#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
game_source=""
old_accounts=""
repository=""
join_host=""
release=""
resume_initial=0
while (($#)); do
    case "$1" in
        --source-game) game_source="$2"; shift 2 ;;
        --source-accounts) old_accounts="$2"; shift 2 ;;
        --repo) repository="$2"; shift 2 ;;
        --join-host) join_host="$2"; shift 2 ;;
        --release) release="$2"; shift 2 ;;
        --resume-initial) resume_initial=1; shift ;;
        *) printf 'Unknown option %s\n' "$1" >&2; exit 2 ;;
    esac
done
if ((EUID != 0)); then
    printf 'Run install.sh with sudo.\n' >&2
    exit 1
fi
if [[ -n "$repository" && ! "$repository" =~ ^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$ ]]; then
    printf 'Use the GitHub repository in OWNER/REPO form.\n' >&2
    exit 1
fi
if [[ -n "$join_host" && ! "$join_host" =~ ^[A-Za-z0-9.-]+$ ]]; then
    printf 'Enter a DNS name or IPv4 address for the game.\n' >&2
    exit 1
fi
release="${release:-initial-$(date -u +%Y%m%d%H%M%S)}"
if [[ ! "$release" =~ ^[A-Za-z0-9_-]+$ ]]; then
    printf 'Use a valid release identifier.\n' >&2
    exit 1
fi

