# -*- coding: utf-8 -*-
"""Security-hardened LAN MCP Server for Tela Studio.

Exposes ONLY controlled compute orchestration tools over LAN via Streamable HTTP
(JSON-RPC 2.0 on ``POST /mcp``) and authenticated read-only artifact downloads
(``GET /artifacts/{kind}/{rel_path}``).

Security invariants:
- Zero new third-party dependencies (FastAPI, Uvicorn, Python stdlib only).
- Mandatory Bearer token authentication (constant-time ``hmac.compare_digest``).
- Anti-DNS-rebinding ``Host`` allowlist (loopback, RFC1918, link-local, Tailscale CGNAT).
- Strict ``Origin`` blocking to prevent cross-site browser-to-LAN attacks.
- Opaque media IDs only (``upload:``, ``image:``, ``video:``, ``swap:``); raw host
  paths and path traversal are unconditionally rejected.
- Strictly whitelisted 10 compute tools; never exposes WebUI settings, LLM API keys,
  updater, model downloads/deletions, open-folder, or raw ``extra_args``.
"""

from __future__ import annotations

import base64
import binascii
import ctypes
from dataclasses import dataclass
import datetime
import hmac
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import threading
import time
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
import uvicorn

# ==============================================================================
# Constants
# ==============================================================================

DEFAULT_MCP_PORT = 17890
MAX_MCP_UPLOAD_BYTES = 64 * 1024 * 1024  # 64 MiB
MAX_MCP_JSON_BODY_BYTES = 96 * 1024 * 1024  # comfortably fits 64 MiB base64 JSON

ALLOWED_MEDIA_EXTS: set[str] = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".mp4",
    ".mov",
    ".mkv",
    ".wav",
    ".mp3",
    ".flac",
    ".m4a",
    ".ogg",
}
ARTIFACT_EXTS: set[str] = {".png", ".jpg", ".jpeg", ".webp", ".mp4"}

KIND_FOLDER_MAP: dict[str, str] = {
    "image": "images",
    "video": "videos",
    "swap": "swaps",
}
_FOLDER_TO_KIND: dict[str, str] = {v: k for k, v in KIND_FOLDER_MAP.items()}

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-03-26", "2024-11-05")

_TAILSCALE_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_RFC1918_NETS = (
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
)
_APIPA_NET = ipaddress.ip_network("169.254.0.0/16")

_FIREWALL_RULE_NAME = "Tela Studio MCP (LAN)"
_DATA_URI_PREFIX_RE = re.compile(r"^data:[a-zA-Z0-9.+/-]+;base64,", re.I)
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:")
_INVALID_OUT_NAME_CHARS = set('/\\:*?"<>|\x00')
_FORBIDDEN_OUTPUT_KEYS = frozenset({
    "abs_path",
    "host_path",
    "local_path",
    "output_path",
    "file_path",
    "cmd",
    "command",
    "full_cmd",
    "api_key",
    "llm_api_key",
    "mcp_token",
    "token",
})

_SEED_MODES = ("random", "increment", "same")
_IMAGE_SUBMODES = ("standard", "inpaint")
_VIDEO_SUBMODES = ("single", "multiref", "fl2va", "inpaint")
_DIFF_DIFFUSION_MODES = ("auto", "on", "off")
_SWAP_ENGINES = ("ref2va", "viggle_swap", "viggle_edit")
_SWAP_DURATION_MODES = ("preview_5s", "full")
_HISTORY_KINDS = ("", "image", "video", "swap")

# ==============================================================================
# 1. Token & Network Security Utilities
# ==============================================================================


def generate_mcp_token() -> str:
    """Generate a cryptographically secure URL-safe Bearer token."""
    return secrets.token_urlsafe(32)


def verify_bearer_token(auth_header: str, expected_token: str) -> bool:
    """Verify an HTTP ``Authorization: Bearer <token>`` header in constant time."""
    if not isinstance(auth_header, str) or not isinstance(expected_token, str):
        return False
    expected = expected_token.strip()
    if not expected:
        return False
    raw = auth_header.strip()
    if not raw:
        return False
    parts = raw.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    presented = parts[1].strip()
    if not presented:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def is_allowed_lan_host(hostname: str) -> bool:
    """Return True iff ``hostname`` is loopback, RFC1918 private, link-local, or Tailscale CGNAT."""
    if not isinstance(hostname, str):
        return False
    host = hostname.strip().lower()
    if not host:
        return False
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1].strip()
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if ip.is_unspecified or ip.is_multicast:
        return False
    if ip.is_loopback or ip.is_private or ip.is_link_local:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_CGNAT_NET:
        return True
    return False


def _parse_host_header(host_header: str) -> tuple[str | None, int | None, str]:
    """Parse an HTTP Host header into ``(hostname, explicit_port, error_reason)``."""
    if not isinstance(host_header, str):
        return None, None, "Missing Host header"
    raw = host_header.strip()
    if not raw:
        return None, None, "Missing Host header"
    if any(ch in raw for ch in (" ", "\t", "\r", "\n", "/", "\\", "@", "?", "#")):
        return None, None, "Malformed Host header"

    hostname: str
    port: int | None = None

    if raw.startswith("["):
        end_idx = raw.find("]")
        if end_idx == -1:
            return None, None, "Malformed IPv6 Host header"
        hostname = raw[1:end_idx]
        rest = raw[end_idx + 1 :]
        if rest:
            if not rest.startswith(":") or len(rest) < 2 or not rest[1:].isdigit():
                return None, None, "Invalid port in Host header"
            port = int(rest[1:])
    else:
        colon_count = raw.count(":")
        if colon_count == 1:
            hostname, port_str = raw.split(":", 1)
            if not port_str or not port_str.isdigit():
                return None, None, "Invalid port in Host header"
            port = int(port_str)
        elif colon_count > 1:
            # Bare IPv6 address without port (e.g. ::1)
            hostname = raw
        else:
            hostname = raw

    if port is not None and not (1 <= port <= 65535):
        return None, None, "Port out of range in Host header"
    if not hostname:
        return None, None, "Empty hostname in Host header"
    return hostname, port, ""


def validate_host_and_origin(
    host_header: str,
    origin_header: str,
    expected_port: int,
) -> tuple[bool, str]:
    """Validate Host (anti-DNS-rebinding) and Origin (anti-cross-site browser-to-LAN)."""
    if isinstance(expected_port, bool) or not isinstance(expected_port, int) or not (1 <= expected_port <= 65535):
        return False, "Invalid expected MCP port"

    hostname, explicit_port, err = _parse_host_header(host_header)
    if err or hostname is None:
        return False, err or "Invalid Host header"

    if not is_allowed_lan_host(hostname):
        return False, f"Forbidden non-LAN Host header: {hostname}"

    if explicit_port is not None and explicit_port != expected_port:
        return False, f"Host port mismatch: expected {expected_port}, got {explicit_port}"

    origin = (origin_header or "").strip() if isinstance(origin_header, str) else ""
    if origin:
        allowed_loopback_origins = {
            f"http://127.0.0.1:{expected_port}",
            f"http://localhost:{expected_port}",
            f"http://[::1]:{expected_port}",
        }
        if origin.lower() not in allowed_loopback_origins:
            return False, "Cross-origin browser requests are forbidden on LAN MCP"

    return True, ""


