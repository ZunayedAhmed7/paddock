import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

workspace = tempfile.TemporaryDirectory()
os.environ["PADDOCK_ROOT"] = workspace.name
os.environ["PADDOCK_PUBLIC_ORIGIN"] = "https://paddock.example.com"
os.environ["PADDOCK_DATA_DIR"] = str(Path(workspace.name) / "state")

import app
from artwork import export_artwork, install_artwork
from controller import Controller, ENTRIES, SERVER, INTENT, ROLLBACK
from core import CONTENT, Problem, catalog, db, media_file, media_url, upload_path
import dev
from downloads import download_mod
from mods import JOURNAL, install_mods, mod_lock, parse_members, remove_mod, upload_lock
from session import Session, parser, render_configs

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
        for identifier in ("mercedes_sls_gt3", "mclaren_mp412c_gt3"):
            extra = CONTENT / "cars" / identifier
            extra.mkdir(parents=True)
            (extra / "data.acd").write_bytes(b"sample")
        SERVER.parent.mkdir(parents=True)
        SERVER.write_bytes(VANILLA)
        ENTRIES.write_bytes(b"[CAR_0]\nMODEL=bmw_m3_e30\n")
        app.accounts.add_user("owner", "test owner passphrase", "owner")
        app.accounts.add_user("driver", "test driver passphrase", "driver")

    def setUp(self):
        app.login_limit.attempts.clear()

    def login(self, name):
        client = TestClient(app.app, base_url=ORIGIN["Origin"])
        result = client.post("/login", data={"username": name, "password": f"test {name} passphrase"},
                             headers=ORIGIN, follow_redirects=False)
        self.assertEqual(result.status_code, 303)
        return client

    def test_frontend_assets_change_urls_together(self):
        with tempfile.TemporaryDirectory() as directory:
            web = Path(directory) / "web"
            shutil.copytree(app.WEB, web)
            with patch.object(app, "WEB", web), self.login("owner") as client:
                dashboard = client.get("/").text
                entry = re.search(r'src="(/assets/[a-f0-9]{16}/)live\.js"', dashboard)
                self.assertIsNotNone(entry)
                base = entry[1]
                self.assertIn(base + "paddock.css", dashboard)
                self.assertIn(base + "session-builder.mjs", client.get("/preview").text)
                for filename in ("live.js", "session-builder.mjs", "session-slots.mjs"):
                    response = client.get(base + filename)
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.headers["content-type"].startswith("text/javascript"))
                    self.assertIn("immutable", response.headers["cache-control"])
                self.assertEqual(client.get(base + "index.html").status_code, 404)

                with (web / "session-slots.mjs").open("a", encoding="utf-8") as script:
                    script.write("\n// Simulate a change to an imported module.\n")
                updated = re.search(r'src="(/assets/[a-f0-9]{16}/)live\.js"', client.get("/").text)
                self.assertIsNotNone(updated)
                self.assertNotEqual(updated[1], base)
                self.assertEqual(client.get(base + "session-slots.mjs").status_code, 404)
                self.assertEqual(client.get(updated[1] + "session-slots.mjs").status_code, 200)

    def test_stock_artwork_import_fills_existing_server_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            steam = root / "assettocorsa/content"
            server = root / "server/content"
            car = Path("cars/abarth500")
            track = Path("tracks/ks_barcelona")
            for content in (steam, server):
                (content / car / "ui").mkdir(parents=True)
                (content / car / "data.acd").write_bytes(b"existing physics")
                (content / track / "layout_gp/data").mkdir(parents=True)
                (content / track / "layout_gp/data/surfaces.ini").write_text("existing surface")
                (content / track / "models_layout_gp.ini").write_text("existing layout")

            photo = b"\xff\xd8\xff\xe0" + b"car preview"
            outline = b"\x89PNG\r\n\x1a\n" + b"track outline"
            (steam / car / "skins/white").mkdir(parents=True)
            (steam / car / "skins/white/preview.jpg").write_bytes(photo)
            (steam / car / "ui/ui_car.json").write_text('{"name":"Abarth 500","brand":"Abarth"}')
            (steam / car / "ui/badge.png").write_bytes(outline + b" incoming")
            (server / car / "ui/badge.png").write_bytes(outline + b" existing")
            (steam / track / "ui/layout_gp").mkdir(parents=True)
            (steam / track / "ui/layout_gp/preview.jpg").write_bytes(photo)
            (steam / track / "ui/layout_gp/outline.png").write_bytes(outline)
            (steam / track / "ui/layout_gp/ui_track.json").write_text('{"name":"Barcelona GP","pitboxes":24}')
            (steam / "cars/client_only/ui").mkdir(parents=True)
            (steam / "cars/client_only/data.acd").write_bytes(b"client-only physics")
            (steam / "cars/client_only/ui/preview.jpg").write_bytes(photo)

            pack = root / "artwork.zip"
            self.assertEqual(export_artwork(steam.parent, pack), 7)
            with zipfile.ZipFile(pack) as bundle:
                self.assertTrue(all("/ui/" in filename for filename in bundle.namelist()))
            self.assertEqual(install_artwork(pack, server), {"added": 5, "existing": 1, "unmatched": 1})
            self.assertEqual(install_artwork(pack, server), {"added": 0, "existing": 6, "unmatched": 1})
            self.assertFalse((server / "cars/client_only").exists())
            self.assertEqual((server / car / "data.acd").read_bytes(), b"existing physics")
            self.assertEqual((server / car / "ui/badge.png").read_bytes(), outline + b" existing")

            with patch("core.CONTENT", server), patch("routes.CONTENT", server), self.login("owner") as client:
                available = client.get("/api/catalog").json()
                self.assertEqual(available["cars"][0]["name"], "Abarth 500")
                self.assertEqual(client.get(available["cars"][0]["image"]).content, photo)
                layout = available["tracks"][0]["layouts"][0]
                self.assertEqual((layout["name"], layout["pitboxes"]), ("Barcelona GP", 24))
                self.assertEqual(client.get(layout["image"]).content, photo)
                self.assertEqual(client.get(layout["outline"]).content, outline)

    @contextmanager
    def uploaded_mod(self, kind, identifier, files):
        root = CONTENT / kind / identifier
        self.assertTrue(root.resolve().is_relative_to(CONTENT.resolve()))
        try:
            for name, data in files.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            with db() as connection:
                connection.execute("INSERT INTO mods VALUES (?,?,?,?,?)",
                                   (kind, identifier, sum(map(len, files.values())), "owner", int(time.time())))
            yield root
        finally:
            with db() as connection:
                connection.execute("DELETE FROM mods WHERE kind=? AND id=?", (kind, identifier))
            self.assertTrue(root.resolve().is_relative_to(CONTENT.resolve()))
            shutil.rmtree(root, ignore_errors=True)

    def test_download_uploaded_car_and_track_for_signed_in_drivers(self):
        car_files = {"data/car.ini": b"[INFO]\nSCREEN_NAME=Downloaded car\n", "ui/ui_car.json": b'{"name":"Download Car"}'}
        track_files = {"models.ini": b"track", "data/surfaces.ini": b"surfaces", "ui/ui_track.json": b'{"name":"Download Track"}'}
        with self.uploaded_mod("cars", "download_car", car_files) as car, \
             self.uploaded_mod("tracks", "download_track", track_files):
            with TestClient(app.app, base_url=ORIGIN["Origin"]) as anonymous:
                self.assertEqual(anonymous.get("/api/mods/cars/download_car/download").status_code, 401)
            with self.login("driver") as driver:
                self.assertFalse(driver.get("/api/me").json()["can_upload"])
                for kind, identifier, files in (("cars", "download_car", car_files), ("tracks", "download_track", track_files)):
                    response = driver.get(f"/api/mods/{kind}/{identifier}/download")
                    self.assertEqual(response.status_code, 200, response.text[:200] if response.status_code != 200 else "")
                    self.assertEqual(response.headers["content-type"], "application/zip")
                    self.assertIn(f'filename="{identifier}.zip"', response.headers["content-disposition"])
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
                        expected = {f"content/{kind}/{identifier}/{name}": data for name, data in files.items()}
                        self.assertEqual(set(package.namelist()), set(expected))
                        for name, data in expected.items():
                            self.assertEqual(package.read(name), data)
                        self.assertIsNone(package.testzip())
                        _, size = parse_members(package)
                        self.assertEqual(size, sum(map(len, files.values())))
                self.assertEqual(driver.get("/api/mods/cars/bmw_m3_e30/download").status_code, 404)
                self.assertEqual(driver.get("/api/mods/cars/missing/download").status_code, 404)
                self.assertEqual(driver.get("/api/mods/other/download_car/download").status_code, 422)
                self.assertEqual(driver.get("/api/mods/cars/bad.name/download").status_code, 409)
                (car / "ui/ui_car.json").write_bytes(b'{"name":"Updated Version"}')
                response = driver.get("/api/mods/cars/download_car/download")
                with zipfile.ZipFile(io.BytesIO(response.content)) as package:
                    self.assertEqual(package.read("content/cars/download_car/ui/ui_car.json"), b'{"name":"Updated Version"}')
            with mod_lock("cars", "download_car"):
                pass

    def test_download_prevents_removal_and_replacement_until_finished(self):
        with self.uploaded_mod("cars", "download_locked", {"data.acd": b"old version"}) as root:
            response = download_mod("cars", "download_locked")
            transfer = "b" * 32
            data = archive({"content/cars/download_locked/data.acd": b"new version"}).getvalue()
            upload_path(transfer).write_bytes(data)
            try:
                with db() as connection:
                    connection.execute(
                        "INSERT INTO uploads(id,username,filename,total,offset,replace_files,state,updated) VALUES(?,?,?,?,?,?,?,?)",
                        (transfer, "owner", "replacement.zip", len(data), len(data), 1, "queued", int(time.time())),
                    )
                with self.assertRaisesRegex(Problem, "being downloaded"):
                    remove_mod(Controller(), "cars", "download_locked")
                with self.assertRaisesRegex(Problem, "being downloaded"):
                    install_mods(Controller(), transfer, "owner")
                self.assertEqual((root / "data.acd").read_bytes(), b"old version")
                self.assertFalse(JOURNAL.exists())
                response.close()
                with db() as connection:
                    connection.execute("UPDATE uploads SET state='queued' WHERE id=?", (transfer,))
                install_mods(Controller(), transfer, "owner")
                self.assertEqual((root / "data.acd").read_bytes(), b"new version")
            finally:
                response.close()
                upload_path(transfer).unlink(missing_ok=True)
                with db() as connection:
                    connection.execute("DELETE FROM uploads WHERE id=?", (transfer,))

    def test_download_cancellation_releases_stream_and_lock(self):
        with self.uploaded_mod("cars", "download_cancel", {"data.acd": os.urandom(1024 * 1024)}):
            response = download_mod("cars", "download_cancel")
            interrupted = []

            async def receive():
                await asyncio.Event().wait()

            async def send(message):
                if message["type"] == "http.response.body" and message.get("body"):
                    interrupted.append(True)
                    raise asyncio.CancelledError()

            try:
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(response({"type":"http", "asgi":{"spec_version":"2.4"}}, receive, send))
                self.assertTrue(interrupted)
                self.assertIsNone(response.archive.gi_frame)
                with mod_lock("cars", "download_cancel"):
                    pass
            finally:
                response.close()

    def test_download_refuses_unsafe_files_and_archive_limit_overflows(self):
        with self.uploaded_mod("cars", "download_unsafe", {"data.acd": b"sample car", "ui/ui_car.json": b"{}"}) as root:
            with self.login("owner") as owner:
                (root / "unsafe.exe").write_bytes(b"unsupported")
                self.assertEqual(owner.get("/api/mods/cars/download_unsafe/download").status_code, 409)
                (root / "unsafe.exe").unlink()
                with patch("downloads.MAX_FILES", 1):
                    self.assertEqual(owner.get("/api/mods/cars/download_unsafe/download").status_code, 409)
                with patch("downloads.MAX_EXPANDED", 1):
                    self.assertEqual(owner.get("/api/mods/cars/download_unsafe/download").status_code, 409)
            with mod_lock("cars", "download_unsafe"):
                pass

    def test_download_refuses_links_outside_the_mod(self):
        with self.uploaded_mod("cars", "download_link", {"data.acd": b"sample car"}) as root, \
             tempfile.TemporaryDirectory() as outside:
            secret = Path(outside) / "private.ini"
            secret.write_bytes(b"private content must never be downloaded")
            try:
                (root / "linked.ini").symlink_to(secret)
            except OSError:
                self.skipTest("Creating symbolic links is unavailable on this host.")
            with self.login("driver") as driver:
                response = driver.get("/api/mods/cars/download_link/download")
                self.assertEqual(response.status_code, 409)
                self.assertNotIn("private content", response.text)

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

    def test_per_car_entries_and_looping_practice(self):
        counts = {"bmw_m3_e30": 5, "mercedes_sls_gt3": 3, "mclaren_mp412c_gt3": 2}
        selection = Session(track="magione", cars=list(counts), car_slots=counts)
        self.assertEqual(selection.drivers, 10)
        self.assertEqual(selection.practice, 180)
        server_bytes, entry_bytes = render_configs(selection, VANILLA)
        server, entries = parser(), parser()
        server.read_string(server_bytes.decode())
        entries.read_string(entry_bytes.decode())
        self.assertEqual(server.getint("SERVER", "MAX_CLIENTS"), 10)
        self.assertEqual(server.getint("SERVER", "LOOP_MODE"), 1)
        self.assertEqual(server.getint("PRACTICE", "TIME"), 180)
        self.assertFalse(server.has_section("QUALIFY"))
        self.assertFalse(server.has_section("RACE"))
        models = [entries[section]["MODEL"] for section in entries.sections()]
        self.assertEqual(Counter(models), counts)
        self.assertEqual(models[:3], list(counts))

    def test_race_phases_and_slot_validation(self):
        selection = Session(track="magione", cars=["bmw_m3_e30"], car_slots={"bmw_m3_e30": 5},
                            mode="race", practice=0, qualifying=9, laps=12)
        server = parser()
        server.read_string(render_configs(selection, VANILLA)[0].decode())
        self.assertFalse(server.has_section("PRACTICE"))
        self.assertEqual(server.getint("QUALIFY", "TIME"), 9)
        self.assertEqual(server.getint("RACE", "LAPS"), 12)
        base = {"track": "magione", "cars": ["bmw_m3_e30"]}
        for value in (0, -1, 1.5, True, "5", None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                Session(**base, car_slots={"bmw_m3_e30": value})
        for slots in ({}, {"other": 5}, {"bmw_m3_e30": 5, "other": 1}):
            with self.subTest(slots=slots), self.assertRaises(ValidationError):
                Session(**base, car_slots=slots)
        with self.assertRaises(ValidationError):
            Session(**base, car_slots={"bmw_m3_e30": 5}, drivers=6)
        with self.assertRaises(ValidationError):
            Session(track="magione", cars=["bmw_m3_e30", "mercedes_sls_gt3"],
                    car_slots={"bmw_m3_e30": 20, "mercedes_sls_gt3": 5})

    def test_legacy_slots_and_preset_roundtrip(self):
        cars = ["bmw_m3_e30", "mercedes_sls_gt3", "mclaren_mp412c_gt3"]
        legacy = {"track": "magione", "cars": cars, "drivers": 8}
        normalized = Session.model_validate(legacy)
        self.assertEqual(normalized.car_slots, dict(zip(cars, [3, 3, 2])))
        self.assertEqual(normalized.practice, 30)
        self.assertEqual(Session.model_validate(normalized.model_dump()), normalized)
        previous_intent = INTENT.read_bytes() if INTENT.exists() else None
        try:
            INTENT.write_text(json.dumps({"running": True, "selection": legacy}))
            with db() as connection:
                connection.execute("INSERT INTO presets VALUES (?,?,?)", ("owner", "Legacy slots", json.dumps(legacy)))
            with self.login("owner") as owner:
                current = owner.get("/api/configuration").json()["selection"]
                self.assertEqual(current["car_slots"], normalized.car_slots)
                saved = next(row for row in owner.get("/api/presets").json() if row["name"] == "Legacy slots")
                self.assertEqual(saved["settings"]["car_slots"], normalized.car_slots)
                settings = {"track": "magione", "cars": cars, "car_slots": dict(zip(cars, [7, 3, 2]))}
                response = owner.put("/api/presets", headers=ORIGIN, json={"name": "Explicit slots", "settings": settings})
                self.assertEqual(response.status_code, 200, response.text)
                saved = next(row for row in owner.get("/api/presets").json() if row["name"] == "Explicit slots")
                self.assertEqual(saved["settings"]["car_slots"], settings["car_slots"])
                self.assertEqual(saved["settings"]["drivers"], 12)
                response = owner.post("/api/sessions", headers=ORIGIN, json=settings)
                self.assertEqual(response.status_code, 202, response.text)
                job = Controller().take_job()
                payload = json.loads(job["payload"])
                self.assertEqual(payload["car_slots"], settings["car_slots"])
                self.assertEqual(payload["drivers"], 12)
                with db() as connection:
                    connection.execute("DELETE FROM jobs WHERE id=?", (job["id"],))
                response = owner.post("/api/sessions", headers=ORIGIN, json={**settings, "drivers": 9})
                self.assertEqual(response.status_code, 422)
                response = owner.post("/api/sessions", headers=ORIGIN,
                                      json={**settings, "car_slots": dict(zip(cars, [10, 5, 5]))})
                self.assertEqual(response.status_code, 409)
        finally:
            if previous_intent is None:
                INTENT.unlink(missing_ok=True)
            else:
                INTENT.write_bytes(previous_intent)
            with db() as connection:
                connection.execute("DELETE FROM presets WHERE name IN ('Legacy slots', 'Explicit slots')")

    def test_session_builder_assets(self):
        with TestClient(app.app, base_url=ORIGIN["Origin"]) as client:
            for path in ("/session-slots.mjs", "/session-builder.mjs", "/session-setup.css"):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/", response.headers["content-type"])

    def test_catalog_artwork_roles_layouts_and_cache_keys(self):
        png = b"\x89PNG\r\n\x1a\nfixture image"
        jpeg = b"\xff\xd8\xfffixture image"
        webp = b"RIFF\x10\x00\x00\x00WEBPfixture image"
        car = CONTENT / "cars/media_car"
        track = CONTENT / "tracks/media_track"
        try:
            (car / "ui").mkdir(parents=True)
            (car / "skins/red").mkdir(parents=True)
            (car / "data.acd").write_bytes(b"sample")
            (car / "ui/ui_car.json").write_text(json.dumps({"name":"Media Car", "brand":"Example", "class":"race", "tags":["gt3"]}))
            (car / "skins/red/PREVIEW.JPG").write_bytes(jpeg)
            (car / "ui/badge.png").write_bytes(png)
            for layout, data in (("club", png), ("gp", webp)):
                (track / layout / "data").mkdir(parents=True)
                (track / "ui" / layout).mkdir(parents=True)
                (track / f"models_{layout}.ini").write_text("sample")
                (track / layout / "data/surfaces.ini").write_text("sample")
                (track / "ui" / layout / "ui_track.json").write_text(json.dumps({"name":layout, "pitboxes":18}))
                (track / "ui" / layout / ("preview.png" if layout == "club" else "preview.webp")).write_bytes(data)
            (track / "ui/club/outline.png").write_bytes(png)
            result = catalog()
            model = next(item for item in result["cars"] if item["id"] == "media_car")
            self.assertEqual(model["brand"], "Example")
            self.assertEqual(model["tags"], ["gt3"])
            self.assertIn("asset=preview", model["image"])
            self.assertIn("asset=badge", model["badge"])
            layouts = next(item for item in result["tracks"] if item["id"] == "media_track")["layouts"]
            self.assertIn("layout=club", layouts[0]["image"])
            self.assertIn("layout=gp", layouts[1]["image"])
            self.assertIsNone(layouts[1]["outline"])
            self.assertEqual(media_file("cars", car)[1], "image/jpeg")
            self.assertEqual(media_file("tracks", track, layout="gp")[1], "image/webp")
            before = media_url("cars", car)
            (car / "skins/red/PREVIEW.JPG").write_bytes(jpeg + b"changed")
            self.assertNotEqual(media_url("cars", car), before)
            with self.login("owner") as client:
                self.assertEqual(client.get(model["badge"]).headers["content-type"], "image/png")
                self.assertEqual(client.get(layouts[1]["image"]).headers["content-type"], "image/webp")
                self.assertEqual(client.get("/api/media/tracks/media_track?asset=outline&layout=gp").status_code, 404)
                self.assertEqual(client.get("/api/media/tracks/media_track?layout=missing").status_code, 404)
                self.assertEqual(client.get("/api/media/tracks/media_track?layout=../outside").status_code, 409)
                self.assertEqual(client.get("/api/media/cars/media_car?asset=script").status_code, 422)
                self.assertEqual(client.get("/api/media/cars/media_car?layout=club").status_code, 400)
            with TestClient(app.app, base_url=ORIGIN["Origin"]) as anonymous:
                self.assertEqual(anonymous.get(model["image"]).status_code, 401)
            (car / "ui/preview.png").write_bytes(b"not an image")
            self.assertEqual(media_file("cars", car)[1], "image/jpeg")
            with (car / "ui/preview.png").open("wb") as large:
                large.write(png)
                large.truncate(6_000_001)
            self.assertEqual(media_file("cars", car)[1], "image/jpeg")
            (car / "skins/red/PREVIEW.JPG").unlink()
            self.assertIsNone(media_file("cars", car))
            self.assertIsNotNone(media_file("cars", car, "badge"))
        finally:
            self.assertTrue(car.resolve().is_relative_to(CONTENT.resolve()))
            self.assertTrue(track.resolve().is_relative_to(CONTENT.resolve()))
            shutil.rmtree(car, ignore_errors=True)
            shutil.rmtree(track, ignore_errors=True)

    def test_demo_imports_only_ui_metadata_and_artwork(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source, target = base / "original", base / "demo"
            car = source / "cars/example"
            (car / "ui").mkdir(parents=True)
            (car / "skins/red").mkdir(parents=True)
            (source / "tracks").mkdir()
            (car / "data.acd").write_bytes(b"game data stays in the original installation")
            (car / "ui/ui_car.json").write_text('{"name":"Example","brand":"Example Brand"}')
            preview = car / "skins/red/preview.jpg"
            preview.write_bytes(b"\xff\xd8\xffsample image")
            dev.seed_content(target)
            result = dev.import_ui_library(source, target)
            copied = target / "game/content/cars/example"
            self.assertEqual(result["cars"], 1)
            self.assertEqual((copied / "ui/preview.jpg").read_bytes(), preview.read_bytes())
            self.assertEqual(json.loads((copied / "ui/ui_car.json").read_text())["brand"], "Example Brand")
            self.assertTrue((copied / "data/car.ini").exists())
            self.assertFalse((copied / "data.acd").exists())
            self.assertEqual((car / "data.acd").read_bytes(), b"game data stays in the original installation")

    def test_demo_seed_is_repeatable_and_refuses_existing_game(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dev.seed_content(root)
            metadata = root / "game/content/cars/bmw_z4_gt3/ui/ui_car.json"
            self.assertEqual(json.loads(metadata.read_text())["name"], "BMW Z4 GT3")
            metadata.write_text('{"name":"Edited local fixture"}')
            dev.seed_content(root)
            self.assertEqual(json.loads(metadata.read_text())["name"], "Edited local fixture")
            self.assertTrue((root / "game/content/tracks/ks_vallelunga/club/data/surfaces.ini").exists())
            (root / "game/.paddock-demo").unlink()
            with self.assertRaisesRegex(RuntimeError, "already contains content"):
                dev.seed_content(root)
        with self.assertRaisesRegex(RuntimeError, "only runs"):
            dev.create_app()

    def test_demo_uses_real_jobs_with_simulated_game_and_auth(self):
        snapshots = {path: path.read_bytes() if path.exists() else None for path in (SERVER, ENTRIES, INTENT)}
        try:
            INTENT.write_text(json.dumps({"running": True, "selection": START_SETUP}))
            with patch.object(dev, "LOCAL_ROOT", Path(workspace.name)), patch.object(dev, "seed_content"), \
                 patch.object(dev, "local_content_source", return_value=None), \
                 patch.dict(os.environ, {"PADDOCK_PUBLIC_ORIGIN": ""}), \
                 patch("controller.subprocess.Popen", side_effect=AssertionError("Demo started a real process")):
                demo_app = dev.create_app()
                with TestClient(demo_app, base_url=ORIGIN["Origin"]) as client:
                    self.assertEqual(client.get("/api/session").status_code, 401)
                    self.assertEqual(client.post("/dev/scenario", json={"scenario":"busy"}, headers=ORIGIN).status_code, 401)
                    response = client.post("/login", headers=ORIGIN,
                                           data={"username":"owner", "password":"test owner passphrase"},
                                           follow_redirects=False)
                    self.assertEqual(response.status_code, 303)
                    self.assertIn("Local demo", client.get("/").text)
                    self.assertEqual(client.get("/api/session").json()["maxclients"], 3)
                    self.assertEqual(client.post("/dev/scenario", json={"scenario":"busy"}, headers={"Origin":"http://wrong.invalid"}).status_code, 403)
                    self.assertEqual(client.post("/dev/scenario", json={"scenario":"busy"}, headers=ORIGIN).status_code, 200)
                    self.assertEqual(client.get("/api/session").json()["clients"], 2)
                    settings = {"track":"magione", "cars":["bmw_m3_e30"], "car_slots":{"bmw_m3_e30":5}}
                    busy_job = client.post("/api/sessions", headers=ORIGIN, json=settings).json()["job"]

                    def completed(identifier):
                        deadline = time.monotonic() + 3
                        while time.monotonic() < deadline:
                            result = client.get("/api/jobs/" + identifier).json()
                            if result["state"] in ("done", "failed"):
                                return result
                            time.sleep(.02)
                        self.fail("The demo controller did not finish its job.")

                    self.assertEqual(completed(busy_job)["state"], "failed")
                    client.post("/dev/scenario", json={"scenario":"empty"}, headers=ORIGIN)
                    launch = client.post("/api/sessions", headers=ORIGIN, json=settings)
                    self.assertEqual(launch.status_code, 202, launch.text)
                    self.assertEqual(completed(launch.json()["job"])["state"], "done")
                    self.assertEqual(client.get("/api/session").json()["maxclients"], 5)
                    client.post("/dev/scenario", json={"scenario":"offline"}, headers=ORIGIN)
                    self.assertEqual(client.get("/api/session").status_code, 503)
                    start = client.post("/api/game/start", headers=ORIGIN).json()["job"]
                    self.assertEqual(completed(start)["state"], "done")
                    stop = client.post("/api/game/stop", headers=ORIGIN).json()["job"]
                    self.assertEqual(completed(stop)["state"], "done")
                    self.assertEqual(client.get("/api/session").status_code, 503)
            with self.login("owner") as production:
                self.assertNotIn("demo-banner", production.get("/").text)
                self.assertEqual(production.get("/dev-controls.mjs").status_code, 404)
                self.assertEqual(production.post("/dev/scenario", headers=ORIGIN, json={"scenario":"busy"}).status_code, 404)
        finally:
            for path, previous in snapshots.items():
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(previous)
            with db() as connection:
                connection.execute("DELETE FROM jobs")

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
        pose_path = "content/cars/test-car/driver_base_pos.knh"
        pose = b"test driver pose"
        data = archive({"content/cars/test-car/data.acd": b"test data", pose_path: pose}).getvalue()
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
            self.assertEqual((CONTENT.parent / pose_path).read_bytes(), pose)
            download = driver.get("/api/mods/cars/test-car/download")
            self.assertEqual(download.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(download.content)) as package:
                self.assertEqual(package.read(pose_path), pose)
            cars = {car["id"]: car for car in driver.get("/api/catalog").json()["cars"]}
            self.assertEqual(cars["test-car"]["upload"]["uploader"], "driver")
            self.assertIsNone(cars["bmw_m3_e30"]["upload"])
            self.assertEqual(driver.delete("/api/mods/cars/test-car", headers=ORIGIN).status_code, 403)
            self.assertEqual(owner.delete("/api/mods/cars/test-car", headers=ORIGIN).status_code, 202)
            remove_mod(Controller(), "cars", "test-car")
            self.assertFalse((CONTENT / "cars/test-car").exists())
