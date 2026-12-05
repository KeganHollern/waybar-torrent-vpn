#!/usr/bin/env bash
set -euo pipefail

CONF="/config/qBittorrent/qBittorrent.conf"
PORT_FILE="/gluetun-tmp/forwarded_port"

mkdir -p "$(dirname "$CONF")"

python3 - "$CONF" "$PORT_FILE" <<'PY'
import os
import re
import sys

conf_path, port_file = sys.argv[1], sys.argv[2]

forwarded_port = None
if os.path.isfile(port_file):
    raw = open(port_file, "r", encoding="utf-8", errors="ignore").read().strip()
    if raw.isdigit() and 1 <= int(raw) <= 65535:
        forwarded_port = raw

# Mandatory safety settings enforced on every start (never clobber user settings)
enforced = {
    "BitTorrent": {
        r"Session\Interface": "tun0",
        r"Session\InterfaceName": "tun0",
        r"Session\LSDEnabled": "false",
    },
    "LegalNotice": {
        "Accepted": "true",
    },
    "Network": {
        "PortForwardingEnabled": "false",
    },
    "Preferences": {
        r"Connection\Interface": "tun0",
        r"Connection\InterfaceName": "tun0",
        r"Connection\UPnP": "false",
        r"WebUI\LocalHostAuth": "false",
        r"WebUI\AuthSubnetWhitelistEnabled": "true",
        r"WebUI\AuthSubnetWhitelist": "172.29.0.1/32",
    },
    "WebUI": {
        "LocalHostAuth": "false",
        "AuthSubnetWhitelistEnabled": "true",
        "AuthSubnetWhitelist": "172.29.0.1/32",
    },
}

if forwarded_port is not None:
    enforced["BitTorrent"][r"Session\Port"] = forwarded_port

# Defaults only added if missing
defaults = {
    "BitTorrent": {
        r"Session\DefaultSavePath": "/downloads/",
        r"Session\TempPath": "/downloads/incomplete/",
        r"Session\TempPathEnabled": "true",
    },
    "Preferences": {
        r"Downloads\SavePath": "/downloads/",
        r"Downloads\TempPath": "/downloads/incomplete/",
        r"Downloads\TempPathEnabled": "true",
        r"WebUI\Address": "*",
        r"WebUI\Port": "8080",
        r"WebUI\ServerDomains": "*",
    },
}

lines = []
if os.path.isfile(conf_path):
    with open(conf_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        lines = f.read().splitlines()

# Parse into ordered list of (section_name_or_None, [lines])
sections = []
current_name = None
current_lines = []
sec_re = re.compile(r"^\[([^\]]+)\]\s*$")

for line in lines:
    m = sec_re.match(line)
    if m:
        sections.append((current_name, current_lines))
        current_name = m.group(1)
        current_lines = []
    else:
        current_lines.append(line)
sections.append((current_name, current_lines))

def ensure_section(name):
    for idx, (sname, slines) in enumerate(sections):
        if sname == name:
            return slines
    slines = []
    sections.append((name, slines))
    return slines

def set_key(slines, key, value, overwrite=True):
    prefix = key + "="
    for i, line in enumerate(slines):
        if line.startswith(prefix):
            if overwrite:
                slines[i] = f"{key}={value}"
            return
    # Insert before trailing blank lines
    insert_at = len(slines)
    while insert_at > 0 and slines[insert_at - 1].strip() == "":
        insert_at -= 1
    slines.insert(insert_at, f"{key}={value}")

for sec_name, kv in defaults.items():
    slines = ensure_section(sec_name)
    for k, v in kv.items():
        set_key(slines, k, v, overwrite=False)

for sec_name, kv in enforced.items():
    slines = ensure_section(sec_name)
    for k, v in kv.items():
        set_key(slines, k, v, overwrite=True)

out = []
for sname, slines in sections:
    if sname is None:
        if any(l.strip() for l in slines):
            out.extend(slines)
            if out and out[-1] != "":
                out.append("")
    else:
        if out and out[-1] != "":
            out.append("")
        out.append(f"[{sname}]")
        out.extend(slines)

with open(conf_path, "w", encoding="utf-8", errors="surrogateescape") as f:
    f.write("\n".join(out).rstrip("\n") + "\n")

if forwarded_port is not None:
    print(f"[torrent-vpn] Enforced tun0 binding and synced initial forwarded port {forwarded_port}")
else:
    print("[torrent-vpn] Enforced tun0 binding (awaiting Gluetun NAT-PMP port hook)")
PY

chown abc:abc "$CONF" 2>/dev/null || true
