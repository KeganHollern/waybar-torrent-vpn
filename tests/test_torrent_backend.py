import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qbit_api import (  # noqa: E402
    QBitClient,
    build_multipart_form,
    map_container_path_to_host,
    tracker_status_label,
)
from torrent_backend import (  # noqa: E402
    TorrentItem,
    TorrentPanelState,
    compute_popup_position,
    format_bytes,
    format_compact_speed,
    format_eta,
    format_speed,
    format_waybar_payload,
    human_torrent_state,
    is_paused_state,
    write_waybar_state,
)


class TorrentBackendTests(unittest.TestCase):
    def test_format_speed_bytes_and_compact(self) -> None:
        self.assertEqual(format_speed(512), "512 B/s")
        self.assertEqual(format_speed(2048), "2 KB/s")
        self.assertEqual(format_speed(15 * 1024 * 1024), "15.0 MB/s")
        self.assertEqual(format_compact_speed(15 * 1024 * 1024), "15.0M")
        self.assertEqual(format_compact_speed(800 * 1024), "800K")
        self.assertEqual(format_bytes(500), "500 B")
        self.assertEqual(format_bytes(2 * 1024 * 1024 * 1024), "2.00 GiB")

    def test_format_eta_and_states(self) -> None:
        self.assertEqual(format_eta(-1), "")
        self.assertEqual(format_eta(8640000), "")
        self.assertEqual(format_eta(45), "45s")
        self.assertEqual(format_eta(300), "5m")
        self.assertEqual(format_eta(3900), "1h 5m")
        self.assertEqual(human_torrent_state("stoppedDL"), "Paused")
        self.assertEqual(human_torrent_state("downloading"), "Downloading")
        self.assertTrue(is_paused_state("stoppedDL"))
        self.assertFalse(is_paused_state("downloading"))

    def test_waybar_payload_off(self) -> None:
        st = TorrentPanelState(status="off", region="United States")
        payload = format_waybar_payload(st)
        self.assertEqual(payload["text"], " ")
        self.assertEqual(payload["class"], "off")
        self.assertIn("Powered off", payload["tooltip"])
        self.assertIn("Right-click: start", payload["tooltip"])

    def test_waybar_payload_starting_and_stopping(self) -> None:
        self.assertEqual(
            format_waybar_payload(TorrentPanelState(status="starting"))["class"],
            "starting",
        )
        self.assertEqual(
            format_waybar_payload(TorrentPanelState(status="stopping"))["class"],
            "stopping",
        )

    def test_waybar_payload_on_and_active(self) -> None:
        on_payload = format_waybar_payload(
            TorrentPanelState(
                status="on",
                vpn_ip="198.51.100.42",
                forwarded_port=54689,
                qbit_interface="tun0",
                qbit_port=54689,
            )
        )
        self.assertEqual(on_payload["text"], " ")
        self.assertEqual(on_payload["class"], "on")
        self.assertIn("198.51.100.42", on_payload["tooltip"])
        self.assertIn("54689", on_payload["tooltip"])

        active_payload = format_waybar_payload(
            TorrentPanelState(
                status="active",
                vpn_ip="198.51.100.42",
                forwarded_port=54689,
                qbit_interface="tun0",
                qbit_port=54689,
                dl_speed=12 * 1024 * 1024,
                up_speed=512 * 1024,
                active_count=1,
                torrents=(
                    TorrentItem("ubuntu.iso", 0.42, "downloading", 12 * 1024 * 1024, 0, 120, 1000),
                ),
            )
        )
        self.assertEqual(active_payload["class"], "active")
        self.assertEqual(active_payload["text"], "↓ 12.0M")
        self.assertIn("12.0 MB/s", active_payload["tooltip"])

    def test_waybar_payload_error(self) -> None:
        payload = format_waybar_payload(
            TorrentPanelState(status="error", error_message="Gluetun unhealthy")
        )
        self.assertEqual(payload["class"], "error")
        self.assertEqual(payload["text"], "VPN!")
        self.assertIn("Gluetun unhealthy", payload["tooltip"])

    def test_atomic_write_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "waybar.json"
            payload = {"text": " ", "class": "off", "tooltip": "test"}
            self.assertTrue(write_waybar_state(payload, target))
            self.assertFalse(write_waybar_state(payload, target))
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), payload)

    def test_popup_position_clamps_to_monitor(self) -> None:
        x, y = compute_popup_position(390, 475, monitor_width=2560, cursor=(2050, 20))
        self.assertEqual(y, 8)
        self.assertEqual(x, 2050 - 195)
        x_edge, _ = compute_popup_position(390, 475, monitor_width=2560, cursor=(2550, 20))
        self.assertEqual(x_edge, 2560 - 390 - 14)

    def test_map_container_path_and_multipart(self) -> None:
        host_root = Path("/home/user/Downloads/Torrents")
        self.assertEqual(
            map_container_path_to_host("/downloads/Linux/arch.iso", host_root=host_root),
            host_root / "Linux/arch.iso",
        )
        self.assertEqual(map_container_path_to_host("/downloads", host_root=host_root), host_root)
        self.assertEqual(tracker_status_label(2), "Working")

        body, ctype = build_multipart_form(
            [("urls", "magnet:?xt=urn:btih:1234")],
            [("torrents", "test.torrent", b"d4:infod4:name4:testee", "application/x-bittorrent")],
        )
        self.assertIn("multipart/form-data; boundary=", ctype)
        self.assertIn(b"magnet:?xt=urn:btih:1234", body)
        self.assertIn(b'filename="test.torrent"', body)

    def test_qbit_client_local_http_endpoints(self) -> None:
        recorded: list[tuple[str, str, str, bytes]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                pass

            def do_GET(self) -> None:
                recorded.append(("GET", self.path, self.headers.get("Referer", ""), b""))
                if self.path.startswith("/api/v2/torrents/files"):
                    body = json.dumps([{"index": 0, "name": "a.iso", "size": 1024, "progress": 0.5, "priority": 1}])
                elif self.path.startswith("/api/v2/torrents/trackers"):
                    body = json.dumps([{"url": "udp://tracker:80", "status": 2, "num_peers": 5, "num_seeds": 9, "msg": ""}])
                else:
                    body = json.dumps({})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(length)
                recorded.append(("POST", self.path, self.headers.get("Referer", ""), data))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"Ok.")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = QBitClient(f"http://127.0.0.1:{port}")
            client.add_magnet("magnet:?xt=urn:btih:abcdef")
            client.stop_torrents(["abc"])
            client.start_torrents(["abc"])
            client.delete_torrents(["abc"], delete_files=True)
            files = client.list_files("abc")
            client.set_file_priority("abc", [0], 0)
            trackers = client.list_trackers("abc")
        finally:
            server.shutdown()
            server.server_close()

        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].name, "a.iso")
        self.assertEqual(len(trackers), 1)
        self.assertEqual(trackers[0].num_seeds, 9)
        paths = [r[1] for r in recorded]
        self.assertIn("/api/v2/torrents/add", paths)
        self.assertIn("/api/v2/torrents/stop", paths)
        self.assertIn("/api/v2/torrents/start", paths)
        self.assertIn("/api/v2/torrents/delete", paths)
        self.assertIn("/api/v2/torrents/filePrio", paths)
        for _m, _p, ref, _d in recorded:
            self.assertEqual(ref, f"http://127.0.0.1:{port}/")


if __name__ == "__main__":
    unittest.main()
