import argparse
import json
import subprocess
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

arguments = argparse.ArgumentParser()
arguments.add_argument("--allow-stopped", action="store_true")
options = arguments.parse_args()
opener = build_opener(ProxyHandler({}))
try:
    with opener.open("http://127.0.0.1:8081/INFO", timeout=2) as response:
        count = json.loads(response.read(32_768))["clients"]
except (OSError, ValueError, KeyError, URLError):
    status = Path("/srv/paddock/state/lobby-state.json")
    if status.is_file():
        try:
            if json.loads(status.read_text())["running"] is False:
                sys.exit(0)
        except (ValueError, KeyError):
            pass
    if options.allow_stopped:
        check = subprocess.run(["pgrep", "-x", "acServer"], capture_output=True)
        if check.returncode == 1:
            sys.exit(0)
    sys.exit("Lobby status unavailable. Leaving the game as-is.")
if type(count) is not int or count != 0:
    sys.exit("Drivers are connected or the count is unavailable. Leaving the game as-is.")