def _is_rfc1918_ipv4(ip: ipaddress.IPv4Address) -> bool:
    return any(ip in net for net in _RFC1918_NETS)


def enumerate_lan_ipv4() -> list[str]:
    """Enumerate local non-loopback, non-APIPA LAN/Tailscale IPv4 addresses.

    RFC1918 private LAN addresses are sorted first, followed by Tailscale CGNAT
    (``100.64.0.0/10``).
    """
    candidates: set[str] = set()

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            sockaddr = info[4]
            if sockaddr and isinstance(sockaddr[0], str):
                candidates.add(sockaddr[0])
    except OSError:
        pass

    for probe_ip in ("223.5.5.5", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.2)
                sock.connect((probe_ip, 53))
                local_ip = sock.getsockname()[0]
                if isinstance(local_ip, str) and local_ip:
                    candidates.add(local_ip)
        except OSError:
            continue

    valid: list[tuple[int, int, str]] = []
    for raw_ip in candidates:
        try:
            ip = ipaddress.IPv4Address(raw_ip)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or ip in _APIPA_NET or ip.is_unspecified or ip.is_multicast:
            continue
        if _is_rfc1918_ipv4(ip):
            valid.append((0, int(ip), str(ip)))
        elif ip in _TAILSCALE_CGNAT_NET:
            valid.append((1, int(ip), str(ip)))

    valid.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in valid]


def _is_windows_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def configure_lan_firewall_rule(port: int, enable: bool = True) -> dict[str, Any]:
    """Opt-in helper to add or remove the Windows Firewall LAN inbound rule.

    Never called automatically on startup. Restricts inbound TCP to ``LocalSubnet``.
    """
    if isinstance(port, bool):
        return {"ok": False, "message": "端口号必须在 1024-65535 之间"}
    try:
        port_num = int(port)
    except (TypeError, ValueError):
        return {"ok": False, "message": "端口号必须在 1024-65535 之间"}
    if not (1024 <= port_num <= 65535):
        return {"ok": False, "message": "端口号必须在 1024-65535 之间"}

    if os.name != "nt":
        return {"ok": False, "message": "仅 Windows 支持自动配置防火墙规则"}

    remove_stmt = (
        f"Remove-NetFirewallRule -DisplayName '{_FIREWALL_RULE_NAME}' "
        "-ErrorAction SilentlyContinue"
    )
    if enable:
        ps_script = (
            f"{remove_stmt}; "
            f"New-NetFirewallRule -DisplayName '{_FIREWALL_RULE_NAME}' "
            f"-Direction Inbound -Protocol TCP -LocalPort {port_num} "
            "-RemoteAddress LocalSubnet -Action Allow | Out-Null"
        )
    else:
        ps_script = remove_stmt

    try:
        if _is_windows_admin():
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    ps_script,
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        else:
            encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
            elevated_cmd = (
                "$p = Start-Process -FilePath powershell.exe "
                f"-ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand','{encoded}' "
                "-Verb RunAs -PassThru -Wait; "
                "exit $p.ExitCode"
            )
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    elevated_cmd,
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "配置防火墙规则超时（请确认 UAC 授权提示）"}
    except OSError as exc:
        return {"ok": False, "message": f"无法启动 PowerShell 配置防火墙：{exc}"}

    if proc.returncode != 0:
        err_text = (proc.stderr or proc.stdout or "").strip()
        detail = f"：{err_text}" if err_text else ""
        return {"ok": False, "message": f"防火墙规则配置失败（退出码 {proc.returncode}）{detail}"}

    if enable:
        return {
            "ok": True,
            "message": f"已添加局域网防火墙放行规则「{_FIREWALL_RULE_NAME}」（TCP {port_num}，仅限 LocalSubnet）",
        }
    return {
        "ok": True,
        "message": f"已移除局域网防火墙规则「{_FIREWALL_RULE_NAME}」",
    }


# ==============================================================================
# 2. Dependency-Injection Bridge & Opaque Media Resolver
# ==============================================================================


@dataclass
class McpBridge:
    """Dependency-injection bridge supplied by ``studio/app.py``."""

    studio_version: str
    output_dir: Path
    upload_dir: Path
    get_capabilities: Callable[[], dict[str, Any]]
    submit_image: Callable[[dict[str, Any]], dict[str, Any]]
    submit_video: Callable[[dict[str, Any]], dict[str, Any]]
    submit_swap: Callable[[dict[str, Any]], dict[str, Any]]
    extract_last_frame: Callable[[str, str], dict[str, Any]]
    list_queue: Callable[[], dict[str, Any]]
    get_task_status: Callable[[str], dict[str, Any] | None]
    cancel_task: Callable[[str], dict[str, Any]]
    list_history: Callable[[str, str, int], list[dict[str, Any]]]


_OPAQUE_ID_ERR = "仅允许使用通过 upload_media 或任务产物返回的受控媒体 ID"


def _parse_opaque_media_id(media_id: str) -> tuple[str, str]:
    """Parse and syntactically validate an opaque media ID into ``(kind, rel)``."""
    if not isinstance(media_id, str):
        raise ValueError(_OPAQUE_ID_ERR)
    raw = media_id.strip()
    if not raw or "\x00" in raw or "\\" in raw:
        raise ValueError(_OPAQUE_ID_ERR)

    prefix, sep, rest = raw.partition(":")
    if not sep or not rest:
        raise ValueError(_OPAQUE_ID_ERR)

    prefix = prefix.lower()
    if prefix == "output":
        folder, slash, sub_rel = rest.partition("/")
        kind = _FOLDER_TO_KIND.get(folder.lower())
        if not slash or not kind or not sub_rel:
            raise ValueError(_OPAQUE_ID_ERR)
        prefix, rest = kind, sub_rel

    if prefix not in ("upload", "image", "video", "swap"):
        raise ValueError(_OPAQUE_ID_ERR)

    if rest.startswith("/") or rest.endswith("/") or "//" in rest:
        raise ValueError(_OPAQUE_ID_ERR)

    parts = Path(rest).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(_OPAQUE_ID_ERR)

    if prefix == "upload":
        if "/" in rest or len(parts) != 1 or Path(rest).name != rest:
            raise ValueError(_OPAQUE_ID_ERR)

    return prefix, rest


def resolve_opaque_media_id(media_id: str, upload_dir: Path, output_dir: Path) -> Path:
    """Resolve an opaque media ID (``upload:``, ``image:``, ``video:``, ``swap:``) safely.

    Rejects raw host paths, path traversal, symlink escapes, and disallowed extensions.
    """
    kind, rel = _parse_opaque_media_id(media_id)

    if kind == "upload":
        base_dir = Path(upload_dir).resolve()
        target = (base_dir / rel).resolve()
        if not target.is_relative_to(base_dir) or target.parent != base_dir:
            raise ValueError(_OPAQUE_ID_ERR)
        if target.suffix.lower() not in ALLOWED_MEDIA_EXTS:
            raise ValueError(_OPAQUE_ID_ERR)
    else:
        folder = KIND_FOLDER_MAP[kind]
        base_dir = (Path(output_dir) / folder).resolve()
        target = (base_dir / Path(rel)).resolve()
        if not target.is_relative_to(base_dir):
            raise ValueError(_OPAQUE_ID_ERR)
        if target.suffix.lower() not in ARTIFACT_EXTS:
            raise ValueError(_OPAQUE_ID_ERR)

    if not target.is_file():
        raise ValueError(f"找不到受控媒体文件：{media_id}")
    return target


