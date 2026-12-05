"""Backend state inspection and control for the Waybar Torrent VPN panel and desktop app."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from qbit_api import QBitClient, QBitError

XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
XDG_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
XDG_STATE_HOME = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))

CONFIG_ROOT = XDG_CONFIG_HOME / "torrent-vpn"
STATE_ROOT = XDG_DATA_HOME / "torrent-vpn"
PANEL_STATE_DIR = XDG_STATE_HOME / "waybar-torrent-vpn"
WAYBAR_STATE_PATH = PANEL_STATE_DIR / "waybar.json"
CLI_PATH = Path(shutil.which("torrent-vpn") or (Path.home() / ".local" / "bin" / "torrent-vpn"))
APP_BIN_PATH = Path(
    shutil.which("waybar-torrent-app") or (Path.home() / ".local" / "bin" / "waybar-torrent-app")
)
DOWNLOADS_DIR = Path(
    os.environ.get("TORRENT_VPN_DOWNLOADS_DIR") or (Path.home() / "Downloads" / "Torrents")
)
WEBUI_URL = "http://127.0.0.1:8080"
WAYBAR_SIGNAL_NUM = 11

GLUETUN_CONTAINER = "torrent-vpn-gluetun"
QBIT_CONTAINER = "torrent-vpn-qbittorrent"

_QBIT_INSPECT_PY = """
import json, urllib.request
def get(path):
    with urllib.request.urlopen("http://127.0.0.1:8080" + path, timeout=2.5) as r:
        return json.loads(r.read().decode("utf-8"))
