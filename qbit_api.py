"""Pure-stdlib local HTTP client for the isolated qBittorrent v5 API on 127.0.0.1:8080."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "http://127.0.0.1:8080"
CONTAINER_DOWNLOADS_ROOT = "/downloads"
HOST_DOWNLOADS_ROOT = Path(
    os.environ.get("TORRENT_VPN_DOWNLOADS_DIR") or (Path.home() / "Downloads" / "Torrents")
)


class QBitError(RuntimeError):
    """Raised when a local qBittorrent API call fails."""


@dataclass(frozen=True)
class TorrentFileItem:
    index: int
    name: str
    size: int
    progress: float
    priority: int  # 0=skip, 1=normal, 6=high, 7=max


@dataclass(frozen=True)
class TrackerItem:
    url: str
    status: int  # 0=disabled, 1=not contacted, 2=working, 3=updating, 4=not working
    num_peers: int
    num_seeds: int
    msg: str


def tracker_status_label(status: int) -> str:
    return {
        0: "Disabled",
        1: "Pending",
        2: "Working",
        3: "Updating",
        4: "Error",
    }.get(status, "Unknown")


def map_container_path_to_host(
    container_path: str,
    *,
    container_root: str = CONTAINER_DOWNLOADS_ROOT,
    host_root: Path = HOST_DOWNLOADS_ROOT,
) -> Path:
    """Translate a container /downloads/... path into the host downloads directory."""
    cleaned = (container_path or "").strip()
    root = container_root.rstrip("/")
    if not cleaned:
        return host_root
    if cleaned == root:
        return host_root
    if cleaned.startswith(root + "/"):
        rel = cleaned[len(root) + 1 :]
        return host_root / Path(rel)
    return host_root


def build_multipart_form(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, bytes, str]] | None = None,
) -> tuple[bytes, str]:
    """Encode a multipart/form-data request body using stdlib only."""
    boundary = f"----WaybarTorrent{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(value.encode("utf-8"))
        chunks.append(b"\r\n")
    for field_name, filename, content, content_type in files or []:
        safe_name = filename.replace('"', "_")
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(
            (
                f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class QBitClient:
    """Talks strictly to 127.0.0.1:8080 (forwarded to the VPN-isolated container)."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout: float = 4.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Origin": self.base_url,
            "Referer": self.base_url + "/",
        }
        if extra:
            headers.update(extra)
        return headers

    def _request(
        self,
        path: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> bytes:
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=self._headers(headers),
            method="POST" if data is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="ignore").strip()
            except OSError:
                pass
            raise QBitError(f"HTTP {exc.code}: {body or exc.reason}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise QBitError(f"Connection failed: {exc}") from exc

    def _get_json(self, path: str, timeout: float | None = None) -> Any:
        raw = self._request(path, timeout=timeout)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise QBitError(f"Invalid JSON from {path}: {exc}") from exc

    def _post_form(self, path: str, fields: dict[str, str]) -> str:
        encoded = urllib.parse.urlencode(fields).encode("utf-8")
        raw = self._request(
            path,
            data=encoded,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return raw.decode("utf-8", errors="ignore").strip()

    def fetch_bundle(self) -> dict[str, Any]:
        return {
            "transfer": self._get_json("/api/v2/transfer/info", timeout=2.5),
            "prefs": self._get_json("/api/v2/app/preferences", timeout=2.5),
            "torrents": self._get_json("/api/v2/torrents/info?sort=added_on&reverse=true", timeout=3.0),
        }

    def add_magnet(self, magnet_uri: str, *, savepath: str | None = None, paused: bool = False) -> None:
        uri = magnet_uri.strip()
        if not uri:
            raise QBitError("Empty magnet link.")
        fields: list[tuple[str, str]] = [("urls", uri)]
        if savepath:
            fields.append(("savepath", savepath))
        if paused:
            fields.append(("paused", "true"))
        body, content_type = build_multipart_form(fields)
        resp = self._request(
            "/api/v2/torrents/add",
            data=body,
            headers={"Content-Type": content_type},
            timeout=10.0,
        ).decode("utf-8", errors="ignore").strip()
        if resp and resp.lower() != "ok.":
            raise QBitError(f"qBittorrent rejected magnet: {resp}")

    def add_torrent_file(self, path: Path, *, savepath: str | None = None, paused: bool = False) -> None:
        if not path.is_file():
            raise QBitError(f"Torrent file not found: {path}")
        content = path.read_bytes()
        fields: list[tuple[str, str]] = []
        if savepath:
            fields.append(("savepath", savepath))
        if paused:
            fields.append(("paused", "true"))
        body, content_type = build_multipart_form(
            fields,
            files=[("torrents", path.name, content, "application/x-bittorrent")],
        )
        resp = self._request(
            "/api/v2/torrents/add",
            data=body,
            headers={"Content-Type": content_type},
            timeout=10.0,
        ).decode("utf-8", errors="ignore").strip()
        if resp and resp.lower() != "ok.":
            raise QBitError(f"qBittorrent rejected torrent file: {resp}")

    def stop_torrents(self, hashes: list[str]) -> None:
        if hashes:
            self._post_form("/api/v2/torrents/stop", {"hashes": "|".join(hashes)})

    def start_torrents(self, hashes: list[str]) -> None:
        if hashes:
            self._post_form("/api/v2/torrents/start", {"hashes": "|".join(hashes)})

    def delete_torrents(self, hashes: list[str], *, delete_files: bool = False) -> None:
        if hashes:
            self._post_form(
                "/api/v2/torrents/delete",
                {
                    "hashes": "|".join(hashes),
                    "deleteFiles": "true" if delete_files else "false",
                },
            )

    def reannounce_torrents(self, hashes: list[str]) -> None:
        if hashes:
            self._post_form("/api/v2/torrents/reannounce", {"hashes": "|".join(hashes)})

    def list_files(self, info_hash: str) -> list[TorrentFileItem]:
        q = urllib.parse.urlencode({"hash": info_hash})
        data = self._get_json(f"/api/v2/torrents/files?{q}")
        out: list[TorrentFileItem] = []
        for idx, item in enumerate(data if isinstance(data, list) else []):
            out.append(
                TorrentFileItem(
                    index=int(item.get("index", idx)),
                    name=str(item.get("name") or f"file-{idx}"),
                    size=int(item.get("size") or 0),
                    progress=float(item.get("progress") or 0.0),
                    priority=int(item.get("priority") or 0),
                )
            )
        return out

    def set_file_priority(self, info_hash: str, file_ids: list[int], priority: int) -> None:
        if not file_ids:
            return
        self._post_form(
            "/api/v2/torrents/filePrio",
            {
                "hash": info_hash,
                "id": "|".join(str(i) for i in file_ids),
                "priority": str(priority),
            },
        )

    def list_trackers(self, info_hash: str) -> list[TrackerItem]:
        q = urllib.parse.urlencode({"hash": info_hash})
        data = self._get_json(f"/api/v2/torrents/trackers?{q}")
        out: list[TrackerItem] = []
        for item in data if isinstance(data, list) else []:
            url = str(item.get("url") or "")
            if not url:
                continue
            out.append(
                TrackerItem(
                    url=url,
                    status=int(item.get("status") or 0),
                    num_peers=int(item.get("num_peers") or 0),
                    num_seeds=int(item.get("num_seeds") or 0),
                    msg=str(item.get("msg") or ""),
                )
            )
        return out
