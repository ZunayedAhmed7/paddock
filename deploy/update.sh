#!/usr/bin/env bash
set -euo pipefail

repository="$(cat /etc/paddock/repository)"
[[ "$repository" =~ ^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$ ]]
temporary="$(mktemp -d)"
trap 'rm -rf -- "$temporary"' EXIT
release="$(curl -fsSL --max-time 15 "https://api.github.com/repos/$repository/releases/latest" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"])')"
[[ "$release" =~ ^paddock-[a-f0-9]{40}$ ]]
if [[ "$(basename "$(readlink -f /opt/paddock/current)")" == "$release" ]]; then
    exit 0
fi
python3 /opt/paddock/current/deploy/lobby-safe.py
base_url="https://github.com/$repository/releases/download/$release"
curl -fsSL --max-time 90 "$base_url/paddock-release.tar.gz" -o "$temporary/paddock-release.tar.gz"
curl -fsSL --max-time 20 "$base_url/paddock-release.tar.gz.sha256" -o "$temporary/paddock-release.tar.gz.sha256"
expected="$(awk 'NR == 1 { print $1 }' "$temporary/paddock-release.tar.gz.sha256")"
[[ "$expected" =~ ^[a-f0-9]{64}$ ]]
(cd "$temporary" && printf '%s  paddock-release.tar.gz\n' "$expected" | sha256sum --check -)
mkdir -- "$temporary/source"
python3 - "$temporary" <<'PY'
import sys
import tarfile
from pathlib import Path
root = Path(sys.argv[1])
with tarfile.open(root / "paddock-release.tar.gz") as archive:
    if any(not member.isfile() and not member.isdir() for member in archive.getmembers()):
        raise ValueError("Release contains unsupported file types")
    archive.extractall(root / "source", filter="data")
PY
bash "$temporary/source/deploy/install.sh" --release "$release"