# ==============================================================================
# 3. MCP Tool Registry (10 Strictly Whitelisted Compute Tools)
# ==============================================================================

MCP_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_capabilities",
        "description": "查询当前 Tela Studio 算力节点的脱敏硬件能力、可用模型列表与渲染队列计数。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "upload_media",
        "description": "以 Base64 上传参考图、视频或音频（上限 64 MB），返回受控不透明媒体 ID（upload:<name>）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "原始文件名（必须包含允许的媒体扩展名，如 .png/.jpg/.mp4/.wav）。",
                },
                "content_base64": {
                    "type": "string",
                    "description": "文件二进制内容的 Base64 编码字符串（解码后不得超过 64 MB）。",
                },
            },
            "required": ["filename", "content_base64"],
            "additionalProperties": False,
        },
    },
    {
        "name": "submit_image",
        "description": "提交单图/多参考图生成任务到渲染队列（仅支持受控媒体 ID 与白名单生成参数）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "正向画面提示词。"},
                "aspect": {"type": "string", "description": "画幅比例，如 9:16、16:9、3:4、1:1。"},
                "megapixels": {"type": "string", "description": "分辨率档位，如 4mp、8mp、16mp。"},
                "checkpoint": {"type": "string", "description": "底座模型名或 auto。"},
                "lora": {"type": "string", "description": "LoRA 文件名或 none/auto。"},
                "lora_strength": {"type": "number", "description": "LoRA 权重强度（-4.0 ~ 4.0）。"},
                "steps": {"type": "integer", "description": "采样步数（0 表示自动）。"},
                "cfg": {"type": "number", "description": "CFG 引导系数（0.0 ~ 20.0）。"},
                "seed": {"type": "integer", "description": "随机种子（-1 表示随机）。"},
                "count": {"type": "integer", "minimum": 1, "maximum": 10, "description": "批量抽卡数量（1~10）。"},
                "seed_mode": {"type": "string", "enum": list(_SEED_MODES), "description": "批量种子策略。"},
                "out_name": {"type": "string", "description": "可选输出文件前缀名（纯安全字符）。"},
                "ref_media_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "参考图受控媒体 ID 列表（upload:... / image:...）。",
                },
                "submode": {
                    "type": "string",
                    "enum": list(_IMAGE_SUBMODES),
                    "description": "静帧模式：standard（文/图生图）或 inpaint（局部重绘/FaceFix）。",
                },
                "canvas_media_id": {"type": "string", "description": "局部重绘底图受控媒体 ID。"},
                "mask_media_id": {"type": "string", "description": "黑白遮罩受控媒体 ID（白=重绘，黑=锁死）。"},
                "mask_invert": {"type": "boolean", "description": "是否反转遮罩黑白区域。"},
                "mask_grow": {"type": "integer", "minimum": 0, "maximum": 128, "description": "遮罩向外膨胀像素。"},
                "mask_feather": {"type": "integer", "minimum": 0, "maximum": 128, "description": "遮罩边缘羽化像素。"},
                "denoise": {"type": "number", "description": "局部重绘去噪强度（0.05 ~ 1.0）。"},
                "diff_diffusion": {
                    "type": "string",
                    "enum": list(_DIFF_DIFFUSION_MODES),
                    "description": "差分重绘强度引导：auto / on / off。",
                },
                "facefix": {"type": "boolean", "description": "是否裁切遮罩边界高清重绘后贴回底图。"},
                "refmods": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "已编译 RefMod 模块名列表（name[:strength[:copies]]，禁止磁盘路径）。",
                },
                "gpu_limit": {"type": "integer", "minimum": 0, "maximum": 100, "description": "GPU 算力温控上限（0=不限，或 10~100）。"},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "submit_video",
        "description": "提交文生/图生/多视频合拍/首尾帧/局部重绘视频生成任务到渲染队列（仅支持受控媒体 ID 与白名单参数）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "视频画面与运镜提示词。"},
                "submode": {
                    "type": "string",
                    "enum": list(_VIDEO_SUBMODES),
                    "description": "视频模式：single / multiref / fl2va / inpaint。",
                },
                "aspect": {"type": "string", "description": "画幅比例，如 16:9、9:16、1:1。"},
                "megapixels": {"type": "string", "description": "分辨率档位，如 0.5、0.7、0.98、1.5。"},
                "seconds": {"type": "number", "description": "目标视频时长（秒，1~60）。"},
                "checkpoint": {"type": "string", "description": "底座模型名或 auto。"},
                "lora": {"type": "string", "description": "LoRA 文件名或 auto/none。"},
                "lora_strength": {"type": "number", "description": "LoRA 权重强度（-4.0 ~ 4.0）。"},
                "steps": {"type": "integer", "description": "采样步数（0 表示自动）。"},
                "cfg": {"type": "number", "description": "CFG 引导系数（0.0 ~ 20.0）。"},
                "seed": {"type": "integer", "description": "随机种子（-1 表示随机）。"},
                "count": {"type": "integer", "minimum": 1, "maximum": 10, "description": "批量抽卡数量（1~10）。"},
                "seed_mode": {"type": "string", "enum": list(_SEED_MODES), "description": "批量种子策略。"},
                "out_name": {"type": "string", "description": "可选输出文件前缀名。"},
                "single_media_id": {"type": "string", "description": "单图参考受控媒体 ID。"},
                "first_media_id": {"type": "string", "description": "FL2VA 首帧受控媒体 ID。"},
                "last_media_id": {"type": "string", "description": "FL2VA 尾帧受控媒体 ID。"},
                "ref_media_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "多参模式受控媒体 ID 列表（最多 16 视频 + 9 图 + 1 音）。",
                },
                "canvas_media_id": {"type": "string", "description": "视频局部重绘底板受控媒体 ID。"},
                "mask_media_id": {"type": "string", "description": "黑白遮罩图/视频受控媒体 ID。"},
                "mask_invert": {"type": "boolean", "description": "是否反转遮罩。"},
                "mask_grow": {"type": "integer", "minimum": 0, "maximum": 128, "description": "遮罩膨胀像素。"},
                "mask_feather": {"type": "integer", "minimum": 0, "maximum": 128, "description": "遮罩羽化像素。"},
                "denoise": {"type": "number", "description": "重绘去噪强度（0.05 ~ 1.0）。"},
                "diff_diffusion": {
                    "type": "string",
                    "enum": list(_DIFF_DIFFUSION_MODES),
                    "description": "差分重绘强度引导：auto / on / off。",
                },
                "facefix": {"type": "boolean", "description": "是否裁切高清重绘后贴回原视频（自动保留原音轨）。"},
                "refmods": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "已编译 RefMod 模块名列表（name[:strength[:copies]]，禁止磁盘路径）。",
                },
                "window_blend": {"type": "string", "description": "长视频滑窗接缝策略：auto / pin[:carry] / warmup[:steps[:carry]] / average。"},
                "gpu_limit": {"type": "integer", "minimum": 0, "maximum": 100, "description": "GPU 算力温控上限（0=不限，或 10~100）。"},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "submit_swap",
        "description": "提交视频换人 / 视频编辑任务（需提供受控角色图 ID 或 RefMod 与驱动视频 ID）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role_media_id": {"type": "string", "description": "目标角色图受控媒体 ID（挂载视觉 RefMod 时可留空）。"},
                "video_media_id": {"type": "string", "description": "驱动参考视频受控媒体 ID。"},
                "swap_engine": {
                    "type": "string",
                    "enum": list(_SWAP_ENGINES),
                    "description": "换人引擎：ref2va / viggle_swap / viggle_edit。",
                },
                "extra_media_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "额外补充参考图受控媒体 ID 列表（最多 6 张）。",
                },
                "refmods": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "已编译 RefMod 模块名列表（Viggle Remake 支持零散图直出）。",
                },
                "target_desc": {"type": "string", "description": "原视频待替换主体描述。"},
                "role_desc": {"type": "string", "description": "新角色外貌/服装特征描述。"},
                "custom_prompt": {"type": "string", "description": "自定义补充提示词。"},
                "aspect": {"type": "string", "description": "输出画幅比例或 auto。"},
                "megapixels": {"type": "string", "description": "输出分辨率档位。"},
                "duration_mode": {
                    "type": "string",
                    "enum": list(_SWAP_DURATION_MODES),
                    "description": "时长模式：preview_5s 或 full。",
                },
                "start_sec": {"type": "number", "description": "参考视频起始截取秒数。"},
                "seed": {"type": "integer", "description": "随机种子。"},
                "count": {"type": "integer", "minimum": 1, "maximum": 10, "description": "批量数量（1~10）。"},
                "seed_mode": {"type": "string", "enum": list(_SEED_MODES), "description": "批量种子策略。"},
                "out_name": {"type": "string", "description": "可选输出文件前缀名。"},
                "pins": {"type": "string", "description": "关键帧锚点配置。"},
                "keyframe_until": {"type": "number", "description": "关键帧约束持续比例（0.0 ~ 1.0）。"},
                "window_blend": {"type": "string", "description": "滑窗接缝策略：auto / pin[:carry] / warmup[:steps[:carry]] / average。"},
                "gpu_limit": {"type": "integer", "minimum": 0, "maximum": 100, "description": "GPU 算力温控上限（0=不限，或 10~100）。"},
            },
            "required": ["video_media_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "extract_last_frame",
        "description": "从已完成的视频或换人产物（video:<rel> / swap:<rel>）提取末帧图像，返回可用于续镜的 upload:... 媒体 ID。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_id": {
                    "type": "string",
                    "description": "产物 ID，格式必须为 video:<rel> 或 swap:<rel>。",
                },
            },
            "required": ["output_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_queue",
        "description": "查看当前正在渲染与排队中的任务快照（脱敏视图）。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_task_status",
        "description": "按 task_id 查询任务状态、进度、output_id 与受鉴权保护的 artifact_path。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "任务 ID。"},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cancel_task",
        "description": "取消排队中或正在运行的渲染任务。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "待取消的任务 ID。"},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_history",
        "description": "查询脱敏的历史生成任务记录（支持按类型、状态与条数过滤）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": list(_HISTORY_KINDS),
                    "description": "按任务类型过滤：image / video / swap，留空表示全部。",
                },
                "status": {"type": "string", "description": "按状态过滤，如 done / error / cancelled。"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                    "description": "返回最大条数（默认 20，最大 100）。",
                },
            },
            "additionalProperties": False,
        },
    },
]

