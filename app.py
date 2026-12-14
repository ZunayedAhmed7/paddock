import hashlib
import os
import re
import time
from collections import deque
from html import escape
from http.client import HTTPException as UpstreamHTTPException
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from core import Problem, initialize
from routes import routes

from account_store import AccountStore, MAX_PASSWORD, SESSION_SECONDS, USERNAME, clean_password, clean_username

WEB = Path(__file__).resolve().parent / "web"
LOGIN_MARKUP = (WEB / "login.html").read_text(encoding="utf-8")
PANEL_ASSETS = {
    "paddock.css": "text/css",
    "session-setup.css": "text/css",
    "live.js": "text/javascript",
    "session-builder.mjs": "text/javascript",
    "session-slots.mjs": "text/javascript",
}
GAME_STATUS_URL = "http://127.0.0.1:8081/INFO"
STATUS_LIMIT_BYTES = 32_768
LOGIN_LIMIT_BYTES = 4096
SESSION_COOKIE = "paddock_session"
PRIVATE_HEADERS = {"Cache-Control": "no-store"}
PAGE_HEADERS = {
    **PRIVATE_HEADERS,
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; font-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}


class LoginRateLimit:
    def __init__(self):
        self.attempts = deque()
        self.lock = Lock()

    def reserve_attempt(self, username):
        with self.lock:
            now = time.monotonic()
            while self.attempts and self.attempts[0][0] <= now - 60:
                self.attempts.popleft()
            account_attempts = sum(name == username for _, name in self.attempts)
            if len(self.attempts) >= 30 or account_attempts >= 5:
                return False
            self.attempts.append((now, username))
            return True


class SkipRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GameStatus(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    track: str = Field(min_length=1, max_length=200)
    cars: list[str] = Field(max_length=200)
    clients: int = Field(ge=0, strict=True)
    maxclients: int = Field(ge=1, strict=True)
    session: int
    sessiontypes: list[int] = Field(max_length=30)
    timeleft: int
    pass_required: bool = Field(validation_alias="pass")
    timed: bool = False


game_http = build_opener(ProxyHandler({}), SkipRedirects())
initialize()
accounts = AccountStore()
login_limit = LoginRateLimit()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
public = urlsplit(os.environ.get("PADDOCK_PUBLIC_ORIGIN", ""))
if public.geturl() and (public.scheme != "https" or not public.hostname or
                       public.netloc != public.hostname or public.path or public.query or public.fragment):
    raise ValueError("PADDOCK_PUBLIC_ORIGIN must be an HTTPS origin with no path.")
hosts = ["127.0.0.1", "localhost"]
if public.hostname:
    hosts.append(public.hostname)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)


def external_request(request):
    return public.hostname is not None and request.url.hostname == public.hostname


def redirect(path):
    return RedirectResponse(path, status_code=303, headers=PRIVATE_HEADERS)


def panel_asset_bundle():
    assets = {name: (WEB / name).read_bytes() for name in PANEL_ASSETS}
    digest = hashlib.sha256()
    for name, content in assets.items():
        digest.update(f"{name} {len(content)}\n".encode("ascii"))
        digest.update(content)
    return digest.hexdigest()[:16], assets


def versioned_markup(markup):
    version, _ = panel_asset_bundle()
    for name in PANEL_ASSETS:
        url = f'"/assets/{version}/{name}"'
        markup = markup.replace(f'"/{name}"', url).replace(f'"./{name}"', url)
    return markup


def show_login(message="", status_code=200, headers=None):
    error = f'<p class="paddock-login-error" role="alert">{escape(message)}</p>' if message else ""
    return HTMLResponse(
        versioned_markup(LOGIN_MARKUP).replace("<!-- LOGIN_ERROR -->", error),
        status_code=status_code,
        headers={**PAGE_HEADERS, **(headers or {})},
    )


def check_origin(request):
    header = request.headers.get("origin") or request.headers.get("referer", "")
    try:
        source = urlsplit(header)
    except ValueError:
        raise HTTPException(403, "Origin check failed.") from None
    expected = ("https", public.netloc) if external_request(request) else (request.url.scheme, request.url.netloc.lower())
    if (source.scheme, source.netloc.lower()) != expected:
        raise HTTPException(403, "Origin check failed.")


async def login_fields(request):
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Submit the sign-in form.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > LOGIN_LIMIT_BYTES:
            raise HTTPException(413, "Sign-in form is too large.")
        body.extend(chunk)
    return parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=2, errors="strict")


