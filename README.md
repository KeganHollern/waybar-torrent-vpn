# waybar-torrent-vpn

A Waybar status module, GTK 4 layer-shell control popup, native GTK 4 desktop
torrent client, and CLI wrapper for an **isolated Proton VPN WireGuard +
qBittorrent** Docker stack.

All BitTorrent traffic stays confined inside a dedicated Gluetun VPN container
with a hard firewall kill switch. Your host routing table is never modified,
and the containers run strictly on demand.

![Waybar Torrent VPN popup](screenshots/panel.png)

![Native GTK 4 Torrent VPN desktop client](screenshots/app.png)

## Highlights

- **Zero host-route impact** — qBittorrent runs with `network_mode: "service:gluetun"`, sharing only Gluetun's VPN network namespace while your host traffic stays on its normal gateway.
- **Defense-in-depth kill switch**:
  - Gluetun `iptables` default `OUTPUT DROP` firewall policy blocks all non-tunnel egress.
  - IPv6 is disabled inside the container network namespace (`disable_ipv6=1`).
  - Container DNS is locked to Gluetun's built-in DNS-over-TLS resolver (`127.0.0.1`).
  - `10-sync-vpn-port.sh` enforces `tun0` interface binding, disables UPnP and LSD, and keeps qBittorrent's listening port synced with Gluetun's Proton VPN NAT-PMP forwarded port on every start.
  - qBittorrent's Web API / Web UI is bound strictly to `127.0.0.1:8080`.
- **Safe on-demand magnet handling** — Opening a `magnet:` link or `.torrent` file when the stack is powered off automatically starts Proton VPN, waits for `tun0`, and only then adds the torrent.
- **Waybar integration** — Event-driven JSON output with instant `RTMIN+11` refreshes, live transfer speeds in the bar, color-coded SVG status icons (`off`, `starting`, `on`, `active`, `error`), and one-click leak verification.
- **Native GTK 4 desktop app** — Filter and search torrents, pause/resume/remove (with confirmation), inspect files and toggle file priorities, inspect trackers and reannounce, drag-and-drop `.torrent` files, or paste magnet links with `Ctrl+V`.

## Architecture

| Component | Role |
|---|---|
| `torrent-vpn` | Bash CLI managing the Gluetun + qBittorrent Docker Compose stack, WireGuard key import, region selection, leak checks (`check`), and live tunnel-drop testing (`killswitch-test`). |
| `waybar-torrent-panel` | D-Bus-activated GTK 4 + `gtk4-layer-shell` Waybar popup (`org.waybar.TorrentPanel`). Polls container state in the background, writes `$XDG_STATE_HOME/waybar-torrent-vpn/waybar.json`, and signals Waybar (`RTMIN+11`). |
| `waybar-torrent-app` | Native GTK 4 desktop client (`org.waybar.TorrentApp`) communicating strictly with `http://127.0.0.1:8080` via pure-stdlib `qbit_api.py`. |
| `docker/compose.yaml` | Gluetun (`qmcgaw/gluetun:v3`) + LinuxServer qBittorrent stack with NAT-PMP port forwarding and automatic port sync hook. |

## Requirements

