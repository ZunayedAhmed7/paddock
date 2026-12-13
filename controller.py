import base64
import json
import logging
import signal
import subprocess
import time
from pathlib import Path

from core import DATA, GAME, Problem, atomic_bytes, atomic_json, db, initialize, upload_path
from mods import install_mods, recover_mods, remove_mod
from session import Session, game_json, parser, render_configs


LOG = logging.getLogger("paddock.controller")
SERVER = GAME / "cfg/server_cfg.ini"
ENTRIES = GAME / "cfg/entry_list.ini"
ROLLBACK = DATA / "session-rollback.json"
INTENT = DATA / "lobby-state.json"
STAMP = DATA / "controller-status.json"


class Controller:
    def __init__(self):
        self.process = None
        self.wake_delay = 0
        self.shutdown = False
        self.intent = self.read_intent()

    @staticmethod
    def read_intent():
        if INTENT.is_file():
            return json.loads(INTENT.read_text())
        return {"running": True, "selection": None}

    def save_intent(self, running, selection):
        self.intent = {"running": running, "selection": selection}
        atomic_json(INTENT, self.intent)

    @staticmethod
    def probe():
        info = game_json("/INFO")
        if info is not None and type(info.get("clients")) is int and info["clients"] >= 0:
            return info
        return None

    def require_empty(self):
        if self.process is None or self.process.poll() is not None:
            if self.probe():
                raise Problem("Another Assetto Corsa process owns port 8081.")
            return
        info = self.probe()
        if info is None:
            raise Problem("The game server is still starting or its status is unavailable.")
        if info["clients"]:
            raise Problem("Wait until all drivers leave the lobby.")

    def stop_game(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.process = None

    def start_game(self, selection=None):
        if self.probe():
            raise Problem("Port 8081 is already serving a different game process.")
        self.process = subprocess.Popen([str(GAME / "acServer")], cwd=GAME)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            if self.shutdown:
                raise Problem("Controller is shutting down.")
            if self.process.poll() is not None:
                raise Problem(f"Assetto Corsa exited with status {self.process.returncode}.")
            info = self.probe()
            if info is not None:
                if selection is None:
                    return
                valid_track = info.get("track") in (selection.track, selection.track + "-" + selection.layout)
                if valid_track and set(info.get("cars", [])) == set(selection.cars) and info.get("maxclients") == selection.drivers:
                    return
            time.sleep(.3)
        raise Problem("The new game session failed its readiness check.")

    def save_rollback(self, old_config, old_entries):
        atomic_json(ROLLBACK, {
            "server": base64.b64encode(old_config).decode(), "entries": base64.b64encode(old_entries).decode(),
            "intent": self.intent,
        })

    def restore(self):
        if not ROLLBACK.exists():
            return
        saved = json.loads(ROLLBACK.read_text())
        atomic_bytes(SERVER, base64.b64decode(saved["server"]))
        atomic_bytes(ENTRIES, base64.b64decode(saved["entries"]))
        self.save_intent(**saved["intent"])
        ROLLBACK.unlink()

    def apply_session(self, payload):
        selection = Session.model_validate(payload)
        old_config, old_entries = SERVER.read_bytes(), ENTRIES.read_bytes()
        new_config, new_entries = render_configs(selection, old_config)
        self.require_empty()
        self.save_rollback(old_config, old_entries)
        self.stop_game()
        try:
            atomic_bytes(SERVER, new_config)
            atomic_bytes(ENTRIES, new_entries)
            self.start_game(selection)
            self.save_intent(True, selection.model_dump())
            ROLLBACK.unlink()
        except Exception:
            self.stop_game()
            self.restore()
            if self.intent["running"] and not self.shutdown:
                try:
                    self.start_game()
                except Exception:
                    LOG.exception("Could not start the previous session after rollback")
                    self.stop_game()
            raise
        return "Session is running."

    def execute(self, job):
        kind = job["kind"]
        payload = json.loads(job["payload"])
        if kind == "launch":
            return self.apply_session(payload)
        if kind == "stop":
            self.require_empty()
            self.save_intent(False, self.intent["selection"])
            self.stop_game()
            return "Game server stopped."
        if kind == "start":
            if self.process and self.process.poll() is None:
                return "Game server is already running."
            self.start_game()
            self.save_intent(True, self.intent["selection"])
            return "Game server started."
        if kind == "import":
            return install_mods(self, payload["id"], job["username"])
        if kind == "remove":
            return remove_mod(self, payload["kind"], payload["id"])
        raise Problem("Unrecognized job.")

    def take_job(self):
        with db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            job = connection.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if job:
                connection.execute("UPDATE jobs SET state='running' WHERE id=?", (job["id"],))
            return job

    def run_job(self, job):
        try:
            result = self.execute(job)
            state = "done"
        except Problem as error:
            result, state = str(error), "failed"
        except Exception:
            LOG.exception("Job %s failed", job["id"])
            result, state = "Operation failed. Check the controller journal for details.", "failed"
        with db() as connection:
            connection.execute("UPDATE jobs SET state=?,message=? WHERE id=?", (state, result, job["id"]))
            if state == "failed" and job["kind"] == "import":
                identifier = json.loads(job["payload"])["id"]
                connection.execute("UPDATE uploads SET state='failed' WHERE id=?", (identifier,))
                upload_path(identifier).unlink(missing_ok=True)

    def auto_start(self):
        if not self.intent["running"] or self.process and self.process.poll() is None:
            return
        if time.monotonic() < self.wake_delay:
            return
        self.wake_delay = time.monotonic() + 30
        try:
            self.start_game()
        except Exception as error:
            self.stop_game()
            LOG.warning("Game start failed: %s", error)

    def expire_uploads(self):
        from mods import upload_lock
        with db() as connection:
            stale = connection.execute(
                "SELECT id FROM uploads WHERE state='uploading' AND updated < ?", (int(time.time()) - 86_400,),
            ).fetchall()
        for row in stale:
            identifier = row["id"]
            try:
                with upload_lock(identifier), db() as connection:
                    expired = connection.execute(
                        "UPDATE uploads SET state='expired' WHERE id=? AND state='uploading' AND updated < ?",
                        (identifier, int(time.time()) - 86_400),
                    )
                    if expired.rowcount:
                        upload_path(identifier).unlink(missing_ok=True)
            except Problem:
                continue

    def run(self):
        self.restore()
        recover_mods()
        with db() as connection:
            connection.execute("UPDATE jobs SET state='failed',message='Controller restarted.' WHERE state='running'")
            connection.execute("UPDATE uploads SET state='failed' WHERE state='installing'")
        last_expiry = 0
        try:
            while not self.shutdown:
                atomic_json(STAMP, {"time": int(time.time()), **self.intent})
                if time.monotonic() - last_expiry > 300:
                    self.expire_uploads()
                    last_expiry = time.monotonic()
                job = self.take_job()
                if job:
                    self.run_job(job)
                elif not self.shutdown:
                    self.auto_start()
                    time.sleep(.5)
        finally:
            self.stop_game()


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    initialize()
    controller = Controller()
    def shutdown(_signum, _frame):
        controller.shutdown = True
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    controller.run()


if __name__ == "__main__":
    main()