@app.get("/login")
def login_page(request: Request):
    if accounts.session_account(request.cookies.get(SESSION_COOKIE)):
        return redirect("/")
    return show_login()


@app.post("/login")
async def login(request: Request):
    check_origin(request)
    try:
        fields = await login_fields(request)
    except ValueError:
        return show_login("Enter your username and web password.", 400)

    username = clean_username(fields.get("username", [""])[0])
    password = clean_password(fields.get("password", [""])[0])
    # Use one limit for malformed usernames to keep the attempt counter bounded.
    valid_username = USERNAME.fullmatch(username) is not None
    if not login_limit.reserve_attempt(username if valid_username else ""):
        return show_login("Too many sign-in attempts. Try again in a minute.", 429, {"Retry-After": "60"})
    if not valid_username or not 1 <= len(password) <= MAX_PASSWORD:
        return show_login("The username or password is incorrect.", 401)

    token = await run_in_threadpool(accounts.authenticate, username, password)
    if token is None:
        return show_login("The username or password is incorrect.", 401)

    await run_in_threadpool(accounts.revoke_session, request.cookies.get(SESSION_COOKIE))
    response = redirect("/")
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
        secure=external_request(request) or request.url.scheme == "https",
    )
    return response


@app.post("/logout")
def logout(request: Request):
    check_origin(request)
    accounts.revoke_session(request.cookies.get(SESSION_COOKIE))
    response = redirect("/login")
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, samesite="strict", secure=external_request(request) or request.url.scheme == "https",
    )
    return response


@app.get("/")
def index(request: Request):
    if not accounts.session_account(request.cookies.get(SESSION_COOKIE)):
        return redirect("/login")
    markup = (WEB / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(versioned_markup(markup), headers=PAGE_HEADERS)


@app.get("/preview")
def preview(request: Request):
    if not accounts.session_account(request.cookies.get(SESSION_COOKIE)):
        return redirect("/login")
    markup = (WEB / "preview.html").read_text(encoding="utf-8")
    return HTMLResponse(
        versioned_markup(markup),
        headers={
            **PAGE_HEADERS,
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; font-src 'self' data:; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'"
            ),
        },
    )


@app.get("/assets/{version}/{name}")
def panel_asset(version: str, name: str):
    current, assets = panel_asset_bundle()
    if version != current or name not in assets:
        raise HTTPException(404, "Panel asset unavailable.")
    return Response(
        assets[name], media_type=PANEL_ASSETS[name],
        headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/paddock.css")
def stylesheet():
    return FileResponse(WEB / "paddock.css", media_type="text/css")


@app.get("/live.js")
def script():
    return FileResponse(WEB / "live.js", media_type="text/javascript")


@app.get("/session-slots.mjs")
def session_slots_script():
    return FileResponse(WEB / "session-slots.mjs", media_type="text/javascript")


@app.get("/session-setup.css")
def session_setup_stylesheet():
    return FileResponse(WEB / "session-setup.css", media_type="text/css")


@app.get("/session-builder.mjs")
def session_builder_script():
    return FileResponse(WEB / "session-builder.mjs", media_type="text/javascript")


@app.get("/api/session")
def session_status(request: Request):
    if not accounts.session_account(request.cookies.get(SESSION_COOKIE)):
        return JSONResponse({"error": "sign_in_required"}, status_code=401, headers=PRIVATE_HEADERS)
    try:
        with game_http.open(GAME_STATUS_URL, timeout=1.5) as response:
            body = response.read(STATUS_LIMIT_BYTES + 1)
        if len(body) > STATUS_LIMIT_BYTES:
            raise ValueError
        status = GameStatus.model_validate_json(body)
        if status.clients > status.maxclients:
            raise ValueError
    except (OSError, UpstreamHTTPException, ValueError):
        return JSONResponse({"online": False}, status_code=503, headers=PRIVATE_HEADERS)

    host = os.environ.get("PADDOCK_JOIN_HOST", "")
    address = host + ":8081" if re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host) else ""
    return JSONResponse(
        {"online": True, **status.model_dump(), "join_address": address},
        headers=PRIVATE_HEADERS,
    )

@app.exception_handler(Problem)
async def show_problem(_request, error):
    return JSONResponse({"detail": str(error)}, status_code=409, headers=PRIVATE_HEADERS)


@app.middleware("http")
async def private_api(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(routes(accounts, check_origin, SESSION_COOKIE))