- **Docker** with the **Compose v2** plugin (`docker compose`) and permission to access `/var/run/docker.sock` (member of the `docker` group)
- **Proton VPN** paid plan with a Linux WireGuard configuration generated with **P2P** and **NAT-PMP (port forwarding)** enabled
- **[Waybar](https://github.com/Alexays/Waybar)** and a wlroots layer-shell compositor (e.g. **[Hyprland](https://hypr.land/)**)
- **Python 3.10+** (stdlib only — no pip packages)
- **GTK 4**, **PyGObject** (`python-gobject`), **`gtk4-layer-shell`**, and **`gapplication`** (`glib2`)
- **`curl`** and **`xdg-open`** (`xdg-utils`)
- Optional: **`wl-clipboard`** (`wl-paste` for `Ctrl+V` magnet auto-fill), **`notify-send`** (`libnotify`), and **JetBrainsMono Nerd Font** (for glyphs matching the screenshots)

On Arch Linux:

```sh
sudo pacman -S docker docker-compose python-gobject gtk4 gtk4-layer-shell \
  glib2 curl xdg-utils wl-clipboard libnotify ttf-jetbrains-mono-nerd
```

## Install

Clone the repository and install each piece into standard XDG directories:

```sh
git clone https://github.com/KeganHollern/waybar-torrent-vpn
cd waybar-torrent-vpn
```

### 1. Binaries, modules, and GTK 4 themes

Make sure `~/.local/bin` is on your `PATH` (required by the `.desktop` entry's `Exec=waybar-torrent-app %U` and systemd/D-Bus activation):

```sh
install -d ~/.local/bin ~/.config/waybar-torrent-vpn
install -m 755 waybar-torrent-panel waybar-torrent-app torrent-vpn ~/.local/bin/
install -m 644 qbit_api.py torrent_backend.py style.css app.css gradient-border.svg \
  ~/.config/waybar-torrent-vpn/
```

### 2. Docker WireGuard + qBittorrent stack

```sh
install -d -m 700 ~/.config/torrent-vpn ~/.config/torrent-vpn/scripts
install -m 644 docker/compose.yaml ~/.config/torrent-vpn/compose.yaml
install -m 755 docker/scripts/10-sync-vpn-port.sh ~/.config/torrent-vpn/scripts/10-sync-vpn-port.sh
install -m 600 docker/.env.example ~/.config/torrent-vpn/.env
```

Edit `~/.config/torrent-vpn/.env` to set your `PUID` / `PGID` (run `id -u` and `id -g`), `TZ`, and preferred `SERVER_COUNTRIES`.

Then download a **Linux WireGuard `.conf`** from [account.protonvpn.com](https://account.protonvpn.com/) (enable **NAT-PMP / Port Forwarding** and **P2P**) and import it:

```sh
torrent-vpn import-wg ~/Downloads/<proton-wireguard>.conf
```

This extracts `PrivateKey` into `~/.config/torrent-vpn/secrets/wireguard_private_key` (mode `0600`) and updates `WIREGUARD_ADDRESSES` in `~/.config/torrent-vpn/.env`. You can delete the original `.conf` file afterward.

Test the stack and leak protection from a terminal:

```sh
torrent-vpn up
torrent-vpn check
```

### 3. Systemd user service, D-Bus activation, desktop entry, and icons

```sh
install -d ~/.config/systemd/user \
  ~/.local/share/dbus-1/services \
  ~/.local/share/applications \
  ~/.local/share/icons/hicolor/scalable/apps \
  ~/.config/waybar/icons

install -m 644 systemd/waybar-torrent-panel.service ~/.config/systemd/user/
install -m 644 dbus/org.waybar.TorrentPanel.service ~/.local/share/dbus-1/services/
install -m 644 desktop/waybar-torrent.desktop ~/.local/share/applications/
install -m 644 icons/waybar-torrent.svg ~/.local/share/icons/hicolor/scalable/apps/
install -m 644 icons/torrent-*.svg ~/.config/waybar/icons/

systemctl --user daemon-reload
systemctl --user enable --now waybar-torrent-panel.service
update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

Optional: set Torrent VPN as your default handler for `magnet:` links and `.torrent` files:

```sh
xdg-mime default waybar-torrent.desktop x-scheme-handler/magnet application/x-bittorrent
```

### 4. Waybar and Hyprland configuration

1. Merge [`waybar/config.jsonc`](waybar/config.jsonc) into `~/.config/waybar/config.jsonc` and add `"custom/torrent"` to a module list (for example `"modules-right": ["custom/torrent", ...]`).
2. Append [`waybar/style.css`](waybar/style.css) to `~/.config/waybar/style.css`.
3. Merge [`hyprland/rules.conf`](hyprland/rules.conf) into `~/.config/hypr/hyprland.conf` for popup blur/fade and centered floating desktop app rules.
4. Reload Waybar:

```sh
pkill -SIGUSR2 waybar
```

## Usage

### Waybar mouse controls

- **Left-click**: toggle the GTK 4 control popup
- **Right-click**: start or shut down the Proton VPN + qBittorrent stack
- **Middle-click**: open the native GTK 4 desktop app

### Desktop app shortcuts

- `Ctrl+V` — open the inline magnet bar prefilled from your Wayland clipboard
- `Ctrl+O` — open the `.torrent` file picker
- `Ctrl+F` — focus the torrent search box
- `Esc` — close the inline magnet bar, delete confirmation, or inspector drawer
- Drag and drop `.torrent` files or `magnet:` URIs directly onto the window

### CLI (`torrent-vpn`)

```sh
torrent-vpn import-wg <file.conf>   # Import WireGuard PrivateKey and IPv4 Address
torrent-vpn country [countries]     # Show or set SERVER_COUNTRIES (default: United States)
torrent-vpn up [--open]             # Start Proton VPN + qBittorrent stack (--open launches Web UI)
torrent-vpn down                    # Stop and remove containers
torrent-vpn status                  # Show container status, VPN IP, forwarded port, and qBittorrent iface
torrent-vpn check                   # Verify IP split, host route, OUTPUT DROP, IPv6, DoT DNS, and port sync
torrent-vpn killswitch-test         # Briefly drop tun0 to verify zero leak and automatic tunnel recovery
torrent-vpn open [target...]        # Launch waybar-torrent-app (optionally with magnet: or .torrent args)
torrent-vpn logs [service]          # Tail logs for gluetun, qbittorrent, or both
```

Sanity-check the panel backend directly:

```sh
waybar-torrent-panel --check
waybar-torrent-panel --waybar
```

## Configuration & Theming

- **XDG paths**:
  - Docker stack config & secret: `${XDG_CONFIG_HOME:-~/.config}/torrent-vpn`
  - Persistent Gluetun & qBittorrent state: `${XDG_DATA_HOME:-~/.local/share}/torrent-vpn`
  - Panel CSS & shared Python modules: `${XDG_CONFIG_HOME:-~/.config}/waybar-torrent-vpn`
  - Waybar cached JSON payload: `${XDG_STATE_HOME:-~/.local/state}/waybar-torrent-vpn/waybar.json`
  - Host downloads folder: `${TORRENT_VPN_DOWNLOADS_DIR:-~/Downloads/Torrents}`
- **Theme**: edit `~/.config/waybar-torrent-vpn/style.css` (popup), `app.css` (desktop app), and `gradient-border.svg` to match your desktop palette.
- **Waybar icons**: monochrome SVGs in `~/.config/waybar/icons/torrent-{off,starting,on,active,error}.svg` — adjust their `stroke` colors to match your bar.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
