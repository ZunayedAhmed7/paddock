# Paddock.zunayed7

A self-hosted control panel for the original Assetto Corsa dedicated server. A small group can choose installed content, plan a session, and upload cars or tracks from a browser.

## What’s included

- **Race Control** shows the game's live session, track, time and driver count. Session setup groups Track, Lineup, and Session on one page, with numbered headings, light dividers, and open car rows. Choose a track, browse installed car pictures with search and brand filters, and set the slots for each model in your lineup. New cars start with five slots; larger allocations automatically shrink to fit the layout and the 24-slot server limit. Practice repeats in three-hour sessions by default. A Practice / Race switch reveals race settings; weather and assists sit under optional settings. Saved setups belong to individual accounts.
- **Mod Library** lists user-uploaded cars and tracks as horizontal cards with previews, file sizes, and uploader names. Signed-in users can download each uploaded mod as a ZIP, including drivers without upload access. Search and type filters apply to uploads. Session setup browses the full installed catalog. ZIP uploads resume in 50 MB requests. The owner assigns upload permissions and can replace or remove previously uploaded content.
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
node --test tests/session_slots.test.mjs
```

See [deployment](deploy/README.md) for the initial migration, Codespaces access, and optional Cloudflare route.

### Local UI on Windows

In PowerShell, use Python 3.12 or newer to create the environment and install the app and test dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r tests\requirements.txt
powershell -ExecutionPolicy Bypass -File .\dev.ps1
```

The launcher binds to `127.0.0.1:8765`, reloads Python changes, and keeps local data in the ignored `state/local` folder. It creates a throwaway `dev-owner` account on the first run and prints its credentials on each launch. These credentials are also saved in `state/local/login.json`. Use `-Port 8766` to choose another port, and press Ctrl+C to stop.

Sign in at <http://127.0.0.1:8765/>. The development launcher seeds ten sample cars and five tracks with varied pit capacities and an unknown-capacity example. If Assetto Corsa is installed in a Steam library, it also imports the installed car/track UI metadata, car previews, badges, track pictures, and layout outlines into the ignored demo folder. You can point it at another installation with `-AssettoCorsaPath 'D:\SteamLibrary\steamapps\common\assettocorsa'`. The original installation is read-only; game binaries, physics data, and models are not copied.

Launch sessions, save setups, and use the **Demo lobby** control to try empty, occupied, and offline states. Session jobs and INI generation use the real app; the game process is simulated. The sample files are UI fixtures and cannot be used to drive in Assetto Corsa. Local presets and session choices persist between restarts.

Demo mode only accepts this checkout's `state/local` paths and an empty public origin. It refuses to seed an existing game folder without its demo marker. Production continues to run `app:app`. Visit <http://127.0.0.1:8765/preview> for the standalone interactive prototype. Refresh the browser to see HTML, CSS, and JavaScript edits.

## Content and weather

Install or pack Assetto Corsa through Steam. The repository includes project code and credited interface artwork. Game binaries, tracks, mods and passwords are supplied separately by the host. The UI prototype carries the original artwork credits.

Base-game weather is available immediately. For Sol, import a working Content Manager WeatherFX server preset on the Dell. Drivers need the compatible CSP and Sol setup used by that preset. Rain rendering depends on client-side RainFX support.

The panel reads artwork from each installed content folder: car `ui/preview.*` or skin `preview.*`, car badges, and track `ui/preview.*`, `ui/outline.*`, and `ui/<layout>/` artwork. PNG, JPEG, and WebP are supported. Layout outlines stay specific to the selected layout, and missing artwork uses a neutral placeholder. Artwork is served through authenticated media routes and stays on the host or in ignored local demo data.

Downloads package the current installed version under `content/cars/<id>/` or `content/tracks/<id>/`. ZIPs stream directly to the browser. An active download prevents replacement or removal of that mod until the transfer finishes. Base-game content is excluded from the download endpoint.
