import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

workspace = tempfile.TemporaryDirectory()
os.environ["PADDOCK_ROOT"] = workspace.name
os.environ["PADDOCK_PUBLIC_ORIGIN"] = "https://paddock.example.com"
os.environ["PADDOCK_DATA_DIR"] = str(Path(workspace.name) / "state")

import app
from controller import Controller, ENTRIES, SERVER, INTENT, ROLLBACK
from core import CONTENT, Problem, db
from mods import install_mods, parse_members, remove_mod, upload_lock
from session import Session, render_configs

VANILLA = b"[SERVER]\nNAME=Paddock\nPASSWORD=localgame\nADMIN_PASSWORD=localadmin\nTRACK=magione\nCARS=bmw_m3_e30\n[WEATHER_4]\nGRAPHICS=3_clear\n"
START_SETUP = {"track": "magione", "cars": ["bmw_m3_e30"], "drivers": 3, "clock": "17:15"}
INFO = {
    "name": "Paddock", "cars": ["bmw_m3_e30"], "track": "magione", "clients": 1,
    "maxclients": 18, "session": 0, "sessiontypes": [1, 2, 3], "timeleft": 120, "pass": True,
}
ORIGIN = {"Origin": "http://127.0.0.1:8765"}


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for name, value in files.items():
            package.writestr(name, value)
    return data


class GoodGameResponse(io.BytesIO):
    pass


class PaddockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tr = CONTENT / "tracks/magione"
        (tr / "data").mkdir(parents=True)
        (tr / "ui").mkdir()
        (tr / "models.ini").write_text("track")
        (tr / "data/surfaces.ini").write_text("surfaces")
        (tr / "ui/ui_track.json").write_text('{"name":"Magione","pitboxes":"18"}')
        car = CONTENT / "cars/bmw_m3_e30"
        car.mkdir(parents=True)
        (car / "data.acd").write_bytes(b"sample")
        SERVER.parent.mkdir(parents=True)
        SERVER.write_bytes(VANILLA)
        ENTRIES.write_bytes(b"[CAR_0]\nMODEL=bmw_m3_e30\n")
        app.accounts.add_user("owner", "test owner passphrase", "owner")
        app.accounts.add_user("driver", "test driver passphrase", "driver")

    def login(self, name):
        client = TestClient(app.app, base_url=ORIGIN["Origin"])
        result = client.post("/login", data={"username": name, "password": f"test {name} passphrase"},
                             headers=ORIGIN, follow_redirects=False)
        self.assertEqual(result.status_code, 303)
        return client

    def test_signed_out_and_origin(self):
        client = TestClient(app.app, base_url=ORIGIN["Origin"])
        self.assertEqual(client.get("/api/session").status_code, 401)
        self.assertEqual(client.get("/", follow_redirects=False).headers["location"], "/login")
        with self.login("driver") as driver:
            self.assertEqual(driver.post("/api/sessions", json=START_SETUP, headers={"Origin":"http://other.invalid"}).status_code, 403)
            self.assertEqual(driver.post("/api/game/stop", headers=ORIGIN).status_code, 403)

    def test_live_count_and_queue_serialization(self):
        with self.login("owner") as client:
            with patch.object(app.game_http, "open", return_value=GoodGameResponse(json.dumps(INFO).encode())):
                self.assertEqual(client.get("/api/session").json()["clients"], 1)
            result = client.post("/api/sessions", headers=ORIGIN, json=START_SETUP)
            self.assertEqual(result.status_code, 202, result.text)
            self.assertEqual(client.post("/api/sessions", headers=ORIGIN, json=START_SETUP).status_code, 409)
            job = Controller().take_job()
            self.assertEqual(job["state"], "queued")
            self.assertEqual(json.loads(job["payload"])["drivers"], 3)
            with db() as connection:
                connection.execute("DELETE FROM jobs WHERE id=?", (job["id"],))

    def test_public_https_origin_and_cookie(self):
        origin = {"Origin": "https://paddock.example.com"}
        with TestClient(app.app, base_url="https://paddock.example.com") as client:
            response = client.post("/login", headers=origin,
                                   data={"username":"owner", "password":"test owner passphrase"},
                                   follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertIn("Secure", response.headers["set-cookie"])
            self.assertEqual(client.get("/api/me").json()["role"], "owner")
            self.assertEqual(client.post("/logout", headers={"Origin":"https://unrelated.example"}).status_code, 403)
            self.assertEqual(client.post("/logout", headers=origin, follow_redirects=False).status_code, 303)

    def test_build_three_entries_and_preserve_credentials(self):
        server, entries = render_configs(Session.model_validate(START_SETUP), VANILLA)
        self.assertIn(b"PASSWORD=localgame", server)
        self.assertIn(b"ADMIN_PASSWORD=localadmin", server)
        self.assertIn(b"REGISTER_TO_LOBBY=0", server)
        self.assertIn(b"SUN_ANGLE=68", server)
        self.assertNotIn(b"WEATHER_4", server)
        self.assertEqual(entries.count(b"[CAR_"), 3)
        with self.assertRaises(Problem):
            render_configs(Session.model_validate({**START_SETUP, "drivers": 24}), VANILLA)

    def test_busy_and_rollback(self):
        controller = Controller()
        process = unittest.mock.Mock()
        process.poll.return_value = None
        controller.process = process
        with patch.object(controller, "probe", return_value=INFO):
            with self.assertRaisesRegex(Problem, "drivers"):
                controller.require_empty()
        old_config, old_entries = SERVER.read_bytes(), ENTRIES.read_bytes()
        with patch.object(controller, "probe", return_value={**INFO, "clients": 0}), \
             patch.object(controller, "stop_game"), \
             patch.object(controller, "start_game", side_effect=[Problem("failed"), None]):
            with self.assertRaisesRegex(Problem, "failed"):
                controller.apply_session(START_SETUP)
        self.assertEqual(SERVER.read_bytes(), old_config)
        self.assertEqual(ENTRIES.read_bytes(), old_entries)
        self.assertFalse(ROLLBACK.exists())

    def test_archive_validation(self):
        for name in ["content/cars/example/unsupported.exe", "content/cars/example/./data.acd"]:
            with zipfile.ZipFile(archive({name:b"test"})) as package:
                with self.assertRaises(Problem):
                    parse_members(package)

    def test_upload_lock_excludes_other_processes_and_releases_after_error(self):
        identifier = "a" * 32
        contender = """
from core import Problem
from mods import upload_lock
try:
    with upload_lock("a" * 32):
        pass
except Problem:
    raise SystemExit(0)
raise SystemExit("A concurrent process acquired the upload lock.")
"""
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            with upload_lock(identifier):
                result = subprocess.run(
                    [sys.executable, "-c", contender], cwd=Path(__file__).resolve().parent.parent,
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                raise RuntimeError("interrupted")
        with upload_lock(identifier):
            pass

    @patch.object(shutil, "disk_usage", return_value=shutil._ntuple_diskusage(100 * 1024**3, 20 * 1024**3, 80 * 1024**3))
    def test_permission_resumable_install_owner_removal(self, _disk):
        data = archive({"content/cars/test-car/data.acd": b"test data"}).getvalue()
        with self.login("owner") as owner, self.login("driver") as driver:
            metadata = {"filename": "car.zip", "total": len(data)}
            self.assertEqual(driver.post("/api/uploads", headers=ORIGIN, json=metadata).status_code, 403)
            self.assertEqual(owner.put("/api/accounts/driver/uploads", headers=ORIGIN, json={"allowed": True}).status_code, 200)
            response = driver.post("/api/uploads", headers=ORIGIN, json=metadata)
            self.assertEqual(response.status_code, 201, response.text)
            identifier = response.json()["id"]
            self.assertEqual(owner.get(f"/api/uploads/{identifier}").status_code, 404)
            offset_conflict = driver.put(f"/api/uploads/{identifier}/chunk/1", headers=ORIGIN, content=data)
            self.assertEqual(offset_conflict.status_code, 409)
            chunk = driver.put(f"/api/uploads/{identifier}/chunk/0", headers=ORIGIN, content=data)
            self.assertEqual(chunk.status_code, 200, chunk.text)
            status = driver.get(f"/api/uploads/{identifier}").json()
            self.assertEqual(status["offset"], len(data))
            finished = driver.post(f"/api/uploads/{identifier}/finish", headers=ORIGIN)
            self.assertEqual(finished.status_code, 202, finished.text)
            self.assertEqual(install_mods(Controller(), identifier, "driver"), "Installed 1 mod folder.")
            self.assertTrue((CONTENT / "cars/test-car/data.acd").is_file())
            self.assertIn("test-car", {car["id"] for car in driver.get("/api/catalog").json()["cars"]})
            self.assertEqual(driver.delete("/api/mods/cars/test-car", headers=ORIGIN).status_code, 403)
            self.assertEqual(owner.delete("/api/mods/cars/test-car", headers=ORIGIN).status_code, 202)
            remove_mod(Controller(), "cars", "test-car")
            self.assertFalse((CONTENT / "cars/test-car").exists())
