# Deploy Paddock

## 1. Connect the Codespace privately

Start Tailscale on the Dell from the existing PuTTY session. Add the Codespace to the same Tailscale network using the Tailscale feature in the project's dev container. When importing into an existing Codespace, rebuild its container once to load the feature, then follow the device approval link.

On the Dell, check its address and SSH host-key fingerprint:

```bash
tailscale ip -4
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

In the Codespace, confirm the Tailscale address is reachable and create a dedicated key if you have not already created it:

```bash
tailscale status
test -f ~/.ssh/paddock_dell || ssh-keygen -t ed25519 -f ~/.ssh/paddock_dell -C paddock-codespace
cat ~/.ssh/paddock_dell.pub
```

Add that single public line to `~/.ssh/authorized_keys` on the Dell from the existing PuTTY session. Keep the original entries. Set mode 700 on `~/.ssh` and mode 600 on `authorized_keys`.

From the Codespace, connect using its key. Replace the placeholder with the Dell’s Tailscale IP. Verify the first-connect fingerprint against the PuTTY output.

```bash
ssh -i ~/.ssh/paddock_dell -o IdentitiesOnly=yes zun7@DELL_TAILSCALE_IP
```

Give the Codespace access to Dell SSH only while needed. Friends need game TCP and UDP 9600 plus TCP 8081 for the Content Manager query. Use Tailscale device sharing or narrowly scoped grants so game access does not include the Dell’s SSH port.

## 2. Migrate the working Dell installation

The migration uses the working Kunos folder and the web account database you already configured. It stages the release, checks the lobby, then switches the panel and game to system services. Stop foreground Uvicorn in your existing PuTTY window before the cutover. An occupied lobby blocks the switch.

From the checkout on the Dell, run:

```bash
sudo apt install -y curl python3-venv
sudo bash deploy/install.sh \
  --source-game /home/zun7/server \
  --source-accounts /home/zun7/.local/share/zunayed7-paddock/accounts.sqlite3 \
  --repo YOUR_GITHUB_USER/paddock \
  --join-host DELL_TAILSCALE_IP
```

Use the PuTTY forward for `127.0.0.1:8765` and sign in with your existing web account. The upgraded panel uses your existing game passwords. Add friends on the Dell and then grant upload access in **Admin**.

```bash
sudo paddock-users add-user friend-name
sudo paddock-users list-users
sudo systemctl status paddock-controller.service paddock-panel.service --no-pager
```

Use the server’s Tailscale IP with query port 8081 when joining from Content Manager. The app and game services keep running independently of PuTTY.

## 3. Publish updates

Merge or push tested code to `main`. Under **GitHub Actions → Test and release Paddock**, choose **Run workflow** to publish an update. The hosted workflow tests the code and publishes a release for that commit. The Dell checks roughly every five minutes. A live session with connected drivers defers the update.

```bash
sudo systemctl start paddock-update.service
sudo journalctl -u paddock-update.service -u paddock-controller.service -n 80 --no-pager
```

Treat publishing a release as permission to run that code on the Dell. Keep repository write access limited to the people you trust with deployment.

## Stock car and track artwork

The dedicated server can run stock content with just the server data. Paddock reads preview images, badges, and track layout metadata from UI files in the full Steam game installation.

On the gaming PC, open PowerShell in your Paddock checkout. Use Steam’s **Assetto Corsa → Properties → Installed Files → Browse** to find the full game folder and substitute its path below.

```powershell
py -3 .\artwork.py "D:\SteamLibrary\steamapps\common\assettocorsa" "$env:USERPROFILE\Downloads\paddock-artwork.zip"
```

Copy `paddock-artwork.zip` to your home directory on the Dell through SFTP. With Paddock's artwork import release installed, run this in your existing PuTTY window.

```bash
sudo paddock-users import-artwork - < ~/paddock-artwork.zip
```

The import fills missing UI files for stock cars, tracks, and layouts already installed. It reports added, existing, and unmatched files. Reload Paddock to see the previews, names, and pit counts. The ZIP contains UI files and can stay on your own machines.

## Sol and CSP WeatherFX

Export a server preset from Content Manager with compatible CSP and Sol settings. Import its `server_cfg.ini` on the Dell. The import reads the weather fields and validates the chosen graphics string.

```bash
sudo paddock-users import-weather late-afternoon - < /path/to/server_cfg.ini
```

Select **Sol / CSP WeatherFX** and **Late Afternoon** in the builder. This uses the imported WeatherFX preset. Check it in the game with your actual client combination.

## Optional Cloudflare web address

Create a Cloudflare Tunnel for a hostname you control. Route the web hostname to `http://127.0.0.1:8765` and configure it to send that hostname as the origin Host header. In `/etc/paddock/config`, add:

```text
PADDOCK_PUBLIC_ORIGIN=https://paddock.example.com
```

Replace the example with your hostname, restart `paddock-panel.service`, and verify the HTTPS page prompts for sign-in and shows live status afterward. Keep the tunnel credential on the Dell. Gameplay stays on Tailscale.

## Upload limits and supported content

One ZIP can contain multiple car or track folders. Transfer requests are 50 MB with a 5 GiB total compressed limit and a 12 GiB expanded limit. The default installed mod quota is 40 GiB. Paddock holds space for other transfers and leaves a 10 GiB disk reserve. Existing game content is accounted for by the disk-free indicator.

Standard car and track data files and images are supported. Archives containing executable files, nested archives, links, or unsupported file types are rejected. Install trusted client-side extensions separately if a mod needs them.
