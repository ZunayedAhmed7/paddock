"""Local UI development server. Production continues to use app:app."""

import json
import os
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from controller import Controller, INTENT
from core import DATA, ID, ROOT, initialize, media_file, read_metadata, track_layouts, valid_car
from session import Session

LOCAL_ROOT = Path(__file__).resolve().parent / "state/local"
CARS = {
    "bmw_z4_gt3": "BMW Z4 GT3", "mercedes_sls_gt3": "Mercedes-Benz SLS AMG GT3",
    "mclaren_mp412c_gt3": "McLaren MP4-12C GT3", "ks_mazda_mx5_cup": "Mazda MX-5 Cup",
    "bmw_m3_e30_drift": "BMW M3 E30 Drift", "bmw_z4_drift": "BMW Z4 Drift",
    "bmw_m3_e30": "BMW M3 E30", "ks_toyota_gt86": "Toyota GT86",
    "lotus_elise_sc": "Lotus Elise SC", "tatuusfa1": "Tatuus FA01",
}
TRACKS = {
    "magione": [("", "Magione", 18)],
    "monza": [("", "Monza GP", 24)],
    "ks_vallelunga": [("club", "Vallelunga Club", 8), ("classic", "Vallelunga Classic", 16)],
    "sample_drift": [("", "Sample Drift Playground", 6)],
    "sample_unknown": [("", "Sample Track — Unknown Capacity", None)],
}
DEFAULT_SELECTION = {
    "track": "magione", "cars": ["bmw_z4_gt3", "mercedes_sls_gt3"],
    "car_slots": {"bmw_z4_gt3": 5, "mercedes_sls_gt3": 5}, "practice": 180,
}


def seed_content(root):
    """Create synthetic catalog fixtures once; never overwrite an existing game."""
    game = root / "game"
    marker = game / ".paddock-demo"
    if game.exists() and not marker.exists() and any(game.iterdir()):
        raise RuntimeError("The local game folder already contains content. Move it aside before using demo mode.")
    game.mkdir(parents=True, exist_ok=True)
    marker.touch(exist_ok=True)

    def write(relative, content):
        path = game / relative
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    for identifier, name in CARS.items():
        write(f"content/cars/{identifier}/data/car.ini", "[INFO]\nSCREEN_NAME=Sample UI fixture\n")
        write(f"content/cars/{identifier}/ui/ui_car.json", json.dumps({"name": name}))
    for identifier, layouts in TRACKS.items():
        for layout, name, pits in layouts:
            suffix = "/" + layout if layout else ""
            write(f"content/tracks/{identifier}/models{('_' + layout) if layout else ''}.ini", "; Sample UI fixture\n")
            write(f"content/tracks/{identifier}{suffix}/data/surfaces.ini", "; Sample UI fixture\n")
            write(f"content/tracks/{identifier}/ui{suffix}/ui_track.json",
                  json.dumps({"name": name, **({"pitboxes": pits} if pits else {})}))
    write("cfg/server_cfg.ini", "[SERVER]\nNAME=Paddock Local Demo\nPASSWORD=\nADMIN_PASSWORD=local-demo-only\n")
    write("cfg/entry_list.ini", "; Entries are generated when you launch a sample session.\n")


def local_content_source():
    explicit = os.environ.get("PADDOCK_LOCAL_ASSETS", "")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if (path / "content/cars").is_dir():
            path /= "content"
        if not (path / "cars").is_dir() or not (path / "tracks").is_dir():
            raise RuntimeError("AssettoCorsaPath must contain content/cars and content/tracks.")
        return path
    steam = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Steam/steamapps"
    libraries = [steam, Path.home() / ".local/share/Steam/steamapps", Path.home() / ".steam/steam/steamapps"]
    for library in list(libraries):
        try:
            text = (library / "libraryfolders.vdf").read_text(encoding="utf-8")
            libraries += [Path(value.replace("\\\\", "\\")) / "steamapps"
                          for value in re.findall(r'"path"\s*"([^"]+)"', text)]
        except OSError:
            pass
    # Prefer Steam's registered game installation over an old loose/server copy.
    libraries = sorted(dict.fromkeys(libraries), key=lambda path: not (path / "appmanifest_244210.acf").is_file())
    for library in libraries:
        content = library / "common/assettocorsa/content"
        if (content / "cars").is_dir() and (content / "tracks").is_dir():
            return content.resolve()
    return None


