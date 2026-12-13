# zunayed7.Paddock

A self-hosted control panel for the original Assetto Corsa dedicated server. A small group can choose installed content, plan a session, and upload cars or tracks from a browser.

## What’s included

- **Race Control** shows the game’s live session, track, time and driver count. The builder controls the grid, practice, qualifying, race, weather, time, grip and assists. Saved setups belong to individual accounts.
- **Mod Library** discovers game content and previews. ZIP uploads resume in 50 MB requests. The owner assigns upload permissions and can replace or remove previously uploaded content.
- **Friend accounts** use separate web passwords. Sign-in, sign-out and revocation use server-side sessions.
- **Deployment** uses GitHub-hosted checks and manually published releases. The Dell checks for a release and applies it while the lobby is empty.

## How it fits together

```mermaid
flowchart TD
  Drivers -->|HTTPS| Panel["FastAPI panel"]
  Drivers -->|Tailscale| Game["Kunos acServer"]
  Panel --> Jobs["SQLite jobs"]
  Jobs --> Controller
  Controller -->|Starts and monitors| Game
  Panel -->|Reads live status| Game
```

The controller writes two checked INI files and verifies the game after a restart. If a new session fails, it restores the previous configuration and attempts to restart it. Game data, account records, credentials, and uploads live on the Dell.

## Develop

Use Python 3.12 or newer. The tests use synthetic game and HTTP data.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r tests/requirements.txt
.venv/bin/python -m unittest discover -s tests -v
node --check web/live.js
```

See [deployment](deploy/README.md) for the initial migration, Codespaces access, and optional Cloudflare route.

## Content and weather

Install or pack Assetto Corsa through Steam. The repository includes project code and credited interface artwork. Game binaries, tracks, mods and passwords are supplied separately by the host. The UI prototype carries the original artwork credits.

Base-game weather is available immediately. For Sol, import a working Content Manager WeatherFX server preset on the Dell. Drivers need the compatible CSP and Sol setup used by that preset. Rain rendering depends on client-side RainFX support.
