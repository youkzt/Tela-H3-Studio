"""Unit, security, and end-to-end tests for Tela Studio LAN MCP Server."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from fastapi.testclient import TestClient

from studio import mcp_server
from studio.mcp_server import (
    DEFAULT_MCP_PORT,
    MCP_TOOL_SCHEMAS,
    McpBridge,
    McpServerManager,
    configure_lan_firewall_rule,
    create_mcp_app,
    enumerate_lan_ipv4,
    generate_mcp_token,
    is_allowed_lan_host,
    resolve_opaque_media_id,
    validate_host_and_origin,
    verify_bearer_token,
)


def _make_fake_bridge(root: Path) -> tuple[McpBridge, dict[str, list]]:
    """Build a deterministic in-memory McpBridge backed by temporary directories."""
    output_dir = root / "outputs"
    upload_dir = output_dir / "uploads"
    for sub in ("images", "videos", "swaps", "uploads"):
        (output_dir / sub).mkdir(parents=True, exist_ok=True)

    calls: dict[str, list] = {
        "submit_image": [],
        "submit_video": [],
        "submit_swap": [],
        "extract_last_frame": [],
        "cancel_task": [],
        "list_history": [],
    }

    def get_capabilities() -> dict:
        return {
            "gpu": {"name": "RTX 5090", "vram_gb": 32},
            "models": {"dit": ["h3_fl2va.safetensors"], "lora": ["lightx2v_8step.safetensors"]},
            "queue": {"active": 0, "pending": 0},
            # Ensure sensitive keys are stripped if ever returned accidentally
            "llm_api_key": "sk-should-be-stripped",
            "host_path": "C:\\secret\\dir",
        }

    def submit_image(payload: dict) -> dict:
        calls["submit_image"].append(payload)
        return {"ok": True, "task_id": "img_task_001", "kind": "image", "status": "queued"}

    def submit_video(payload: dict) -> dict:
        calls["submit_video"].append(payload)
        return {"ok": True, "task_id": "vid_task_001", "kind": "video", "status": "queued"}

    def submit_swap(payload: dict) -> dict:
        calls["submit_swap"].append(payload)
        return {"ok": True, "task_id": "swp_task_001", "kind": "swap", "status": "queued"}

    def extract_last_frame(kind: str, rel: str) -> dict:
        calls["extract_last_frame"].append((kind, rel))
        frame_name = "mcp_lastframe_abc123.png"
        (upload_dir / frame_name).write_bytes(b"\x89PNG\r\n\x1a\nlastframe")
        return {
            "ok": True,
            "media_id": f"upload:{frame_name}",
            "width": 1312,
            "height": 736,
        }

    def list_queue() -> dict:
        return {
            "active": {"task_id": "vid_task_001", "status": "running", "progress": 0.45},
            "pending": [{"task_id": "img_task_001", "status": "queued"}],
        }

    def get_task_status(task_id: str) -> dict | None:
        if task_id == "vid_done_001":
            return {
                "task_id": task_id,
                "kind": "video",
                "status": "done",
                "output_id": "video:vid_001.mp4",
                "output_path": "C:\\should\\not\\leak\\vid_001.mp4",
            }
        if task_id == "img_done_001":
            return {
                "task_id": task_id,
                "kind": "image",
                "status": "done",
                "output_id": "image:img_001.png",
                "artifact_path": "/artifacts/image/img_001.png",
            }
        return None

    def cancel_task(task_id: str) -> dict:
        calls["cancel_task"].append(task_id)
        return {"ok": True, "task_id": task_id, "status": "cancelled"}

    def list_history(kind: str, status: str, limit: int) -> list[dict]:
        calls["list_history"].append((kind, status, limit))
        return [
            {
                "task_id": "vid_done_001",
                "kind": "video",
                "status": "done",
                "output_id": "video:vid_001.mp4",
                "artifact_path": "/artifacts/video/vid_001.mp4",
                "cmd": ["tela.exe", "--secret"],
            }
        ]

    bridge = McpBridge(
        studio_version="0.3.8",
        output_dir=output_dir,
        upload_dir=upload_dir,
        get_capabilities=get_capabilities,
        submit_image=submit_image,
        submit_video=submit_video,
        submit_swap=submit_swap,
        extract_last_frame=extract_last_frame,
        list_queue=list_queue,
        get_task_status=get_task_status,
        cancel_task=cancel_task,
        list_history=list_history,
    )
    return bridge, calls


class McpSecurityUtilitiesTests(unittest.TestCase):
    def test_generate_and_verify_bearer_token(self):
        tok = generate_mcp_token()
        self.assertGreaterEqual(len(tok), 32)
        self.assertNotEqual(tok, generate_mcp_token())

        self.assertTrue(verify_bearer_token(f"Bearer {tok}", tok))
        self.assertTrue(verify_bearer_token(f"bearer {tok}", tok))
        self.assertTrue(verify_bearer_token(f"BEARER   {tok}  ", tok))

        self.assertFalse(verify_bearer_token(f"Bearer wrong-{tok}", tok))
        self.assertFalse(verify_bearer_token(f"Basic {tok}", tok))
        self.assertFalse(verify_bearer_token(tok, tok))
        self.assertFalse(verify_bearer_token("Bearer ", tok))
        self.assertFalse(verify_bearer_token("", tok))
        self.assertFalse(verify_bearer_token(f"Bearer {tok}", ""))
        self.assertFalse(verify_bearer_token(f"Bearer {tok}", "   "))

    def test_is_allowed_lan_host(self):
        for good in (
            "localhost",
            "LOCALHOST",
            "127.0.0.1",
            "::1",
            "[::1]",
            "192.168.1.50",
            "10.0.0.8",
            "172.16.4.20",
            "169.254.10.2",
            "100.64.1.2",
            "100.127.255.254",
            "fe80::1",
            "fd12:3456:789a::1",
            "::ffff:192.168.1.10",
        ):
            self.assertTrue(is_allowed_lan_host(good), f"Should allow LAN host {good}")

        for bad in (
            "",
            "evil.com",
            "127.0.0.1.evil.com",
            "studio.local",
            "8.8.8.8",
            "1.1.1.1",
            "0.0.0.0",
            "::",
            "224.0.0.1",
            "::ffff:8.8.8.8",
            "100.63.255.255",
            "100.128.0.1",
        ):
            self.assertFalse(is_allowed_lan_host(bad), f"Should reject non-LAN host {bad}")

    def test_validate_host_and_origin_anti_dns_rebinding(self):
        port = DEFAULT_MCP_PORT
        for good_host in (
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
            f"192.168.1.50:{port}",
            f"10.0.0.9:{port}",
            f"100.64.1.2:{port}",
            "127.0.0.1",
        ):
            ok, reason = validate_host_and_origin(good_host, "", port)
            self.assertTrue(ok, f"Expected allow for {good_host}, got: {reason}")

        # Loopback same-port Origin is allowed
        for good_origin in (
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        ):
            ok, reason = validate_host_and_origin(f"127.0.0.1:{port}", good_origin, port)
            self.assertTrue(ok, f"Expected allow for loopback origin {good_origin}, got: {reason}")

        # DNS rebinding & port mismatch rejections
        for bad_host in (
            "",
            f"evil.com:{port}",
            f"8.8.8.8:{port}",
            f"0.0.0.0:{port}",
            "127.0.0.1:8080",
            "192.168.1.50:9999",
            "[::1]:8080",
            "127.0.0.1:",
            "user@127.0.0.1:17890",
        ):
            ok, _ = validate_host_and_origin(bad_host, "", port)
            self.assertFalse(ok, f"Expected reject for Host={bad_host}")

        # Cross-origin browser attacks rejected even with valid Host
        for bad_origin in (
            "https://evil.com",
            "http://evil.com",
            f"http://192.168.1.50:{port}",
            f"http://100.64.1.2:{port}",
            "http://127.0.0.1:8080",
            "null",
            f"http://127.0.0.1:{port}/path",
        ):
            ok, reason = validate_host_and_origin(f"192.168.1.50:{port}", bad_origin, port)
            self.assertFalse(ok, f"Expected reject for Origin={bad_origin}")
            self.assertEqual(reason, "Cross-origin browser requests are forbidden on LAN MCP")

    def test_enumerate_lan_ipv4_sorting_and_filtering(self):
        fake_infos = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.12.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("100.64.10.2", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.168.1.50", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.0.0.5", 0)),
        ]

        class _FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def settimeout(self, t):
                pass

            def connect(self, addr):
                pass

            def getsockname(self):
                return ("192.168.1.50", 54321)

        with patch("studio.mcp_server.socket.getaddrinfo", return_value=fake_infos), patch(
            "studio.mcp_server.socket.socket", return_value=_FakeSock()
        ):
            ips = enumerate_lan_ipv4()

        self.assertEqual(ips, ["10.0.0.5", "192.168.1.50", "100.64.10.2"])

    def test_configure_lan_firewall_rule_validation_and_commands(self):
        # Invalid ports rejected
        for bad_port in (0, 80, 1023, 65536, True, "bad"):
            res = configure_lan_firewall_rule(bad_port)  # type: ignore[arg-type]
            self.assertFalse(res["ok"])

        # Non-Windows returns clear error without invoking subprocess
        with patch("studio.mcp_server.os.name", "posix"):
            res = configure_lan_firewall_rule(17890, enable=True)
            self.assertFalse(res["ok"])
            self.assertIn("仅 Windows", res["message"])

        # Windows admin path builds safe literal command without Invoke-Expression
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch("studio.mcp_server.os.name", "nt"), patch(
            "studio.mcp_server._is_windows_admin", return_value=True
        ), patch("studio.mcp_server.subprocess.run", return_value=fake_ok) as run_mock:
            res = configure_lan_firewall_rule(17890, enable=True)
            self.assertTrue(res["ok"])
            cmd_arg = run_mock.call_args.args[0][-1]
            self.assertIn("Tela Studio MCP (LAN)", cmd_arg)
            self.assertIn("-LocalPort 17890", cmd_arg)
            self.assertIn("-RemoteAddress LocalSubnet", cmd_arg)
            self.assertNotIn("Invoke-Expression", cmd_arg)

        # Windows non-admin path uses Start-Process -Verb RunAs -PassThru -Wait
        with patch("studio.mcp_server.os.name", "nt"), patch(
            "studio.mcp_server._is_windows_admin", return_value=False
        ), patch("studio.mcp_server.subprocess.run", return_value=fake_ok) as run_mock:
            res = configure_lan_firewall_rule(17890, enable=False)
            self.assertTrue(res["ok"])
            cmd_arg = run_mock.call_args.args[0][-1]
            self.assertIn("Start-Process", cmd_arg)
            self.assertIn("-Verb RunAs", cmd_arg)
            self.assertIn("-Wait", cmd_arg)

    def test_resolve_opaque_media_id_blocks_raw_paths_and_traversal(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            output_dir = root / "outputs"
            upload_dir = output_dir / "uploads"
            for sub in ("images", "videos", "swaps", "uploads"):
                (output_dir / sub).mkdir(parents=True, exist_ok=True)

            up_file = upload_dir / "mcp_0101_000000_abcdef.png"
            up_file.write_bytes(b"png")
            vid_file = output_dir / "videos" / "clip_01.mp4"
            vid_file.write_bytes(b"mp4")
            img_file = output_dir / "images" / "shot_01.png"
            img_file.write_bytes(b"png")
            swp_file = output_dir / "swaps" / "swap_01.mp4"
            swp_file.write_bytes(b"mp4")
            sidecar = output_dir / "videos" / "clip_01.meta.json"
            sidecar.write_text("{}", encoding="utf-8")
            outside = root / "secret.png"
            outside.write_bytes(b"secret")

            self.assertEqual(
                resolve_opaque_media_id(f"upload:{up_file.name}", upload_dir, output_dir),
                up_file.resolve(),
            )
            self.assertEqual(
                resolve_opaque_media_id("video:clip_01.mp4", upload_dir, output_dir),
                vid_file.resolve(),
            )
            self.assertEqual(
                resolve_opaque_media_id("image:shot_01.png", upload_dir, output_dir),
                img_file.resolve(),
            )
            self.assertEqual(
                resolve_opaque_media_id("swap:swap_01.mp4", upload_dir, output_dir),
                swp_file.resolve(),
            )
            self.assertEqual(
                resolve_opaque_media_id("output:videos/clip_01.mp4", upload_dir, output_dir),
                vid_file.resolve(),
            )

            # Raw Windows / POSIX paths, traversal, subdirectories in upload, and non-media sidecars must fail
            for bad_id in (
                "",
                str(up_file),
                r"C:\Windows\System32\drivers\etc\hosts",
                "/etc/passwd",
                "file:///etc/passwd",
                "upload:../secret.png",
                "upload:sub/file.png",
                "upload:..\\secret.png",
                "video:../../secret.png",
                "video:../uploads/mcp_0101_000000_abcdef.png",
                "video:clip_01.meta.json",
                "cache:something.png",
            ):
                with self.assertRaises(ValueError, msg=f"Should reject {bad_id}") as ctx:
                    resolve_opaque_media_id(bad_id, upload_dir, output_dir)
                self.assertIn("受控媒体 ID", str(ctx.exception))


class McpHttpAndJsonRpcTests(unittest.TestCase):
    def setUp(self):
        self._td = TemporaryDirectory()
        self.root = Path(self._td.name)
        self.bridge, self.calls = _make_fake_bridge(self.root)
        self.token = generate_mcp_token()
        self.port = DEFAULT_MCP_PORT

        # Seed sample media files
        (self.bridge.output_dir / "images" / "img_001.png").write_bytes(b"\x89PNG\r\n\x1a\nimgdata")
        (self.bridge.output_dir / "videos" / "vid_001.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
        (self.bridge.output_dir / "videos" / "vid_001.meta.json").write_text('{"secret":1}', encoding="utf-8")
        (self.bridge.output_dir / "videos" / "evil.py").write_text("print(1)", encoding="utf-8")
        (self.bridge.output_dir / "swaps" / "swap_001.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42swap")
        (self.bridge.upload_dir / "seed_ref.png").write_bytes(b"\x89PNG\r\n\x1a\nref")
        (self.bridge.upload_dir / "seed_vid.mp4").write_bytes(b"\x00\x00\x00\x18ftypvid")

        self.app = create_mcp_app(
            self.bridge,
            get_token=lambda: self.token,
            get_port=lambda: self.port,
        )
        self.client = TestClient(self.app, base_url=f"http://127.0.0.1:{self.port}")
        self.auth_headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        try:
            self.client.close()
        finally:
            self._td.cleanup()

    def _rpc(self, method: str, params: dict | None = None, req_id: int | None = 1, headers: dict | None = None):
        body: dict = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            body["id"] = req_id
        if params is not None:
            body["params"] = params
        hdrs = dict(self.auth_headers)
        if headers:
            hdrs.update(headers)
        return self.client.post("/mcp", json=body, headers=hdrs)

    def test_health_is_minimal_and_leaks_nothing(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "service": "tela-mcp"})

    def test_auth_and_host_origin_guards_on_mcp_and_delete(self):
        # Missing token -> 401 with WWW-Authenticate: Bearer
        resp = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.headers.get("www-authenticate"), "Bearer")

        # Wrong token -> 401
        resp = self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"Authorization": "Bearer wrong-token"},
        )
        self.assertEqual(resp.status_code, 401)

        # Malicious Host (DNS rebinding) -> 403 even with valid Bearer token
        resp = self._rpc("ping", headers={"Host": f"evil.com:{self.port}"})
        self.assertEqual(resp.status_code, 403)

        # Malicious Origin -> 403 even with valid Bearer token
        resp = self._rpc("ping", headers={"Origin": "https://evil.com"})
        self.assertEqual(resp.status_code, 403)

        # Valid LAN IP Host without Origin -> 200
        resp = self._rpc("ping", headers={"Host": f"192.168.1.50:{self.port}"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["result"], {})

        # Valid Tailscale IP Host without Origin -> 200
        resp = self._rpc("ping", headers={"Host": f"100.64.1.2:{self.port}"})
        self.assertEqual(resp.status_code, 200)

        # DELETE /mcp requires auth and returns 204
        self.assertEqual(self.client.delete("/mcp").status_code, 401)
        self.assertEqual(self.client.delete("/mcp", headers=self.auth_headers).status_code, 204)

    def test_initialize_notifications_invalid_json_and_unknown_method(self):
        # initialize echoes supported protocol version
        resp = self._rpc("initialize", {"protocolVersion": "2024-11-05"}, req_id=1)
        self.assertEqual(resp.status_code, 200)
        res = resp.json()["result"]
        self.assertEqual(res["protocolVersion"], "2024-11-05")
        self.assertEqual(res["serverInfo"]["version"], "0.3.8")
        self.assertIn("tools", res["capabilities"])

        resp2 = self._rpc("initialize", {"protocolVersion": "2025-03-26"}, req_id=2)
        self.assertEqual(resp2.json()["result"]["protocolVersion"], "2025-03-26")

        # Notification without id -> HTTP 202 empty body
        notif = self._rpc("notifications/initialized", req_id=None)
        self.assertEqual(notif.status_code, 202)
        self.assertEqual(notif.content, b"")

        # Unknown method -> -32601
        unk = self._rpc("nonexistent/method", req_id=3)
        self.assertEqual(unk.status_code, 200)
        self.assertEqual(unk.json()["error"]["code"], -32601)

        # Invalid JSON -> -32700
        bad_json = self.client.post(
            "/mcp",
            content=b"{not valid json",
            headers={**self.auth_headers, "Content-Type": "application/json"},
        )
        self.assertEqual(bad_json.status_code, 200)
        self.assertEqual(bad_json.json()["error"]["code"], -32700)

    def test_tools_list_whitelisted_10_tools_and_zero_dangerous_surfaces(self):
        resp = self._rpc("tools/list")
        self.assertEqual(resp.status_code, 200)
        tools = resp.json()["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(len(tools), 10)
        self.assertEqual(
            names,
            [
                "get_capabilities",
                "upload_media",
                "submit_image",
                "submit_video",
                "submit_swap",
                "extract_last_frame",
                "list_queue",
                "get_task_status",
                "cancel_task",
                "list_history",
            ],
        )
        for tool in tools:
            props = tool["inputSchema"].get("properties", {})
            self.assertNotIn("extra_args", props)
            self.assertNotIn("expert_override", props)
        raw_schema = json.dumps(tools)
        for forbidden in ("extra_args", "api_key", "settings", "updater", "open_folder", "delete_model", "download_model"):
            self.assertNotIn(forbidden, raw_schema)

    def test_tool_calls_end_to_end(self):
        # 1. get_capabilities (verifies sensitive keys stripped)
        resp = self._rpc("tools/call", {"name": "get_capabilities", "arguments": {}})
        result = resp.json()["result"]
        self.assertFalse(result["isError"])
        caps = json.loads(result["content"][0]["text"])
        self.assertEqual(caps["gpu"]["name"], "RTX 5090")
        self.assertNotIn("llm_api_key", caps)
        self.assertNotIn("host_path", caps)

        # 2. upload_media: valid
        payload_bytes = b"\x89PNG\r\n\x1a\nhello-mcp"
        up_resp = self._rpc(
            "tools/call",
            {
                "name": "upload_media",
                "arguments": {
                    "filename": "测试角色.png",
                    "content_base64": base64.b64encode(payload_bytes).decode("ascii"),
                },
            },
        )
        up_res = up_resp.json()["result"]
        self.assertFalse(up_res["isError"])
        up_data = json.loads(up_res["content"][0]["text"])
        self.assertTrue(up_data["ok"])
        self.assertTrue(up_data["media_id"].startswith("upload:mcp_"))
        self.assertTrue(up_data["name"].endswith(".png"))
        self.assertTrue(up_data["name"].isascii())
        self.assertEqual(up_data["size_bytes"], len(payload_bytes))
        self.assertNotIn("path", up_data)
        uploaded_id = up_data["media_id"]
        self.assertEqual((self.bridge.upload_dir / up_data["name"]).read_bytes(), payload_bytes)

        # 2b. upload_media: disallowed extension
        bad_ext = self._rpc(
            "tools/call",
            {
                "name": "upload_media",
                "arguments": {
                    "filename": "evil.exe",
                    "content_base64": base64.b64encode(b"MZ").decode("ascii"),
                },
            },
        ).json()["result"]
        self.assertTrue(bad_ext["isError"])

        # 2c. upload_media: oversized
        with patch.object(mcp_server, "MAX_MCP_UPLOAD_BYTES", 16):
            too_big = self._rpc(
                "tools/call",
                {
                    "name": "upload_media",
                    "arguments": {
                        "filename": "big.png",
                        "content_base64": base64.b64encode(b"A" * 32).decode("ascii"),
                    },
                },
            ).json()["result"]
            self.assertTrue(too_big["isError"])
            self.assertIn("64 MB", too_big["content"][0]["text"])

        # 3. submit_image: valid + raw path / extra_args rejected
        img_ok = self._rpc(
            "tools/call",
            {
                "name": "submit_image",
                "arguments": {
                    "prompt": "cinematic portrait",
                    "aspect": "9:16",
                    "count": 2,
                    "seed_mode": "increment",
                    "ref_media_ids": [uploaded_id, "image:img_001.png"],
                },
            },
        ).json()["result"]
        self.assertFalse(img_ok["isError"])
        self.assertEqual(len(self.calls["submit_image"]), 1)

        img_extra = self._rpc(
            "tools/call",
            {
                "name": "submit_image",
                "arguments": {"prompt": "cinematic portrait", "extra_args": "--bad"},
            },
        ).json()["result"]
        self.assertTrue(img_extra["isError"])

        img_raw_path = self._rpc(
            "tools/call",
            {
                "name": "submit_image",
                "arguments": {
                    "prompt": "cinematic portrait",
                    "ref_media_ids": [r"C:\Windows\win.ini"],
                },
            },
        ).json()["result"]
        self.assertTrue(img_raw_path["isError"])
        self.assertEqual(len(self.calls["submit_image"]), 1)

        # 4. submit_video: rejects extra_args & raw paths; accepts valid args
        vid_bad = self._rpc(
            "tools/call",
            {
                "name": "submit_video",
                "arguments": {
                    "prompt": "ocean waves",
                    "extra_args": "--shell-inject 1",
                },
            },
        ).json()["result"]
        self.assertTrue(vid_bad["isError"])
        self.assertIn("extra_args", vid_bad["content"][0]["text"])
        self.assertEqual(len(self.calls["submit_video"]), 0)

        vid_raw_path = self._rpc(
            "tools/call",
            {
                "name": "submit_video",
                "arguments": {
                    "prompt": "ocean waves",
                    "single_media_id": "/etc/passwd",
                },
            },
        ).json()["result"]
        self.assertTrue(vid_raw_path["isError"])
        self.assertEqual(len(self.calls["submit_video"]), 0)

        vid_ok = self._rpc(
            "tools/call",
            {
                "name": "submit_video",
                "arguments": {
                    "prompt": "ocean waves at sunset",
                    "submode": "fl2va",
                    "seconds": 5,
                    "first_media_id": uploaded_id,
                    "last_media_id": "upload:seed_ref.png",
                },
            },
        ).json()["result"]
        self.assertFalse(vid_ok["isError"])
        self.assertEqual(len(self.calls["submit_video"]), 1)
        self.assertNotIn("extra_args", self.calls["submit_video"][0])

        # 5. submit_swap: valid + extra_args rejected
        swp_bad = self._rpc(
            "tools/call",
            {
                "name": "submit_swap",
                "arguments": {
                    "role_media_id": "upload:seed_ref.png",
                    "video_media_id": "upload:seed_vid.mp4",
                    "extra_args": "--bad",
                },
            },
        ).json()["result"]
        self.assertTrue(swp_bad["isError"])

        swp_ok = self._rpc(
            "tools/call",
            {
                "name": "submit_swap",
                "arguments": {
                    "role_media_id": "upload:seed_ref.png",
                    "video_media_id": "upload:seed_vid.mp4",
                    "swap_engine": "viggle_swap",
                    "duration_mode": "preview_5s",
                    "keyframe_until": 0.85,
                },
            },
        ).json()["result"]
        self.assertFalse(swp_ok["isError"])
        self.assertEqual(len(self.calls["submit_swap"]), 1)

        # 6. extract_last_frame: valid video & swap, rejects image/upload/traversal
        elf_ok = self._rpc(
            "tools/call",
            {"name": "extract_last_frame", "arguments": {"output_id": "video:vid_001.mp4"}},
        ).json()["result"]
        self.assertFalse(elf_ok["isError"])
        elf_data = json.loads(elf_ok["content"][0]["text"])
        self.assertTrue(elf_data["media_id"].startswith("upload:"))
        self.assertEqual(elf_data["width"], 1312)

        elf_swap = self._rpc(
            "tools/call",
            {"name": "extract_last_frame", "arguments": {"output_id": "swap:swap_001.mp4"}},
        ).json()["result"]
        self.assertFalse(elf_swap["isError"])
        self.assertEqual(self.calls["extract_last_frame"], [("video", "vid_001.mp4"), ("swap", "swap_001.mp4")])

        elf_bad_kind = self._rpc(
            "tools/call",
            {"name": "extract_last_frame", "arguments": {"output_id": "image:img_001.png"}},
        ).json()["result"]
        self.assertTrue(elf_bad_kind["isError"])

        elf_traversal = self._rpc(
            "tools/call",
            {"name": "extract_last_frame", "arguments": {"output_id": "video:../uploads/seed_vid.mp4"}},
        ).json()["result"]
        self.assertTrue(elf_traversal["isError"])

        # Unknown tool name rejected with JSON-RPC -32602
        unk_tool = self._rpc(
            "tools/call",
            {"name": "delete_all_models", "arguments": {}},
        ).json()
        self.assertEqual(unk_tool["error"]["code"], -32602)

        # 7. list_queue
        q_res = self._rpc("tools/call", {"name": "list_queue", "arguments": {}}).json()["result"]
        self.assertFalse(q_res["isError"])
        q_data = json.loads(q_res["content"][0]["text"])
        self.assertEqual(q_data["active"]["task_id"], "vid_task_001")

        # 8. get_task_status: auto-populates artifact_path & strips output_path; missing task -> isError
        st_res = self._rpc(
            "tools/call",
            {"name": "get_task_status", "arguments": {"task_id": "vid_done_001"}},
        ).json()["result"]
        self.assertFalse(st_res["isError"])
        st_data = json.loads(st_res["content"][0]["text"])
        self.assertEqual(st_data["output_id"], "video:vid_001.mp4")
        self.assertEqual(st_data["artifact_path"], "/artifacts/video/vid_001.mp4")
        self.assertNotIn("output_path", st_data)

        st_missing = self._rpc(
            "tools/call",
            {"name": "get_task_status", "arguments": {"task_id": "no_such_task"}},
        ).json()["result"]
        self.assertTrue(st_missing["isError"])

        # 9. cancel_task
        cn_res = self._rpc(
            "tools/call",
            {"name": "cancel_task", "arguments": {"task_id": "vid_task_001"}},
        ).json()["result"]
        self.assertFalse(cn_res["isError"])
        self.assertEqual(self.calls["cancel_task"], ["vid_task_001"])

        # 10. list_history (limit clamped at 100, sensitive cmd stripped)
        hist_res = self._rpc(
            "tools/call",
            {"name": "list_history", "arguments": {"kind": "video", "status": "done", "limit": 250}},
        ).json()["result"]
        self.assertFalse(hist_res["isError"])
        self.assertEqual(self.calls["list_history"], [("video", "done", 100)])
        hist_data = json.loads(hist_res["content"][0]["text"])
        self.assertEqual(hist_data["count"], 1)
        self.assertNotIn("cmd", hist_data["items"][0])

    def test_artifacts_endpoint_security_and_downloads(self):
        # Missing token -> 401
        resp = self.client.get("/artifacts/image/img_001.png")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.headers.get("www-authenticate"), "Bearer")

        # Malicious Host / Origin -> 403
        resp = self.client.get(
            "/artifacts/image/img_001.png",
            headers={**self.auth_headers, "Host": f"evil.com:{self.port}"},
        )
        self.assertEqual(resp.status_code, 403)

        resp = self.client.get(
            "/artifacts/image/img_001.png",
            headers={**self.auth_headers, "Origin": "https://evil.com"},
        )
        self.assertEqual(resp.status_code, 403)

        # Traversal & non-media extensions rejected (400 or 404)
        for bad_url in (
            "/artifacts/video/%2e%2e/images/img_001.png",
            "/artifacts/video/..%2F..%2Fsecret.png",
            "/artifacts/video/vid_001.meta.json",
            "/artifacts/video/evil.py",
            "/artifacts/uploads/seed_ref.png",
        ):
            r = self.client.get(bad_url, headers=self.auth_headers)
            self.assertIn(r.status_code, (400, 404), f"Should block {bad_url}, got {r.status_code}")

        # Missing valid-ext file -> 404
        r_404 = self.client.get("/artifacts/video/missing.mp4", headers=self.auth_headers)
        self.assertEqual(r_404.status_code, 404)

        # Valid .png and .mp4 -> 200 with exact bytes
        r_png = self.client.get("/artifacts/image/img_001.png", headers=self.auth_headers)
        self.assertEqual(r_png.status_code, 200)
        self.assertEqual(r_png.content, b"\x89PNG\r\n\x1a\nimgdata")

        r_mp4 = self.client.get("/artifacts/video/vid_001.mp4", headers=self.auth_headers)
        self.assertEqual(r_mp4.status_code, 200)
        self.assertEqual(r_mp4.content, b"\x00\x00\x00\x18ftypmp42")

    def test_v051_mcp_tools_inpaint_refmods_and_security(self):
        # Still inpaint with managed canvas/mask + bare refmods + gpu_limit
        img_inp = self._rpc(
            "tools/call",
            {
                "name": "submit_image",
                "arguments": {
                    "prompt": "sharp eyes",
                    "submode": "inpaint",
                    "canvas_media_id": "image:img_001.png",
                    "mask_media_id": "image:img_001.png",
                    "mask_invert": True,
                    "mask_grow": 4,
                    "mask_feather": 6,
                    "denoise": 0.72,
                    "diff_diffusion": "on",
                    "facefix": True,
                    "refmods": ["hero_alice:0.9"],
                    "gpu_limit": 80,
                },
            },
        ).json()["result"]
        self.assertFalse(img_inp["isError"], img_inp)
        self.assertEqual(self.calls["submit_image"][-1]["submode"], "inpaint")
        self.assertEqual(self.calls["submit_image"][-1]["refmods"], ["hero_alice:0.9"])
        self.assertEqual(self.calls["submit_image"][-1]["gpu_limit"], 80)

        # Reject path traversal / backslash inside refmods
        bad_rm = self._rpc(
            "tools/call",
            {
                "name": "submit_video",
                "arguments": {
                    "prompt": "dance",
                    "refmods": [r"..\secret\hero.safetensors"],
                },
            },
        ).json()["result"]
        self.assertTrue(bad_rm["isError"])

        # Multi-video + window_blend + video inpaint
        vid_mr = self._rpc(
            "tools/call",
            {
                "name": "submit_video",
                "arguments": {
                    "prompt": "scene with <Video 1> and <Video 2>",
                    "submode": "multiref",
                    "ref_media_ids": ["video:vid_001.mp4", "video:vid_001.mp4"],
                    "window_blend": "warmup:4:5",
                    "gpu_limit": 75,
                },
            },
        ).json()["result"]
        self.assertFalse(vid_mr["isError"], vid_mr)
        self.assertEqual(self.calls["submit_video"][-1]["window_blend"], "warmup:4:5")

        # Swap with Viggle Remake + visual refmod and omitted role_media_id
        swap_rm = self._rpc(
            "tools/call",
            {
                "name": "submit_swap",
                "arguments": {
                    "swap_engine": "viggle_swap",
                    "video_media_id": "video:vid_001.mp4",
                    "refmods": ["hero_alice:1.0"],
                },
            },
        ).json()["result"]
        self.assertFalse(swap_rm["isError"], swap_rm)
        self.assertEqual(self.calls["submit_swap"][-1]["role_media_id"], "")


class McpServerManagerLifecycleTests(unittest.TestCase):
    @staticmethod
    def _pick_free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def test_start_live_token_rotation_port_conflict_and_stop(self):
        with TemporaryDirectory() as td:
            bridge, _ = _make_fake_bridge(Path(td))
            mgr = McpServerManager()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            port = self._pick_free_port()
            tok1 = generate_mcp_token()
            tok2 = generate_mcp_token()

            # Invalid port or empty token rejected before bind
            self.assertFalse(mgr.start(bridge, 80, tok1)["ok"])
            self.assertFalse(mgr.start(bridge, port, "")["ok"])

            try:
                started = mgr.start(bridge, port, tok1)
                self.assertTrue(started["ok"], f"Failed to start MCP server: {started}")
                self.assertTrue(started["running"])
                self.assertEqual(started["port"], port)
                self.assertEqual(started["tool_count"], 10)
                self.assertEqual(started["local_url"], f"http://127.0.0.1:{port}/mcp")
                cfg = json.loads(started["client_config_json"])
                self.assertIn("tela-studio", cfg["mcpServers"])

                # Verify live HTTP /health
                with opener.open(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(json.loads(resp.read().decode("utf-8")), {"ok": True, "service": "tela-mcp"})

                # Verify live POST /mcp with tok1
                req_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
                req1 = urllib.request.Request(
                    f"http://127.0.0.1:{port}/mcp",
                    data=req_body,
                    headers={"Authorization": f"Bearer {tok1}", "Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req1, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(json.loads(resp.read().decode("utf-8"))["result"], {})

                # Live token rotation without restart
                mgr.update_token(tok2)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(req1, timeout=3)
                self.assertEqual(ctx.exception.code, 401)

                req2 = urllib.request.Request(
                    f"http://127.0.0.1:{port}/mcp",
                    data=req_body,
                    headers={"Authorization": f"Bearer {tok2}", "Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req2, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)

                # Second manager on same port must detect port conflict
                mgr2 = McpServerManager()
                conflict = mgr2.start(bridge, port, tok2)
                self.assertFalse(conflict["ok"])
                self.assertFalse(conflict["running"])
                self.assertTrue(bool(conflict["last_error"]))
            finally:
                stopped = mgr.stop()
                self.assertTrue(stopped["ok"])
                self.assertFalse(stopped["running"])


if __name__ == "__main__":
    unittest.main()