umask 027
install -d -m 755 /opt/paddock /opt/paddock/releases
exec 9>/opt/paddock/deploy.lock
flock -n 9 || { printf 'Another Paddock deployment is in progress.\n' >&2; exit 1; }
first_install=0
old_current=""
if [[ -L /opt/paddock/current ]]; then
    old_current="$(readlink -e /opt/paddock/current || true)"
    if [[ -n "$old_current" && "$old_current" != /opt/paddock/releases/* ]]; then
        printf 'The active link does not point into the release directory.\n' >&2
        exit 1
    fi
elif [[ -e /opt/paddock/current ]]; then
    printf 'The active path is not a release link.\n' >&2
    exit 1
fi
if [[ -z "$old_current" ]]; then
    first_install=1
    if [[ -z "$game_source" || ! -x "$game_source/acServer" || ! -f "$game_source/cfg/server_cfg.ini" || ! -f "$game_source/cfg/entry_list.ini" ]]; then
        printf 'First install needs --source-game pointing to your working Kunos server folder.\n' >&2
        exit 1
    fi
    if curl -fsS --max-time 2 -o /dev/null http://127.0.0.1:8765/login 2>/dev/null; then
        printf 'Stop the old Paddock Uvicorn process in PuTTY before moving to the service.\n' >&2
        exit 1
    fi
    if [[ -e /srv/paddock/game ]]; then
        if [[ "$resume_initial" != 1 || -L /srv/paddock/game ]] ||
           ! cmp -s -- "$game_source/acServer" /srv/paddock/game/acServer ||
           ! cmp -s -- "$game_source/cfg/server_cfg.ini" /srv/paddock/game/cfg/server_cfg.ini ||
           ! cmp -s -- "$game_source/cfg/entry_list.ini" /srv/paddock/game/cfg/entry_list.ini; then
            printf 'The migrated game differs from the source, or this is not a recovery. It was left in place.\n' >&2
            exit 1
        fi
    fi
fi
if [[ "$resume_initial" == 1 && "$first_install" != 1 ]]; then
    printf 'A Paddock release is already installed. Use the normal update command.\n' >&2
    exit 1
fi

if ! id paddock >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin paddock
fi
install -d -m 750 -o paddock -g paddock /srv/paddock /srv/paddock/state
install -d -m 700 /etc/paddock
if [[ ! -f /etc/paddock/config ]]; then
    printf 'PADDOCK_ROOT=/srv/paddock\nPADDOCK_DATA_DIR=/srv/paddock/state\nPADDOCK_MOD_QUOTA_GIB=40\nPADDOCK_JOIN_HOST=%s\n' "$join_host" > /etc/paddock/config
    chmod 600 /etc/paddock/config
fi
if [[ -n "$repository" ]]; then
    printf '%s\n' "$repository" > /etc/paddock/repository
    chmod 600 /etc/paddock/repository
fi
if [[ "$first_install" == 1 ]]; then
    # Copy the local game and config only. This directory is never part of Git or a release.
    staging=""
    if [[ ! -d /srv/paddock/game ]]; then
        staging="$(mktemp -d /srv/paddock/migration.XXXXXX)"
        cp -a -- "$game_source/." "$staging/"
        chown -R paddock:paddock "$staging"
        chmod 750 "$staging"
    fi
    if [[ -n "$old_accounts" && -f "$old_accounts" && ! -f /srv/paddock/state/accounts.sqlite3 ]]; then
        python3 - "$old_accounts" <<'PY'
import sqlite3
import sys
source = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
target = sqlite3.connect("/srv/paddock/state/accounts.sqlite3")
with target:
    source.backup(target)
    target.execute("DELETE FROM sessions")
source.close()
target.close()
PY
        chown paddock:paddock /srv/paddock/state/accounts.sqlite3
        chmod 600 /srv/paddock/state/accounts.sqlite3
    fi
fi

release_dir="/opt/paddock/releases/$release"
reuse_venv=0
if [[ -e "$release_dir" ]]; then
    if [[ "$resume_initial" == 1 && -d "$release_dir" && ! -L "$release_dir" &&
          -x "$release_dir/.venv/bin/python" ]] &&
       cmp -s -- "$source_dir/requirements.txt" "$release_dir/requirements.txt"; then
        reuse_venv=1
    else
        release_dir="/opt/paddock/releases/$release-retry-$(date -u +%s)"
    fi
fi
install -d -m 755 "$release_dir"
cp -a -- "$source_dir/web" "$source_dir/deploy" "$release_dir/"
install -m 644 "$source_dir/"*.py "$source_dir/requirements.txt" "$release_dir/"
# Dependency installation runs as the application account.
if [[ "$reuse_venv" != 1 ]]; then
    chown -hR paddock:paddock "$release_dir"
    runuser -u paddock -- python3 -m venv "$release_dir/.venv"
    runuser -u paddock -- "$release_dir/.venv/bin/python" -m pip install --disable-pip-version-check -r "$release_dir/requirements.txt"
fi
# The service account needs read/search access to the root-owned release.
chown -hR root:paddock "$release_dir"
chmod -R g+rX,go-w "$release_dir"
runuser -u paddock -- "$release_dir/.venv/bin/python" -c 'import fastapi, pydantic, uvicorn'
runuser -u paddock -- test -r "$release_dir/web/login.html"
cat > /usr/local/bin/paddock-users <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
exec runuser -u paddock -- env PADDOCK_DATA_DIR=/srv/paddock/state python3 /opt/paddock/current/manage.py "$@"
EOF
chmod 755 /usr/local/bin/paddock-users

swap() {
    local target="$1"
    local swap_dir
    swap_dir="$(mktemp -d /opt/paddock/swap.XXXXXX)"
    ln -s -- "$target" "$swap_dir/current"
    mv -Tf -- "$swap_dir/current" /opt/paddock/current
    rmdir -- "$swap_dir"
}

python3 "$source_dir/deploy/lobby-safe.py" --allow-stopped
old_game=0
if [[ "$first_install" == 1 ]] && { systemctl is-active --quiet paddock-game.service ||
                                    systemctl is-enabled --quiet paddock-game.service; }; then
    old_game=1
fi
cutover=0
revert_failed_cutover() {
    local result=$?
    if [[ "$result" == 0 || "$cutover" != 1 ]]; then
        return
    fi
    systemctl stop paddock-panel.service paddock-controller.service || true
    if [[ -n "$old_current" && -d "$old_current" ]]; then
        swap "$old_current" || true
        install -m 644 "$old_current/deploy/"*.service "$old_current/deploy/"*.timer /etc/systemd/system/ || true
        systemctl daemon-reload || true
        systemctl start paddock-controller.service paddock-panel.service || true
    else
        if [[ "$(readlink /opt/paddock/current || true)" == "$release_dir" ]]; then
            unlink /opt/paddock/current || true
        fi
        if [[ "$old_game" == 1 ]]; then
            systemctl start paddock-game.service || true
        fi
    fi
    printf 'The release did not activate. Check the Paddock journals.\n' >&2
}
trap revert_failed_cutover EXIT
if [[ "$first_install" == 1 ]]; then
    cutover=1
    if [[ "$old_game" == 1 ]]; then
        systemctl stop paddock-game.service
    fi
    if [[ -n "$staging" ]]; then
        mv -- "$staging" /srv/paddock/game
    fi
else
    systemctl stop paddock-panel.service
    # A request could have landed just before stopping the panel.
    if ! python3 "$source_dir/deploy/lobby-safe.py" --allow-stopped; then
        systemctl start paddock-panel.service
        exit 1
    fi
    cutover=1
    systemctl stop paddock-controller.service
fi

swap "$release_dir"
install -m 644 "$source_dir/deploy/"*.service "$source_dir/deploy/"*.timer /etc/systemd/system/
systemctl daemon-reload
healthy=0
if systemctl start paddock-controller.service paddock-panel.service; then
    for attempt in {1..24}; do
        if curl -fsS --max-time 2 -o /dev/null http://127.0.0.1:8765/login &&
           systemctl is-active --quiet paddock-controller.service; then
            if curl -fsS --max-time 2 -o /dev/null http://127.0.0.1:8081/INFO ||
               python3 -c 'import json; assert json.load(open("/srv/paddock/state/lobby-state.json"))["running"] is False' 2>/dev/null; then
                healthy=1
                break
            fi
        fi
        sleep 1
    done
fi
if [[ "$healthy" != 1 ]]; then
    exit 1
fi
cutover=0

if [[ "$old_game" == 1 ]]; then
    systemctl disable paddock-game.service
fi
systemctl enable paddock-controller.service paddock-panel.service
if [[ -f /etc/paddock/repository ]]; then
    systemctl enable --now paddock-update.timer
fi
printf 'Paddock %s is running.\n' "$release"