_TOOL_NAMES = frozenset(schema["name"] for schema in MCP_TOOL_SCHEMAS)

_SUBMIT_IMAGE_ALLOWED_KEYS = frozenset(
    MCP_TOOL_SCHEMAS[2]["inputSchema"]["properties"].keys()
)
_SUBMIT_VIDEO_ALLOWED_KEYS = frozenset(
    MCP_TOOL_SCHEMAS[3]["inputSchema"]["properties"].keys()
)
_SUBMIT_SWAP_ALLOWED_KEYS = frozenset(
    MCP_TOOL_SCHEMAS[4]["inputSchema"]["properties"].keys()
)

# ==============================================================================
# Validation & Sanitization Helpers
# ==============================================================================


def _sanitize_bridge_output(value: Any) -> Any:
    """Strip sensitive host-path or credential keys from bridge responses."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in _FORBIDDEN_OUTPUT_KEYS:
                continue
            cleaned[k] = _sanitize_bridge_output(v)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_bridge_output(item) for item in value]
    return value


def _reject_unexpected_keys(args: dict[str, Any], allowed: frozenset[str], tool_name: str) -> None:
    if "extra_args" in args:
        raise ValueError(f"{tool_name} 禁止传递 extra_args 参数")
    unknown = sorted(set(args.keys()) - allowed)
    if unknown:
        raise ValueError(f"{tool_name} 包含不支持的参数：{', '.join(unknown)}")


def _require_str(args: dict[str, Any], key: str, *, max_len: int = 20000) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"缺少必填字符串参数：{key}")
    if "\x00" in val:
        raise ValueError(f"参数 {key} 包含非法空字符")
    cleaned = val.strip()
    if len(cleaned) > max_len:
        raise ValueError(f"参数 {key} 超出最大长度限制（{max_len}）")
    return cleaned


def _optional_str(args: dict[str, Any], key: str, *, max_len: int = 4000) -> str | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(f"参数 {key} 必须为字符串")
    if "\x00" in val:
        raise ValueError(f"参数 {key} 包含非法空字符")
    cleaned = val.strip()
    if len(cleaned) > max_len:
        raise ValueError(f"参数 {key} 超出最大长度限制（{max_len}）")
    return cleaned


def _optional_enum(args: dict[str, Any], key: str, allowed: tuple[str, ...]) -> str | None:
    val = _optional_str(args, key, max_len=64)
    if val is None:
        return None
    low = val.lower()
    if low not in allowed:
        raise ValueError(f"参数 {key} 仅允许：{', '.join(allowed)}")
    return low


def _optional_int(args: dict[str, Any], key: str, min_v: int, max_v: int) -> int | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"参数 {key} 必须为整数")
    if not (min_v <= val <= max_v):
        raise ValueError(f"参数 {key} 必须在 {min_v} 到 {max_v} 之间")
    return val


def _optional_float(args: dict[str, Any], key: str, min_v: float, max_v: float) -> float | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"参数 {key} 必须为数值")
    fval = float(val)
    if not math.isfinite(fval) or not (min_v <= fval <= max_v):
        raise ValueError(f"参数 {key} 必须在 {min_v} 到 {max_v} 之间")
    return fval


def _optional_bool(args: dict[str, Any], key: str) -> bool | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if not isinstance(val, bool):
        raise ValueError(f"参数 {key} 必须为布尔值")
    return val


def _validate_safe_refmod_list(args: dict[str, Any], max_items: int = 8) -> list[str] | None:
    if "refmods" not in args or args["refmods"] is None:
        return None
    raw = args["refmods"]
    if not isinstance(raw, list):
        raise ValueError("参数 refmods 必须为字符串列表")
    if len(raw) > max_items:
        raise ValueError(f"参数 refmods 最多允许 {max_items} 项")
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("参数 refmods 各项必须为非空模块名")
        safe = _validate_safe_model_ref(item.strip(), "refmods")
        if "/" in safe:
            raise ValueError("参数 refmods 仅支持裸模块名 (name[:strength[:copies]])")
        cleaned.append(safe)
    return cleaned


def _validate_window_blend_opt(args: dict[str, Any]) -> str | None:
    val = _optional_str(args, "window_blend", max_len=64)
    if val is None:
        return None
    low = val.lower()
    if not re.match(r"^(auto|average|pin(?::(?:auto|full|\d+))?|warmup(?::(?:auto|\d+)(?::(?:auto|\d+))?)?)$", low):
        raise ValueError("参数 window_blend 仅支持 auto / average / pin[:carry] / warmup[:steps[:carry]]")
    return low


def _validate_safe_model_ref(val: str, key: str) -> str:
    if not val:
        return ""
    if (
        val.startswith("/")
        or val.startswith("\\")
        or _DRIVE_PATH_RE.match(val)
        or ".." in val
        or "\\" in val
    ):
        raise ValueError(f"参数 {key} 不允许传递原始磁盘路径")
    return val


def _validate_out_name(val: str) -> str:
    if not val:
        return ""
    if len(val) > 80 or ".." in val or any(ch in _INVALID_OUT_NAME_CHARS or ord(ch) < 32 for ch in val):
        raise ValueError("参数 out_name 包含非法路径字符或超出 80 字符限制")
    return val


def _validate_media_id_opt(
    args: dict[str, Any],
    key: str,
    bridge: McpBridge,
    *,
    required: bool = False,
) -> str | None:
    if key not in args or args[key] is None:
        if required:
            raise ValueError(f"缺少必填媒体 ID 参数：{key}")
        return None
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(_OPAQUE_ID_ERR)
    cleaned = val.strip()
    if not cleaned:
        if required:
            raise ValueError(f"缺少必填媒体 ID 参数：{key}")
        return ""
    resolve_opaque_media_id(cleaned, bridge.upload_dir, bridge.output_dir)
    return cleaned


def _validate_media_id_list_opt(
    args: dict[str, Any],
    key: str,
    bridge: McpBridge,
    *,
    max_items: int = 12,
) -> list[str] | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if not isinstance(val, list):
        raise ValueError(f"参数 {key} 必须为媒体 ID 列表")
    if len(val) > max_items:
        raise ValueError(f"参数 {key} 最多允许 {max_items} 项")
    result: list[str] = []
    for item in val:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(_OPAQUE_ID_ERR)
        cleaned = item.strip()
        resolve_opaque_media_id(cleaned, bridge.upload_dir, bridge.output_dir)
        result.append(cleaned)
    return result


def _handle_upload_media(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, frozenset({"filename", "content_base64"}), "upload_media")
    filename = _require_str(args, "filename", max_len=256)
    b64_raw = args.get("content_base64")
    if not isinstance(b64_raw, str) or not b64_raw.strip():
        raise ValueError("缺少必填参数：content_base64")

    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_MEDIA_EXTS:
        raise ValueError(
            f"不支持的媒体扩展名「{ext or '(无)'}」，允许格式：{', '.join(sorted(ALLOWED_MEDIA_EXTS))}"
        )

    cleaned_b64 = _DATA_URI_PREFIX_RE.sub("", b64_raw.strip())
    # Strip standard base64 line breaks / spaces before length check
    compact_b64 = "".join(cleaned_b64.split())
    max_b64_len = ((MAX_MCP_UPLOAD_BYTES + 2) // 3) * 4
    if len(compact_b64) > max_b64_len:
        raise ValueError("上传文件超过 64 MB 大小上限")
    if not compact_b64:
        raise ValueError("上传文件内容为空")

    try:
        data = base64.b64decode(compact_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("content_base64 不是合法的 Base64 编码") from exc

    if not data:
        raise ValueError("上传文件内容为空")
    if len(data) > MAX_MCP_UPLOAD_BYTES:
        raise ValueError("上传文件超过 64 MB 大小上限")

    upload_dir = Path(bridge.upload_dir).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    nonce = secrets.token_hex(3)
    name = f"mcp_{ts}_{nonce}{ext}"
    dst = (upload_dir / name).resolve()
    if dst.parent != upload_dir:
        raise ValueError("目标上传路径校验失败")
    dst.write_bytes(data)

    return {
        "ok": True,
        "media_id": f"upload:{name}",
        "name": name,
        "size_bytes": len(data),
    }


def _handle_submit_image(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, _SUBMIT_IMAGE_ALLOWED_KEYS, "submit_image")
    payload: dict[str, Any] = {"prompt": _require_str(args, "prompt")}

    v_submode = _optional_enum(args, "submode", _IMAGE_SUBMODES)
    if v_submode is not None:
        payload["submode"] = v_submode
    for str_key in ("aspect", "megapixels"):
        v = _optional_str(args, str_key, max_len=64)
        if v is not None:
            payload[str_key] = v
    for model_key in ("checkpoint", "lora"):
        v = _optional_str(args, model_key, max_len=256)
        if v is not None:
            payload[model_key] = _validate_safe_model_ref(v, model_key)

    v_out = _optional_str(args, "out_name", max_len=80)
    if v_out is not None:
        payload["out_name"] = _validate_out_name(v_out)

    v_lora_str = _optional_float(args, "lora_strength", -4.0, 4.0)
    if v_lora_str is not None:
        payload["lora_strength"] = v_lora_str
    v_steps = _optional_int(args, "steps", 0, 100)
    if v_steps is not None:
        payload["steps"] = v_steps
    v_cfg = _optional_float(args, "cfg", 0.0, 20.0)
    if v_cfg is not None:
        payload["cfg"] = v_cfg
    v_seed = _optional_int(args, "seed", -1, 2**32 - 1)
    if v_seed is not None:
        payload["seed"] = v_seed
    v_count = _optional_int(args, "count", 1, 10)
    if v_count is not None:
        payload["count"] = v_count
    v_seed_mode = _optional_enum(args, "seed_mode", _SEED_MODES)
    if v_seed_mode is not None:
        payload["seed_mode"] = v_seed_mode

    for mid_key in ("canvas_media_id", "mask_media_id"):
        mid = _validate_media_id_opt(args, mid_key, bridge, required=False)
        if mid is not None:
            payload[mid_key] = mid
    for b_key in ("mask_invert", "facefix"):
        bval = _optional_bool(args, b_key)
        if bval is not None:
            payload[b_key] = bval
    for px_key in ("mask_grow", "mask_feather"):
        pxv = _optional_int(args, px_key, 0, 128)
        if pxv is not None:
            payload[px_key] = pxv
    v_denoise = _optional_float(args, "denoise", 0.05, 1.0)
    if v_denoise is not None:
        payload["denoise"] = v_denoise
    v_dd = _optional_enum(args, "diff_diffusion", _DIFF_DIFFUSION_MODES)
    if v_dd is not None:
        payload["diff_diffusion"] = v_dd
    v_glim = _optional_int(args, "gpu_limit", 0, 100)
    if v_glim is not None:
        if 0 < v_glim < 10:
            raise ValueError("参数 gpu_limit 须为 0（不限）或 10~100")
        payload["gpu_limit"] = v_glim

    refs = _validate_media_id_list_opt(args, "ref_media_ids", bridge, max_items=12)
    if refs is not None:
        payload["ref_media_ids"] = refs
    refmods = _validate_safe_refmod_list(args)
    if refmods is not None:
        payload["refmods"] = refmods

    return _sanitize_bridge_output(bridge.submit_image(payload))


def _handle_submit_video(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, _SUBMIT_VIDEO_ALLOWED_KEYS, "submit_video")
    payload: dict[str, Any] = {"prompt": _require_str(args, "prompt")}

    v_submode = _optional_enum(args, "submode", _VIDEO_SUBMODES)
    if v_submode is not None:
        payload["submode"] = v_submode
    for str_key in ("aspect", "megapixels"):
        v = _optional_str(args, str_key, max_len=64)
        if v is not None:
            payload[str_key] = v
    for model_key in ("checkpoint", "lora"):
        v = _optional_str(args, model_key, max_len=256)
        if v is not None:
            payload[model_key] = _validate_safe_model_ref(v, model_key)

    v_out = _optional_str(args, "out_name", max_len=80)
    if v_out is not None:
        payload["out_name"] = _validate_out_name(v_out)

    v_seconds = _optional_float(args, "seconds", 1.0, 60.0)
    if v_seconds is not None:
        payload["seconds"] = v_seconds
    v_lora_str = _optional_float(args, "lora_strength", -4.0, 4.0)
    if v_lora_str is not None:
        payload["lora_strength"] = v_lora_str
    v_steps = _optional_int(args, "steps", 0, 100)
    if v_steps is not None:
        payload["steps"] = v_steps
    v_cfg = _optional_float(args, "cfg", 0.0, 20.0)
    if v_cfg is not None:
        payload["cfg"] = v_cfg
    v_seed = _optional_int(args, "seed", -1, 2**32 - 1)
    if v_seed is not None:
        payload["seed"] = v_seed
    v_count = _optional_int(args, "count", 1, 10)
    if v_count is not None:
        payload["count"] = v_count
    v_seed_mode = _optional_enum(args, "seed_mode", _SEED_MODES)
    if v_seed_mode is not None:
        payload["seed_mode"] = v_seed_mode

    for mid_key in ("single_media_id", "first_media_id", "last_media_id", "canvas_media_id", "mask_media_id"):
        mid = _validate_media_id_opt(args, mid_key, bridge, required=False)
        if mid is not None:
            payload[mid_key] = mid

    for b_key in ("mask_invert", "facefix"):
        bval = _optional_bool(args, b_key)
        if bval is not None:
            payload[b_key] = bval
    for px_key in ("mask_grow", "mask_feather"):
        pxv = _optional_int(args, px_key, 0, 128)
        if pxv is not None:
            payload[px_key] = pxv
    v_denoise = _optional_float(args, "denoise", 0.05, 1.0)
    if v_denoise is not None:
        payload["denoise"] = v_denoise
    v_dd = _optional_enum(args, "diff_diffusion", _DIFF_DIFFUSION_MODES)
    if v_dd is not None:
        payload["diff_diffusion"] = v_dd
    v_wb = _validate_window_blend_opt(args)
    if v_wb is not None:
        payload["window_blend"] = v_wb
    v_glim = _optional_int(args, "gpu_limit", 0, 100)
    if v_glim is not None:
        if 0 < v_glim < 10:
            raise ValueError("参数 gpu_limit 须为 0（不限）或 10~100")
        payload["gpu_limit"] = v_glim

    refs = _validate_media_id_list_opt(args, "ref_media_ids", bridge, max_items=26)
    if refs is not None:
        payload["ref_media_ids"] = refs
    refmods = _validate_safe_refmod_list(args)
    if refmods is not None:
        payload["refmods"] = refmods

    return _sanitize_bridge_output(bridge.submit_video(payload))


def _handle_submit_swap(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, _SUBMIT_SWAP_ALLOWED_KEYS, "submit_swap")
    refmods = _validate_safe_refmod_list(args)
    role_mid = _validate_media_id_opt(args, "role_media_id", bridge, required=not bool(refmods))
    video_mid = _validate_media_id_opt(args, "video_media_id", bridge, required=True)
    payload: dict[str, Any] = {
        "role_media_id": role_mid or "",
        "video_media_id": video_mid,
    }
    if refmods is not None:
        payload["refmods"] = refmods

    v_engine = _optional_enum(args, "swap_engine", _SWAP_ENGINES)
    if v_engine is not None:
        payload["swap_engine"] = v_engine
    extra_mids = _validate_media_id_list_opt(args, "extra_media_ids", bridge, max_items=6)
    if extra_mids is not None:
        payload["extra_media_ids"] = extra_mids

    for text_key in ("target_desc", "role_desc", "custom_prompt"):
        v = _optional_str(args, text_key, max_len=10000)
        if v is not None:
            payload[text_key] = v
    for short_key in ("aspect", "megapixels", "pins"):
        v = _optional_str(args, short_key, max_len=256)
        if v is not None:
            payload[short_key] = v

    v_dur = _optional_enum(args, "duration_mode", _SWAP_DURATION_MODES)
    if v_dur is not None:
        payload["duration_mode"] = v_dur
    v_start = _optional_float(args, "start_sec", 0.0, 3600.0)
    if v_start is not None:
        payload["start_sec"] = v_start
    v_seed = _optional_int(args, "seed", -1, 2**32 - 1)
    if v_seed is not None:
        payload["seed"] = v_seed
    v_count = _optional_int(args, "count", 1, 10)
    if v_count is not None:
        payload["count"] = v_count
    v_seed_mode = _optional_enum(args, "seed_mode", _SEED_MODES)
    if v_seed_mode is not None:
        payload["seed_mode"] = v_seed_mode
    v_out = _optional_str(args, "out_name", max_len=80)
    if v_out is not None:
        payload["out_name"] = _validate_out_name(v_out)
    v_kf = _optional_float(args, "keyframe_until", 0.0, 1.0)
    if v_kf is not None:
        payload["keyframe_until"] = v_kf
    v_wb = _validate_window_blend_opt(args)
    if v_wb is not None:
        payload["window_blend"] = v_wb
    v_glim = _optional_int(args, "gpu_limit", 0, 100)
    if v_glim is not None:
        if 0 < v_glim < 10:
            raise ValueError("参数 gpu_limit 须为 0（不限）或 10~100")
        payload["gpu_limit"] = v_glim

    return _sanitize_bridge_output(bridge.submit_swap(payload))


def _handle_extract_last_frame(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, frozenset({"output_id"}), "extract_last_frame")
    output_id = _require_str(args, "output_id", max_len=512)
    kind, rel = _parse_opaque_media_id(output_id)
    if kind not in ("video", "swap"):
        raise ValueError("extract_last_frame 仅支持 video:<rel> 或 swap:<rel> 格式的产物 ID")
    resolve_opaque_media_id(output_id, bridge.upload_dir, bridge.output_dir)
    return _sanitize_bridge_output(bridge.extract_last_frame(kind, rel))


def _handle_get_task_status(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, frozenset({"task_id"}), "get_task_status")
    task_id = _require_str(args, "task_id", max_len=128)
    raw = bridge.get_task_status(task_id)
    if raw is None:
        raise ValueError(f"找不到任务：{task_id}")
    sanitized = _sanitize_bridge_output(dict(raw))
    # Auto-populate artifact_path from output_id when valid and not yet set
    output_id = sanitized.get("output_id")
    if isinstance(output_id, str) and output_id.strip() and not sanitized.get("artifact_path"):
        try:
            kind, rel = _parse_opaque_media_id(output_id)
            if kind in KIND_FOLDER_MAP:
                sanitized["artifact_path"] = f"/artifacts/{kind}/{rel}"
        except ValueError:
            pass
    return sanitized


def _handle_cancel_task(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, frozenset({"task_id"}), "cancel_task")
    task_id = _require_str(args, "task_id", max_len=128)
    return _sanitize_bridge_output(bridge.cancel_task(task_id))


def _handle_list_history(bridge: McpBridge, args: dict[str, Any]) -> dict[str, Any]:
    _reject_unexpected_keys(args, frozenset({"kind", "status", "limit"}), "list_history")
    kind = _optional_enum(args, "kind", _HISTORY_KINDS) or ""
    status = _optional_str(args, "status", max_len=64) or ""
    raw_limit = args.get("limit", 20)
    if raw_limit is None:
        limit = 20
    elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise ValueError("参数 limit 必须为整数")
    elif raw_limit < 1:
        raise ValueError("参数 limit 必须大于等于 1")
    else:
        limit = min(raw_limit, 100)

    items = bridge.list_history(kind, status, limit)
    sanitized_items = _sanitize_bridge_output(list(items) if isinstance(items, list) else [])
    return {"items": sanitized_items, "count": len(sanitized_items)}


def dispatch_mcp_tool(bridge: McpBridge, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Validate and dispatch a single whitelisted MCP tool call."""
    if not isinstance(arguments, dict):
        raise ValueError("工具参数必须为 JSON 对象")

    if name == "get_capabilities":
        _reject_unexpected_keys(arguments, frozenset(), "get_capabilities")
        return _sanitize_bridge_output(bridge.get_capabilities())
    if name == "upload_media":
        return _handle_upload_media(bridge, arguments)
    if name == "submit_image":
        return _handle_submit_image(bridge, arguments)
    if name == "submit_video":
        return _handle_submit_video(bridge, arguments)
    if name == "submit_swap":
        return _handle_submit_swap(bridge, arguments)
    if name == "extract_last_frame":
        return _handle_extract_last_frame(bridge, arguments)
    if name == "list_queue":
        _reject_unexpected_keys(arguments, frozenset(), "list_queue")
        return _sanitize_bridge_output(bridge.list_queue())
    if name == "get_task_status":
        return _handle_get_task_status(bridge, arguments)
    if name == "cancel_task":
        return _handle_cancel_task(bridge, arguments)
    if name == "list_history":
        return _handle_list_history(bridge, arguments)

    raise KeyError(f"Unknown tool: {name}")