out = {
    "transfer": get("/api/v2/transfer/info"),
    "prefs": get("/api/v2/app/preferences"),
    "torrents": get("/api/v2/torrents/info?sort=added_on&reverse=true"),
}
print(json.dumps(out))
""".strip()


@dataclass(frozen=True)
class TorrentItem:
    name: str
    progress: float
    state: str
    dlspeed: int
    upspeed: int
    eta: int
    size: int
    info_hash: str = ""
    num_seeds: int = 0
    num_leechs: int = 0
    ratio: float = 0.0
    completed: int = 0
    save_path: str = ""
    content_path: str = ""
    added_on: int = 0
    downloaded: int = 0
    uploaded: int = 0


@dataclass(frozen=True)
class TorrentPanelState:
    status: str  # "off" | "starting" | "stopping" | "on" | "active" | "error"
    gluetun_running: bool = False
    gluetun_health: str = ""
    qbittorrent_running: bool = False
    vpn_ip: str = ""
    forwarded_port: int = 0
    region: str = "United States"
    key_configured: bool = False
    qbit_interface: str = ""
    qbit_port: int = 0
    dl_speed: int = 0
    up_speed: int = 0
    dht_nodes: int = 0
    connection_status: str = ""
    active_count: int = 0
    total_count: int = 0
    torrents: tuple[TorrentItem, ...] = field(default_factory=tuple)
    error_message: str = ""
    downloads_dir: str = str(DOWNLOADS_DIR)
    webui_url: str = WEBUI_URL


def format_bytes(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(value)} B"
            if value >= 100:
                return f"{value:.0f} {unit}"
            if value >= 10:
                return f"{value:.1f} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{size} B"


def format_speed(bps: int) -> str:
    value = max(0, int(bps))
    if value < 1024:
        return f"{value} B/s"
    if value < 1024 * 1024:
        return f"{value / 1024:.0f} KB/s"
    if value < 1024 * 1024 * 1024:
        return f"{value / (1024 * 1024):.1f} MB/s"
    return f"{value / (1024 * 1024 * 1024):.2f} GB/s"


def format_compact_speed(bps: int) -> str:
    value = max(0, int(bps))
    if value < 1024:
        return f"{value}B"
    if value < 1024 * 1024:
        return f"{value / 1024:.0f}K"
    if value < 1024 * 1024 * 1024:
        return f"{value / (1024 * 1024):.1f}M"
    return f"{value / (1024 * 1024 * 1024):.2f}G"


def format_eta(seconds: int) -> str:
    if seconds < 0 or seconds >= 8640000:
        return ""
    if seconds < 60:
        return f"{seconds}s"
    mins, secs = divmod(seconds, 60)
    if mins < 60:
        return f"{mins}m"
    hours, mins = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h {mins}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def human_torrent_state(state: str) -> str:
    return {
        "downloading": "Downloading",
        "stalledDL": "Stalled",
        "metaDL": "Fetching metadata",
        "forcedDL": "Downloading",
        "queuedDL": "Queued",
        "uploading": "Seeding",
        "stalledUP": "Seeding (idle)",
        "forcedUP": "Seeding",
        "queuedUP": "Queued seed",
        "pausedDL": "Paused",
        "stoppedDL": "Paused",
        "pausedUP": "Completed",
        "stoppedUP": "Completed",
        "checkingDL": "Checking",
        "checkingUP": "Checking",
        "checkingResumeData": "Checking",
        "allocating": "Allocating",
        "moving": "Moving",
        "error": "Error",
        "missingFiles": "Missing files",
    }.get(state, state or "Idle")


def is_paused_state(state: str) -> bool:
    return state in {"pausedDL", "stoppedDL", "pausedUP", "stoppedUP"}


def is_downloading_state(state: str) -> bool:
    return state in {"downloading", "stalledDL", "metaDL", "forcedDL", "queuedDL", "allocating", "checkingDL"}


def is_seeding_state(state: str) -> bool:
    return state in {"uploading", "stalledUP", "forcedUP", "queuedUP"}


def shorten_home(path: str) -> str:
    home = str(Path.home())
    if path == home:
        return "~"
    if path.startswith(home + "/"):
        return "~" + path[len(home):]
    return path


def read_region(env_path: Path = CONFIG_ROOT / ".env") -> str:
    try:
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("SERVER_COUNTRIES="):
                val = line.split("=", 1)[1].strip()
                if val:
                    return val
    except OSError:
        pass
    return "United States"


def read_text_stripped(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _run_docker(args: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
    if os.access("/var/run/docker.sock", os.W_OK):
        return subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    cmd = " ".join(shlex.quote(part) for part in ["docker", *args])
    return subprocess.run(
        ["newgrp", "docker"],
        input=cmd + "\n",
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _inspect_containers() -> dict[str, tuple[str, str]]:
    """Return {container_name: (state, status_text)} for torrent-vpn containers."""
    try:
        proc = _run_docker(
            [
                "ps",
                "-a",
                "--filter",
                "name=^/torrent-vpn-",
                "--format",
                "{{.Names}}\t{{.State}}\t{{.Status}}",
            ],
            timeout=5.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    result: dict[str, tuple[str, str]] = {}
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            result[parts[0].strip()] = (parts[1].strip().lower(), parts[2].strip())
    return result


def _query_qbittorrent_api() -> dict[str, Any] | None:
    try:
        return QBitClient(WEBUI_URL, timeout=2.5).fetch_bundle()
    except QBitError:
        pass
    try:
        proc = _run_docker(
            ["exec", QBIT_CONTAINER, "python3", "-c", _QBIT_INSPECT_PY],
            timeout=4.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def _parse_health(status_text: str) -> str:
    lower = status_text.lower()
    if "(healthy)" in lower:
        return "healthy"
    if "(unhealthy)" in lower:
        return "unhealthy"
    if "(health: starting)" in lower:
        return "starting"
    return ""


def _is_active_torrent_state(tstate: str) -> bool:
    return tstate in {
        "downloading",
        "uploading",
        "metaDL",
        "forcedDL",
        "forcedUP",
        "checkingDL",
        "checkingUP",
        "allocating",
        "moving",
    }


def poll_state(transition: str = "", *, max_torrents: int | None = None) -> TorrentPanelState:
    region = read_region()
    secret_path = CONFIG_ROOT / "secrets" / "wireguard_private_key"
    key_ok = secret_path.is_file() and secret_path.stat().st_size > 20

    if transition in ("starting", "stopping"):
        return TorrentPanelState(
            status=transition,
            region=region,
            key_configured=key_ok,
        )

    containers = _inspect_containers()
    g_state, g_status = containers.get(GLUETUN_CONTAINER, ("", ""))
    q_state, _q_status = containers.get(QBIT_CONTAINER, ("", ""))
    g_running = g_state == "running"
    q_running = q_state == "running"
    g_health = _parse_health(g_status)

    if not g_running and not q_running:
        return TorrentPanelState(
            status="off",
            region=region,
            key_configured=key_ok,
        )

    tmp_dir = STATE_ROOT / "gluetun-tmp"
    vpn_ip = read_text_stripped(tmp_dir / "ip")
    port_raw = read_text_stripped(tmp_dir / "forwarded_port")
    fwd_port = int(port_raw) if port_raw.isdigit() else 0

    if g_running and g_health == "starting":
        return TorrentPanelState(
            status="starting",
            gluetun_running=True,
            gluetun_health=g_health,
            qbittorrent_running=q_running,
            vpn_ip=vpn_ip,
            forwarded_port=fwd_port,
            region=region,
            key_configured=key_ok,
        )

    if not g_running or g_health == "unhealthy":
        return TorrentPanelState(
            status="error",
            gluetun_running=g_running,
            gluetun_health=g_health or "stopped",
            qbittorrent_running=q_running,
            vpn_ip=vpn_ip,
            forwarded_port=fwd_port,
            region=region,
            key_configured=key_ok,
            error_message="Gluetun VPN is unhealthy or stopped (kill switch holds traffic blocked).",
        )

    qbit_interface = ""
    qbit_port = 0
    dl_speed = 0
    up_speed = 0
    dht_nodes = 0
    conn_status = ""
    torrents: list[TorrentItem] = []
    active_count = 0
    total_count = 0

    if q_running:
        api = _query_qbittorrent_api()
        if isinstance(api, dict):
            transfer = api.get("transfer") or {}
            prefs = api.get("prefs") or {}
            raw_torrents = api.get("torrents") or []
            dl_speed = int(transfer.get("dl_info_speed") or 0)
            up_speed = int(transfer.get("up_info_speed") or 0)
            dht_nodes = int(transfer.get("dht_nodes") or 0)
            conn_status = str(transfer.get("connection_status") or "")
            qbit_interface = str(prefs.get("current_network_interface") or "")
            qbit_port = int(prefs.get("listen_port") or 0)
            total_count = len(raw_torrents)
            for item in raw_torrents:
                tstate = str(item.get("state") or "")
                tdl = int(item.get("dlspeed") or 0)
                tup = int(item.get("upspeed") or 0)
                if _is_active_torrent_state(tstate) or tdl > 0 or tup > 0:
                    active_count += 1
            subset = raw_torrents if max_torrents is None else raw_torrents[:max_torrents]
            for item in subset:
                torrents.append(
                    TorrentItem(
                        name=str(item.get("name") or "Torrent"),
                        progress=float(item.get("progress") or 0.0),
                        state=str(item.get("state") or ""),
                        dlspeed=int(item.get("dlspeed") or 0),
                        upspeed=int(item.get("upspeed") or 0),
                        eta=int(item.get("eta") or -1),
                        size=int(item.get("size") or 0),
                        info_hash=str(item.get("hash") or ""),
                        num_seeds=int(item.get("num_seeds") or 0),
                        num_leechs=int(item.get("num_leechs") or 0),
                        ratio=float(item.get("ratio") or 0.0),
                        completed=int(item.get("completed") or 0),
                        save_path=str(item.get("save_path") or ""),
                        content_path=str(item.get("content_path") or ""),
                        added_on=int(item.get("added_on") or 0),
                        downloaded=int(item.get("downloaded") or 0),
                        uploaded=int(item.get("uploaded") or 0),
                    )
                )

    if q_running and qbit_interface and qbit_interface != "tun0":
        return TorrentPanelState(
            status="error",
            gluetun_running=True,
            gluetun_health=g_health,
            qbittorrent_running=True,
            vpn_ip=vpn_ip,
            forwarded_port=fwd_port,
            region=region,
            key_configured=key_ok,
            qbit_interface=qbit_interface,
            qbit_port=qbit_port,
            dl_speed=dl_speed,
            up_speed=up_speed,
            dht_nodes=dht_nodes,
            connection_status=conn_status,
            active_count=active_count,
            total_count=total_count,
            torrents=tuple(torrents),
            error_message=f"qBittorrent interface is '{qbit_interface}' instead of 'tun0'.",
        )

    is_active = dl_speed > 0 or up_speed > 0 or active_count > 0
    return TorrentPanelState(
        status="active" if is_active else "on",
        gluetun_running=True,
        gluetun_health=g_health or "healthy",
        qbittorrent_running=q_running,
        vpn_ip=vpn_ip,
        forwarded_port=fwd_port,
        region=region,
        key_configured=key_ok,
        qbit_interface=qbit_interface or "tun0",
        qbit_port=qbit_port or fwd_port,
        dl_speed=dl_speed,
        up_speed=up_speed,
        dht_nodes=dht_nodes,
        connection_status=conn_status,
        active_count=active_count,
        total_count=total_count,
        torrents=tuple(torrents),
    )


def format_waybar_payload(state: TorrentPanelState) -> dict[str, Any]:
    if state.status == "off":
        tooltip_lines = [
            "Torrent VPN · Powered off",
            f"Region: {state.region} · Kill switch armed",
            "Left-click: controls · Right-click: start · Middle-click: open app",
        ]
        return {"text": " ", "class": "off", "tooltip": "\n".join(tooltip_lines)}

    if state.status == "starting":
        return {
            "text": "VPN…",
            "class": "starting",
            "tooltip": f"Torrent VPN · Connecting Proton VPN ({state.region})…",
        }

    if state.status == "stopping":
        return {
            "text": "Off…",
            "class": "stopping",
            "tooltip": "Torrent VPN · Shutting down containers…",
        }

    if state.status == "error":
        detail = state.error_message or "VPN tunnel needs attention"
        return {
            "text": "VPN!",
            "class": "error",
            "tooltip": f"Torrent VPN · Attention needed\n{detail}\nLeft-click: open controls",
        }

    ip_text = state.vpn_ip or "connecting"
    port_text = str(state.qbit_port or state.forwarded_port or "pending")
    iface_text = state.qbit_interface or "tun0"

    if state.status == "active":
        if state.dl_speed > 0:
            label = f"↓ {format_compact_speed(state.dl_speed)}"
        elif state.up_speed > 0:
            label = f"↑ {format_compact_speed(state.up_speed)}"
        else:
            label = f"{state.active_count} active"
        tooltip_lines = [
            f"Torrent VPN · Protected ({ip_text})",
            f"↓ {format_speed(state.dl_speed)} · ↑ {format_speed(state.up_speed)} · {state.active_count} active",
            f"Interface: {iface_text} · Port: {port_text}",
            "Left-click: controls · Right-click: shut down · Middle-click: open app",
        ]
        return {"text": label, "class": "active", "tooltip": "\n".join(tooltip_lines)}

    tooltip_lines = [
        f"Torrent VPN · Protected ({ip_text})",
        f"Interface: {iface_text} · Port: {port_text} · Idle",
        "Left-click: controls · Right-click: shut down · Middle-click: open app",
    ]
    return {"text": " ", "class": "on", "tooltip": "\n".join(tooltip_lines)}


def write_waybar_state(payload: dict[str, Any], path: Path = WAYBAR_STATE_PATH) -> bool:
    """Atomically write waybar.json. Return True if contents changed."""
    serialized = json.dumps(payload, ensure_ascii=False) + "\n"
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == serialized:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(serialized, encoding="utf-8")
    os.replace(tmp_path, path)
    return True


def signal_waybar() -> None:
    try:
        subprocess.run(
            ["pkill", f"-RTMIN+{WAYBAR_SIGNAL_NUM}", "-x", "waybar"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
    except OSError:
        pass


def send_notification(title: str, body: str, urgency: str = "normal") -> None:
    try:
        subprocess.Popen(
            [
                "notify-send",
                "-a",
                "Torrent VPN",
                "-u",
                urgency,
                title,
                body,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        pass


def run_cli(subcommand: str, timeout: float = 90.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [str(CLI_PATH), subcommand],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return (False, str(exc))
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    return (proc.returncode == 0, combined)


def compute_popup_position(
    card_width: int,
    fallback_right_offset: int,
    *,
    monitor_x: int = 0,
    monitor_y: int = 0,
    monitor_width: int = 2560,
    top_reserved: int = 37,
    cursor: tuple[int, int] | None = None,
    edge_margin: int = 14,
) -> tuple[int, int]:
    """Compute (margin_start, margin_top) anchored under the clicked Waybar icon."""
    margin_top = 8
    max_start = max(edge_margin, monitor_width - card_width - edge_margin)
    if cursor is not None:
        cx = cursor[0] - monitor_x
        cy = cursor[1] - monitor_y
        if 0 <= cx <= monitor_width and 0 <= cy <= max(56, top_reserved + 18):
            target = cx - (card_width // 2)
            return (max(edge_margin, min(max_start, target)), margin_top)
    target = (monitor_width - fallback_right_offset) - (card_width // 2)
    return (max(edge_margin, min(max_start, target)), margin_top)


def _hypr_ipc_json(command: str) -> Any | None:
    xdg = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    sock_path: Path | None = None
    if sig:
        candidate = Path(xdg) / "hypr" / sig / ".socket.sock"
        if candidate.exists():
            sock_path = candidate
    if sock_path is None:
        hypr_dir = Path(xdg) / "hypr"
        if hypr_dir.is_dir():
            candidates = sorted(
                hypr_dir.glob("*/.socket.sock"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                sock_path = candidates[0]
    if sock_path is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            sock.connect(str(sock_path))
            sock.sendall(command.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
        return json.loads(b"".join(chunks).decode("utf-8"))
    except (OSError, ValueError):
        return None


def resolve_popup_position(card_width: int, fallback_right_offset: int) -> tuple[int, int]:
    mon_x, mon_y, mon_w, top_reserved = 0, 0, 2560, 37
    monitors = _hypr_ipc_json("j/monitors")
    if isinstance(monitors, list) and monitors:
        focused = next((m for m in monitors if m.get("focused")), monitors[0])
        scale = float(focused.get("scale") or 1.0) or 1.0
        mon_x = int(focused.get("x") or 0)
        mon_y = int(focused.get("y") or 0)
        mon_w = max(card_width + 28, int(round(float(focused.get("width") or 2560) / scale)))
        reserved = focused.get("reserved") or [0, 37, 0, 0]
        if isinstance(reserved, list) and len(reserved) >= 2 and int(reserved[1]) > 0:
            top_reserved = int(reserved[1])

    cursor: tuple[int, int] | None = None
    pos = _hypr_ipc_json("j/cursorpos")
    if isinstance(pos, dict) and "x" in pos and "y" in pos:
        cursor = (int(pos["x"]), int(pos["y"]))

    return compute_popup_position(
        card_width,
        fallback_right_offset,
        monitor_x=mon_x,
        monitor_y=mon_y,
        monitor_width=mon_w,
        top_reserved=top_reserved,
        cursor=cursor,
    )