def import_ui_library(source, root):
    """Copy only UI metadata/artwork into marked, synthetic development content."""
    game = root / "game"
    if not (game / ".paddock-demo").is_file():
        raise RuntimeError("UI artwork can only be imported into a marked demo game folder.")

    def destination(relative):
        target = game / relative
        if target.is_symlink() or not target.resolve().is_relative_to(game.resolve()):
            raise RuntimeError("The demo content destination must stay inside its game folder.")
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def text(relative, value, overwrite=False):
        target = destination(relative)
        if (overwrite or not target.exists()) and (not target.exists() or target.read_text(encoding="utf-8") != value):
            target.write_text(value, encoding="utf-8")

    def metadata(relative, data, keys):
        clean = {key: data[key] for key in keys if key in data}
        text(relative, json.dumps(clean, ensure_ascii=False, indent=2) + "\n", overwrite=True)

    def artwork(kind, folder, target_ui, asset, layout=None):
        found = media_file(kind, folder, asset, layout)
        if not found:
            return
        original, mime = found
        extension = {"image/png":".png", "image/jpeg":".jpg", "image/webp":".webp"}[mime]
        target = destination(target_ui / (("logo" if kind == "tracks" and asset == "badge" else asset) + extension))
        current, incoming = target.stat() if target.exists() else None, original.stat()
        if current is None or (current.st_size, current.st_mtime_ns) != (incoming.st_size, incoming.st_mtime_ns):
            shutil.copy2(original, target)

    counts = {"cars": 0, "tracks": 0}
    for folder in sorted((source / "cars").iterdir()):
        if folder.is_symlink() or not ID.fullmatch(folder.name) or not valid_car(folder):
            continue
        base = Path("content/cars") / folder.name
        data = read_metadata(folder / "ui/ui_car.json")
        metadata(base / "ui/ui_car.json", data or {"name": folder.name}, ("name", "brand", "class", "tags"))
        text(base / "data/car.ini", "[INFO]\nSCREEN_NAME=Sample UI fixture\n")
        for asset in ("preview", "badge"):
            artwork("cars", folder, base / "ui", asset)
        counts["cars"] += 1
    aliases = {"ks_vallelunga": {"club_circuit":"club", "classic_circuit":"classic"}}
    for folder in sorted((source / "tracks").iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not ID.fullmatch(folder.name):
            continue
        layouts = track_layouts(folder)
        if not layouts:
            continue
        base = Path("content/tracks") / folder.name
        common = read_metadata(folder / "ui/ui_track.json") or {
            "name": str(layouts[0][1].get("name", folder.name)).split(" - ")[0],
        }
        metadata(base / "ui/ui_track.json", common, ("name", "country", "city", "length", "pitboxes"))
        for asset in ("preview", "outline", "badge"):
            artwork("tracks", folder, base / "ui", asset)
        for source_layout, data in layouts:
            layout = aliases.get(folder.name, {}).get(source_layout, source_layout)
            relative = Path(layout) if layout else Path()
            text(base / (f"models_{layout}.ini" if layout else "models.ini"), "; Sample UI fixture\n")
            text(base / relative / "data/surfaces.ini", "; Sample UI fixture\n")
            metadata(base / "ui" / relative / "ui_track.json", data, ("name", "country", "city", "length", "pitboxes"))
            for asset in ("preview", "outline", "badge"):
                artwork("tracks", folder, base / "ui" / relative, asset, source_layout)
        counts["tracks"] += 1
    return counts


class DemoProcess:
    def poll(self):
        return None


class DemoController(Controller):
    """Use the real job/config pipeline with an in-memory game process."""

    def __init__(self):
        super().__init__()
        self.lock = threading.RLock()
        self.clients = 0
        self.started = time.monotonic()
        self.selection = Session.model_validate(self.intent["selection"] or DEFAULT_SELECTION)

    def start_game(self, selection=None):
        self.selection = selection or Session.model_validate(self.intent["selection"] or DEFAULT_SELECTION)
        self.process = DemoProcess()
        self.started = time.monotonic()

    def stop_game(self):
        self.process = None
        self.clients = 0

    def probe(self):
        with self.lock:
            if self.process is None:
                return None
            selection = self.selection
            phases = ([1] if selection.practice else [])
            if selection.mode == "race":
                phases += ([2] if selection.qualifying else []) + [3]
            duration = (selection.practice if phases[0] == 1 else selection.qualifying) * 60
            remaining = duration - int(time.monotonic() - self.started) % duration if duration else 0
            return {
                "name": "Paddock Local Demo", "track": selection.track + ("-" + selection.layout if selection.layout else ""),
                "cars": selection.cars, "clients": self.clients, "maxclients": selection.drivers,
                "session": 0, "sessiontypes": phases, "timeleft": remaining, "pass": False, "timed": False,
            }

    def execute(self, job):
        with self.lock:
            return super().execute(job)

    def auto_start(self):
        with self.lock:
            super().auto_start()

    def set_scenario(self, scenario):
        with self.lock:
            if scenario == "offline":
                self.stop_game()
                self.save_intent(False, self.intent["selection"])
            else:
                if self.process is None:
                    self.start_game()
                self.clients = min(2, self.selection.drivers) if scenario == "busy" else 0
                self.save_intent(True, self.selection.model_dump())


class Scenario(BaseModel):
    scenario: Literal["empty", "busy", "offline"]


def create_app():
    if ROOT != LOCAL_ROOT.resolve() or DATA != (LOCAL_ROOT / "state").resolve() or os.environ.get("PADDOCK_PUBLIC_ORIGIN"):
        raise RuntimeError("Demo mode only runs in this checkout's state/local folder with no public origin. Use dev.ps1.")
    seed_content(ROOT)
    source = local_content_source()
    imported = import_ui_library(source, ROOT) if source else None
    if imported:
        print(f"Loaded UI artwork and metadata for {imported['cars']} cars and {imported['tracks']} tracks.")
    initialize()
    import app as panel

    controller = DemoController()
    if not INTENT.exists():
        controller.save_intent(True, controller.selection.model_dump())
    if controller.intent["running"]:
        # Generate initial configs through the same validation used for a launch.
        controller.apply_session(controller.selection.model_dump())

    @asynccontextmanager
    async def lifespan(_app):
        worker = threading.Thread(target=controller.run, name="paddock-demo-controller", daemon=True)
        worker.start()
        try:
            yield
        finally:
            controller.shutdown = True
            worker.join(timeout=5)

    demo = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    demo.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def account(request):
        who = panel.accounts.session_account(request.cookies.get(panel.SESSION_COOKIE))
        if not who:
            raise HTTPException(401, "Sign in to Paddock.")
        return who

    @demo.get("/")
    def index(request: Request):
        if not panel.accounts.session_account(request.cookies.get(panel.SESSION_COOKIE)):
            return panel.redirect("/login")
        banner = '''<aside class="wrap demo-banner" aria-label="Local demo controls">
          <div><strong>Local demo</strong><span>Sample content · session launches are simulated</span></div>
          <label for="demo-scenario">Demo lobby</label>
          <select id="demo-scenario"><option value="empty">Online · empty</option>
            <option value="busy">Online · drivers connected</option><option value="offline">Offline</option></select>
          <span id="demo-feedback" role="status"></span>
        </aside>'''
        if imported:
            banner = banner.replace("Sample content · session launches are simulated", "Installed car and track artwork · session launches are simulated")
        scenario = "offline" if controller.process is None else "busy" if controller.clients else "empty"
        banner = banner.replace(f'value="{scenario}"', f'value="{scenario}" selected')
        markup = (panel.WEB / "index.html").read_text(encoding="utf-8")
        markup = markup.replace('  <main id="main"', banner + '\n  <main id="main"', 1)
        markup = markup.replace("</body>", '<script type="module" src="/dev-controls.mjs"></script>\n</body>')
        return HTMLResponse(panel.versioned_markup(markup), headers=panel.PAGE_HEADERS)

    @demo.get("/api/session")
    def session_status(request: Request):
        account(request)
        info = controller.probe()
        if info is None:
            return JSONResponse({"online": False}, status_code=503, headers=panel.PRIVATE_HEADERS)
        return JSONResponse({"online": True, **panel.GameStatus.model_validate(info).model_dump(), "join_address": ""},
                            headers=panel.PRIVATE_HEADERS)

    @demo.post("/dev/scenario")
    def scenario(payload: Scenario, request: Request):
        account(request)
        panel.check_origin(request)
        controller.set_scenario(payload.scenario)
        return JSONResponse({"scenario": payload.scenario}, headers=panel.PRIVATE_HEADERS)

    @demo.get("/dev-controls.mjs")
    def controls_script():
        return FileResponse(panel.WEB / "dev-controls.mjs", media_type="text/javascript")

    demo.mount("/", panel.app)
    return demo