# ==============================================================================
# 4. FastAPI MCP Application Factory
# ==============================================================================


def _jsonrpc_ok(req_id: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"jsonrpc": "2.0", "id": req_id, "result": result},
    )


def _jsonrpc_error(req_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        },
    )


def create_mcp_app(
    bridge: McpBridge,
    get_token: Callable[[], str],
    get_port: Callable[[], int],
) -> FastAPI:
    """Create the isolated, security-hardened LAN MCP FastAPI application."""
    mcp_app = FastAPI(
        title="Tela Studio LAN MCP",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def _enforce_guard(request: Request) -> JSONResponse | None:
        host_header = request.headers.get("host", "")
        origin_header = request.headers.get("origin", "")
        ok_host, reason = validate_host_and_origin(host_header, origin_header, int(get_port()))
        if not ok_host:
            return JSONResponse(status_code=403, content={"detail": reason})

        auth_header = request.headers.get("authorization", "")
        if not verify_bearer_token(auth_header, get_token()):
            return JSONResponse(
                status_code=401,
                content={"detail": "Unauthorized: valid Bearer token required"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        return None

    @mcp_app.get("/health")
    async def mcp_health() -> dict[str, Any]:
        return {"ok": True, "service": "tela-mcp"}

    @mcp_app.delete("/mcp")
    async def mcp_delete(request: Request) -> Response:
        denied = _enforce_guard(request)
        if denied is not None:
            return denied
        return Response(status_code=204)

    @mcp_app.post("/mcp")
    async def mcp_rpc(request: Request) -> Response:
        denied = _enforce_guard(request)
        if denied is not None:
            return denied

        content_len_raw = request.headers.get("content-length", "")
        if content_len_raw.isdigit() and int(content_len_raw) > MAX_MCP_JSON_BODY_BYTES:
            return JSONResponse(status_code=413, content={"detail": "Request body too large"})

        body = await request.body()
        if len(body) > MAX_MCP_JSON_BODY_BYTES:
            return JSONResponse(status_code=413, content={"detail": "Request body too large"})

        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _jsonrpc_error(None, -32700, "Parse error: invalid JSON")

        if not isinstance(payload, dict):
            return _jsonrpc_error(None, -32600, "Invalid Request: JSON-RPC payload must be an object")

        if "jsonrpc" in payload and payload["jsonrpc"] != "2.0":
            return _jsonrpc_error(payload.get("id"), -32600, "Invalid Request: jsonrpc must be '2.0'")

        method = payload.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(payload.get("id"), -32600, "Invalid Request: missing method")

        has_id = "id" in payload and payload["id"] is not None
        req_id = payload.get("id")
        params = payload.get("params")

        # JSON-RPC notifications (no id)
        if method == "notifications/initialized":
            if not has_id:
                return Response(status_code=202)
            return _jsonrpc_ok(req_id, {})

        if method == "initialize":
            req_ver = ""
            if isinstance(params, dict) and isinstance(params.get("protocolVersion"), str):
                req_ver = params["protocolVersion"].strip()
            protocol_version = (
                req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            return _jsonrpc_ok(
                req_id,
                {
                    "protocolVersion": protocol_version,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "tela-studio-mcp",
                        "version": bridge.studio_version,
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_ok(req_id, {})

        if method == "tools/list":
            return _jsonrpc_ok(req_id, {"tools": MCP_TOOL_SCHEMAS})

        if method == "tools/call":
            if not isinstance(params, dict):
                return _jsonrpc_error(req_id, -32602, "Invalid params: expected object")
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name:
                return _jsonrpc_error(req_id, -32602, "Invalid params: missing tool name")
            tool_args = params.get("arguments")
            if tool_args is None:
                tool_args = {}
            if not isinstance(tool_args, dict):
                return _jsonrpc_error(req_id, -32602, "Invalid params: arguments must be an object")

            if tool_name not in _TOOL_NAMES:
                return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")

            try:
                res = dispatch_mcp_tool(bridge, tool_name, tool_args)
            except (ValueError, RuntimeError) as exc:
                return _jsonrpc_ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                )
            except Exception:
                return _jsonrpc_ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": "工具执行失败，请检查 Studio 本地日志"}],
                        "isError": True,
                    },
                )

            return _jsonrpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "isError": False,
                },
            )

        if not has_id and method.startswith("notifications/"):
            return Response(status_code=202)

        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    @mcp_app.get("/artifacts/{kind}/{rel_path:path}")
    async def mcp_get_artifact(kind: str, rel_path: str, request: Request) -> Response:
        denied = _enforce_guard(request)
        if denied is not None:
            return denied

        folder = KIND_FOLDER_MAP.get((kind or "").strip().lower())
        if not folder:
            raise HTTPException(status_code=400, detail="无效的产物类型")

        raw_path_bytes = request.scope.get("raw_path", b"")
        if raw_path_bytes:
            raw_path_str = raw_path_bytes.decode("latin-1", errors="ignore").lower()
            if "%2e%2e" in raw_path_str or ".." in raw_path_str or "%5c" in raw_path_str:
                raise HTTPException(status_code=400, detail="禁止路径穿越访问")

        if (
            not rel_path
            or "\x00" in rel_path
            or "\\" in rel_path
            or rel_path.startswith("/")
            or rel_path.endswith("/")
        ):
            raise HTTPException(status_code=400, detail="无效的产物相对路径")

        parts = Path(rel_path).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise HTTPException(status_code=400, detail="禁止路径穿越访问")

        base_dir = (Path(bridge.output_dir) / folder).resolve()
        target = (base_dir / Path(rel_path)).resolve()
        if not target.is_relative_to(base_dir):
            raise HTTPException(status_code=400, detail="产物路径超出允许目录")

        if target.suffix.lower() not in ARTIFACT_EXTS:
            raise HTTPException(status_code=400, detail="仅允许下载受控图像或视频产物")

        if not target.is_file():
            raise HTTPException(status_code=404, detail="找不到指定的产物文件")

        return FileResponse(
            path=str(target),
            filename=target.name,
            headers={"Cache-Control": "private, no-store"},
        )

    return mcp_app


# ==============================================================================
# 5. Background Server Lifecycle Manager
# ==============================================================================


class McpServerManager:
    """Manages the dedicated LAN MCP Uvicorn server inside a daemon thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._port: int = DEFAULT_MCP_PORT
        self._token: str = ""
        self._last_error: str = ""
        self._running: bool = False

    def _get_token(self) -> str:
        with self._lock:
            return self._token

    def _get_port(self) -> int:
        with self._lock:
            return self._port

    def update_token(self, token: str) -> None:
        """Rotate the live Bearer token immediately without restarting the server."""
        with self._lock:
            self._token = (token or "").strip() if isinstance(token, str) else ""

    def start(self, bridge: McpBridge, port: int, token: str) -> dict[str, Any]:
        """Start the LAN MCP server on ``0.0.0.0:<port>`` and verify port bind."""
        if isinstance(port, bool):
            with self._lock:
                self._last_error = "端口号必须在 1024-65535 之间"
            return {"ok": False, **self.status()}
        try:
            port_num = int(port)
        except (TypeError, ValueError):
            with self._lock:
                self._last_error = "端口号必须在 1024-65535 之间"
            return {"ok": False, **self.status()}

        if not (1024 <= port_num <= 65535):
            with self._lock:
                self._last_error = "端口号必须在 1024-65535 之间"
            return {"ok": False, **self.status()}

        clean_token = (token or "").strip() if isinstance(token, str) else ""
        if not clean_token:
            with self._lock:
                self._last_error = "MCP Token 不能为空"
            return {"ok": False, **self.status()}

        # Stop any existing instance cleanly first
        self.stop()

        with self._lock:
            self._port = port_num
            self._token = clean_token
            self._last_error = ""

        mcp_app = create_mcp_app(bridge, self._get_token, self._get_port)
        config = uvicorn.Config(
            mcp_app,
            host="0.0.0.0",
            port=port_num,
            log_level="warning",
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        exited_event = threading.Event()
        startup_error: list[str] = []

        def _run_server() -> None:
            try:
                server.run()
            except SystemExit as exc:
                startup_error.append(
                    f"MCP 服务端口 {port_num} 绑定失败（端口可能已被占用，退出码 {exc.code}）"
                )
            except BaseException as exc:
                startup_error.append(f"MCP 服务启动异常：{exc}")
            finally:
                with self._lock:
                    if self._server is server:
                        self._running = False
                        if startup_error:
                            self._last_error = startup_error[0]
                exited_event.set()

        thread = threading.Thread(
            target=_run_server,
            name=f"tela-mcp-{port_num}",
            daemon=True,
        )

        with self._lock:
            self._server = server
            self._thread = thread
            self._running = False

        thread.start()

        # Wait briefly for uvicorn startup or immediate bind failure
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if server.started:
                with self._lock:
                    self._running = True
                    self._last_error = ""
                return {"ok": True, **self.status()}
            if exited_event.is_set() or not thread.is_alive():
                break
            time.sleep(0.05)

        err_msg = startup_error[0] if startup_error else f"MCP 服务在端口 {port_num} 启动超时"
        server.should_exit = True
        thread.join(timeout=2.0)
        with self._lock:
            self._server = None
            self._thread = None
            self._running = False
            self._last_error = err_msg
        return {"ok": False, **self.status()}

    def stop(self) -> dict[str, Any]:
        """Gracefully stop the running LAN MCP server."""
        with self._lock:
            server = self._server
            thread = self._thread

        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

        with self._lock:
            self._server = None
            self._thread = None
            self._running = False

        return {"ok": True, **self.status()}

    def status(self) -> dict[str, Any]:
        """Return live status, LAN URLs, and a ready-to-paste MCP client JSON snippet."""
        with self._lock:
            port = self._port
            token = self._token
            last_error = self._last_error
            running = bool(
                self._running
                and self._server is not None
                and self._thread is not None
                and self._thread.is_alive()
                and not self._server.should_exit
            )

        local_url = f"http://127.0.0.1:{port}/mcp"
        lan_urls = [f"http://{ip}:{port}/mcp" for ip in enumerate_lan_ipv4()]
        primary_url = lan_urls[0] if lan_urls else local_url
        shown_token = token or "<YOUR_MCP_TOKEN>"
        client_config = {
            "mcpServers": {
                "tela-studio": {
                    "url": primary_url,
                    "headers": {
                        "Authorization": f"Bearer {shown_token}",
                    },
                }
            }
        }

        return {
            "running": running,
            "port": port,
            "lan_urls": lan_urls,
            "local_url": local_url,
            "last_error": last_error,
            "tool_count": len(MCP_TOOL_SCHEMAS),
            "client_config_json": json.dumps(client_config, ensure_ascii=False, indent=2),
        }


__all__ = [
    "ALLOWED_MEDIA_EXTS",
    "ARTIFACT_EXTS",
    "DEFAULT_MCP_PORT",
    "KIND_FOLDER_MAP",
    "MAX_MCP_UPLOAD_BYTES",
    "MCP_TOOL_SCHEMAS",
    "McpBridge",
    "McpServerManager",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "configure_lan_firewall_rule",
    "create_mcp_app",
    "dispatch_mcp_tool",
    "enumerate_lan_ipv4",
    "generate_mcp_token",
    "is_allowed_lan_host",
    "resolve_opaque_media_id",
    "validate_host_and_origin",
    "verify_bearer_token",
]
