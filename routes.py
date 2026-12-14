import json
import os
import secrets
import shutil
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from core import (CHUNK, DATA, FLOOR, KINDS, MAX_UPLOAD, ROOT, TOKEN, Problem, add_job, can_upload,
                  catalog, db, enqueue_control, media_file, safe_id, storage, track_layouts, upload_path, CONTENT)
from mods import reserve_remaining, upload_lock
from downloads import download_mod
from session import Session, WEATHER, validate_content, weather_profiles


class Upload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=160)
    total: int = Field(ge=1, le=MAX_UPLOAD, strict=True)
    replace: bool = False


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=48)
    settings: Session


class Permission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed: bool


def routes(accounts, check_origin, session_cookie):
    router = APIRouter(prefix="/api")

    def account(request: Request):
        who = accounts.session_account(request.cookies.get(session_cookie))
        if not who:
            raise HTTPException(401, "Sign in to Paddock.")
        return who

    def writer(request: Request, who=Depends(account)):
        check_origin(request)
        return who

    def owner(who=Depends(writer)):
        if who["role"] != "owner":
            raise HTTPException(403, "Only the owner can do that.")
        return who

    def uploader(who=Depends(writer)):
        if not can_upload(who):
            raise HTTPException(403, "The owner has not enabled uploads for this account.")
        return who

    @router.get("/me")
    def me(who=Depends(account)):
        return {**dict(who), "can_upload": can_upload(who)}

    @router.get("/catalog")
    def all_content(who=Depends(account)):
        return {
            **catalog(), "storage": storage(who["role"] == "owner"),
            "weather": [{"id": key, "name": value[0]} for key, value in WEATHER.items()],
            "weather_profiles": weather_profiles(),
        }

    @router.get("/media/{kind}/{identifier}")
    def image(kind: Literal["cars", "tracks"], identifier: str,
              asset: Literal["preview", "badge", "outline"] = "preview", layout: str | None = None,
              _who=Depends(account)):
        folder = CONTENT / kind / safe_id(identifier)
        if layout is not None:
            if kind != "tracks":
                raise HTTPException(400, "Only tracks have layouts.")
            if layout:
                safe_id(layout)
            if layout not in dict(track_layouts(folder)):
                raise HTTPException(404, "Track layout unavailable.")
        found = media_file(kind, folder, asset, layout) if folder.is_dir() and not folder.is_symlink() else None
        if not found:
            raise HTTPException(404, "Preview unavailable.")
        path, mime = found
        return FileResponse(path, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})

    @router.get("/configuration")
    def configuration(_who=Depends(account)):
        try:
            state = json.loads((DATA / "lobby-state.json").read_text())
            if state.get("selection"):
                state["selection"] = Session.model_validate(state["selection"]).model_dump()
        except (OSError, ValueError):
            state = {"running": True, "selection": None}
        return state

    @router.post("/sessions", status_code=202)
    def launch(payload: Session, who=Depends(writer)):
        validate_content(payload)
        return {"job": enqueue_control("launch", payload.model_dump(), who["username"])}

    @router.post("/game/{action}", status_code=202)
    def game(action: Literal["start", "stop"], who=Depends(owner)):
        return {"job": enqueue_control(action, {}, who["username"])}

    @router.get("/jobs/{identifier}")
    def job(identifier: str, who=Depends(account)):
        with db() as connection:
            row = connection.execute(
                "SELECT id,kind,username,state,message FROM jobs WHERE id=?", (identifier,),
            ).fetchone()
        if not row or row["username"] != who["username"] and who["role"] != "owner":
            raise HTTPException(404, "Job unavailable.")
        return dict(row)

    @router.get("/presets")
    def presets(who=Depends(account)):
        with db() as connection:
            rows = connection.execute(
                "SELECT name,payload FROM presets WHERE username=? ORDER BY name", (who["username"],),
            ).fetchall()
        return [{"name": row["name"], "settings": Session.model_validate_json(row["payload"]).model_dump()}
                for row in rows]

    @router.put("/presets")
    def store_preset(preset: Preset, who=Depends(writer)):
        name = preset.name.strip()
        if not name:
            raise Problem("Enter a preset name.")
        validate_content(preset.settings)
        with db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            known = connection.execute(
                "SELECT COUNT(*) FROM presets WHERE username=?", (who["username"],),
            ).fetchone()[0]
            if known >= 25 and not connection.execute(
                "SELECT 1 FROM presets WHERE username=? AND name=?", (who["username"], name),
            ).fetchone():
                raise Problem("Remove a preset before saving another.")
            connection.execute(
                "INSERT OR REPLACE INTO presets(username,name,payload) VALUES (?,?,?)",
                (who["username"], name, preset.settings.model_dump_json()),
            )
        return {"name": name}

    @router.delete("/presets/{name}")
    def delete_preset(name: str, who=Depends(writer)):
        with db() as connection:
            connection.execute("DELETE FROM presets WHERE username=? AND name=?", (who["username"], name))
        return {"deleted": True}

    @router.get("/accounts")
    def list_accounts(who=Depends(account)):
        if who["role"] != "owner":
            raise HTTPException(403, "Only the owner can manage accounts.")
        return [{**dict(user), "can_upload": can_upload(user)} for user in accounts.list_users()]

    @router.put("/accounts/{name}/uploads")
    def set_permission(name: str, permission: Permission, _who=Depends(owner)):
        user = next((user for user in accounts.list_users() if user["username"] == name and user["role"] == "driver"), None)
        if not user:
            raise HTTPException(404, "Driver account unavailable.")
        with db() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO upload_permissions(username,allowed) VALUES (?,?)",
                (name, permission.allowed),
            )
        return {"allowed": permission.allowed}

    def get_upload(connection, identifier, who):
        if not TOKEN.fullmatch(identifier):
            raise HTTPException(404, "Upload unavailable.")
        row = connection.execute(
            "SELECT * FROM uploads WHERE id=? AND username=?", (identifier, who["username"]),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Upload unavailable.")
        return row

    @router.post("/uploads", status_code=201)
    def begin(payload: Upload, who=Depends(uploader)):
        if not payload.filename.lower().endswith(".zip") or any(char in payload.filename for char in "/\\\x00"):
            raise Problem("Select an Assetto Corsa ZIP file.")
        if payload.replace and who["role"] != "owner":
            raise HTTPException(403, "Only the owner can replace a mod.")
        identifier = secrets.token_hex(16)
        with db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            count = connection.execute(
                "SELECT COUNT(*) FROM uploads WHERE username=? AND state='uploading'", (who["username"],),
            ).fetchone()[0]
            if count >= 4:
                raise Problem("Resume or cancel an unfinished upload.")
            free = shutil.disk_usage(ROOT).free
            if free - FLOOR - reserve_remaining(connection) < payload.total:
                raise Problem("The Dell has insufficient free space for this upload.")
            connection.execute(
                "INSERT INTO uploads (id,username,filename,total,replace_files,updated) VALUES(?,?,?,?,?,?)",
                (identifier, who["username"], payload.filename, payload.total, int(payload.replace), int(time.time())),
            )
        return {"id": identifier, "offset": 0, "chunk_bytes": CHUNK}

    @router.get("/uploads")
    def resumable(who=Depends(account)):
        with db() as connection:
            rows = connection.execute(
                """SELECT id,filename,total,offset,state,job FROM uploads
                   WHERE username=? AND state IN ('uploading','queued','installing') ORDER BY updated DESC""",
                (who["username"],),
            ).fetchall()
        return [dict(row) for row in rows]

    @router.get("/uploads/{identifier}")
    def upload_status(identifier: str, who=Depends(account)):
        with db() as connection:
            return dict(get_upload(connection, identifier, who))

    @router.put("/uploads/{identifier}/chunk/{offset}")
    async def chunk(identifier: str, offset: int, request: Request, who=Depends(uploader)):
        with upload_lock(identifier):
            with db() as connection:
                row = get_upload(connection, identifier, who)
            if row["state"] != "uploading" or offset != row["offset"]:
                return JSONResponse({"detail": "Resume at the reported offset.", "offset": row["offset"]}, 409)
            expected = min(CHUNK, row["total"] - offset)
            try:
                length = int(request.headers.get("content-length", "-1"))
            except ValueError:
                length = -1
            if expected <= 0 or length != expected or expected > CHUNK:
                raise HTTPException(400, "Chunk length does not match the upload.")
            path = upload_path(identifier)
            mode = "r+b" if path.exists() else "x+b"
            with path.open(mode) as file:
                file.seek(0, os.SEEK_END)
                if file.tell() < offset:
                    raise Problem("Staged upload is incomplete on disk.")
                file.truncate(offset)
                file.seek(offset)
                received = 0
                try:
                    async for piece in request.stream():
                        received += len(piece)
                        if received > expected:
                            raise HTTPException(413, "Chunk is too large.")
                        file.write(piece)
                    if received != expected:
                        raise HTTPException(400, "Chunk was interrupted.")
                    file.flush()
                    os.fsync(file.fileno())
                    with db() as connection:
                        connection.execute(
                            "UPDATE uploads SET offset=?,updated=? WHERE id=?",
                            (offset + received, int(time.time()), identifier),
                        )
                except BaseException:
                    file.truncate(offset)
                    raise
            return {"offset": offset + received}

    @router.post("/uploads/{identifier}/finish", status_code=202)
    def finish(identifier: str, who=Depends(uploader)):
        with upload_lock(identifier), db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = get_upload(connection, identifier, who)
            if row["job"]:
                return {"job": row["job"]}
            if row["state"] != "uploading" or row["offset"] != row["total"]:
                raise Problem("Finish transferring the ZIP first.")
            identifier_for_job = add_job(connection, "import", {"id": identifier}, who["username"])
            connection.execute("UPDATE uploads SET state='queued',job=? WHERE id=?", (identifier_for_job, identifier))
            return {"job": identifier_for_job}

    @router.delete("/uploads/{identifier}")
    def cancel(identifier: str, who=Depends(writer)):
        with upload_lock(identifier), db() as connection:
            row = get_upload(connection, identifier, who)
            if row["state"] != "uploading":
                raise Problem("This transfer is already queued or complete.")
            connection.execute("UPDATE uploads SET state='cancelled' WHERE id=?", (identifier,))
            upload_path(identifier).unlink(missing_ok=True)
        return {"cancelled": True}

    @router.get("/mods/{kind}/{identifier}/download")
    def download(kind: Literal["cars", "tracks"], identifier: str, _who=Depends(account)):
        try:
            return download_mod(kind, identifier)
        except FileNotFoundError:
            raise HTTPException(404, "Only available uploaded mods can be downloaded here.") from None

    @router.delete("/mods/{kind}/{identifier}", status_code=202)
    def remove(kind: Literal["cars", "tracks"], identifier: str, who=Depends(owner)):
        safe_id(identifier)
        with db() as connection:
            if not connection.execute("SELECT 1 FROM mods WHERE kind=? AND id=?", (kind, identifier)).fetchone():
                raise HTTPException(404, "Only uploaded mods can be removed here.")
            return {"job": add_job(connection, "remove", {"kind": kind, "id": identifier}, who["username"])}

    return router
