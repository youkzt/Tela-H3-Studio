# -*- coding: utf-8 -*-
"""Tela Studio v0.4.1 — Visual Workbench & Production Backend for sfumato-ai/tela v0.5.1 (abi v4)."""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import ctypes
import datetime
import importlib
import io
import json
import math
import mimetypes
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import site
import socket
import subprocess
import sys
import threading
import time
import traceback
from typing import Any
from urllib.parse import urlparse
import uuid
import webbrowser
import zipfile

from fastapi import Body, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import requests

from studio.i18n import message, request_language

from studio.model_registry import (
    MODEL_CATALOG,
    _read_safetensors_header,
    build_bundle_model_ids,
    flatten_subfolders_with_hardlinks,
    inspect_safetensors_header,
    inspect_text_encoder_header,
    scan_models_directory,
)
from studio.updater import (
    BACKUP_NAME_RE,
    GITHUB_RELEASES_URL,
    TELA_RELEASES_URL,
    UPDATE_RESTART_EXIT_CODE,
    apply_pending_update,
    check_remote_release,
    create_backup,
    download_release_archive,
    evaluate_tela_compatibility,
    get_update_paths,
    is_git_repo,
    list_backups,
    load_cached_check,
    mark_last_result_seen,
    normalize_update_mirror,
    read_last_result,
    save_cached_check,
    stage_archive_for_apply,
    validate_update_archive,
)
from studio.task_queue import (
    BatchQueueController,
    KIND_TO_FOLDER,
    TaskHistoryStore,
    expand_batch_seeds,
    extract_video_last_frame,
    outputs_url,
    resolve_out_path,
)
from studio.mcp_server import (
    DEFAULT_MCP_PORT,
    McpBridge,
    McpServerManager,
    configure_lan_firewall_rule,
    generate_mcp_token,
    resolve_opaque_media_id,
)

STUDIO_VERSION = "0.4.1"
RECOMMENDED_TELA_VERSION = "0.5.1"
BEST_TELA_VERSION = "0.5.1"
_UVICORN_SERVER: Any = None
_EXIT_CODE_OVERRIDE: int = 0
STUDIO_DIR = Path(__file__).resolve().parent
ROOT_DIR = STUDIO_DIR.parent
BIN_DIR = ROOT_DIR / "bin"
TELA_EXE = BIN_DIR / ("tela.exe" if os.name == "nt" else "tela")
OUTPUT_DIR = ROOT_DIR / "outputs"
UPLOAD_DIR = OUTPUT_DIR / "uploads"
CONFIG_FILE = ROOT_DIR / "studio_config.json"
RECIPES_FILE = ROOT_DIR / "studio_recipes.json"
PROMPTS_FILE = ROOT_DIR / "studio_prompts.json"
TASK_HISTORY_FILE = ROOT_DIR / "studio_task_history.json"

BIN_DIR.mkdir(parents=True, exist_ok=True)
for sub in ("images", "videos", "swaps", "uploads", "cache"):
    (OUTPUT_DIR / sub).mkdir(parents=True, exist_ok=True)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\].*?(?:\x07|\x1b\\)")
HUD_UP_RE = re.compile(r"\x1b\[(\d+)A")
HUD_DOWN_RE = re.compile(r"\x1b\[(\d+)B")
HUD_HIDE_CURSOR = "\x1b[?25l"
HUD_SHOW_CURSOR = "\x1b[?25h"
HUD_EL = "\x1b[K"
_SEG_TMP_RE = re.compile(r"_seg\d+\.mp4$", re.I)

# Official 32-multiple video resolution ladder (0.38 ~ 2.0 MP, including Viggle Remake 480p & 0.57 MP)
VIDEO_SIZE_MAP: dict[str, dict[str, str]] = {
    "0.38": {"16:9": "832x480", "9:16": "480x832", "4:3": "704x544", "3:4": "544x704", "1:1": "608x608"},
    "0.4": {"16:9": "832x480", "9:16": "480x832", "4:3": "736x544", "3:4": "544x736", "1:1": "640x640"},
    "0.5": {"16:9": "928x544", "9:16": "544x928", "4:3": "832x608", "3:4": "608x832", "1:1": "704x704"},
    "0.57": {"16:9": "1024x576", "9:16": "576x1024", "4:3": "864x640", "3:4": "640x864", "1:1": "768x768"},
    "0.7": {"16:9": "1120x640", "9:16": "640x1120", "4:3": "960x736", "3:4": "736x960", "1:1": "832x832"},
    "0.98": {"16:9": "1312x736", "9:16": "736x1312", "4:3": "1152x864", "3:4": "864x1152", "1:1": "992x992"},
    "1.5": {"16:9": "1632x928", "9:16": "928x1632", "4:3": "1408x1056", "3:4": "1056x1408", "1:1": "1216x1216"},
    "2.0": {"16:9": "1888x1056", "9:16": "1056x1888", "4:3": "1632x1216", "3:4": "1216x1632", "1:1": "1408x1408"},
}

# Corrected standard still-image resolution grid (true 9:16, 3:4, 16:9, 1:1 up to 16MP)
IMAGE_SIZE_MAP: dict[tuple[str, str], str] = {
    ("9:16", "4mp"): "1536x2720",
    ("9:16", "8mp"): "2144x3808",
    ("9:16", "16mp"): "3072x5440",
    ("3:4", "4mp"): "1728x2304",
    ("3:4", "8mp"): "2432x3264",
    ("3:4", "16mp"): "3456x4608",
    ("16:9", "4mp"): "2560x1440",
    ("16:9", "8mp"): "3840x2176",
    ("16:9", "16mp"): "5120x2880",
    ("1:1", "4mp"): "2048x2048",
    ("1:1", "8mp"): "2816x2816",
    ("1:1", "16mp"): "4096x4096",
}

BUILTIN_RECIPES: list[dict[str, Any]] = [
    {
        "id": "builtin_lightx2v8",
        "name": "LightX2V 8步官方极速 (FL2VA 主力)",
        "short_name": "LightX2V 8步",
        "short_sub": "FL2VA 主力稳态",
        "builtin": True,
        "badge": "首推",
        "source": "builtin",
        "desc": "上游官方主推 FL2VA 加速流：8 步 Euler + Shift 6/3 + Spark 全稀疏（CFG=1.0，免手工曲线），速度与动态稳定性最均衡。",
        "params": {
            "prefer_role": "fl2va",
            "lora": "auto_lightx2v",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "euler",
            "steps": 8,
            "cfg": 1.0,
            "shift": "6/3",
            "knots": "",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_pika6",
        "name": "Pika Flex 6步极速 (抽卡 / 图生)",
        "short_name": "Pika Flex 6步",
        "short_sub": "抽卡 / 图生极速",
        "builtin": True,
        "badge": "极速",
        "source": "builtin",
        "desc": "6 步 LCM 蒸馏曲线（CFG=1.0，关 TeaCache），适合快速抽分镜构图、图生视频与 Ref2VA 多参极速预览。",
        "params": {
            "prefer_role": "auto_submode",
            "lora": "auto_pika",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "lcm",
            "steps": 0,
            "cfg": 1.0,
            "shift": "",
            "knots": "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_czx15",
        "name": "CZX 15步渐进流 (电影级画质)",
        "short_name": "CZX 15步",
        "short_sub": "无LoRA 电影质感",
        "builtin": True,
        "badge": "口碑",
        "source": "builtin",
        "desc": "免 LoRA 原生 FL2VA 15 步渐进 Sigma 曲线 + Spark 保护，光影与镜头质感极强；推荐 0.5MP 或搭配 NVFP4 / 自动滑窗。",
        "params": {
            "prefer_role": "fl2va",
            "lora": "none",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "euler",
            "steps": 15,
            "cfg": 1.0,
            "shift": "",
            "knots": "1,0.99,0.975,0.95,0.915,0.87,0.81,0.735,0.645,0.545,0.435,0.325,0.22,0.13,0.055,0",
            "spark_mode": "on",
            "spark_tau": 1.3,
            "spark_warmup": 0.2,
            "spark_min_rows": 12288,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.5",
            "seconds": 15,
        },
    },
    {
        "id": "builtin_native25_tea",
        "name": "原生 25步全质量 + TeaCache",
        "short_name": "原生 25步",
        "short_sub": "TeaCache 满血",
        "builtin": True,
        "badge": "满血",
        "source": "builtin",
        "desc": "不挂加速 LoRA 的原生 25 步 Euler + TeaCache，支持开启 CFG>1 与负向提示词（开 CFG 时需单次直出不切窗）。",
        "params": {
            "prefer_role": "fl2va",
            "lora": "none",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "euler",
            "steps": 25,
            "cfg": 1.0,
            "shift": "",
            "knots": "",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "tea",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_pih3_dwd",
        "name": "pi-H3 4步 DWD (免解码秒出)",
        "short_name": "pi-H3 4步",
        "short_sub": "DWD 免解码秒出",
        "builtin": True,
        "badge": "4步",
        "source": "builtin",
        "desc": "FL2VA INT8 + pi-H3 1.5 4步 DWD + piflow，绕过 3D Video VAE 直接出片（需单次直出、禁挂其它 LoRA、仅支持 INT8 底座）。",
        "params": {
            "prefer_role": "fl2va",
            "prefer_precision": "int8",
            "lora": "none",
            "lora_strength": 1.0,
            "dwd_adapter": "auto_pih3",
            "sampler": "piflow",
            "steps": 4,
            "cfg": 1.0,
            "shift": "",
            "knots": "",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "off",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
]


# ==============================================================================
# Config & Environment Helpers
# ==============================================================================
def load_config() -> dict[str, Any]:
    default_models = os.environ.get("TELA_MODELS") or os.environ.get("H3_MODELS") or ""
    cfg: dict[str, Any] = {
        "onboarding_done": False,
        "user_mode": "",
        "user_ui_mode": "beginner",  # beginner | pro
        "models_dir": default_models,
        "gpu_device": 0,
        "vram_policy": "auto",  # auto | quality | speed | low_vram
        "vram_budget_mode": "recommended",  # recommended | low | high | custom
        "vram_budget_custom_gb": 0.0,
        "text_quant": "auto",  # auto | int8 | int4 | w4a8 | nvfp4 | nvfp4a8
        "text_int4": False,  # Legacy compat synced with text_quant == "int4"
        "gpu_limit": 0,  # 0=off, or 10..100 for --gpu-limit <N>%
        "comfyui_fallback": True,  # Read-only $COMFYUI_MODELS fallback discovery
        "llm_api_base": "",
        "llm_api_key": "",
        "llm_model": "deepseek-chat",
        "llm_auto_analyze": True,
        "auto_check_update": True,
        "update_mirror": "",
        "skipped_update_version": "",
        "mcp_lan_enabled": False,
        "mcp_lan_port": DEFAULT_MCP_PORT,
        "mcp_lan_token": "",
    }
    if CONFIG_FILE.is_file():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
                if "text_quant" not in saved and saved.get("text_int4"):
                    cfg["text_quant"] = "int4"
        except Exception:
            pass
    cfg["text_quant"] = _normalize_text_quant(str(cfg.get("text_quant") or "auto"))
    cfg["text_int4"] = cfg["text_quant"] == "int4"
    cfg["gpu_limit"] = _normalize_gpu_limit(cfg.get("gpu_limit"))
    cfg["comfyui_fallback"] = bool(cfg.get("comfyui_fallback", True))
    return cfg


def _normalize_text_quant(raw: str) -> str:
    val = (raw or "auto").strip().lower()
    return val if val in ("auto", "int8", "int4", "w4a8", "nvfp4", "nvfp4a8") else "auto"


def _normalize_gpu_limit(raw: Any) -> int:
    try:
        val = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    if val <= 0:
        return 0
    return max(10, min(100, val))


def _tela_runtime_env(cfg: dict[str, Any]) -> dict[str, str]:
    """Builds subprocess environment variables for tela CLI calls respecting ComfyUI fallback preference."""
    env: dict[str, str] = {
        "TELA_PREVIEW_PROTO": "ansi",
        "TERM": "xterm-256color",
        "NO_COLOR": "",
    }
    if not bool(cfg.get("comfyui_fallback", True)):
        env["COMFYUI_MODELS"] = "off"
    else:
        env["COMFYUI_MODELS"] = ""
    return env


def _fallback_model_roots(cfg: dict[str, Any], doc: dict[str, Any] | None = None) -> list[Path]:
    """Extracts verified read-only fallback model roots reported by `tela doctor --json`."""
    if not bool(cfg.get("comfyui_fallback", True)) or not isinstance(doc, dict):
        return []
    out: list[Path] = []
    for item in doc.get("models_roots") or []:
        if not isinstance(item, dict):
            continue
        if not item.get("exists") or item.get("source") == "tela":
            continue
        raw_p = str(item.get("path") or "").strip()
        if raw_p:
            p = Path(raw_p)
            if p.is_dir():
                out.append(p)
    return out


def save_config(cfg: dict[str, Any]) -> None:
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_FILE)


def load_user_recipes() -> list[dict[str, Any]]:
    if not RECIPES_FILE.is_file():
        return []
    try:
        data = json.loads(RECIPES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict) and r.get("id") and r.get("name")]
    except Exception:
        pass
    return []


def save_user_recipes(recipes: list[dict[str, Any]]) -> None:
    tmp = RECIPES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(recipes, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(RECIPES_FILE)


_SESSION_PROMPTS_LOCK = threading.Lock()
_SESSION_PROMPTS: list[dict[str, Any]] = []
_VALID_PROMPT_KINDS = ("video", "swap", "image")
_MAX_SESSION_PROMPTS_PER_KIND = 20
_MAX_SAVED_PROMPTS = 120


def _prompt_short_title(text: str, max_len: int = 34) -> str:
    first = " ".join((text or "").strip().splitlines()[0].split()) if (text or "").strip() else ""
    if len(first) <= max_len:
        return first
    return first[: max_len - 1].rstrip() + "…"


def load_saved_prompts() -> list[dict[str, Any]]:
    if not PROMPTS_FILE.is_file():
        return []
    try:
        data = json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [
                p
                for p in data
                if isinstance(p, dict)
                and p.get("id")
                and p.get("kind") in _VALID_PROMPT_KINDS
                and isinstance(p.get("text"), str)
                and p["text"].strip()
            ]
    except Exception:
        pass
    return []


def save_saved_prompts(items: list[dict[str, Any]]) -> None:
    tmp = PROMPTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[:_MAX_SAVED_PROMPTS], ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PROMPTS_FILE)


def record_session_prompt(kind: str, text: str) -> dict[str, Any] | None:
    k = (kind or "").strip().lower()
    cleaned = (text or "").strip()
    if k not in _VALID_PROMPT_KINDS or len(cleaned) < 2:
        return None
    now_str = datetime.datetime.now().strftime("%H:%M:%S")
    now_ts = time.monotonic()
    with _SESSION_PROMPTS_LOCK:
        # Deduplicate identical prompt for the same kind (bump to top)
        for idx, item in enumerate(_SESSION_PROMPTS):
            if item["kind"] == k and item["text"] == cleaned:
                item["time_str"] = now_str
                item["_ts"] = now_ts
                _SESSION_PROMPTS.insert(0, _SESSION_PROMPTS.pop(idx))
                return {key: val for key, val in item.items() if not key.startswith("_")}
        # If the newest entry for the same kind was typed <45s ago and one is a direct edit/prefix of the other, update in-place
        for idx, item in enumerate(_SESSION_PROMPTS):
            if item["kind"] == k:
                prev = item["text"]
                if (now_ts - float(item.get("_ts") or 0.0)) < 45.0 and (
                    cleaned.startswith(prev) or prev.startswith(cleaned)
                ):
                    item["text"] = cleaned
                    item["title"] = _prompt_short_title(cleaned)
                    item["time_str"] = now_str
                    item["_ts"] = now_ts
                    _SESSION_PROMPTS.insert(0, _SESSION_PROMPTS.pop(idx))
                    return {key: val for key, val in item.items() if not key.startswith("_")}
                break
        entry: dict[str, Any] = {
            "id": f"tmp_{uuid.uuid4().hex[:10]}",
            "kind": k,
            "title": _prompt_short_title(cleaned),
            "text": cleaned,
            "time_str": now_str,
            "_ts": now_ts,
        }
        _SESSION_PROMPTS.insert(0, entry)
        # Trim per kind
        kept: list[dict[str, Any]] = []
        counts: dict[str, int] = {}
        for item in _SESSION_PROMPTS:
            ik = item["kind"]
            counts[ik] = counts.get(ik, 0) + 1
            if counts[ik] <= _MAX_SESSION_PROMPTS_PER_KIND:
                kept.append(item)
        _SESSION_PROMPTS[:] = kept
        return {key: val for key, val in entry.items() if not key.startswith("_")}


def list_prompts_payload(kind: str = "") -> dict[str, list[dict[str, Any]]]:
    want = (kind or "").strip().lower()
    with _SESSION_PROMPTS_LOCK:
        temps = [
            {k: v for k, v in item.items() if not k.startswith("_")}
            for item in _SESSION_PROMPTS
            if not want or item["kind"] == want
        ]
    saved = [
        item
        for item in load_saved_prompts()
        if not want or item["kind"] == want
    ]
    return {"temp": temps, "saved": saved}


def refresh_windows_path() -> None:
    if os.name != "nt":
        return
    try:
        import winreg  # type: ignore

        parts: list[str] = []
        for root, subkey in (
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            (winreg.HKEY_CURRENT_USER, r"Environment"),
        ):
            try:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "Path")
                    if val:
                        parts.append(os.path.expandvars(str(val)))
            except OSError:
                pass
        if parts:
            os.environ["PATH"] = str(BIN_DIR) + os.pathsep + os.pathsep.join(parts)
    except Exception:
        pass


def set_persistent_env_models(models_dir: str) -> None:
    os.environ["TELA_MODELS"] = models_dir
    if os.name == "nt":
        try:
            import winreg  # type: ignore

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
                winreg.SetValueEx(key, "TELA_MODELS", 0, winreg.REG_SZ, models_dir)
        except Exception:
            pass


def _normalize_win_path_entry(raw: str) -> str:
    txt = os.path.expandvars((raw or "").strip().strip('"')).rstrip("\\/")
    if not txt:
        return ""
    try:
        return os.path.normcase(os.path.normpath(txt))
    except Exception:
        return txt.lower()


def _is_dir_in_windows_user_path(directory: str | Path) -> bool:
    if os.name != "nt":
        return True
    target = _normalize_win_path_entry(str(directory))
    if not target:
        return False
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            val, _ = winreg.QueryValueEx(key, "Path")
            entries = [_normalize_win_path_entry(p) for p in str(val).split(";") if p.strip()]
            return target in entries
    except OSError:
        return False


def add_dir_to_persistent_windows_path(directory: str | Path) -> bool:
    """Ensure *directory* is registered in persistent HKCU\\Environment\\Path and current process PATH."""
    dir_str = str(Path(directory))
    if not dir_str:
        return False

    cur_parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip()]
    target_norm = _normalize_win_path_entry(dir_str)
    if target_norm not in {_normalize_win_path_entry(p) for p in cur_parts}:
        os.environ["PATH"] = dir_str + (os.pathsep + os.environ["PATH"] if os.environ.get("PATH") else "")

    if os.name != "nt":
        return True

    try:
        import winreg  # type: ignore

        existing_val = ""
        reg_type = winreg.REG_EXPAND_SZ
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            try:
                raw_val, found_type = winreg.QueryValueEx(key, "Path")
                existing_val = str(raw_val or "")
                if found_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                    reg_type = found_type
            except FileNotFoundError:
                existing_val = ""

            entries = [p.strip() for p in existing_val.split(";") if p.strip()]
            norms = {_normalize_win_path_entry(p) for p in entries}
            if target_norm not in norms:
                entries.append(dir_str)
                new_val = ";".join(entries)
                winreg.SetValueEx(key, "Path", 0, reg_type, new_val)
                try:
                    # Broadcast WM_SETTINGCHANGE so newly spawned shells pick up updated user PATH immediately
                    ctypes.windll.user32.SendMessageTimeoutW(
                        0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None
                    )
                except Exception:
                    pass
        return True
    except Exception:
        return False


def _probe_exe_output(exe_path: str, args: list[str], timeout_sec: float = 5.0) -> tuple[bool, str]:
    if not exe_path:
        return False, ""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [exe_path, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout_sec,
            creationflags=flags,
        )
        return proc.returncode == 0, (proc.stdout or "")
    except Exception:
        return False, ""


def probe_ffmpeg_capabilities() -> dict[str, Any]:
    """Verify ffmpeg/ffprobe execute cleanly directly (bypassing cmd AutoRun) and check full-build codecs."""
    ffmpeg_path = find_tool("ffmpeg")
    ffprobe_path = find_tool("ffprobe")
    ffplay_path = find_tool("ffplay")
    info: dict[str, Any] = {
        "ok": False,
        "ffmpeg_path": ffmpeg_path,
        "ffprobe_path": ffprobe_path,
        "ffplay_path": ffplay_path,
        "version": "",
        "has_libx264": False,
        "has_libx265": False,
        "has_aac": False,
        "is_full_build": False,
        "in_user_path": False,
        "needs_upgrade": True,
        "source": "",
    }
    if not ffmpeg_path or not ffprobe_path:
        return info

    ok_ver, ver_out = _probe_exe_output(ffmpeg_path, ["-version"])
    ok_probe, _ = _probe_exe_output(ffprobe_path, ["-version"])
    if not ok_ver or not ok_probe:
        return info

    first_line = next((ln.strip() for ln in ver_out.splitlines() if ln.strip()), "")
    ok_enc, enc_out = _probe_exe_output(ffmpeg_path, ["-hide_banner", "-encoders"])
    has_x264 = ok_enc and ("libx264" in enc_out)
    has_x265 = ok_enc and ("libx265" in enc_out)
    has_aac = ok_enc and (" aac " in enc_out or "\taac" in enc_out or " libfdk_aac" in enc_out or " aac\n" in enc_out)

    ffmpeg_parent = str(Path(ffmpeg_path).resolve().parent)
    in_path = _is_dir_in_windows_user_path(ffmpeg_parent)
    is_full = bool(has_x264 and has_x265)
    is_local_bin = _normalize_win_path_entry(ffmpeg_parent) == _normalize_win_path_entry(str(BIN_DIR))

    info.update({
        "ok": bool(ok_ver and ok_probe and has_x264),
        "version": first_line[:120],
        "has_libx264": has_x264,
        "has_libx265": has_x265,
        "has_aac": has_aac,
        "is_full_build": is_full,
        "in_user_path": in_path,
        "needs_upgrade": not (ok_ver and ok_probe and has_x264 and is_full and in_path),
        "source": "bin" if is_local_bin else ("system_path" if ffmpeg_path else ""),
    })
    return info


def find_tool(name: str) -> str:
    exe_name = f"{name}.exe" if os.name == "nt" else name
    local_bin = BIN_DIR / exe_name
    if local_bin.is_file():
        return str(local_bin)
    found = shutil.which(name)
    if found:
        return found
    refresh_windows_path()
    return shutil.which(name) or ""


REQUIRED_CUDA_DLLS = ("cudart64_12.dll", "cublas64_12.dll", "cublasLt64_12.dll")


def discover_nvidia_cuda_bin_dirs() -> list[Path]:
    """Discovers unmodified official NVIDIA CUDA 12 runtime directories (pip packages & CUDA Toolkit)."""
    if os.name != "nt":
        return []
    found: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        if p.is_dir():
            key = str(p.resolve()).lower()
            if key not in seen:
                seen.add(key)
                found.append(p)

    site_roots: list[Path] = []
    try:
        for sp in site.getsitepackages():
            site_roots.append(Path(sp))
    except Exception:
        pass
    try:
        usp = site.getusersitepackages()
        if usp:
            site_roots.append(Path(usp))
    except Exception:
        pass
    for sp in sys.path:
        if sp:
            site_roots.append(Path(sp))

    cfg_models = load_config().get("models_dir", "")
    if cfg_models:
        mp = Path(cfg_models)
        site_roots.extend([
            mp.parent.parent / "python_embeded" / "Lib" / "site-packages",
            mp.parent / "venv" / "Lib" / "site-packages",
        ])

    for root in site_roots:
        for rel in (
            Path("nvidia") / "cuda_runtime" / "bin",
            Path("nvidia") / "cublas" / "bin",
            Path("torch") / "lib",
        ):
            _add(root / rel)

    cuda_root = Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA")
    if cuda_root.is_dir():
        for ver_dir in sorted(cuda_root.glob("v12.*"), reverse=True):
            _add(ver_dir / "bin")

    return found


def inject_nvidia_cuda_paths() -> list[Path]:
    """Prepends discovered official CUDA 12 runtime bin dirs to process PATH (zero DLL copying)."""
    dirs = discover_nvidia_cuda_bin_dirs()
    if not dirs:
        return []
    cur_parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    cur_norm = {p.rstrip("\\/").lower() for p in cur_parts}
    to_prepend = [str(d) for d in dirs if str(d).rstrip("\\/").lower() not in cur_norm]
    if to_prepend:
        os.environ["PATH"] = os.pathsep.join(to_prepend + cur_parts)
    return dirs


def check_cuda_runtime_details() -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": True, "missing_dlls": []}
    inject_nvidia_cuda_paths()
    path_dirs = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    missing: list[str] = []
    for dll_name in REQUIRED_CUDA_DLLS:
        if (BIN_DIR / dll_name).is_file():
            continue
        if any((d / dll_name).is_file() for d in path_dirs):
            continue
        missing.append(dll_name)
    return {"ok": len(missing) == 0, "missing_dlls": missing}


def check_cublas_installed() -> bool:
    return bool(check_cuda_runtime_details()["ok"])


_GPU_LIST_CACHE_LOCK = threading.Lock()
_GPU_LIST_CACHE: dict[str, Any] = {"ts": 0.0, "cuda_vis": None, "gpus": None}


def _invalidate_gpu_caches() -> None:
    with _DOCTOR_CACHE_LOCK:
        _DOCTOR_CACHE["ts"] = 0.0
        _DOCTOR_CACHE["data"] = None
    with _GPU_LIST_CACHE_LOCK:
        _GPU_LIST_CACHE["ts"] = 0.0
        _GPU_LIST_CACHE["gpus"] = None


def _find_nvidia_smi() -> str:
    smi = shutil.which("nvidia-smi")
    if not smi and os.name == "nt":
        sys32_smi = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        if sys32_smi.is_file():
            smi = str(sys32_smi)
    return smi or ""


def _parse_compute_cap(raw: str) -> int:
    s = (raw or "").strip()
    if not s:
        return 0
    try:
        if "." in s:
            maj, minor = s.split(".", 1)
            return int(maj) * 10 + int(minor[:1])
        return int(s)
    except Exception:
        return 0


def _probe_tela_doctor_json(
    models_dir: str = "",
    device: int = 0,
    *,
    comfyui_fallback: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    if not (TELA_EXE.is_file() and check_cublas_installed()):
        return None, ""
    cmd = [str(TELA_EXE), "doctor", "--json", "--device", str(max(0, int(device)))]
    if models_dir:
        cmd += ["--models", models_dir]
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    if models_dir:
        env["TELA_MODELS"] = models_dir
    if not comfyui_fallback:
        env["COMFYUI_MODELS"] = "off"
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(BIN_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        raw_out = (proc.stdout or "").strip()
        full_raw = raw_out or (proc.stderr or "").strip()
        s_idx = raw_out.find("{")
        e_idx = raw_out.rfind("}")
        if s_idx != -1 and e_idx > s_idx:
            data = json.loads(raw_out[s_idx : e_idx + 1])
            if isinstance(data, dict):
                return data, full_raw
        return None, full_raw
    except Exception as exc:
        return None, f"doctor --json 调用异常: {exc}"


def _query_nvidia_smi_gpus() -> list[dict[str, Any]]:
    smi = _find_nvidia_smi()
    if not smi:
        return []
    try:
        proc = subprocess.run(
            [smi, "--query-gpu=index,name,driver_version,memory.total,memory.free,compute_cap", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        gpus: list[dict[str, Any]] = []
        for raw_line in (proc.stdout or "").strip().splitlines():
            parts = [x.strip() for x in raw_line.split(",")]
            if len(parts) < 5:
                continue
            try:
                phys_idx = int(parts[0])
            except ValueError:
                phys_idx = len(gpus)
            cc = _parse_compute_cap(parts[5]) if len(parts) >= 6 else 0
            v_tot = round(float(parts[3]) / 1024.0, 1) if parts[3] else 0.0
            v_free = round(float(parts[4]) / 1024.0, 1) if parts[4] else 0.0
            gpus.append({
                "index": len(gpus),
                "physical_index": phys_idx,
                "name": parts[1],
                "driver_version": parts[2],
                "vram_total_gb": v_tot,
                "vram_free_gb": v_free,
                "gpu_cc": cc,
                "cc_supported": cc == 0 or cc >= 86,
                "is_blackwell": cc >= 120,
                "recommended_precision": "nvfp4" if cc >= 120 else "int4",
            })
        return gpus
    except Exception:
        return []


def enumerate_nvidia_gpus(force_refresh: bool = False) -> list[dict[str, Any]]:
    """Enumerates all CUDA-visible NVIDIA GPUs aligned to tela `--device N` ordinals."""
    cuda_vis = os.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    now = time.monotonic()
    if not force_refresh:
        with _GPU_LIST_CACHE_LOCK:
            if (
                _GPU_LIST_CACHE["gpus"] is not None
                and _GPU_LIST_CACHE["cuda_vis"] == cuda_vis
                and (now - _GPU_LIST_CACHE["ts"]) <= 15.0
            ):
                return [dict(g) for g in _GPU_LIST_CACHE["gpus"]]

    smi_gpus = _query_nvidia_smi_gpus()
    drv_ver = smi_gpus[0]["driver_version"] if smi_gpus else ""

    # Respect CUDA_VISIBLE_DEVICES filtering/reordering so ordinal index matches tela `--device N`
    if cuda_vis and smi_gpus:
        tokens = [t.strip() for t in cuda_vis.split(",") if t.strip()]
        if tokens == ["-1"] or tokens == ["NoDevFiles"]:
            visible: list[dict[str, Any]] = []
        elif all(t.isdigit() for t in tokens):
            by_phys = {g["physical_index"]: g for g in smi_gpus}
            visible = []
            for tok in tokens:
                p = int(tok)
                if p in by_phys:
                    rec = dict(by_phys[p])
                    rec["index"] = len(visible)
                    visible.append(rec)
        else:
            visible = smi_gpus[: max(1, len(tokens))]
    else:
        visible = smi_gpus

    # On multi-GPU hosts, reconcile exact CUDA device ordinals & cc via `tela doctor --json --device N`
    if len(visible) > 1 and TELA_EXE.is_file() and check_cublas_installed():
        reconciled: list[dict[str, Any]] = []
        for idx in range(len(visible)):
            data, _ = _probe_tela_doctor_json("", device=idx)
            gpu = (data or {}).get("gpu") or {}
            if gpu.get("ok") is False and not gpu.get("name"):
                continue
            base = dict(visible[idx])
            if gpu.get("name"):
                base["name"] = str(gpu["name"])
            if gpu.get("cc") is not None:
                base["gpu_cc"] = int(gpu["cc"])
            if gpu.get("vram_total_mb"):
                base["vram_total_gb"] = round(float(gpu["vram_total_mb"]) / 1024.0, 1)
            if gpu.get("vram_free_mb"):
                base["vram_free_gb"] = round(float(gpu["vram_free_mb"]) / 1024.0, 1)
            cc = int(base.get("gpu_cc") or 0)
            base["index"] = idx
            base["driver_version"] = base.get("driver_version") or drv_ver
            base["cc_supported"] = cc == 0 or cc >= 86
            base["is_blackwell"] = cc >= 120
            base["recommended_precision"] = "nvfp4" if cc >= 120 else "int4"
            reconciled.append(base)
        if reconciled:
            visible = reconciled
    elif not visible and TELA_EXE.is_file() and check_cublas_installed():
        for idx in range(8):
            data, _ = _probe_tela_doctor_json("", device=idx)
            gpu = (data or {}).get("gpu") or {}
            if not gpu.get("name"):
                break
            cc = int(gpu.get("cc") or 0)
            visible.append({
                "index": idx,
                "physical_index": idx,
                "name": str(gpu["name"]),
                "driver_version": drv_ver,
                "vram_total_gb": round(float(gpu.get("vram_total_mb") or 0) / 1024.0, 1),
                "vram_free_gb": round(float(gpu.get("vram_free_mb") or 0) / 1024.0, 1),
                "gpu_cc": cc,
                "cc_supported": cc == 0 or cc >= 86,
                "is_blackwell": cc >= 120,
                "recommended_precision": "nvfp4" if cc >= 120 else "int4",
            })

    with _GPU_LIST_CACHE_LOCK:
        _GPU_LIST_CACHE["ts"] = time.monotonic()
        _GPU_LIST_CACHE["cuda_vis"] = cuda_vis
        _GPU_LIST_CACHE["gpus"] = [dict(g) for g in visible]
    return visible


def get_active_gpu_device(cfg: dict[str, Any] | None = None, gpus: list[dict[str, Any]] | None = None) -> int:
    conf = cfg if cfg is not None else load_config()
    try:
        dev = max(0, int(conf.get("gpu_device") or 0))
    except (TypeError, ValueError):
        dev = 0
    if gpus is not None and gpus and dev >= len(gpus):
        dev = 0
    return dev


def _device_cli_flags(doc: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    dev = int(doc["gpu_device"]) if doc.get("gpu_device") is not None else get_active_gpu_device(cfg)
    cnt = int(doc.get("gpu_count") or 1)
    if dev > 0 or cnt > 1:
        return ["--device", str(max(0, dev))]
    return []


def inspect_nvidia_driver(device: int | None = None) -> dict[str, Any]:
    res: dict[str, Any] = {
        "has_gpu": False,
        "gpu_name": "",
        "driver_version": "",
        "vram_total_gb": 0.0,
        "gpu_count": 0,
        "driver_ok": True,
        "driver_warn": "",
        "message": "待检测",
    }
    if os.name != "nt":
        return res
    if not _find_nvidia_smi():
        res["driver_ok"] = False
        res["message"] = "未检测到 NVIDIA 显卡驱动（请先安装 NVIDIA 官方驱动 572+）"
        return res
    try:
        gpus = enumerate_nvidia_gpus()
        res["gpu_count"] = len(gpus)
        if gpus:
            idx = get_active_gpu_device(gpus=gpus) if device is None else max(0, min(len(gpus) - 1, int(device)))
            g = gpus[idx]
            res["has_gpu"] = True
            res["gpu_name"] = g["name"]
            res["driver_version"] = g.get("driver_version", "")
            res["vram_total_gb"] = g["vram_total_gb"]
            ver_str = res["driver_version"]
            if ver_str and ver_str.split(".")[0].isdigit():
                major = int(ver_str.split(".")[0])
                if major < 570:
                    res["driver_ok"] = False
                    res["driver_warn"] = f"当前驱动 {ver_str} 低于 CUDA 12.8 要求，请升级至 NVIDIA 572+ 驱动"
                    res["message"] = res["driver_warn"]
                elif major < 572:
                    res["driver_ok"] = True
                    res["driver_warn"] = f"当前驱动 {ver_str} 建议升级至 572+ 以获得完整 CUDA 12.8 支持"
                    res["message"] = f"{g['name']} ({g['vram_total_gb']:.0f}GB) · 驱动 {ver_str}"
                else:
                    res["driver_ok"] = True
                    res["message"] = f"{g['name']} ({g['vram_total_gb']:.0f}GB) · 驱动 {ver_str}"
            else:
                res["message"] = f"{g['name']} ({g['vram_total_gb']:.0f}GB)"
    except Exception as exc:
        res["message"] = f"驱动读取提示: {exc}"
    return res


def get_host_memory_info() -> dict[str, float]:
    """Reads real physical RAM AND Windows total/available commit memory (RAM + PageFile)."""
    info = {
        "ram_total_gb": 0.0,
        "ram_avail_gb": 0.0,
        "commit_total_gb": 0.0,
        "commit_avail_gb": 0.0,
        "pagefile_gb": 0.0,
    }
    if os.name == "nt":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                info["ram_total_gb"] = round(stat.ullTotalPhys / (1024**3), 1)
                info["ram_avail_gb"] = round(stat.ullAvailPhys / (1024**3), 1)
                info["commit_total_gb"] = round(stat.ullTotalPageFile / (1024**3), 1)
                info["commit_avail_gb"] = round(stat.ullAvailPageFile / (1024**3), 1)
                info["pagefile_gb"] = round(max(0.0, (stat.ullTotalPageFile - stat.ullTotalPhys) / (1024**3)), 1)
                return info
        except Exception:
            pass
    else:
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            total = round((pages * page_size) / (1024**3), 1)
            info["ram_total_gb"] = total
            info["commit_total_gb"] = total
        except Exception:
            pass
    return info


def get_host_ram_gb() -> float:
    return get_host_memory_info()["ram_total_gb"]


def compute_vram_budget_flags(
    vram_total_gb: float,
    vram_policy: str,
    explicit_budget: str = "",
) -> list[str]:
    """Computes exact --vram-budget, --qkv-chunk and small-VRAM --preload-codecs flags for 6GB~32GB+ GPUs."""
    small_gpu = vram_policy == "low_vram" or (0 < vram_total_gb <= 13.5)
    tail = ["--qkv-chunk", "auto"] + (["--preload-codecs", "off"] if small_gpu else [])
    if explicit_budget:
        return ["--vram-budget", explicit_budget, *tail]
    if vram_policy == "low_vram":
        cap = "4600mb" if 0 < vram_total_gb <= 7.0 else "6gb"
        return ["--vram-budget", cap, *tail]
    if vram_total_gb <= 0:
        return tail
    if vram_total_gb <= 7.0:
        return ["--vram-budget", "4600mb", *tail]
    if vram_total_gb <= 9.0:
        return ["--vram-budget", "6gb", *tail]
    if vram_total_gb <= 11.0:
        return ["--vram-budget", "7gb", *tail]
    if vram_total_gb <= 13.5:
        return ["--vram-budget", "9gb", *tail]
    if vram_total_gb <= 17.5:
        return ["--vram-budget", "12gb", *tail]
    return tail


def _parse_vram_budget_gb(flag_val: str) -> float:
    s = (flag_val or "").strip().lower()
    if s.endswith("mb"):
        try:
            return round(float(s[:-2]) / 1024.0, 2)
        except ValueError:
            return 0.0
    if s.endswith("gb"):
        try:
            return float(s[:-2])
        except ValueError:
            return 0.0
    return 0.0


def resolve_effective_vram_budget_gb(
    vram_total_gb: float,
    vram_policy: str,
    explicit_budget: str = "",
) -> float:
    """Returns the effective --vram-budget GiB passed to tela.exe (0.0 when uncapped)."""
    flags = compute_vram_budget_flags(vram_total_gb, vram_policy, explicit_budget)
    for idx, tok in enumerate(flags):
        if tok == "--vram-budget" and idx + 1 < len(flags):
            return _parse_vram_budget_gb(flags[idx + 1])
    return 0.0


_DOCTOR_CACHE_LOCK = threading.Lock()
_DOCTOR_CACHE: dict[str, Any] = {"ts": 0.0, "models_dir": "", "device": -1, "data": None}


def get_cached_doctor(models_dir: str = "", max_age: float = 8.0, device: int | None = None) -> dict[str, Any]:
    dev = get_active_gpu_device() if device is None else max(0, int(device))
    now = time.monotonic()
    with _DOCTOR_CACHE_LOCK:
        if (
            _DOCTOR_CACHE["data"] is not None
            and _DOCTOR_CACHE["models_dir"] == models_dir
            and _DOCTOR_CACHE["device"] == dev
            and (now - _DOCTOR_CACHE["ts"]) <= max_age
        ):
            return dict(_DOCTOR_CACHE["data"])
    doc = run_tela_doctor(models_dir, device=dev)
    with _DOCTOR_CACHE_LOCK:
        _DOCTOR_CACHE["ts"] = time.monotonic()
        _DOCTOR_CACHE["models_dir"] = models_dir
        _DOCTOR_CACHE["device"] = dev
        _DOCTOR_CACHE["data"] = dict(doc)
    return doc


def list_windows_drives() -> list[dict[str, Any]]:
    drives: list[dict[str, Any]] = []
    if os.name == "nt":
        for letter in "CDEFGHIJ":
            root = Path(f"{letter}:\\")
            if root.exists():
                try:
                    usage = shutil.disk_usage(str(root))
                    drives.append({
                        "drive": f"{letter}:",
                        "default_dir": f"{letter}:\\Tela_Models",
                        "free_gb": round(usage.free / (1024**3), 1),
                        "total_gb": round(usage.total / (1024**3), 1),
                    })
                except OSError:
                    pass
    else:
        usage = shutil.disk_usage(str(ROOT_DIR))
        drives.append({
            "drive": "/",
            "default_dir": str(ROOT_DIR / "models"),
            "free_gb": round(usage.free / (1024**3), 1),
            "total_gb": round(usage.total / (1024**3), 1),
        })
    return drives


def get_tela_version() -> str:
    if not TELA_EXE.is_file():
        return ""
    try:
        proc = subprocess.run(
            [str(TELA_EXE), "--version"],
            cwd=str(BIN_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        m = re.search(r"tela\s+([0-9]+\.[0-9]+\.[0-9]+[^\s]*)", out, re.I)
        return m.group(1) if m else out[:40]
    except Exception:
        return ""


def parse_semver(ver: str) -> tuple[int, int, int] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", ver or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def tela_version_at_least(ver: str, min_ver: tuple[int, int, int]) -> bool:
    """Returns True when ver is unknown/absent (preserves unit-test mocks) or >= min_ver."""
    parsed = parse_semver(ver)
    return True if parsed is None else parsed >= min_ver


def compute_tela_capabilities(ver: str) -> dict[str, Any]:
    parsed = parse_semver(ver)
    rec = parse_semver(RECOMMENDED_TELA_VERSION) or (0, 5, 1)
    return {
        "ref_cache": tela_version_at_least(ver, (0, 4, 9)),
        "attn_fp4": tela_version_at_least(ver, (0, 4, 11)),
        "vae_bf16": tela_version_at_least(ver, (0, 4, 16)),
        "viggle_remake": tela_version_at_least(ver, (0, 4, 19)),
        "text_4bit": tela_version_at_least(ver, (0, 4, 22)),
        "window_warmup": tela_version_at_least(ver, (0, 4, 23)),
        "gpu_limit": tela_version_at_least(ver, (0, 4, 25)),
        "multi_video_ref": tela_version_at_least(ver, (0, 5, 0)),
        "inpaint": tela_version_at_least(ver, (0, 5, 0)),
        "refmod": tela_version_at_least(ver, (0, 5, 0)),
        "shots_batch": tela_version_at_least(ver, (0, 5, 0)),
        "comfyui_multi_root": tela_version_at_least(ver, (0, 5, 0)),
        "doctor_abi_v4": tela_version_at_least(ver, (0, 5, 1)),
        "recommended_version": RECOMMENDED_TELA_VERSION,
        "best_version": BEST_TELA_VERSION,
        "needs_upgrade": parsed is not None and parsed < rec,
    }


def run_tela_doctor(models_dir: str = "", device: int | None = None) -> dict[str, Any]:
    """Runs `tela doctor --json --device N` for the selected GPU and merges real Windows physical + commit memory stats."""
    mem = get_host_memory_info()
    gpus = enumerate_nvidia_gpus()
    dev = get_active_gpu_device(gpus=gpus) if device is None else max(0, int(device))
    if gpus and dev >= len(gpus):
        dev = 0
    cuda_vis = os.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    tela_ver = get_tela_version()
    info: dict[str, Any] = {
        "tela_exists": TELA_EXE.is_file(),
        "tela_version": tela_ver,
        "tela_caps": compute_tela_capabilities(tela_ver),
        "abi_version": 0,
        "codec_gazer": None,
        "models_roots": [],
        "models_write_dir": models_dir or "",
        "doctor_checkpoints": [],
        "gpu_device": dev,
        "gpu_count": len(gpus),
        "cuda_visible_devices": cuda_vis,
        "gpu_name": "未检测到 NVIDIA GPU",
        "gpu_cc": 0,
        "gpu_support": "unknown",
        "cc_supported": True,
        "is_blackwell": False,
        "recommended_precision": "int4",
        "vram_total_gb": 0.0,
        "vram_free_gb": 0.0,
        "cuda_driver_version": 0,
        "cuda_runtime_version": 0,
        "max_resident_blocks": {},
        "ram_total_gb": mem["ram_total_gb"],
        "ram_avail_gb": mem["ram_avail_gb"],
        "commit_total_gb": mem["commit_total_gb"],
        "commit_avail_gb": mem["commit_avail_gb"],
        "pagefile_gb": mem["pagefile_gb"],
        "vram_tier": "mid",
        "raw_output": "",
    }
    if gpus and dev < len(gpus):
        sel = gpus[dev]
        info["gpu_name"] = sel["name"]
        info["vram_total_gb"] = sel["vram_total_gb"]
        info["vram_free_gb"] = sel["vram_free_gb"]
        info["gpu_cc"] = sel["gpu_cc"]

    comfy_fb = True
    if CONFIG_FILE.is_file():
        try:
            saved_cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved_cfg, dict):
                comfy_fb = bool(saved_cfg.get("comfyui_fallback", True))
        except Exception:
            pass
    data, raw_out = _probe_tela_doctor_json(models_dir, device=dev, comfyui_fallback=comfy_fb)
    if raw_out:
        info["raw_output"] = raw_out
    if data:
        if data.get("abi_version") is not None:
            info["abi_version"] = int(data["abi_version"])
        gpu = data.get("gpu") or {}
        host = data.get("host") or {}
        media = data.get("media") or {}
        models_block = data.get("models") or {}
        if isinstance(models_block, dict):
            if isinstance(models_block.get("roots"), list):
                info["models_roots"] = models_block["roots"]
            if models_block.get("write_dir"):
                info["models_write_dir"] = str(models_block["write_dir"])
            if isinstance(models_block.get("checkpoints"), list):
                info["doctor_checkpoints"] = models_block["checkpoints"]
        if "codec_gazer" in media:
            info["codec_gazer"] = bool(media.get("codec_gazer"))
        if gpu.get("name"):
            info["gpu_name"] = str(gpu["name"])
        if gpu.get("cc") is not None:
            info["gpu_cc"] = int(gpu["cc"])
        if gpu.get("support"):
            info["gpu_support"] = str(gpu["support"])
        if gpu.get("vram_total_mb"):
            info["vram_total_gb"] = round(float(gpu["vram_total_mb"]) / 1024.0, 1)
        if gpu.get("vram_free_mb"):
            info["vram_free_gb"] = round(float(gpu["vram_free_mb"]) / 1024.0, 1)
        if gpu.get("driver_version"):
            info["cuda_driver_version"] = int(gpu["driver_version"])
        if gpu.get("runtime_version"):
            info["cuda_runtime_version"] = int(gpu["runtime_version"])
        if isinstance(gpu.get("max_resident_blocks"), dict):
            info["max_resident_blocks"] = gpu["max_resident_blocks"]
        if host.get("ram_total_mb") and info["ram_total_gb"] <= 0:
            info["ram_total_gb"] = round(float(host["ram_total_mb"]) / 1024.0, 1)
        if host.get("ram_avail_mb") and info["ram_avail_gb"] <= 0:
            info["ram_avail_gb"] = round(float(host["ram_avail_mb"]) / 1024.0, 1)

    cc = info["gpu_cc"]
    info["cc_supported"] = cc == 0 or cc >= 86
    info["is_blackwell"] = cc >= 120
    info["recommended_precision"] = "nvfp4" if cc >= 120 else "int4"

    total_vram = info["vram_total_gb"]
    if total_vram >= 20.0:
        info["vram_tier"] = "high"
    elif total_vram >= 11.5:
        info["vram_tier"] = "mid"
    elif total_vram > 0:
        info["vram_tier"] = "low"
    with _DOCTOR_CACHE_LOCK:
        _DOCTOR_CACHE["ts"] = time.monotonic()
        _DOCTOR_CACHE["models_dir"] = models_dir
        _DOCTOR_CACHE["device"] = dev
        _DOCTOR_CACHE["data"] = dict(info)
    return info


# ==============================================================================
# Global Task Runner & Live Log Broadcaster (Single GPU Serial Queue)
# ==============================================================================
DEBUG_LOG_FILE = OUTPUT_DIR / "latest_debug.log"


def fmt_elapsed(sec: float) -> str:
    """Formats elapsed duration in seconds cleanly (e.g. 48.2 秒 / 5 分 12 秒 / 1 小时 04 分)."""
    try:
        sec = max(0.0, float(sec))
    except (TypeError, ValueError):
        return "-"
    if sec < 60:
        return f"{sec:.1f} 秒"
    total = int(round(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} 小时 {m:02d} 分"
    return f"{m} 分 {s:02d} 秒"


class TelaHudParser:
    """Stateful virtual-screen ANSI HUD parser for sfumato-ai/tela `--preview on`.

    Handles full-frame redraws (`\\x1b[NA\\r` + N lines), in-place single-row patches
    (`\\x1b[NA\\r<row>\\x1b[NB\\r` emitted by tela v0.4.x preview.cpp), Windows CRLF
    (`\\r\\n`) vs Unix LF (`\\n`) line endings, cursor hide/show delimiters
    (`\\x1b[?25l` / `\\x1b[?25h`), and pre-HUD single-line status updates (`\\r...\\x1b[K`),
    without swallowing normal log lines or wiping HUD rows.
    """

    def __init__(
        self,
        on_hud: Any,
        on_status: Any,
        on_log: Any,
        *,
        emit_interval: float = 0.08,
    ) -> None:
        self.on_hud = on_hud
        self.on_status = on_status
        self.on_log = on_log
        self.emit_interval = emit_interval
        self.in_hud = False
        self.rows: list[str] = []
        self.cursor = 0
        self.buf = ""
        self.last_emit = 0.0
        self._dirty = False
        self._cr_wrote_row = False
        self._pending_cr_log = ""

    def _write_row(self, row: str, *, advance: bool) -> None:
        if self.cursor < 0:
            self.cursor = 0
        while len(self.rows) < self.cursor:
            self.rows.append("")
        if self.cursor < len(self.rows):
            self.rows[self.cursor] = row
        else:
            self.rows.append(row)
        if advance:
            self.cursor += 1
        self._dirty = True

    def _maybe_emit(self, *, force: bool = False) -> None:
        if not self._dirty or not self.rows:
            return
        now = time.monotonic()
        if force or self.cursor >= len(self.rows) or (now - self.last_emit) >= self.emit_interval:
            self.on_hud(list(self.rows))
            self.last_emit = now
            self._dirty = False

    def _enter_hud(self) -> None:
        self.in_hud = True
        self.rows = []
        self.cursor = 0
        self._dirty = False
        self._cr_wrote_row = False
        self._pending_cr_log = ""
        self.on_status("")

    def _exit_hud(self) -> None:
        self._maybe_emit(force=True)
        self.in_hud = False
        self._cr_wrote_row = False
        self.on_status("")

    def feed_char(self, ch: str) -> None:
        if ch == "\n":
            line = self.buf
            self.buf = ""
            pending_log = self._pending_cr_log
            self._pending_cr_log = ""
            cr_wrote = self._cr_wrote_row
            self._cr_wrote_row = False

            if HUD_HIDE_CURSOR in line:
                self._enter_hud()
                line = line.replace(HUD_HIDE_CURSOR, "")
                cr_wrote = False
            m_up = HUD_UP_RE.search(line)
            if m_up:
                if not self.in_hud:
                    self.in_hud = True
                    self.on_status("")
                self.cursor = max(0, self.cursor - int(m_up.group(1)))
                line = HUD_UP_RE.sub("", line).lstrip("\r")
                cr_wrote = False
                if not line:
                    return
            has_show = HUD_SHOW_CURSOR in line
            if has_show:
                line = line.replace(HUD_SHOW_CURSOR, "")
            if self.in_hud:
                row = line.replace(HUD_EL, "").rstrip("\r")
                if cr_wrote and not row:
                    # Windows CRLF (`<row>\r\n`): `\r` already wrote this row; `\n` only advances cursor
                    self.cursor += 1
                elif row or not has_show:
                    self._write_row(row, advance=True)
                self._maybe_emit(force=has_show)
            else:
                if not line and pending_log:
                    line = pending_log
                clean_chunk = line.replace(HUD_EL, "").rstrip("\r")
                if clean_chunk.strip():
                    self.on_log(clean_chunk, preserve_ansi=True)
            if has_show:
                self._exit_hud()
            return

        if ch == "\r":
            seg = self.buf
            self.buf = ""
            self._cr_wrote_row = False
            self._pending_cr_log = ""
            if HUD_HIDE_CURSOR in seg:
                self._enter_hud()
                seg = seg.replace(HUD_HIDE_CURSOR, "")
            has_show = HUD_SHOW_CURSOR in seg
            if has_show:
                seg = seg.replace(HUD_SHOW_CURSOR, "")

            # In-place single-row patch: \x1b[NA\r<content>\x1b[NB\r
            m_up = HUD_UP_RE.search(seg)
            m_down = HUD_DOWN_RE.search(seg)
            if m_up and not m_down:
                if not self.in_hud:
                    self.in_hud = True
                    self.on_status("")
                self.cursor = max(0, self.cursor - int(m_up.group(1)))
                rest = HUD_UP_RE.sub("", seg).replace(HUD_EL, "")
                if rest:
                    self._write_row(rest, advance=False)
                    self._cr_wrote_row = True
                    self._maybe_emit(force=True)
            elif m_down and self.in_hud:
                if m_up:
                    self.cursor = max(0, self.cursor - int(m_up.group(1)))
                    seg = HUD_UP_RE.sub("", seg)
                    m_down = HUD_DOWN_RE.search(seg)
                before = seg[: m_down.start()] if m_down else seg
                row = before.replace(HUD_EL, "")
                if row:
                    self._write_row(row, advance=False)
                if m_down:
                    self.cursor = min(len(self.rows), self.cursor + int(m_down.group(1)))
                self._maybe_emit(force=True)
            elif self.in_hud:
                has_el = HUD_EL in seg
                row = seg.replace(HUD_EL, "")
                if row or has_el:
                    self._write_row(row, advance=False)
                    self._cr_wrote_row = True
                    self._maybe_emit(force=False)
            elif HUD_EL in seg:
                status_txt = seg.replace(HUD_EL, "")
                self.on_status(status_txt if status_txt.strip() else "")
            elif seg.strip():
                # Defer non-HUD text before `\r`: if followed by `\n` (Windows CRLF), emit as normal log
                self._pending_cr_log = seg

            if has_show:
                self._exit_hud()
            return

        # Any regular character cancels a pending CRLF continuation
        self._cr_wrote_row = False
        self._pending_cr_log = ""
        self.buf += ch
        if self.buf.endswith(HUD_HIDE_CURSOR):
            self.buf = self.buf[: -len(HUD_HIDE_CURSOR)]
            self._enter_hud()
        elif self.buf.endswith(HUD_SHOW_CURSOR):
            prefix = self.buf[: -len(HUD_SHOW_CURSOR)].replace(HUD_EL, "")
            self.buf = ""
            if self.in_hud and prefix:
                self._write_row(prefix, advance=True)
            self._exit_hud()
        elif not self.in_hud and self.buf.endswith(HUD_EL):
            status_txt = self.buf[: -len(HUD_EL)]
            self.on_status(status_txt if status_txt.strip() else "")
            self.buf = ""

    def feed(self, text: str) -> None:
        for ch in text:
            self.feed_char(ch)

    def flush(self) -> None:
        rem = self.buf or self._pending_cr_log
        self.buf = ""
        self._pending_cr_log = ""
        self._cr_wrote_row = False
        if rem.strip():
            if self.in_hud:
                self._write_row(rem.replace(HUD_EL, ""), advance=True)
            else:
                self.on_log(rem.replace(HUD_EL, ""), preserve_ansi=True)
        self._maybe_emit(force=True)


_HUD_MILESTONE_RE = re.compile(
    r"\b(step\s+\d+/\d+|done\s+\d+/\d+|encode|decode|calibrate|loading)\b",
    re.IGNORECASE,
)


class TaskManager:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.task_type = ""
        self.title = ""
        self.progress_text = ""
        self.last_result: dict[str, Any] | None = None
        self.last_error: str = ""
        self.started_at: float = 0.0
        self.elapsed_sec: float = 0.0
        self.proc: subprocess.Popen[str] | None = None
        self.cancel_flag = False
        self.history: deque[str] = deque(maxlen=2000)
        self.hud_lines: list[str] = []
        self.hud_status: str = ""
        self._last_hud_milestone: str = ""
        self.subscribers: list[queue.Queue[dict[str, Any]]] = []

    def _record_hud_milestone(self, plain: str) -> None:
        cleaned = " ".join((plain or "").split())
        if not cleaned:
            return
        m = _HUD_MILESTONE_RE.search(cleaned)
        if not m:
            return
        key = m.group(1).lower()
        if key != self._last_hud_milestone:
            self._last_hud_milestone = key
            self.log(f"[Tela] {cleaned[:160]}")

    def _broadcast(self, payload: dict[str, Any]) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass

    def update_hud(self, lines: list[str]) -> None:
        self.hud_lines = list(lines)
        for raw_ln in lines:
            plain = ANSI_RE.sub("", raw_ln).replace("▀", "").strip()
            if plain and _HUD_MILESTONE_RE.search(plain):
                self.progress_text = plain[:140]
                QUEUE_CTRL.update_active_progress(self.progress_text)
                self._record_hud_milestone(plain)
                break
        self._broadcast({"hud_lines": self.hud_lines})

    def update_hud_status(self, raw_line: str) -> None:
        self.hud_status = raw_line
        plain = ANSI_RE.sub("", raw_line).strip()
        if plain:
            self.progress_text = plain[:140]
            QUEUE_CTRL.update_active_progress(self.progress_text)
            self._record_hud_milestone(plain)
        self._broadcast({"hud_status": self.hud_status})

    def _append_log_line(self, line: str, preserve_ansi: bool = False, raw_msg: str = "") -> None:
        self.history.append(line)
        try:
            with open(DEBUG_LOG_FILE, "a", encoding="utf-8") as lf:
                lf.write(line + "\n")
        except OSError:
            pass
        payload: dict[str, Any] = {"line": line}
        if preserve_ansi and "\x1b[" in raw_msg:
            prefix = line[: len(line) - len(ANSI_RE.sub("", raw_msg).rstrip("\r\n"))]
            payload["ansi"] = f"{prefix}{raw_msg.rstrip(chr(13) + chr(10))}"
        self._broadcast(payload)

    def log(self, msg: str, is_progress_cr: bool = False, preserve_ansi: bool = False) -> None:
        clean = ANSI_RE.sub("", msg).rstrip("\r\n")
        if not clean.strip():
            return
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        prefix = f"[{ts}] [进度] " if is_progress_cr else f"[{ts}] "
        line = f"{prefix}{clean}"
        self.progress_text = clean[:140]
        QUEUE_CTRL.update_active_progress(self.progress_text)
        self._append_log_line(line, preserve_ansi=preserve_ansi, raw_msg=msg)
        low = clean.lower()
        if "context windowing enabled" in low:
            self._append_log_line(
                f"{prefix}⚠ 提示：tela 引擎因显存预算上限自动切分了时间窗，建议提高显存预设、减少参考图或降低分辨率，或用 || 分段写作避免重复。"
            )
        elif "using the full prompt for all" in low or "last beat will repeat" in low:
            self._append_log_line(
                f"{prefix}⚠ 提示：当前时间窗数多于 || 提示词段数，多出窗口将复用原提示词；长视频建议用 || 拆分各段剧情。"
            )

    def _begin_task_runtime(self, task_type: str, title: str) -> None:
        with self.lock:
            self.running = True
            self.task_type = task_type
            self.title = title
            self.progress_text = "正在启动..."
            self.last_error = ""
            self.last_result = None
            self.started_at = time.monotonic()
            self.elapsed_sec = 0.0
            self.cancel_flag = False
            self.history.clear()
            self.hud_lines = []
            self.hud_status = ""
            self._last_hud_milestone = ""
            self._broadcast({"clear_hud": True})
            try:
                DEBUG_LOG_FILE.write_text(
                    f"=== Tela Studio v{STUDIO_VERSION} Debug Log ({datetime.datetime.now().isoformat()}) ===\n",
                    encoding="utf-8",
                )
            except OSError:
                pass

    def run_queued_render(self, item: dict[str, Any]) -> dict[str, Any]:
        """Execute one queued creative render task synchronously inside BatchQueueController's pump thread."""
        title = str(item.get("title") or "渲染任务")
        kind = str(item.get("kind") or "generate")
        target_fn = item.get("_fn")
        target_args = item.get("_args") or ()
        self._begin_task_runtime("generate", title)
        self._broadcast({"queue_event": "start", "task_id": item.get("id", ""), "title": title})
        self.log(f"▶ 开始任务：{title} (类型={kind})")
        self.log(f"[调试信息] Python={sys.executable} | 工作目录={ROOT_DIR}")
        status = "done"
        try:
            res = target_fn(*target_args)
            if self.cancel_flag:
                status = "canceled"
                self.last_error = "任务已手动取消"
                self.log("⏹ 任务已由用户手动取消。")
            else:
                self.last_result = res or {"ok": True}
                self.log(f"✅ 任务完成：{title}")
        except RuntimeError as exc:
            status = "canceled" if self.cancel_flag else "failed"
            self.last_error = "任务已手动取消" if self.cancel_flag else str(exc)
            self.log(f"❌ 任务未完成：{self.last_error}")
        except Exception as exc:
            status = "canceled" if self.cancel_flag else "failed"
            self.last_error = "任务已手动取消" if self.cancel_flag else str(exc)
            self.log(f"❌ 程序内部异常：{self.last_error}")
            for tb_line in traceback.format_exc().splitlines():
                if tb_line.strip():
                    self.log(f"  [Traceback] {tb_line}")
        finally:
            with self.lock:
                self.proc = None
                self.running = False
                if self.started_at:
                    self.elapsed_sec = round(time.monotonic() - self.started_at, 1)
                elapsed_text = fmt_elapsed(self.elapsed_sec)
                if self.last_error:
                    self.progress_text = f"总耗时 {elapsed_text} · 已中止"
                else:
                    self.progress_text = f"总耗时 {elapsed_text}"
        return {
            "status": status,
            "result": self.last_result,
            "error": self.last_error,
            "elapsed_sec": self.elapsed_sec,
            "elapsed_text": fmt_elapsed(self.elapsed_sec),
            "progress_text": self.progress_text,
        }

    def start_task(self, task_type: str, title: str, target_fn, *args) -> None:
        """Exclusive entry point for system maintenance tasks (env_fix / download / quantize / update)."""
        try:
            QUEUE_CTRL.acquire_system_task(title)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        with self.lock:
            if self.running:
                QUEUE_CTRL.release_system_task()
                raise HTTPException(status_code=409, detail=f"当前正在执行任务：{self.title}，请等待完成或先点击停止。")
        self._begin_task_runtime(task_type, title)

        def wrapper() -> None:
            self.log(f"▶ 开始任务：{title} (类型={task_type})")
            self.log(f"[调试信息] Python={sys.executable} | 工作目录={ROOT_DIR}")
            try:
                res = target_fn(*args)
                if self.cancel_flag:
                    self.last_error = "任务已手动取消"
                    self.log("⏹ 任务已由用户手动取消。")
                else:
                    self.last_result = res or {"ok": True}
                    self.log(f"✅ 任务完成：{title}")
            except RuntimeError as exc:
                self.last_error = str(exc)
                self.log(f"❌ 任务未完成：{exc}")
            except Exception as exc:
                self.last_error = str(exc)
                self.log(f"❌ 程序内部异常：{exc}")
                for tb_line in traceback.format_exc().splitlines():
                    if tb_line.strip():
                        self.log(f"  [Traceback] {tb_line}")
            finally:
                with self.lock:
                    self.proc = None
                    self.running = False
                    if self.started_at:
                        self.elapsed_sec = round(time.monotonic() - self.started_at, 1)
                    if self.last_error:
                        self.progress_text = f"总耗时 {fmt_elapsed(self.elapsed_sec)} · 已中止"
                    else:
                        self.progress_text = f"总耗时 {fmt_elapsed(self.elapsed_sec)}"
                QUEUE_CTRL.release_system_task()

        threading.Thread(target=wrapper, daemon=True).start()

    def run_cmd(
        self,
        cmd: list[str],
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        capture_tela_hud: bool = False,
    ) -> int:
        if self.cancel_flag:
            raise RuntimeError("任务已取消")
        work_cwd = cwd or BIN_DIR
        cmd_display = " ".join(f'"{c}"' if (" " in c and not c.startswith('"')) else c for c in cmd)
        self.log(f"[CMD] {cmd_display}")
        if env:
            env_summary = ", ".join(f"{k}={v}" for k, v in env.items() if v != "")
            if env_summary:
                self.log(f"[ENV] {env_summary}")

        merged_env = dict(os.environ)
        merged_env["PYTHONUNBUFFERED"] = "1"
        merged_env["PYTHONIOENCODING"] = "utf-8"
        merged_env["NO_COLOR"] = "1"
        merged_env["PIP_PROGRESS_BAR"] = "on"
        merged_env["TQDM_MININTERVAL"] = "1.0"
        if env:
            for k, v in env.items():
                if v == "":
                    merged_env.pop(k, None)
                else:
                    merged_env[k] = v

        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        if capture_tela_hud:
            proc = subprocess.Popen(
                cmd,
                cwd=str(work_cwd),
                env=merged_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=creationflags,
            )
            assert proc.stdout is not None
            stream = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline="")
        else:
            proc = subprocess.Popen(
                cmd,
                cwd=str(work_cwd),
                env=merged_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            assert proc.stdout is not None
            stream = proc.stdout
        with self.lock:
            self.proc = proc

        buf = ""
        last_cr_emit = 0.0
        hud_parser = (
            TelaHudParser(
                on_hud=self.update_hud,
                on_status=self.update_hud_status,
                on_log=self.log,
            )
            if capture_tela_hud
            else None
        )
        while True:
            ch = stream.read(1)
            if not ch:
                if hud_parser is not None:
                    hud_parser.flush()
                elif buf.strip():
                    self.log(buf, preserve_ansi=False)
                break

            if hud_parser is not None:
                hud_parser.feed_char(ch)
            else:
                if ch == "\n":
                    if buf.strip():
                        self.log(buf, is_progress_cr=False)
                    buf = ""
                elif ch == "\r":
                    now = time.monotonic()
                    if buf.strip() and (now - last_cr_emit >= 0.9 or "100%" in buf):
                        self.log(buf, is_progress_cr=True)
                        last_cr_emit = now
                    buf = ""
                else:
                    buf += ch

            if self.cancel_flag and proc.poll() is None:
                proc.terminate()
                break

        if capture_tela_hud and self.hud_lines:
            summary_parts = [ANSI_RE.sub("", ln).replace("▀", "").strip() for ln in self.hud_lines]
            summary_parts = [s for s in summary_parts if s]
            if summary_parts:
                try:
                    with open(DEBUG_LOG_FILE, "a", encoding="utf-8") as lf:
                        lf.write("[TELA HUD SUMMARY]\n" + "\n".join(summary_parts) + "\n")
                except OSError:
                    pass

        rc = proc.wait()
        self.log(f"[EXIT] 子进程退出码: {rc}")
        with self.lock:
            self.proc = None
        return rc

    def last_tela_error(self) -> str:
        """Finds the actual `tela:` error line, ignoring `[tela:perf]` timing lines."""
        for line in reversed(self.history):
            if "[tela:perf]" in line:
                continue
            m = re.search(r"(?:^|\s)tela:\s*(.+)$", line)
            if m:
                return m.group(1).strip()
        return ""

    def cancel(self) -> None:
        self.cancel_flag = True
        with self.lock:
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.terminate()
                except Exception:
                    pass


TASKS = TaskManager()
TASK_HISTORY = TaskHistoryStore(TASK_HISTORY_FILE, max_items=500)
QUEUE_CTRL = BatchQueueController(
    history_store=TASK_HISTORY,
    run_render_item=TASKS.run_queued_render,
    on_queue_change=lambda snap: TASKS._broadcast({"queue_updated": True, "queue": snap}),
    max_remote_pending=20,
)
MCP_SERVER = McpServerManager()
app = FastAPI(title="Tela Studio", version=STUDIO_VERSION)
app.mount("/outputs", StaticFiles(directory=str(OUTPUT_DIR)), name="outputs")
app.mount("/static", StaticFiles(directory=str(STUDIO_DIR / "static")), name="static")


# ==============================================================================
# Media Probing, Frame/Size Grid & CLI Flag Resolution
# ==============================================================================
def probe_media_file(file_path: Path) -> dict[str, Any]:
    ffprobe = find_tool("ffprobe")
    res: dict[str, Any] = {
        "width": 0,
        "height": 0,
        "duration": 0.0,
        "fps": 24.0,
        "has_audio": False,
        "suggested_aspect": "9:16",
        "suggested_size": "736x1312",
    }
    if not ffprobe or not file_path.is_file():
        return res
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        data = json.loads(proc.stdout or "{}")
        for st in data.get("streams", []):
            ctype = st.get("codec_type")
            if ctype == "video" and res["width"] == 0:
                res["width"] = int(st.get("width") or 0)
                res["height"] = int(st.get("height") or 0)
                r_fps = st.get("r_frame_rate", "24/1")
                if "/" in r_fps:
                    num, den = r_fps.split("/", 1)
                    if float(den) > 0:
                        res["fps"] = round(float(num) / float(den), 2)
            elif ctype == "audio":
                res["has_audio"] = True
        dur = data.get("format", {}).get("duration")
        if dur:
            res["duration"] = round(float(dur), 2)

        w, h = res["width"], res["height"]
        if w > 0 and h > 0:
            ratio = w / h
            if ratio >= 1.55:
                res["suggested_aspect"] = "16:9"
                res["suggested_size"] = VIDEO_SIZE_MAP["0.98"]["16:9"]
            elif ratio >= 1.15:
                res["suggested_aspect"] = "4:3"
                res["suggested_size"] = VIDEO_SIZE_MAP["0.98"]["4:3"]
            elif ratio <= 0.65:
                res["suggested_aspect"] = "9:16"
                res["suggested_size"] = VIDEO_SIZE_MAP["0.98"]["9:16"]
            elif ratio <= 0.88:
                res["suggested_aspect"] = "3:4"
                res["suggested_size"] = VIDEO_SIZE_MAP["0.98"]["3:4"]
            else:
                res["suggested_aspect"] = "1:1"
                res["suggested_size"] = VIDEO_SIZE_MAP["0.98"]["1:1"]
    except Exception:
        pass
    return res


def align32(val: int) -> int:
    return max(256, int(round(val / 32.0)) * 32)


def seconds_to_h3_frames(sec: float) -> int:
    """Snaps any positive duration (including decimals like 2.5s) @ 24fps onto MiniMax-H3's nearest 17k+5 frame grid."""
    s = max(0.5, float(sec))
    k = max(1, int(round((s * 24.0 - 5.0) / 17.0)))
    return 17 * k + 5


def snap_h3_window_frames(raw_frames: int) -> int:
    """Snaps context window frames onto MiniMax-H3's 17k+5 5-token phase grid (min 73 = 17*4+5)."""
    k = max(4, int(round((int(raw_frames or 141) - 5) / 17.0)))
    return 17 * k + 5


def snap_h3_window_overlap(raw_overlap: int, window_frames: int) -> int:
    """Snaps context window overlap onto MiniMax-H3's 17j+5 phase grid (min 22, stride = wf-wo = 17m >= 17)."""
    max_j = max(1, (window_frames - 5) // 17 - 1)
    j = max(1, min(max_j, int(round((int(raw_overlap or 39) - 5) / 17.0))))
    return 17 * j + 5


def count_h3_windows(frames: int, window_frames: int, window_overlap: int) -> int:
    """Exact MiniMax-H3 MultiDiffusion window count for (frames, wf, wo)."""
    if frames <= window_frames:
        return 1
    stride = max(17, window_frames - window_overlap)
    return 1 + int(math.ceil((frames - window_frames) / float(stride)))


def count_prompt_window_beats(prompt: str) -> int:
    """Counts explicit Tela MultiDiffusion window beats separated by '||'."""
    if not prompt or "||" not in prompt:
        return 1
    parts = [p.strip() for p in prompt.split("||") if p.strip()]
    return max(1, len(parts))


MAX_SAFE_SINGLE_PASS_SECONDS = 22.0
MAX_RECOMMENDED_WINDOW_FRAMES = 209  # 17*12 + 5 (~8.7s per window)
HARD_SINGLE_WINDOW_FRAMES = 532      # ~22.1s temporal RoPE limit


def ceil_h3_window_frames(frames: int) -> int:
    """Returns smallest valid MiniMax-H3 17k+5 window size >= frames to lock true single-pass mode."""
    k = max(4, int(math.ceil(max(0, int(frames) - 5) / 17.0)))
    return 17 * k + 5


def recommend_long_video_beats(
    seconds: float,
    window_frames: int = MAX_RECOMMENDED_WINDOW_FRAMES,
    window_overlap: int = 39,
) -> int:
    """Recommends non-repeating || beat count so long videos (>22s) fit safe <=8.7s context windows."""
    sec = float(seconds or 5.0)
    if sec <= MAX_SAFE_SINGLE_PASS_SECONDS:
        return 1
    frames = seconds_to_h3_frames(sec)
    wf = snap_h3_window_frames(min(MAX_RECOMMENDED_WINDOW_FRAMES, max(141, int(window_frames or MAX_RECOMMENDED_WINDOW_FRAMES))))
    wo = snap_h3_window_overlap(int(window_overlap or 39), wf)
    return max(2, count_h3_windows(frames, wf, wo))


def estimate_tela_single_pass_gb(
    mp_val: float,
    frames: int,
    ref_img_count: int = 0,
    has_video_ref: bool = False,
) -> float:
    """Mirrors tela.exe's internal context-window threshold estimate (GiB)."""
    patch_per_step = max(16.0, float(mp_val or 0.98) * 977.0)
    t_chunks = max(4, (max(73, int(frames)) - 5) // 17)
    total_t = 5 * t_chunks + 2
    vid_tok = (total_t + 1) * patch_per_step
    rcnt = max(0, int(ref_img_count or 0))
    ref_tok = rcnt * (760 if rcnt <= 1 else 620) + (320 if has_video_ref else 0) + 256
    eff_tok = vid_tok + 3.0 * ref_tok
    return round(2.91 + (eff_tok * 79_872.0) / (1024.0 ** 3), 1)


def compute_window_for_beats(frames: int, n_beats: int, default_overlap: int = 39) -> tuple[int, int]:
    """Computes MiniMax-H3 17k+5 (window_frames, window_overlap) so Tela creates exactly n_beats unbroken windows."""
    if n_beats <= 1 or frames <= 73:
        wf = snap_h3_window_frames(max(73, frames))
        return wf, snap_h3_window_overlap(default_overlap, wf)

    total_k = max(4, (frames - 5) // 17)
    pref_o = max(1, (snap_h3_window_overlap(default_overlap, frames) - 5) // 17)
    o_candidates = [pref_o] + [o for o in (2, 1, 3) if o != pref_o]

    for overlap_k in o_candidates:
        w_start = max(4, overlap_k + 1, int(math.ceil((total_k + (n_beats - 1) * overlap_k) / float(n_beats))))
        for win_k in (w_start, w_start - 1, w_start + 1):
            if win_k < max(4, overlap_k + 1):
                continue
            wf = 17 * win_k + 5
            wo = 17 * overlap_k + 5
            if count_h3_windows(frames, wf, wo) == n_beats:
                return wf, wo

    overlap_k = 1
    win_k = max(4, int(math.ceil((total_k + (n_beats - 1) * overlap_k) / float(n_beats))))
    wf = 17 * win_k + 5
    wo = snap_h3_window_overlap(17 * overlap_k + 5, wf)
    return wf, wo


_WIN_LABEL_RE = re.compile(
    r"(?:第\s*[一二三四五六七八九十\d]+\s*窗|窗口\s*[一二三四五六七八九十\d]+|window\s*\d+)",
    re.IGNORECASE,
)
_SHOT_LABEL_RE = re.compile(
    r"(?:第\s*[一二三四五六七八九十\d]+\s*[镜幕段]|镜头\s*[一二三四五六七八九十\d]+|shot\s*\d+)",
    re.IGNORECASE,
)


def _detect_requested_window_beats(text: str, seconds: float, explicit_beats: int = 1) -> int:
    """Determines whether multi-window || beats are needed (explicit markers or duration > 22s)."""
    if int(explicit_beats or 1) >= 2:
        return int(explicit_beats)
    s = (text or "").strip()
    if "||" in s:
        return count_prompt_window_beats(s)
    win_hits = {m.group(0).lower().replace(" ", "") for m in _WIN_LABEL_RE.finditer(s)}
    if len(win_hits) >= 2:
        return len(win_hits)
    sec = float(seconds or 5.0)
    if sec > 15.0:
        shot_hits = {m.group(0).lower().replace(" ", "") for m in _SHOT_LABEL_RE.finditer(s)}
        if len(shot_hits) >= 2:
            return len(shot_hits)
    if sec > MAX_SAFE_SINGLE_PASS_SECONDS:
        return recommend_long_video_beats(sec)
    return 1


def _analyze_video_window_safety(
    req: Any,
    cfg: dict[str, Any],
    vplan: dict[str, Any],
    frames: int,
    tw: int,
    th: int,
    use_window: bool,
    vram_gb: float,
) -> dict[str, Any]:
    """Analyzes multi-ref / long-duration window safety and computes explicit single-pass lock frames."""
    submode = (getattr(req, "video_submode", "standard") or "standard").strip().lower()
    is_shots = submode == "shots"
    is_inpaint = submode == "inpaint" or bool((getattr(req, "canvas_path", "") or "").strip())
    ref_items = [str(it).strip() for it in (getattr(req, "ref_items", None) or []) if str(it).strip()]
    vid_cnt = sum(1 for it in ref_items if it.lower().endswith((".mp4", ".mov", ".mkv", ".webm", ".avi")))
    if submode == "multiref":
        img_cnt = max(0, len(ref_items) - vid_cnt)
    elif submode == "fl2va":
        img_cnt = int(bool((getattr(req, "first_frame", "") or "").strip())) + int(bool((getattr(req, "last_frame", "") or "").strip()))
    elif submode == "standard":
        img_cnt = 1 if ((getattr(req, "ref_image", "") or "").strip() or (getattr(req, "first_frame", "") or "").strip()) else 0
    else:
        img_cnt = 0
    has_multi_video = submode == "multiref" and vid_cnt >= 2
    prompt_beats = count_prompt_window_beats(getattr(req, "prompt", "") or "")
    dur = frames / 24.0
    policy = str(cfg.get("vram_policy", "auto") or "auto")
    eff_cli_budget_gb = resolve_effective_vram_budget_gb(vram_gb, policy, vplan.get("vram_budget", ""))
    extra_tokens = parse_extra_cli_args(getattr(req, "extra_args", "") or "")
    has_explicit_wf_flag = any(tok == "--window-frames" for tok in extra_tokens)
    has_explicit_budget_flag = any(tok == "--vram-budget" for tok in extra_tokens)
    mp_val = (tw * th) / 1_000_000.0
    est_tela_sp_gb = estimate_tela_single_pass_gb(mp_val, frames, img_cnt, vid_cnt > 0)
    tela_would_auto_window = bool(eff_cli_budget_gb > 0 and est_tela_sp_gb > eff_cli_budget_gb + 0.1)
    can_lock_single_pass = bool(
        not use_window
        and not is_shots
        and not is_inpaint
        and not has_multi_video
        and not has_explicit_wf_flag
        and frames > 22
        and dur <= MAX_SAFE_SINGLE_PASS_SECONDS
        and prompt_beats <= 1
        and not vplan.get("stream_floor_tight")
        and not vplan.get("commit_tight")
    )
    single_pass_lock_wf = (
        ceil_h3_window_frames(frames)
        if (can_lock_single_pass and (eff_cli_budget_gb > 0 or has_explicit_budget_flag))
        else 0
    )
    return {
        "submode": submode,
        "is_shots": is_shots,
        "is_inpaint": is_inpaint,
        "vid_cnt": vid_cnt,
        "img_cnt": img_cnt,
        "has_multi_video": has_multi_video,
        "prompt_beats": prompt_beats,
        "dur": dur,
        "eff_cli_budget_gb": eff_cli_budget_gb,
        "est_tela_sp_gb": est_tela_sp_gb,
        "tela_would_auto_window": tela_would_auto_window,
        "has_explicit_wf_flag": has_explicit_wf_flag,
        "can_lock_single_pass": can_lock_single_pass,
        "single_pass_lock_wf": single_pass_lock_wf,
    }


PIKA_6STEP_KNOTS = "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0"
CZX_15STEP_KNOTS = "1,0.99,0.975,0.95,0.915,0.87,0.81,0.735,0.645,0.545,0.435,0.325,0.22,0.13,0.055,0"
VIGGLE_SWAP_KNOTS = "1.0,0.990476,0.965243,0.923077,0.8,0.631579,0.0"
VIGGLE_EDIT_KNOTS = "1.0,0.983607,0.96,0.923077,0.857143,0.705882,0.0"


def infer_ckpt_precision(ckpt: str) -> str:
    low = (ckpt or "").lower()
    if "nvfp4" in low:
        return "nvfp4"
    if "int4" in low or "w4a4" in low or "w4a8" in low:
        return "int4"
    if "bf16" in low:
        return "bf16"
    return "int8"


def infer_ckpt_role(ckpt: str) -> str:
    low = (ckpt or "").lower()
    if "viggle" in low or "remake" in low:
        return "remake_edit" if "edit" in low else "remake_swap"
    if "image" in low:
        return "image"
    if "ref2va" in low or "ref2v" in low or "singularity" in low:
        return "ref2va"
    return "fl2va"


def parse_and_validate_pins(raw_pins: str) -> tuple[list[int], str]:
    """Parses comma/space separated non-negative frame indices for `--pins`."""
    cleaned = (raw_pins or "").strip()
    if not cleaned or cleaned.lower() == "off":
        return [], ""
    parts = [p.strip() for p in re.split(r"[\s,，]+", cleaned) if p.strip()]
    vals: list[int] = []
    seen: set[int] = set()
    for p in parts:
        if not re.fullmatch(r"\d+", p):
            return [], f"关键帧号 (--pins) 必须为非负整数列表（例如 12,184），发现无效项：{p}"
        n = int(p)
        if n in seen:
            return [], f"关键帧号 (--pins) 包含重复帧号：{n}"
        seen.add(n)
        vals.append(n)
    return vals, ""


def infer_lora_family(lora: str) -> str:
    low = (lora or "").strip().lower()
    if low in ("", "none", "auto"):
        return low or "none"
    if "codecopsd" in low:
        return "codecopsd"
    if "dwd" in low or "pi_h3" in low:
        return "dwd"
    if "fl2v_turbo_8step" in low or "lightx2v" in low:
        return "lightx2v"
    if "pika" in low:
        return "pika_8step" if "8step" in low else "pika"
    return "style"


_ACCEL_LORA_FAMILIES = {"lightx2v", "pika", "pika_8step"}


def is_accel_lora(name: str) -> bool:
    """Only distilled/acceleration LoRAs may be auto-selected; style LoRAs are never auto-attached."""
    return infer_lora_family(name) in _ACCEL_LORA_FAMILIES


def infer_lora_role(lora: str) -> str:
    low = (lora or "").strip().lower()
    if low in ("", "none", "auto"):
        return "any"
    if "codecopsd" in low:
        return "codecopsd"
    if "dwd" in low or "pi_h3" in low:
        return "dwd_adapter"
    if "fl2v" in low:
        return "fl2va"
    if "ref2v" in low:
        return "ref2va"
    return "any"


def resolve_video_size(aspect: str, mp: str, fallback_size: str = "") -> str:
    """Resolves official aspect x MP (0.4/0.5/0.7/0.98/1.5/2.0) to exact 32-multiple WxH."""
    mp_key = (mp or "").strip().lower().replace("mp", "")
    asp_key = (aspect or "").strip()
    if mp_key in VIDEO_SIZE_MAP and asp_key in VIDEO_SIZE_MAP[mp_key]:
        return VIDEO_SIZE_MAP[mp_key][asp_key]
    if fallback_size and "x" in fallback_size.lower():
        try:
            ws, hs = fallback_size.lower().split("x", 1)
            return f"{align32(int(ws))}x{align32(int(hs))}"
        except Exception:
            pass
    return VIDEO_SIZE_MAP["0.98"]["16:9"]


def validate_knots_csv(raw_knots: str) -> str:
    """Validates strictly decreasing sigma knots in [0.0, 1.0] with >= 2 points."""
    cleaned = (raw_knots or "").strip()
    if not cleaned:
        return ""
    parts = [p.strip() for p in re.split(r"[\s,，]+", cleaned) if p.strip()]
    if len(parts) < 2:
        raise RuntimeError("手动 Sigmas (--knots) 至少需要 2 个递减数值（例如 1.0, 0.5, 0.0）。")
    vals: list[float] = []
    for p in parts:
        try:
            v = float(p)
        except ValueError as exc:
            raise RuntimeError(f"手动 Sigmas 包含无效数字：{p}") from exc
        if v < 0.0 or v > 1.0:
            raise RuntimeError(f"手动 Sigmas 数值必须在 [0, 1] 范围内，发现越界值：{v}")
        if vals and v >= vals[-1]:
            raise RuntimeError(f"手动 Sigmas 必须严格递减（{vals[-1]} 之后不能出现 {v}）。")
        vals.append(v)
    return ",".join(f"{v:g}" for v in vals)


def parse_extra_cli_args(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    try:
        tokens = shlex.split(raw.strip(), posix=False)
    except Exception:
        tokens = raw.strip().split()
    out: list[str] = []
    for tok in tokens:
        if len(tok) >= 2 and ((tok[0] == '"' and tok[-1] == '"') or (tok[0] == "'" and tok[-1] == "'")):
            out.append(tok[1:-1])
        else:
            out.append(tok)
    return out


def resolve_auto_checkpoint_and_lora(
    models_dir: str,
    requested_ckpt: str,
    requested_lora: str,
    prefer_role: str,  # "ref2va" | "fl2va" | "image"
    gpu_cc: int = 0,
    *,
    prefer_precision: str = "",
    allow_missing_for_preview: bool = False,
    extra_roots: list[Path] | None = None,
) -> tuple[str, str]:
    """Resolves 'auto' checkpoint/LoRA while 100% respecting any explicit user selection."""
    scan = scan_models_directory(Path(models_dir) if models_dir else None, gpu_cc=gpu_cc, extra_roots=extra_roots)
    dits = scan.get("available_dit", [])
    loras = scan.get("available_loras", [])

    def _pick_dit(role: str) -> str:
        cands = [d for d in dits if d["role"] == role]
        if prefer_precision:
            p_hit = next((d["filename"] for d in cands if d.get("precision") == prefer_precision), "")
            if p_hit:
                return p_hit
        return cands[0]["filename"] if cands else ""

    if not requested_ckpt or requested_ckpt == "auto":
        if prefer_role == "fl2va":
            picked = _pick_dit("fl2va") or _pick_dit("ref2va")
        elif prefer_role == "ref2va":
            picked = _pick_dit("ref2va") or _pick_dit("fl2va")
        elif prefer_role == "remake_swap":
            picked = _pick_dit("remake_swap")
        elif prefer_role == "remake_edit":
            picked = _pick_dit("remake_edit")
        else:
            picked = _pick_dit("image") or _pick_dit("ref2va") or _pick_dit("fl2va") or (dits[0]["filename"] if dits else "")
        final_ckpt = picked
    else:
        final_ckpt = requested_ckpt

    if not final_ckpt:
        if allow_missing_for_preview:
            fallback_map = {
                "fl2va": "minimax-h3-fl2va-nvfp4.safetensors" if gpu_cc >= 120 else "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
                "ref2va": "minimax-h3-ref2va-nvfp4.safetensors" if gpu_cc >= 120 else "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
                "remake_swap": "viggle_remake_swap_pruned_int8_convrot.safetensors",
                "remake_edit": "viggle_remake_edit_pruned_int8_convrot.safetensors",
                "image": "minimax-h3-image-nvfp4.safetensors" if gpu_cc >= 120 else "minimax-h3-image-int4.safetensors",
            }
            final_ckpt = fallback_map.get(prefer_role, fallback_map["fl2va"])
        elif prefer_role in ("remake_swap", "remake_edit"):
            need_name = "viggle_remake_edit_pruned_int8_convrot.safetensors" if prefer_role == "remake_edit" else "viggle_remake_swap_pruned_int8_convrot.safetensors"
            raise RuntimeError(f"未检测到 Viggle Remake 底座 ({need_name})，请先在顶部『模型管家』下载 Viggle Remake 模型。")
        else:
            raise RuntimeError("未检测到可用的 MiniMax-H3 主模型，请先在顶部『模型管家』下载或关联 ComfyUI 目录。")

    if prefer_role in ("remake_swap", "remake_edit") or infer_ckpt_role(final_ckpt) in ("remake_swap", "remake_edit"):
        return final_ckpt, "none"

    req_lora = (requested_lora or "auto").strip()
    if req_lora == "auto_lightx2v":
        matched = next((l["filename"] for l in loras if "fl2v_turbo_8step" in l["filename"].lower()), "")
        if not matched:
            matched = next((l["filename"] for l in loras if l["role"] == "fl2va" and is_accel_lora(l["filename"])), "")
        final_lora = matched or "none"
    elif req_lora == "auto_pika":
        role_want = "fl2va" if "fl2va" in final_ckpt.lower() else "ref2va"
        matched = next(
            (l["filename"] for l in loras if "pika" in l["filename"].lower() and l["role"] == role_want),
            "",
        )
        if not matched:
            matched = next((l["filename"] for l in loras if l["role"] == role_want and is_accel_lora(l["filename"])), "")
        final_lora = matched or "none"
    elif not req_lora or req_lora == "auto":
        ckpt_low = final_ckpt.lower()
        if "image" in ckpt_low:
            final_lora = "none"
        elif "fl2va" in ckpt_low:
            matched = next((l["filename"] for l in loras if "fl2v_turbo_8step" in l["filename"].lower()), "")
            if not matched:
                matched = next((l["filename"] for l in loras if l["role"] == "fl2va" and is_accel_lora(l["filename"])), "")
            final_lora = matched or "none"
        else:
            if prefer_role == "fl2va":
                final_lora = "none"
            else:
                matched = next((l["filename"] for l in loras if l["role"] == "ref2va" and is_accel_lora(l["filename"])), "")
                final_lora = matched or "none"
    else:
        final_lora = req_lora

    return final_ckpt, final_lora


def resolve_dwd_adapter(models_dir: str, requested_dwd: str, gpu_cc: int = 0) -> str:
    raw = (requested_dwd or "").strip()
    if not raw or raw.lower() == "none":
        return ""
    if raw.lower() == "auto_pih3":
        scan = scan_models_directory(Path(models_dir) if models_dir else None, gpu_cc=gpu_cc)
        dwds = scan.get("available_dwd_adapters", [])
        return dwds[0]["filename"] if dwds else ""
    return raw


def _format_lora_spec(lora_file: str, strength: float, lora_mode: str, is_lowbit_ckpt: bool) -> str:
    s = max(0.0, min(2.0, float(strength if strength is not None else 1.0)))
    mode = (lora_mode or "auto").strip().lower()
    # Hard engine rule (tela.dll): pre-quantized NVFP4/INT4 checkpoints NEVER support :fold
    if is_lowbit_ckpt:
        return f"{lora_file}:{s:g}:branch"
    if mode == "branch":
        return f"{lora_file}:{s:g}:branch"
    if mode == "fold":
        return f"{lora_file}:{s:g}:fold"
    if mode == "ref":
        return f"{lora_file}:{s:g}:ref"
    return f"{lora_file}:{s:g}"


def select_quant_and_lora_flags(
    checkpoint: str,
    lora_file: str,
    vram_total_gb: float,
    vram_policy: str,
    *,
    gpu_cc: int = 0,
    text_int4: bool = False,
    text_quant: str = "auto",
    gpu_limit: int = 0,
    dit_quant: str = "auto",
    attn_quant: str = "auto",
    vae_enc_quant: str = "auto",
    vae_dec_quant: str = "auto",
    cuda_graph: str = "auto",
    ref_vlm_drop: str = "auto",
    ref_cache: str = "off",
    remake_mode: str = "",  # "" | "viggle_swap" | "viggle_edit"
    pins_csv: str = "",
    keyframe_until: float = 0.9,
    lora_strength: float = 1.0,
    lora_mode: str = "auto",
    lora2_file: str = "",
    lora2_strength: float = 1.0,
    dwd_adapter: str = "",
    steps: int = 0,
    sampler: str = "auto",
    cfg: float = 1.0,
    shift: str = "",
    knots: str = "",
    spark_mode: str = "auto",
    spark_tau: float | None = None,
    spark_warmup: float | None = None,
    spark_min_rows: int | None = None,
    spark_topk: float | None = None,
    step_cache: str = "off",
    step_cache_thresh: float | None = None,
    text_encoder: str = "",
    is_video: bool = True,
    explicit_vram_budget: str = "",
) -> list[str]:
    """Compiles verified Tela v0.4.x CLI flags (never emits deprecated v0.3 flags)."""
    flags: list[str] = []
    ckpt_low = checkpoint.lower()
    is_nvfp4 = "nvfp4" in ckpt_low
    is_int4 = "int4" in ckpt_low
    is_bf16 = "bf16" in ckpt_low
    is_lowbit = is_nvfp4 or is_int4

    # 1. DiT quantization (strict v0.4.x vocabulary: nvfp4|nvfp4a8|w4a8|int8|bf16)
    dq = (dit_quant or "auto").strip().lower()
    if dq in ("", "auto"):
        if is_nvfp4:
            dq = "nvfp4"
        elif is_int4:
            dq = "w4a8"
        elif is_bf16:
            dq = "bf16"
        else:
            dq = "int8"
    elif dq == "int4":
        dq = "w4a8"
    elif dq == "w4a4" and gpu_cc >= 90:
        dq = "nvfp4" if is_nvfp4 and gpu_cc >= 120 else "w4a8"
    flags += ["--quant", f"dit={dq}"]

    # 2. Video VAE quantization (v0.4.21: vae-video-enc=int8|fp16, vae-video-dec=int8|int8:bf16|int4 [no int4 on sm_90+])
    veq = (vae_enc_quant or "auto").strip().lower()
    if veq == "fp16" or (veq == "auto" and vram_policy == "quality" and vram_total_gb >= 20.0):
        flags += ["--quant", "vae-video-enc=fp16"]
    elif veq == "int8":
        flags += ["--quant", "vae-video-enc=int8"]

    vdq = (vae_dec_quant or "auto").strip().lower()
    if vdq == "int8:bf16":
        flags += ["--quant", "vae-video-dec=int8:bf16"]
    elif vdq == "int4" and 0 < gpu_cc < 90:
        flags += ["--quant", "vae-video-dec=int4"]
    else:
        flags += ["--quant", "vae-video-dec=int8"]

    # 3. Attention, Text Encoder, CUDA Graph, Ref VLM Drop & DnA Ref Cache (v0.4.9–v0.4.21)
    aq = (attn_quant or "auto").strip().lower()
    if aq == "fp4" and (gpu_cc == 0 or gpu_cc >= 120):
        flags += ["--quant", "attn=fp4"]
    elif aq in ("fp8", "int8"):
        flags += ["--quant", f"attn={aq}"]

    eff_tq = _normalize_text_quant(text_quant)
    if eff_tq == "auto" and text_int4:
        eff_tq = "int4"
    if eff_tq != "auto":
        flags += ["--quant", f"text={eff_tq}"]

    lim = _normalize_gpu_limit(gpu_limit)
    if lim >= 10:
        flags += ["--gpu-limit", f"{lim}%"]

    cg = (cuda_graph or "auto").strip().lower()
    if cg in ("on", "off"):
        flags += ["--cuda-graph", cg]

    rvd = (ref_vlm_drop or "auto").strip().lower()
    if rvd in ("on", "off"):
        flags += ["--ref-vlm-drop", rvd]

    rc_val = (ref_cache or "off").strip().lower()
    is_remake = remake_mode in ("viggle_swap", "viggle_edit")
    if is_video and rc_val and rc_val != "off":
        if rc_val in ("auto", "dna") or rc_val.startswith("dna:"):
            if not (is_remake and pins_csv and float(keyframe_until or 0.0) > 0.0):
                flags += ["--ref-cache", rc_val]

    if is_remake:
        flags += ["--remake", "on"]
        if pins_csv:
            ku = max(0.0, min(1.0, float(keyframe_until if keyframe_until is not None else 0.9)))
            flags += ["--pins", pins_csv, "--keyframe-until", f"{ku:g}"]

    if text_encoder and text_encoder.strip() not in ("", "auto"):
        flags += ["--text-encoder", text_encoder.strip()]

    flags += compute_vram_budget_flags(vram_total_gb, vram_policy, explicit_budget=explicit_vram_budget)

    # 4. Spark sparse attention (must be explicit because --checkpoint skips presets/default.txt!)
    sm = (spark_mode or "auto").strip().lower()
    if is_video:
        if sm == "off":
            flags += ["--spark", "off"]
        elif sm == "on" or (sm == "auto" and (is_remake or vram_policy != "quality")):
            flags += ["--spark", "on"]
            if spark_tau is not None and float(spark_tau) > 0:
                flags += ["--spark-tau", f"{float(spark_tau):g}"]
            if spark_warmup is not None and 0.0 <= float(spark_warmup) <= 1.0:
                flags += ["--spark-warmup", f"{float(spark_warmup):g}"]
            if spark_min_rows is not None and int(spark_min_rows) > 0:
                flags += ["--spark-min-rows", str(int(spark_min_rows))]
            if spark_topk is not None and 0.0 < float(spark_topk) <= 1.0:
                flags += ["--spark-topk", f"{float(spark_topk):g}"]

    # 5. Step cache (TeaCache / Taylor / Reuse)
    sc = (step_cache or "off").strip().lower()
    if is_video and not is_remake and sc in ("tea", "taylor", "reuse", "reuse+tea"):
        flags += ["--step-cache", sc]
        if step_cache_thresh is not None and float(step_cache_thresh) > 0:
            flags += ["--step-cache-thresh", f"{float(step_cache_thresh):g}"]

    # 6. LoRAs & optional pi-H3 DWD adapter (--checkpoint skips preset LoRAs, so omit redundant `--lora none`)
    lora_low = "none" if is_remake else (lora_file or "none").strip().lower()
    lora_fam = "none" if is_remake else infer_lora_family(lora_file)
    if not is_remake:
        if lora_file and lora_low not in ("none", ""):
            flags += ["--lora", _format_lora_spec(lora_file.strip(), lora_strength, lora_mode, is_lowbit)]
        if lora2_file and lora2_file.strip().lower() not in ("none", ""):
            flags += ["--lora", _format_lora_spec(lora2_file.strip(), lora2_strength, lora_mode, is_lowbit)]

    has_dwd = (not is_remake) and bool(dwd_adapter and dwd_adapter.strip().lower() not in ("", "none"))
    if has_dwd:
        flags += ["--dwd-adapter", dwd_adapter.strip()]

    # 7. Sampler, CFG, Shift, Knots / Steps
    valid_knots = validate_knots_csv(knots)
    if is_remake:
        remake_knots = valid_knots or (VIGGLE_EDIT_KNOTS if remake_mode == "viggle_edit" else VIGGLE_SWAP_KNOTS)
        flags += ["--sampler", "euler", "--cfg", "1.0", "--knots", remake_knots]
        return flags
    samp = (sampler or "auto").strip().lower()
    if samp in ("", "auto"):
        if has_dwd or lora_fam == "dwd":
            samp = "piflow"
        elif lora_fam == "pika":
            samp = "lcm"
        elif lora_fam in ("lightx2v", "pika_8step"):
            samp = "euler"
        elif valid_knots:
            samp = "lcm" if "pika" in lora_low else "euler"
        elif lora_low == "none":
            samp = "" if "image" in ckpt_low else "euler"
        else:
            samp = ""

    if samp in ("lcm", "euler", "piflow"):
        flags += ["--sampler", samp]

    eff_cfg = float(cfg) if cfg is not None else 1.0
    if eff_cfg > 1.0:
        flags += ["--cfg", f"{eff_cfg:g}"]
    elif samp == "euler" or lora_low == "none" or lora_fam in ("lightx2v", "pika", "pika_8step") or has_dwd:
        flags += ["--cfg", "1.0"]

    eff_shift = (shift or "").strip()
    if not eff_shift and lora_fam == "lightx2v" and not valid_knots:
        eff_shift = "6/3"
    if eff_shift:
        flags += ["--shift", eff_shift]

    if valid_knots:
        flags += ["--knots", valid_knots]
    elif steps and int(steps) > 0:
        flags += ["--steps", str(int(steps))]
    else:
        if has_dwd or lora_fam == "dwd":
            flags += ["--steps", "4"]
        elif lora_fam == "pika":
            flags += ["--knots", PIKA_6STEP_KNOTS]
        elif lora_fam in ("lightx2v", "pika_8step"):
            flags += ["--steps", "8"]
        elif lora_low == "none" and "image" not in ckpt_low:
            flags += ["--steps", "25"]

    return flags


def estimate_resident_weight_gb(precision: str, dit_quant: str = "auto") -> float:
    dq = (dit_quant or "auto").strip().lower()
    eff = precision if dq in ("", "auto") else ("int4" if dq in ("w4a8", "w4a4", "int4") else ("nvfp4" if dq.startswith("nvfp4") else dq))
    if eff == "bf16":
        return 42.0
    if eff == "int8":
        return 24.2
    if eff == "nvfp4":
        return 13.8
    return 12.8


def _format_vram_budget_gb(gb: float) -> str:
    """Formats a GiB budget into a valid Tela --vram-budget flag (e.g., 6gb, 4600mb, 24gb)."""
    val = max(4.0, float(gb))
    if abs(val - round(val)) < 0.05:
        return f"{int(round(val))}gb"
    mb = max(4096, int((val * 1024.0) // 100.0) * 100)
    return f"{mb}mb"


def compute_safe_vram_gb(vram_total_gb: float, vram_free_gb: float = 0.0) -> float:
    """Computes realistic safe VRAM ceiling after Windows desktop reserve & safety cushion."""
    if vram_total_gb <= 0:
        return 0.0
    if vram_total_gb >= 28.0:
        idle_desktop_reserve, safety_pad = 3.2, 0.8
    elif vram_total_gb >= 20.0:
        idle_desktop_reserve, safety_pad = 2.8, 0.8
    elif vram_total_gb >= 14.0:
        idle_desktop_reserve, safety_pad = 2.2, 0.8
    elif vram_total_gb >= 9.5:
        idle_desktop_reserve, safety_pad = 1.8, 0.6
    elif vram_total_gb > 7.0:
        idle_desktop_reserve, safety_pad = 1.2, 0.5
    else:
        idle_desktop_reserve, safety_pad = 1.1, 0.4
    idle_avail_gb = max(3.5, vram_total_gb - idle_desktop_reserve)
    if vram_free_gb > 0 and vram_free_gb >= vram_total_gb * 0.45:
        return round(max(3.5, min(idle_avail_gb, vram_free_gb) - safety_pad), 1)
    return round(max(3.5, idle_avail_gb - safety_pad), 1)


def compute_vram_budget_presets(vram_total_gb: float, vram_free_gb: float = 0.0) -> dict[str, Any]:
    """Computes real-hardware Low / Recommended / High block-streaming safety lines for any GPU (6GB~96GB)."""
    total = max(0.0, float(vram_total_gb or 0.0))
    safe = compute_safe_vram_gb(total, vram_free_gb)
    if total <= 0:
        return {
            "vram_total_gb": 0.0,
            "safe_vram_gb": 0.0,
            "low_gb": 6.0, "low_flag": "6gb",
            "recommended_gb": 12.0, "recommended_flag": "12gb",
            "high_gb": 16.0, "high_flag": "16gb",
            "min_custom_gb": 4.0,
            "max_custom_gb": 24.0,
        }

    if total <= 7.0:
        rec_gb = 4.5 if safe >= 4.4 else (4.2 if safe >= 4.1 else 4.0)
        low_gb = 4.0
        high_gb = round(min(total - 0.8, 5.0), 1)
    elif total <= 9.0:
        rec_gb = 6.0 if safe >= 5.9 else 5.0
        low_gb = 4.5
        high_gb = round(min(total - 1.2, 6.8), 1)
    elif total <= 11.0:
        rec_gb = float(max(6, min(8, int(math.floor(safe))))) if safe > 0 else 7.0
        low_gb = 5.5
        high_gb = round(min(total - 1.5, 8.5), 1)
    elif total <= 13.5:
        rec_gb = float(max(7, min(9, int(math.floor(safe))))) if safe > 0 else 9.0
        low_gb = 6.5
        high_gb = round(min(total - 1.5, 10.5), 1)
    elif total <= 17.5:
        rec_gb = float(max(10, min(12, int(math.floor(safe - 0.5))))) if safe > 0 else 12.0
        low_gb = 8.0
        high_gb = round(min(total - 2.0, 14.0), 1)
    elif total <= 27.5:
        rec_gb = float(max(12, min(int(math.floor(safe - 2.0)), int(math.floor(total - 6.0)))))
        low_gb = float(max(10, int(round(rec_gb * 0.67))))
        high_gb = float(max(rec_gb + 1.0, int(math.floor(total - 3.0))))
    else:
        rec_gb = float(max(16, min(int(math.floor(safe - 3.0)), int(math.floor(total - 7.0)))))
        low_gb = float(max(12, int(round(rec_gb * 0.75))))
        high_gb = float(max(rec_gb + 2.0, int(math.floor(total - 4.5))))

    low_gb = max(4.0, min(low_gb, rec_gb))
    high_gb = max(rec_gb, high_gb)
    max_custom_gb = round(max(high_gb, total - (0.5 if total <= 13.5 else 1.3)), 1)
    return {
        "vram_total_gb": round(total, 1),
        "safe_vram_gb": safe,
        "low_gb": round(low_gb, 1),
        "low_flag": _format_vram_budget_gb(low_gb),
        "recommended_gb": round(rec_gb, 1),
        "recommended_flag": _format_vram_budget_gb(rec_gb),
        "high_gb": round(high_gb, 1),
        "high_flag": _format_vram_budget_gb(high_gb),
        "min_custom_gb": 4.0,
        "max_custom_gb": max_custom_gb,
    }


def _compute_streaming_budget(
    vram_total_gb: float,
    safe_vram_gb: float,
    vram_policy: str,
    est_active_gb: float,
    *,
    vram_free_gb: float = 0.0,
    vram_budget_mode: str = "recommended",
    vram_budget_custom_gb: float = 0.0,
) -> tuple[str, float, bool, str]:
    """Computes adaptive block-streaming --vram-budget across ALL GPU tiers (6GB~96GB), honoring manual safety lines.
    Returns (budget_flag_str, budget_gb, anti_wddm_triggered, resolved_mode)."""
    presets = compute_vram_budget_presets(vram_total_gb, vram_free_gb)
    bmode = (vram_budget_mode or "recommended").strip().lower()
    if bmode not in ("recommended", "low", "high", "custom"):
        bmode = "recommended"

    # Explicit user custom GB safety line (always enforced!)
    if bmode == "custom" and float(vram_budget_custom_gb or 0.0) >= 4.0:
        gb = float(vram_budget_custom_gb)
        if vram_total_gb > 0:
            gb = min(float(presets["max_custom_gb"]), max(4.0, round(gb, 1)))
        else:
            gb = max(4.0, round(gb, 1))
        return _format_vram_budget_gb(gb), gb, False, "custom"

    # Explicit "low" conservative safety line (always enforced to reserve headroom for desktop/multitasking)
    if bmode == "low":
        return presets["low_flag"], float(presets["low_gb"]), False, "low"

    # Explicit low_vram policy
    if vram_policy == "low_vram":
        if 0 < vram_total_gb <= 7.0:
            return "4600mb", 4.5, False, "low"
        return "6gb", 6.0, False, "low"

    if vram_total_gb <= 0:
        return "", 0.0, False, bmode

    # Explicit "high" aggressive safety line (pushes closer to physical VRAM ceiling for max resident blocks)
    if bmode == "high":
        hi_gb = float(presets["high_gb"])
        if vram_total_gb <= 13.5:
            return presets["high_flag"], hi_gb, False, "high"
        if est_active_gb > hi_gb:
            return presets["high_flag"], hi_gb, True, "high"
        return "", 0.0, False, "high"

    # Default "recommended" safety line
    rec_gb = float(presets["recommended_gb"])
    if vram_total_gb <= 13.5:
        return presets["recommended_flag"], rec_gb, False, "recommended"
    if safe_vram_gb <= 0 or est_active_gb > safe_vram_gb:
        return presets["recommended_flag"], rec_gb, True, "recommended"
    return "", 0.0, False, "recommended"


def evaluate_vram_and_window(
    *,
    vram_total_gb: float,
    vram_free_gb: float,
    commit_avail_gb: float,
    ckpt_precision: str,
    dit_quant: str,
    width: int,
    height: int,
    frames: int,
    is_image: bool,
    is_swap: bool,
    has_video_ref: bool,
    ref_img_count: int,
    cfg: float,
    spark_off: bool,
    spark_warmup: float | None,
    has_dwd: bool,
    window_mode: str,
    window_frames: int,
    window_overlap: int,
    vram_policy: str,
    text_int4: bool,
    text_quant: str = "auto",
    text_encoder: str = "",
    prompt_beats: int = 1,
    vram_budget_mode: str = "recommended",
    vram_budget_custom_gb: float = 0.0,
) -> dict[str, Any]:
    """L4 + L5 real-VRAM planner: single-pass by default across 6GB~96GB GPUs using adaptive 50-block streaming
    (--vram-budget + --qkv-chunk auto + --preload-codecs off on <=13.5GB); supports manual Low/Recommended/High/Custom
    safety lines. Context windowing for video generation ONLY activates via explicit '||' prompt beats or manual mode."""
    mp_val = (max(256, width) * max(256, height)) / 1_000_000.0
    dur = max(0.5, frames / 24.0) if not is_image else 1.0
    resident_wt_gb = estimate_resident_weight_gb(ckpt_precision, dit_quant)
    n_beats = max(1, int(prompt_beats or 1))

    safe_vram_gb = compute_safe_vram_gb(vram_total_gb, vram_free_gb)

    def _est_act_gb(seg_dur: float) -> float:
        if is_image:
            cfg_m = 1.55 if cfg > 1.0 else 1.0
            ref_m = 1.25 if ref_img_count >= 3 else (1.10 if ref_img_count >= 1 else 1.0)
            return round((0.8 + 0.25 * mp_val) * cfg_m * ref_m, 2)
        mp_sec = mp_val * max(1.0, seg_dur)
        dense_m = 1.45 if (spark_off or (spark_warmup is not None and spark_warmup >= 0.1 and mp_sec >= 5.0)) else 1.0
        cfg_m = 1.65 if cfg > 1.0 else 1.0
        ref_m = (
            (1.25 + 0.04 * min(6, max(0, ref_img_count - 3)))
            if (is_swap or has_video_ref or ref_img_count >= 3)
            else (1.10 if ref_img_count >= 1 else 1.0)
        )
        return round((0.75 + 0.42 * mp_sec) * dense_m * cfg_m * ref_m, 2)

    est_single_act_gb = _est_act_gb(dur)
    est_single_pass_gb = round(resident_wt_gb + est_single_act_gb, 1)

    wf = snap_h3_window_frames(window_frames)
    wo = snap_h3_window_overlap(window_overlap, wf)

    use_window = False
    auto_windowed = False
    single_pass_exceeds = bool(safe_vram_gb > 0 and est_single_pass_gb > safe_vram_gb)

    if not is_image:
        if window_mode == "manual":
            use_window = True
        elif window_mode == "auto":
            if is_swap:
                can_split = frames > wf and not has_dwd
                if can_split and ((dur >= 12.0 and single_pass_exceeds) or dur > 18.0):
                    use_window = True
                    auto_windowed = True
            else:
                if n_beats >= 2 and not has_dwd and frames > 73:
                    wf, wo = compute_window_for_beats(frames, n_beats, wo)
                    use_window = True
                    auto_windowed = True

    actual_windows = count_h3_windows(frames, wf, wo) if use_window else 1
    win_dur = wf / 24.0
    est_window_act_gb = _est_act_gb(win_dur)
    est_window_gb = round(resident_wt_gb + est_window_act_gb, 1)
    est_active_gb = est_window_gb if use_window else est_single_pass_gb
    est_active_act_gb = est_window_act_gb if use_window else est_single_act_gb

    # L5 Adaptive Block-Streaming --vram-budget (honors Low / Recommended / High / Custom safety lines)
    vram_budget, vram_budget_gb, anti_wddm_triggered, resolved_bmode = _compute_streaming_budget(
        vram_total_gb,
        safe_vram_gb,
        vram_policy,
        est_active_gb,
        vram_free_gb=vram_free_gb,
        vram_budget_mode=vram_budget_mode,
        vram_budget_custom_gb=vram_budget_custom_gb,
    )
    custom_near_ceiling = bool(
        resolved_bmode == "custom" and vram_total_gb > 0 and vram_budget_gb > 0 and vram_budget_gb >= vram_total_gb - 1.5
    )

    # Non-streamable working floor (resident=0: keep_mib + 2-block ring + activations)
    eff_prec = ckpt_precision
    dq_low = (dit_quant or "auto").strip().lower()
    if dq_low in ("w4a8", "w4a4", "int4"):
        eff_prec = "int4"
    elif dq_low.startswith("nvfp4"):
        eff_prec = "nvfp4"
    elif dq_low in ("int8", "bf16"):
        eff_prec = dq_low
    keep_ring_gb = 4.5 if eff_prec == "bf16" else (3.1 if eff_prec == "int8" else 2.2)
    est_stream_floor_gb = round(keep_ring_gb + est_active_act_gb, 1)
    stream_floor_tight = bool(
        not is_image and vram_budget and vram_budget_gb > 0 and est_stream_floor_gb > vram_budget_gb + 0.3
    )

    is_int8_like = ckpt_precision in ("int8", "bf16")
    tq_low = _normalize_text_quant(text_quant)
    te_low = (text_encoder or "").strip().lower()
    is_text_4bit = bool(
        text_int4
        or tq_low in ("int4", "w4a8", "nvfp4", "nvfp4a8")
        or ("int4" in te_low or "nvfp4" in te_low or "awq" in te_low)
    )
    need_commit_gb = (16 if is_text_4bit else 28) + (22 if is_int8_like else 13)
    commit_tight = bool(commit_avail_gb > 0 and commit_avail_gb < need_commit_gb)

    mode_cn = {"low": "最低保守", "recommended": "推荐安全", "high": "最高激进", "custom": "手动自定义"}.get(resolved_bmode, "推荐安全")

    if commit_tight:
        level = "err"
        summary = f"提交内存偏紧：当前可用提交 {commit_avail_gb} GB（预计需 ~{need_commit_gb} GB），建议在设置开启 text=int4 或调大虚拟内存。"
    elif stream_floor_tight:
        level = "warn"
        summary = f"流式预算偏紧：当前安全线 ({mode_cn}) = {vram_budget}，但本任务全流式底噪约 ~{est_stream_floor_gb}G（建议降分辨率档位、调高安全线或用 || 分段）。"
    elif custom_near_ceiling:
        level = "warn"
        summary = f"自定义安全线偏高：已设定 --vram-budget {vram_budget}（接近 {vram_total_gb:.0f}G 物理上限，若开浏览器等可能触碰共享内存）。"
    elif not is_image and not is_swap and auto_windowed:
        level = "ok"
        b_note = f" + 按块流式 --vram-budget {vram_budget}({mode_cn})" if vram_budget else ""
        summary = f"按 || 提示词自动分窗：检测到 {n_beats} 段剧情，对齐 {actual_windows} 窗（每窗 {wf}f≈{win_dur:.1f}s，重叠 {wo}f）{b_note}。"
    elif anti_wddm_triggered:
        if not use_window and not is_swap and dur <= 22.0 and not stream_floor_tight:
            level = "ok"
            summary = f"单次整段直出 + 按块流式护航：预计峰值 ~{est_active_gb}G，已按「{mode_cn}」注入 --vram-budget {vram_budget}（已锁定单窗直出、剧情不重复）。"
        elif use_window:
            level = "warn"
            summary = f"防击穿流式保护：单窗峰值约 {est_active_gb}G > 安全显存 {safe_vram_gb}G，已启用滑窗 ({wf}/{wo}帧·{actual_windows}窗) + --vram-budget {vram_budget}。"
        else:
            level = "warn"
            summary = f"防击穿流式保护：单次直出峰值约 {est_active_gb}G > 安全显存 {safe_vram_gb}G，已按「{mode_cn}」注入 --vram-budget {vram_budget}。"
    elif auto_windowed:
        level = "warn"
        summary = f"长片自动滑窗：{mp_val:.2f}MP × {dur:.1f}s 单次预计 {est_single_pass_gb}G，已自动启用滑窗 ({wf}/{wo}帧·{actual_windows}窗)，单窗约 {est_window_gb}G。"
    elif vram_budget:
        level = "ok"
        mode_lbl = f"{mp_val:.1f}MP 单帧" if is_image else (f"手动滑窗 ({actual_windows}窗)" if use_window else "单次整段直出")
        preload_note = " + 按需卸载编解码" if (vram_policy == "low_vram" or (0 < vram_total_gb <= 13.5)) else ""
        summary = f"按块流式护航 ({mode_cn})：{vram_total_gb:.0f}G 显存 · 预算 {vram_budget}{preload_note} · 提交 {commit_avail_gb}G · {mode_lbl}。"
    else:
        level = "ok"
        mode_lbl = f"{mp_val:.1f}MP 单帧直出" if is_image else (f"手动滑窗 ({actual_windows}窗)" if use_window else "单次整段直出")
        summary = f"显存充裕 · {vram_total_gb}G 显存 (安全可用 ~{safe_vram_gb}G · 预计峰值 ~{est_active_gb}G) · 提交 {commit_avail_gb}G · {mode_lbl}"

    return {
        "level": level,
        "summary": summary,
        "vram_total_gb": vram_total_gb,
        "vram_free_gb": vram_free_gb,
        "safe_budget_gb": safe_vram_gb,
        "resident_weight_gb": resident_wt_gb,
        "est_single_pass_gb": est_single_pass_gb,
        "est_window_gb": est_window_gb,
        "est_active_gb": est_active_gb,
        "est_stream_floor_gb": est_stream_floor_gb,
        "stream_floor_tight": stream_floor_tight,
        "custom_near_ceiling": custom_near_ceiling,
        "commit_avail_gb": commit_avail_gb,
        "need_commit_gb": need_commit_gb,
        "commit_tight": commit_tight,
        "use_window": use_window,
        "auto_windowed": auto_windowed,
        "window_frames": wf,
        "window_overlap": wo,
        "prompt_beats": n_beats,
        "actual_windows": actual_windows,
        "vram_budget": vram_budget,
        "vram_budget_gb": vram_budget_gb,
        "vram_budget_mode": resolved_bmode,
        "anti_wddm_triggered": anti_wddm_triggered,
    }


def should_auto_window(vram_total_gb: float, width: int, height: int, seconds: float) -> bool:
    """Backward-compatible wrapper using realistic INT8-safe single-pass limits."""
    plan = evaluate_vram_and_window(
        vram_total_gb=vram_total_gb,
        vram_free_gb=0.0,
        commit_avail_gb=999.0,
        ckpt_precision="int8",
        dit_quant="auto",
        width=width,
        height=height,
        frames=seconds_to_h3_frames(seconds),
        is_image=False,
        is_swap=False,
        has_video_ref=False,
        ref_img_count=0,
        cfg=1.0,
        spark_off=False,
        spark_warmup=None,
        has_dwd=False,
        window_mode="auto",
        window_frames=141,
        window_overlap=39,
        vram_policy="auto",
        text_int4=False,
    )
    return bool(plan["use_window"])


_GUARDED_CLI_FLAGS = {
    "--device",
    "--checkpoint",
    "--quant",
    "--vram-budget",
    "--lora",
    "--dwd-adapter",
    "--sampler",
    "--steps",
    "--knots",
    "--cfg",
    "--shift",
    "--spark",
    "--spark-tau",
    "--spark-warmup",
    "--spark-min-rows",
    "--step-cache",
    "--window-frames",
    "--window-overlap",
    "--window-blend",
    "--window-rope",
    "--gpu-limit",
    "--ref-tokens",
    "--ref-cache",
    "--refmod",
    "--shots",
    "--canvas",
    "--mask",
    "--denoise",
    "--diff-diffusion",
    "--facefix",
    "--preset",
    "--remake",
    "--pins",
    "--keyframe-until",
    "--first-frame",
    "--last-frame",
}


def _audit_extra_cli_args(extra_tokens: list[str], gpu_cc: int, tela_version: str = "") -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    if not extra_tokens:
        return issues
    overridden: list[str] = []
    for idx, tok in enumerate(extra_tokens):
        low = tok.lower()
        nxt = extra_tokens[idx + 1].lower() if idx + 1 < len(extra_tokens) else ""
        if low in _GUARDED_CLI_FLAGS and low not in overridden:
            overridden.append(low)
        if low == "--quant" and nxt:
            if nxt in ("dit=nvfp4", "dit=nvfp4a8", "attn=fp4", "attn-dense=fp4", "attn-sparse=fp4", "text=nvfp4", "text=nvfp4a8") and 0 < gpu_cc < 120:
                issues.append({
                    "id": "extra_quant_nvfp4_gpu",
                    "layer": "L0",
                    "severity": "error",
                    "hard": True,
                    "message": f"附加 CLI 中的 `--quant {nxt}` 仅支持 RTX 50 系 (sm_120+)，当前显卡 sm_{gpu_cc} 会直接崩溃。",
                    "fix_label": "清空附加参数",
                    "fix_patch": {"extra_args": ""},
                })
            if nxt in ("dit=w4a4", "vae-video-dec=int4") and gpu_cc >= 90:
                issues.append({
                    "id": "extra_quant_w4a4_sm90",
                    "layer": "L0",
                    "severity": "error",
                    "hard": True,
                    "message": f"附加 CLI 中的 `--quant {nxt}` 在 sm_{gpu_cc} (40/50 系) 已被硬件移除，会直接崩溃。",
                    "fix_label": "清空附加参数",
                    "fix_patch": {"extra_args": ""},
                })
            if nxt in ("vae-video-dec=int8:tile", "vae-video-dec=int4:tile") and tela_version_at_least(tela_version, (0, 4, 16)):
                issues.append({
                    "id": "extra_quant_tile_removed",
                    "layer": "L0",
                    "severity": "error",
                    "hard": True,
                    "message": f"附加 CLI 中的 `--quant {nxt}` 已在 tela v0.4.16+ 移除（现已默认使用无缝羽化解码），继续传入会报错。",
                    "fix_label": "清空附加参数",
                    "fix_patch": {"extra_args": ""},
                })
    if overridden:
        issues.append({
            "id": "extra_args_override",
            "layer": "L6",
            "severity": "warn",
            "hard": False,
            "message": f"附加 CLI 参数包含受保护项 ({', '.join(overridden)})，将追加在命令行末尾并可能覆盖中台保护策略。",
            "fix_label": "清空附加参数",
            "fix_patch": {"extra_args": ""},
        })
    return issues


def _format_cmd_display(cmd: list[str]) -> str:
    return " ".join(f'"{c}"' if (" " in c and not c.startswith('"')) else c for c in cmd)


def _add_conflict(
    conflicts: list[dict[str, Any]],
    *,
    cid: str,
    layer: str,
    severity: str,
    hard: bool,
    message: str,
    fix_label: str = "",
    fix_patch: dict[str, Any] | None = None,
    expert_override: bool = False,
) -> None:
    eff_sev = severity
    if severity == "error" and not hard and expert_override:
        eff_sev = "warn"
    conflicts.append({
        "id": cid,
        "layer": layer,
        "severity": eff_sev,
        "hard": hard,
        "message": message,
        "fix_label": fix_label,
        "fix_patch": fix_patch or {},
    })


def _validate_l0_l2_l3_common(
    *,
    task_kind: str,  # "video" | "swap" | "image"
    submode: str,
    effective_ckpt: str,
    effective_lora: str,
    lora2_file: str,
    lora_mode: str,
    dwd_adapter: str,
    dit_quant: str,
    text_quant: str = "auto",
    attn_quant: str = "auto",
    vae_dec_quant: str = "int8",
    ref_cache: str = "off",
    swap_engine: str = "ref2va",
    sampler: str,
    steps: int,
    knots_raw: str,
    shift: str,
    cfg: float,
    step_cache: str,
    gpu_cc: int,
    tela_version: str = "",
    models_dir: str,
    expert_override: bool,
) -> tuple[list[dict[str, Any]], str]:
    """Runs L0/L1/L2/L3 priority checks shared across Video, Swap, and Image."""
    conflicts: list[dict[str, Any]] = []
    ckpt_prec = infer_ckpt_precision(effective_ckpt)
    ckpt_role = infer_ckpt_role(effective_ckpt)
    lora_fam = infer_lora_family(effective_lora)
    lora_role = infer_lora_role(effective_lora)
    has_dwd = bool(dwd_adapter and dwd_adapter.strip().lower() not in ("", "none"))
    is_lowbit = ckpt_prec in ("nvfp4", "int4")
    is_remake = task_kind == "swap" and swap_engine in ("viggle_swap", "viggle_edit")

    # Validate knots syntax safely (L3 hard)
    valid_knots = ""
    knot_steps = 0
    if (knots_raw or "").strip():
        try:
            valid_knots = validate_knots_csv(knots_raw)
            knot_steps = len(valid_knots.split(",")) - 1
        except RuntimeError as exc:
            _add_conflict(
                conflicts,
                cid="invalid_knots",
                layer="L3",
                severity="error",
                hard=True,
                message=str(exc),
                fix_label="清空无效 Sigmas",
                fix_patch={"knots": ""},
            )

    # L0: GPU architecture & hardware quant gates
    if gpu_cc > 0 and gpu_cc < 86:
        _add_conflict(
            conflicts,
            cid="gpu_unsupported",
            layer="L0",
            severity="error",
            hard=True,
            message=f"当前显卡架构 sm_{gpu_cc} 不受官方 Tela 支持（需 RTX 30/40/50 系 sm_86+）。",
        )
    dq = (dit_quant or "auto").strip().lower()
    if (ckpt_prec == "nvfp4" or dq in ("nvfp4", "nvfp4a8")) and 0 < gpu_cc < 120:
        _add_conflict(
            conflicts,
            cid="nvfp4_requires_blackwell",
            layer="L0",
            severity="error",
            hard=True,
            message=f"NVFP4 仅支持 RTX 50 系 Blackwell (sm_120+)，当前显卡为 sm_{gpu_cc}，请换用 INT4/INT8 底座。",
            fix_label="切回自动底座与精度",
            fix_patch={"checkpoint": "auto", "dit_quant": "auto"},
        )
    if dq == "w4a4" and gpu_cc >= 90:
        _add_conflict(
            conflicts,
            cid="w4a4_removed_sm90",
            layer="L0",
            severity="error",
            hard=True,
            message=f"dit=w4a4 在 sm_{gpu_cc} (40/50 系) 已被硬件移除，请改用 dit=auto / w4a8 / nvfp4。",
            fix_label="DiT 精度切回自动",
            fix_patch={"dit_quant": "auto"},
        )
    aq_low = (attn_quant or "auto").strip().lower()
    if aq_low == "fp4":
        if 0 < gpu_cc < 120:
            _add_conflict(
                conflicts,
                cid="attn_fp4_requires_blackwell",
                layer="L0",
                severity="error",
                hard=True,
                message=f"NVFP4 注意力 (`attn=fp4`) 仅支持 RTX 50 系 Blackwell (sm_120+)，当前显卡为 sm_{gpu_cc}。",
                fix_label="注意力精度切回自动",
                fix_patch={"attn_quant": "auto"},
            )
        elif not tela_version_at_least(tela_version, (0, 4, 11)):
            _add_conflict(
                conflicts,
                cid="attn_fp4_requires_tela_0411",
                layer="L0",
                severity="error",
                hard=True,
                message=f"NVFP4 注意力 (`attn=fp4`) 需 tela v0.4.11+（当前本机为 tela {tela_version}），请升级 bin/tela.exe 或切回自动。",
                fix_label="注意力精度切回自动",
                fix_patch={"attn_quant": "auto"},
            )
    eff_tq = _normalize_text_quant(text_quant)
    if eff_tq in ("nvfp4", "nvfp4a8") and 0 < gpu_cc < 120:
        _add_conflict(
            conflicts,
            cid="text_nvfp4_requires_blackwell",
            layer="L0",
            severity="error",
            hard=True,
            message=f"文本编码器量化 `text={eff_tq}` 仅支持 RTX 50 系 Blackwell (sm_120+)，当前显卡为 sm_{gpu_cc}，请在设置切换 auto / w4a8 / int4。",
        )

    vdq_low = (vae_dec_quant or "").strip().lower()
    if vdq_low == "int4" and gpu_cc >= 90:
        _add_conflict(
            conflicts,
            cid="vae_dec_int4_sm90",
            layer="L0",
            severity="warn",
            hard=False,
            message=f"vae-video-dec=int4 在 sm_{gpu_cc} (40/50 系) 不可用，已自动回退为 int8。",
            fix_label="VAE 解码切为 int8",
            fix_patch={"vae_dec_quant": "int8"},
        )
    elif vdq_low == "int8:bf16" and not tela_version_at_least(tela_version, (0, 4, 16)):
        _add_conflict(
            conflicts,
            cid="vae_dec_bf16_requires_tela_0416",
            layer="L0",
            severity="error",
            hard=True,
            message=f"`vae-video-dec=int8:bf16` 需 tela v0.4.16+（当前为 tela {tela_version}），请升级引擎或切回默认 int8。",
            fix_label="VAE 解码切为 int8",
            fix_patch={"vae_dec_quant": "int8"},
        )

    rc_low = (ref_cache or "off").strip().lower()
    if rc_low not in ("", "off") and not tela_version_at_least(tela_version, (0, 4, 9)):
        _add_conflict(
            conflicts,
            cid="ref_cache_requires_tela_049",
            layer="L0",
            severity="error",
            hard=True,
            message=f"DnA 参考缓存 (`--ref-cache`) 需 tela v0.4.9+（当前为 tela {tela_version}），请升级引擎或关闭参考缓存。",
            fix_label="关闭参考缓存",
            fix_patch={"ref_cache": "off"},
        )

    if is_remake and not tela_version_at_least(tela_version, (0, 4, 19)):
        _add_conflict(
            conflicts,
            cid="viggle_remake_requires_tela_0419",
            layer="L0",
            severity="error",
            hard=True,
            message=f"Viggle Remake 模式 (`--remake` / `--pins`) 需 tela v0.4.19+（当前为 tela {tela_version}），请升级至 tela v0.4.21。",
            fix_label="切回 Ref2VA 换人",
            fix_patch={"swap_engine": "ref2va", "checkpoint": "auto"},
        )

    # L1: Task modality <-> Checkpoint role
    if task_kind in ("video", "image") and ckpt_role in ("remake_swap", "remake_edit"):
        _add_conflict(
            conflicts,
            cid="remake_ckpt_wrong_task",
            layer="L1",
            severity="error",
            hard=True,
            message=f"主模型 `{effective_ckpt}` 属于 Viggle Remake 专用底座，请在「视频换人」页的 Viggle Remake 模式中使用。",
            fix_label="切回自动底座",
            fix_patch={"checkpoint": "auto"},
        )
    elif task_kind in ("video", "swap") and ckpt_role == "image":
        _add_conflict(
            conflicts,
            cid="image_ckpt_in_video",
            layer="L1",
            severity="error",
            hard=True,
            message=f"主模型 `{effective_ckpt}` 是纯静态生图底座 (H3-Image)，无音频/视频流，在视频/换人模式下会直接崩溃。",
            fix_label="切回自动视频底座",
            fix_patch={"checkpoint": "auto"},
        )
    elif task_kind == "video" and submode == "fl2va" and ckpt_role == "ref2va":
        _add_conflict(
            conflicts,
            cid="fl2va_submode_ref_ckpt",
            layer="L1",
            severity="warn",
            hard=False,
            message="当前处于「首尾帧 (FL2VA)」子模式，但主模型为 Ref2VA 底座，首尾帧锁定效果会明显下降。",
            fix_label="自动匹配 FL2VA 底座",
            fix_patch={"checkpoint": "auto"},
        )
    elif task_kind == "video" and submode == "multiref" and ckpt_role == "fl2va":
        _add_conflict(
            conflicts,
            cid="multiref_submode_fl2va_ckpt",
            layer="L1",
            severity="warn",
            hard=False,
            message="当前处于「多参合拍」子模式，但主模型为 FL2VA 底座，建议改用 Ref2VA 底座以保持多图一致性。",
            fix_label="自动匹配 Ref2VA 底座",
            fix_patch={"checkpoint": "auto"},
        )
    elif task_kind == "swap" and is_remake:
        if ckpt_role not in ("remake_swap", "remake_edit"):
            _add_conflict(
                conflicts,
                cid="remake_requires_viggle_ckpt",
                layer="L1",
                severity="error",
                hard=True,
                message=f"Viggle Remake 模式必须使用 Viggle Remake 底座，当前所选 `{effective_ckpt}` 为普通 H3 底座。",
                fix_label="自动匹配 Viggle 底座",
                fix_patch={"checkpoint": "auto"},
            )
        elif swap_engine == "viggle_swap" and ckpt_role == "remake_edit":
            _add_conflict(
                conflicts,
                cid="remake_swap_edit_mismatch",
                layer="L1",
                severity="warn",
                hard=False,
                message="当前处于「Viggle 换人」模式，但底座选择了 `viggle_remake_edit`（视频编辑专用），建议切至「Viggle 视频编辑」或换回 swap 底座。",
                fix_label="切至 Viggle 视频编辑",
                fix_patch={"swap_engine": "viggle_edit"},
            )
        elif swap_engine == "viggle_edit" and ckpt_role == "remake_swap":
            _add_conflict(
                conflicts,
                cid="remake_edit_swap_mismatch",
                layer="L1",
                severity="warn",
                hard=False,
                message="当前处于「Viggle 视频编辑」模式，但底座选择了 `viggle_remake_swap`（换人专用），建议切至「Viggle 换人」或换回 edit 底座。",
                fix_label="切至 Viggle 换人",
                fix_patch={"swap_engine": "viggle_swap"},
            )
    elif task_kind == "swap" and not is_remake and ckpt_role in ("remake_swap", "remake_edit"):
        target_eng = "viggle_edit" if ckpt_role == "remake_edit" else "viggle_swap"
        _add_conflict(
            conflicts,
            cid="ref2va_mode_with_remake_ckpt",
            layer="L1",
            severity="error",
            hard=False,
            message=f"所选 `{effective_ckpt}` 是 Viggle Remake 专用底座，需开启对应的 Viggle Remake 引擎模式（自动配置 6 步曲线与 `--remake on`）。",
            fix_label="切换至 Viggle Remake 模式",
            fix_patch={"swap_engine": target_eng},
            expert_override=expert_override,
        )
    elif task_kind == "swap" and not is_remake and ckpt_role == "fl2va":
        _add_conflict(
            conflicts,
            cid="swap_fl2va_ckpt",
            layer="L1",
            severity="warn",
            hard=False,
            message="视频换人应使用 Ref2VA / Singularity 底座，当前所选为 FL2VA 底座。",
            fix_label="自动匹配 Ref2VA 底座",
            fix_patch={"checkpoint": "auto"},
        )

    # L2: Checkpoint file format <-> dit_quant <-> lora_mode <-> DWD
    if dq not in ("", "auto"):
        if ckpt_prec == "nvfp4" and dq not in ("nvfp4", "nvfp4a8"):
            _add_conflict(
                conflicts,
                cid="quant_mismatch_nvfp4",
                layer="L2",
                severity="error",
                hard=True,
                message=f"所选底座为预量化 NVFP4 文件，但 DiT 精度设为 `{dq}`，引擎仅接受 `nvfp4` / `nvfp4a8`。",
                fix_label="DiT 精度切回自动",
                fix_patch={"dit_quant": "auto"},
            )
        elif ckpt_prec == "int4" and dq not in ("w4a8", "w4a4", "int4"):
            _add_conflict(
                conflicts,
                cid="quant_mismatch_int4",
                layer="L2",
                severity="error",
                hard=True,
                message=f"所选底座为预量化 INT4 文件，但 DiT 精度设为 `{dq}`，引擎仅接受 `w4a8`。",
                fix_label="DiT 精度切回自动",
                fix_patch={"dit_quant": "auto"},
            )
        elif ckpt_prec == "int8" and dq in ("nvfp4", "nvfp4a8", "w4a8", "w4a4", "int4"):
            _add_conflict(
                conflicts,
                cid="quant_mismatch_int8",
                layer="L2",
                severity="error",
                hard=True,
                message=f"所选底座为 INT8 文件，不能直接以 `{dq}` 运行（需在模型管家先量化导出 NVFP4/INT4 文件）。",
                fix_label="DiT 精度切回自动",
                fix_patch={"dit_quant": "auto"},
            )

    has_any_lora = (effective_lora or "none").strip().lower() not in ("", "none") or bool((lora2_file or "").strip())
    if is_lowbit and has_any_lora and (lora_mode or "auto").strip().lower() == "fold":
        _add_conflict(
            conflicts,
            cid="lowbit_lora_fold",
            layer="L2",
            severity="error",
            hard=True,
            message="NVFP4 / INT4 预量化底座不支持 `:fold` 融合挂载 LoRA，必须使用 `:branch` 模式。",
            fix_label="LoRA 模式切为 branch",
            fix_patch={"lora_mode": "branch"},
        )

    if has_dwd:
        if is_lowbit or ckpt_role != "fl2va":
            scan = scan_models_directory(Path(models_dir) if models_dir else None, gpu_cc=gpu_cc)
            fl2va_int8 = next(
                (d["filename"] for d in scan.get("available_dit", []) if d["role"] == "fl2va" and d["precision"] == "int8"),
                "",
            )
            fix_p = {"checkpoint": fl2va_int8} if fl2va_int8 else {"dwd_adapter": ""}
            fix_l = "切至 FL2VA INT8 底座" if fl2va_int8 else "关闭 DWD 适配器"
            _add_conflict(
                conflicts,
                cid="dwd_requires_fl2va_int8",
                layer="L2",
                severity="error",
                hard=True,
                message="pi-H3 1.5 DWD 适配器仅支持非低比特的 FL2VA INT8/BF16 底座（不能与 NVFP4/INT4 或 Ref2VA 混用）。",
                fix_label=fix_l,
                fix_patch=fix_p,
            )
        if has_any_lora:
            _add_conflict(
                conflicts,
                cid="dwd_with_lora",
                layer="L2",
                severity="error",
                hard=False,
                message="启用 pi-H3 DWD 4 步模式时不应同时叠加主/副 LoRA（可能触发 DiT adapter overlay 冲突或崩坏）。",
                fix_label="清空主/副 LoRA",
                fix_patch={"lora": "none", "lora2": ""},
                expert_override=expert_override,
            )
        samp_low = (sampler or "auto").strip().lower()
        if samp_low not in ("", "auto", "piflow") or valid_knots or (steps > 0 and steps != 4) or cfg > 1.0:
            _add_conflict(
                conflicts,
                cid="dwd_sampling_mismatch",
                layer="L3",
                severity="error",
                hard=False,
                message="pi-H3 DWD 需配合 `piflow` 采样器 + `4 步` + `CFG=1.0`（且留空手动 Sigmas）。",
                fix_label="套用 pi-H3 4步标准采样",
                fix_patch={"sampler": "piflow", "steps": 4, "knots": "", "shift": "", "cfg": 1.0, "step_cache": "off"},
                expert_override=expert_override,
            )

    # L3: Pipeline / LoRA <-> Sampler / Knots / Shift / CFG / TeaCache
    samp_low = (sampler or "auto").strip().lower()
    sc_low = (step_cache or "off").strip().lower()

    if task_kind == "image" and ckpt_role == "image" and lora_fam in ("pika", "pika_8step", "lightx2v", "codecopsd", "dwd"):
        _add_conflict(
            conflicts,
            cid="video_lora_on_image_ckpt",
            layer="L3",
            severity="error",
            hard=False,
            message=f"原生 H3-Image 生图底座已内置 6 步 PDD，不能挂视频加速 LoRA (`{effective_lora}`)。",
            fix_label="切为不使用 LoRA",
            fix_patch={"lora": "none"},
            expert_override=expert_override,
        )

    if task_kind in ("video", "swap") and lora_fam in ("codecopsd", "dwd"):
        _add_conflict(
            conflicts,
            cid="special_adapter_as_main_lora",
            layer="L3",
            severity="error",
            hard=True,
            message=f"`{effective_lora}` 属于专用适配器（CodecOPSD / DWD），请勿放在「主 LoRA」槽位。",
            fix_label="主 LoRA 切回自动",
            fix_patch={"lora": "auto"},
        )
    elif task_kind in ("video", "swap") and lora_role in ("fl2va", "ref2va") and ckpt_role in ("fl2va", "ref2va") and lora_role != ckpt_role:
        _add_conflict(
            conflicts,
            cid="lora_ckpt_role_mismatch",
            layer="L3",
            severity="error",
            hard=False,
            message=f"底座是 {ckpt_role.upper()}，但主 LoRA `{effective_lora}` 属于 {lora_role.upper()} 路线，跨线混挂会导致画面崩坏。",
            fix_label="自动匹配同线 LoRA",
            fix_patch={"lora": "auto"},
            expert_override=expert_override,
        )

    if task_kind in ("video", "swap") and not has_dwd and not is_remake:
        if lora_fam == "pika":
            if (valid_knots and knot_steps != 6) or (samp_low in ("euler", "piflow")) or (steps > 0 and steps != 6):
                _add_conflict(
                    conflicts,
                    cid="pika_sampling_conflict",
                    layer="L3",
                    severity="error",
                    hard=False,
                    message=f"Pika Flex 6 步蒸馏 LoRA 与当前采样参数冲突（采样器={samp_low or 'auto'}，Sigmas={knot_steps or steps}步），会严重拖慢且过采样发糊。",
                    fix_label="一键对齐 Pika 6步配置",
                    fix_patch={
                        "sampler": "lcm",
                        "steps": 0,
                        "knots": PIKA_6STEP_KNOTS,
                        "shift": "",
                        "cfg": 1.0,
                        "step_cache": "off",
                        "spark_tau": None,
                        "spark_warmup": None,
                        "spark_min_rows": None,
                    },
                    expert_override=expert_override,
                )
            if cfg > 1.0:
                _add_conflict(
                    conflicts,
                    cid="distill_cfg_gt_1",
                    layer="L3",
                    severity="error",
                    hard=False,
                    message="Pika 6 步蒸馏 LoRA 在 CFG=1.0 下训练，拉高 CFG 会导致画面过曝/畸变且耗时翻倍。",
                    fix_label="CFG 归 1.0",
                    fix_patch={"cfg": 1.0},
                    expert_override=expert_override,
                )
            if sc_low != "off":
                _add_conflict(
                    conflicts,
                    cid="teacache_on_short_steps",
                    layer="L3",
                    severity="warn",
                    hard=False,
                    message="6 步蒸馏流开启 TeaCache 跳步极易丢细节或闪烁，建议关闭。",
                    fix_label="关闭 TeaCache",
                    fix_patch={"step_cache": "off"},
                )
        elif lora_fam == "lightx2v":
            if valid_knots or samp_low in ("lcm", "piflow") or (steps > 0 and steps != 8):
                _add_conflict(
                    conflicts,
                    cid="lightx2v_sampling_conflict",
                    layer="L3",
                    severity="error",
                    hard=False,
                    message="LightX2V 8 步 LoRA 需配合 `euler + 8 步 + Shift 6/3`（残留手动 Sigmas 会吞掉 Shift 并错配步数）。",
                    fix_label="一键对齐 LightX2V 8步",
                    fix_patch={
                        "sampler": "euler",
                        "steps": 8,
                        "knots": "",
                        "shift": "6/3",
                        "cfg": 1.0,
                        "step_cache": "off",
                        "spark_tau": None,
                        "spark_warmup": None,
                        "spark_min_rows": None,
                    },
                    expert_override=expert_override,
                )
            if cfg > 1.0:
                _add_conflict(
                    conflicts,
                    cid="distill_cfg_gt_1",
                    layer="L3",
                    severity="error",
                    hard=False,
                    message="LightX2V 8 步蒸馏 LoRA 要求 CFG=1.0，拉高 CFG 会画质崩坏且耗时翻倍。",
                    fix_label="CFG 归 1.0",
                    fix_patch={"cfg": 1.0},
                    expert_override=expert_override,
                )
            if sc_low != "off":
                _add_conflict(
                    conflicts,
                    cid="teacache_on_short_steps",
                    layer="L3",
                    severity="warn",
                    hard=False,
                    message="8 步蒸馏流不建议叠加 TeaCache 跳步，易产生闪烁残影。",
                    fix_label="关闭 TeaCache",
                    fix_patch={"step_cache": "off"},
                )
        elif lora_fam == "none":
            if samp_low in ("lcm", "piflow"):
                _add_conflict(
                    conflicts,
                    cid="native_wrong_sampler",
                    layer="L3",
                    severity="error",
                    hard=False,
                    message=f"未挂载蒸馏 LoRA / DWD 适配器，不能使用 `{samp_low}` 采样器，请切回 `euler`。",
                    fix_label="切回 euler 采样器",
                    fix_patch={"sampler": "euler"},
                    expert_override=expert_override,
                )
            if (valid_knots and knot_steps <= 8) or (not valid_knots and 0 < steps < 10):
                _add_conflict(
                    conflicts,
                    cid="native_too_few_steps",
                    layer="L3",
                    severity="error",
                    hard=False,
                    message=f"无加速 LoRA 原生去噪仅跑 {knot_steps or steps} 步（疑似残留 6 步 Pika 曲线）无法收敛，建议用 CZX 15步或原生 25步。",
                    fix_label="切为原生 25步 + TeaCache",
                    fix_patch={"sampler": "euler", "knots": "", "steps": 25, "step_cache": "tea", "cfg": 1.0},
                    expert_override=expert_override,
                )

    if valid_knots and steps > 0:
        _add_conflict(
            conflicts,
            cid="knots_overrides_steps",
            layer="L3",
            severity="info",
            hard=False,
            message=f"已填写手动 Sigmas（{knot_steps} 步），其优先级高于步数框（{steps} 步），执行时以 Sigmas 为准。",
        )

    return conflicts, valid_knots


def _parse_window_blend(raw: str) -> tuple[str, str]:
    """Validate `auto | average | pin[:carry] | warmup[:steps[:carry]]` for tela v0.5.1."""
    val = (raw or "auto").strip().lower()
    if not val:
        return "auto", ""
    parts = val.split(":")
    mode = parts[0]
    if mode in ("auto", "average"):
        if len(parts) > 1:
            return "auto", f"`--window-blend {mode}` 不接收额外冒号参数。"
        return mode, ""
    if mode == "pin":
        if len(parts) > 2:
            return "auto", "pin 模式格式应为 `pin` 或 `pin:<carry帧数|full|auto>`。"
        if len(parts) == 2 and parts[1]:
            c = parts[1]
            if c not in ("auto", "full"):
                if not c.isdigit() or int(c) < 5:
                    return "auto", "`pin:<carry>` 的 carry 帧数必须 >= 5（或填 auto / full）。"
        return val, ""
    if mode == "warmup":
        if len(parts) > 3:
            return "auto", "warmup 模式格式应为 `warmup[:steps[:carry]]`（例如 `warmup` 或 `warmup:4:5`）。"
        if len(parts) >= 2 and parts[1] and parts[1] != "auto":
            if not parts[1].isdigit() or int(parts[1]) < 1:
                return "auto", "`warmup:<steps>` 的顺序步数必须 >= 1（若需 0 步请改用 average）。"
        if len(parts) == 3 and parts[2] and parts[2] != "auto":
            if not parts[2].isdigit() or int(parts[2]) < 5:
                return "auto", "`warmup:<steps>:<carry>` 的 carry 帧数必须 >= 5（或留空）。"
        return val, ""
    return "auto", f"不支持的接缝融合策略：{raw}（可选 auto / average / pin / warmup）。"


def _build_mask_cli_spec(mask_path: str, *, invert: bool = False, grow: int = 0, feather: int = 0) -> str:
    mp = (mask_path or "").strip()
    if not mp:
        return ""
    spec = mp
    if invert:
        spec += ":invert"
    g = int(grow or 0)
    if g > 0:
        spec += f":grow={g}"
    f = int(feather or 0)
    if f > 0:
        spec += f":feather={f}"
    return spec


def _parse_refmod_entries(raw_items: list[Any], *, scan_refmods: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    meta_by_name = {str(r.get("name") or "").lower(): r for r in (scan_refmods or []) if isinstance(r, dict)}
    entries: list[dict[str, Any]] = []
    for item in raw_items or []:
        name = ""
        strength = 1.0
        copies = 1
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("path") or "").strip()
            try:
                strength = float(item.get("strength") if item.get("strength") is not None else 1.0)
            except (TypeError, ValueError):
                strength = 1.0
            try:
                copies = int(item.get("copies") if item.get("copies") is not None else 1)
            except (TypeError, ValueError):
                copies = 1
        elif isinstance(item, str) and item.strip():
            raw_s = item.strip()
            tail_start = max(raw_s.rfind("/"), raw_s.rfind("\\")) + 1
            tail = raw_s[tail_start:]
            pieces = tail.split(":")
            name = raw_s[:tail_start] + pieces[0]
            if len(pieces) >= 2 and pieces[1]:
                try:
                    strength = float(pieces[1])
                except ValueError:
                    strength = 1.0
            if len(pieces) >= 3 and pieces[2]:
                try:
                    copies = int(pieces[2])
                except ValueError:
                    copies = 1
        name = name.strip()
        if not name or name.lower() in ("none", "off"):
            continue
        strength = max(0.0, min(1.0, strength))
        copies = max(1, min(10, copies))
        spec = name
        if copies != 1:
            spec = f"{name}:{strength:g}:{copies}"
        elif abs(strength - 1.0) > 1e-6:
            spec = f"{name}:{strength:g}"
        stem_low = Path(name).stem.lower()
        rm_info = meta_by_name.get(stem_low, {})
        has_visual = bool(rm_info.get("has_visual", True))
        entries.append({"name": name, "spec": spec, "has_visual": has_visual})
    return entries


def _normalize_shots_payload(raw_shots: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    normalized: list[dict[str, Any]] = []
    errors: list[str] = []
    for idx, sh in enumerate(raw_shots or [], 1):
        if not isinstance(sh, dict):
            errors.append(f"第 {idx} 镜格式必须是对象。")
            continue
        prompt = str(sh.get("prompt") or "").strip()
        if not prompt:
            errors.append(f"第 {idx} 镜缺少提示词 prompt。")
            continue
        obj: dict[str, Any] = {"prompt": prompt}
        if str(sh.get("prompt_neg") or "").strip():
            obj["prompt_neg"] = str(sh.get("prompt_neg") or "").strip()
        if sh.get("frames") is not None and str(sh.get("frames")).strip():
            fval = int(sh.get("frames"))
            if fval < 5:
                errors.append(f"第 {idx} 镜 frames 必须 >= 5。")
            else:
                obj["frames"] = fval
        else:
            try:
                sec = float(sh.get("seconds") if sh.get("seconds") is not None else 5.0)
            except (TypeError, ValueError):
                sec = 0.0
            if sec <= 0:
                errors.append(f"第 {idx} 镜时长 seconds 必须大于 0。")
            else:
                obj["seconds"] = sec
        if sh.get("seed") is not None and str(sh.get("seed")).strip() != "":
            obj["seed"] = int(sh.get("seed"))
        if sh.get("cfg") is not None and str(sh.get("cfg")).strip() != "":
            obj["cfg"] = float(sh.get("cfg"))
        if sh.get("chain") is not None:
            obj["chain"] = bool(sh.get("chain"))
        if str(sh.get("first_frame") or "").strip():
            obj["first_frame"] = str(sh.get("first_frame")).strip()
        if str(sh.get("last_frame") or "").strip():
            obj["last_frame"] = str(sh.get("last_frame")).strip()
        rm = sh.get("refmod")
        if isinstance(rm, list):
            rms = [str(x).strip() for x in rm if str(x).strip()]
            if rms:
                obj["refmod"] = rms
        elif isinstance(rm, str) and rm.strip():
            obj["refmod"] = rm.strip()
        rf = sh.get("ref")
        if isinstance(rf, list):
            rfs = [str(x).strip() for x in rf if str(x).strip()]
            if rfs:
                obj["ref"] = rfs
        elif isinstance(rf, str) and rf.strip():
            obj["ref"] = rf.strip()
        normalized.append(obj)
    return normalized, errors


def compile_video_plan(
    req: "VideoGenReq",
    cfg: dict[str, Any],
    doc: dict[str, Any],
    *,
    out_path_str: str = "outputs/videos/preview.mp4",
    prompt_arg: str = "@prompt.txt",
    neg_prompt_arg: str = "",
    shots_arg: str = "@storyboard.json",
    audio_resolved: str = "",
    is_preview: bool = False,
) -> dict[str, Any]:
    """Single source of truth for Video generation (L0 -> L6 priority compiler + preview + execution)."""
    models_dir = cfg.get("models_dir", "")
    extra_roots = _fallback_model_roots(cfg, doc)
    target_size = resolve_video_size(req.aspect, req.mp, req.size)
    tw, th = [int(x) for x in target_size.split("x")]
    frames = seconds_to_h3_frames(req.seconds)
    gpu_cc = int(doc.get("gpu_cc") or 0)
    vram_gb = float(doc.get("vram_total_gb") or 0.0)
    vram_free_gb = float(doc.get("vram_free_gb") or 0.0)
    commit_avail_gb = float(doc.get("commit_avail_gb") or 0.0)
    policy = cfg.get("vram_policy", "auto")
    text_quant = _normalize_text_quant(str(cfg.get("text_quant") or "auto"))
    text_int4 = bool(cfg.get("text_int4", False) or text_quant == "int4")
    gpu_limit = _normalize_gpu_limit(req.gpu_limit if req.gpu_limit is not None else cfg.get("gpu_limit"))

    submode = (req.video_submode or "standard").strip().lower()
    if submode not in ("standard", "multiref", "fl2va", "inpaint", "shots"):
        submode = "standard"

    items = [x.strip() for x in req.ref_items if x.strip()]
    if submode == "multiref":
        img_refs = [x for x in items if not _is_video_path(x) and not _is_audio_path(x)][:9]
        vid_refs = [x for x in items if _is_video_path(x)][:16]
        aud_refs = [x for x in items if _is_audio_path(x)][:1]
    elif submode == "inpaint":
        img_refs = [x for x in items if not _is_video_path(x) and not _is_audio_path(x)][:6]
        if not img_refs and req.ref_image.strip():
            img_refs = [req.ref_image.strip()]
        vid_refs = [x for x in items if _is_video_path(x)][:1]
        aud_refs = [x for x in items if _is_audio_path(x)][:1]
    elif submode == "standard":
        img_refs = [req.ref_image.strip()] if req.ref_image.strip() else []
        vid_refs = []
        aud_refs = []
    else:
        img_refs = []
        vid_refs = []
        aud_refs = []

    refmod_entries = _parse_refmod_entries(req.refmods)

    is_pure_t2v = submode == "standard" and not img_refs and not items and not refmod_entries
    if submode == "inpaint":
        prefer_role = "ref2va"
    elif submode in ("fl2va", "shots") or is_pure_t2v:
        prefer_role = "fl2va"
    else:
        prefer_role = "ref2va"

    resolved_dwd = resolve_dwd_adapter(models_dir, req.dwd_adapter, gpu_cc=gpu_cc)
    has_dwd = bool(resolved_dwd)
    prefer_prec = "int8" if has_dwd else ""

    effective_ckpt, effective_lora = resolve_auto_checkpoint_and_lora(
        models_dir,
        req.checkpoint,
        req.lora,
        prefer_role,
        gpu_cc=gpu_cc,
        prefer_precision=prefer_prec,
        allow_missing_for_preview=is_preview,
        extra_roots=extra_roots,
    )

    tela_ver = str(doc.get("tela_version") or "")
    conflicts, valid_knots = _validate_l0_l2_l3_common(
        task_kind="video",
        submode=submode,
        effective_ckpt=effective_ckpt,
        effective_lora=effective_lora,
        lora2_file=req.lora2,
        lora_mode=req.lora_mode,
        dwd_adapter=resolved_dwd,
        dit_quant=req.dit_quant,
        text_quant=text_quant,
        attn_quant=req.attn_quant,
        vae_dec_quant=req.vae_dec_quant,
        ref_cache=req.ref_cache,
        sampler=req.sampler,
        steps=req.steps,
        knots_raw=req.knots,
        shift=req.shift,
        cfg=float(req.cfg or 1.0),
        step_cache=req.step_cache,
        gpu_cc=gpu_cc,
        tela_version=tela_ver,
        models_dir=models_dir,
        expert_override=bool(req.expert_override),
    )

    if req.dwd_adapter and req.dwd_adapter.strip().lower() == "auto_pih3" and not resolved_dwd:
        _add_conflict(
            conflicts,
            cid="dwd_not_installed",
            layer="L2",
            severity="error",
            hard=True,
            message="本机未安装 pi-H3 1.5 4步 DWD 适配器，请先在「模型管家」下载，或切换其它流派。",
            fix_label="关闭 DWD 切回 LightX2V 8步",
            fix_patch={"recipe_id": "builtin_lightx2v8"},
        )

    # L1/L4: v0.5.1 submode & multi-video / inpaint / shots validation
    all_vid_refs = [x for x in items if _is_video_path(x)] if submode == "multiref" else vid_refs
    if submode == "multiref":
        if not is_preview and not items and not refmod_entries:
            _add_conflict(conflicts, cid="multiref_empty", layer="L1", severity="error", hard=True, message="多参模式下请至少添加 1 个参考素材或 RefMod 模块。")
        bad_aac = [x for x in items if Path(x).suffix.lower() == ".aac"]
        if bad_aac:
            _add_conflict(conflicts, cid="bad_aac", layer="L1", severity="error", hard=True, message="Tela 不支持裸 .aac 音频，请转换为 .wav / .mp3 / .m4a / .flac / .ogg。")
        if len(all_vid_refs) > 16:
            _add_conflict(conflicts, cid="too_many_videos", layer="L1", severity="error", hard=True, message="多视频参考上限为 16 个（k_max_guides=16），请减少参考视频数量。")
        if len([x for x in items if _is_audio_path(x)]) > 1:
            _add_conflict(conflicts, cid="too_many_audios", layer="L1", severity="error", hard=True, message="多参模式最多支持 1 个参考音频。")
    if len(all_vid_refs) > 1 and not tela_version_at_least(tela_ver, (0, 5, 0)):
        _add_conflict(
            conflicts,
            cid="multi_video_requires_050",
            layer="L0",
            severity="error",
            hard=True,
            message=f"多视频合拍 (<Video 1..{len(all_vid_refs)}>) 需 tela v0.5.0+（当前为 tela {tela_ver}）。",
        )

    if submode == "fl2va" and not is_preview and not req.first_frame.strip() and not req.last_frame.strip():
        _add_conflict(conflicts, cid="fl2va_empty", layer="L1", severity="error", hard=True, message="首尾帧模式下请至少上传一张『起始首帧图』或『结束尾帧图』。")

    canvas_p = (req.canvas_path or "").strip()
    mask_p = (req.mask_path or "").strip()
    denoise_val = float(req.denoise if req.denoise is not None else 0.85)
    if submode == "inpaint":
        if not tela_version_at_least(tela_ver, (0, 5, 0)):
            _add_conflict(conflicts, cid="inpaint_requires_050", layer="L0", severity="error", hard=True, message=f"局部重绘 (--canvas) 需 tela v0.5.0+（当前为 tela {tela_ver}）。")
        if not canvas_p and not is_preview:
            _add_conflict(conflicts, cid="inpaint_canvas_missing", layer="L1", severity="error", hard=True, message="局部重绘模式必须上传『原视频底板 (--canvas)』。")
        if req.facefix and not mask_p and not is_preview:
            _add_conflict(conflicts, cid="facefix_mask_missing", layer="L1", severity="error", hard=True, message="启用高清局部精修 (--facefix) 必须上传『黑白遮罩 (--mask)』。")
        if not (0.0 < denoise_val <= 1.0):
            _add_conflict(conflicts, cid="invalid_denoise", layer="L3", severity="error", hard=True, message="重绘强度 (`--denoise`) 必须在 (0, 1] 范围内。", fix_label="设为 0.85", fix_patch={"denoise": 0.85})
        if infer_ckpt_role(effective_ckpt) == "image":
            _add_conflict(conflicts, cid="inpaint_requires_ref2va", layer="L3", severity="error", hard=False, message="局部重绘需配合 Ref2VA / FL2VA 底座，不能使用 PDD 静帧底座。", fix_label="切回自动底座", fix_patch={"checkpoint": "auto", "lora": "auto"}, expert_override=bool(req.expert_override))

    norm_shots: list[dict[str, Any]] = []
    if submode == "shots":
        if not tela_version_at_least(tela_ver, (0, 5, 0)):
            _add_conflict(conflicts, cid="shots_requires_050", layer="L0", severity="error", hard=True, message=f"故事板连拍 (`--shots`) 需 tela v0.5.0+（当前为 tela {tela_ver}）。")
        norm_shots, shot_errs = _normalize_shots_payload(req.shots)
        if shot_errs and (not is_preview or any("prompt" not in e for e in shot_errs)):
            _add_conflict(conflicts, cid="invalid_shots", layer="L1", severity="error", hard=True, message="故事板参数错误：" + "；".join(shot_errs[:2]))
        elif not norm_shots and not is_preview:
            _add_conflict(conflicts, cid="shots_empty", layer="L1", severity="error", hard=True, message="故事板模式请至少添加 1 个分镜条目。")

    if refmod_entries and not tela_version_at_least(tela_ver, (0, 5, 0)):
        _add_conflict(conflicts, cid="refmod_requires_050", layer="L0", severity="error", hard=True, message=f"`--refmod` 潜空间模块需 tela v0.5.0+（当前为 tela {tela_ver}）。")

    if gpu_limit >= 10 and not tela_version_at_least(tela_ver, (0, 4, 25)):
        _add_conflict(conflicts, cid="gpu_limit_requires_0425", layer="L0", severity="warn", hard=False, message=f"GPU 功耗限流 (`--gpu-limit`) 需 tela v0.4.25+，当前引擎 {tela_ver} 将不识别该参数。")

    spark_off = (req.spark_mode or "auto").strip().lower() == "off" or (
        (req.spark_mode or "auto").strip().lower() == "auto" and policy == "quality"
    )
    eff_cfg = float(req.cfg or 1.0)
    raw_wf = int(req.window_frames or 141)
    raw_wo = int(req.window_overlap or 39)
    eff_win_mode = "off" if (len(all_vid_refs) > 1 or submode in ("inpaint", "shots")) and req.window_mode == "auto" else req.window_mode
    prompt_beats = 1 if submode in ("inpaint", "shots") or len(all_vid_refs) > 1 else count_prompt_window_beats(req.prompt)
    vplan = evaluate_vram_and_window(
        vram_total_gb=vram_gb,
        vram_free_gb=vram_free_gb,
        commit_avail_gb=commit_avail_gb,
        ckpt_precision=infer_ckpt_precision(effective_ckpt),
        dit_quant=req.dit_quant,
        width=tw,
        height=th,
        frames=frames,
        is_image=False,
        is_swap=False,
        has_video_ref=bool(vid_refs),
        ref_img_count=len(img_refs),
        cfg=eff_cfg,
        spark_off=spark_off,
        spark_warmup=req.spark_warmup,
        has_dwd=has_dwd,
        window_mode=eff_win_mode,
        window_frames=raw_wf,
        window_overlap=raw_wo,
        vram_policy=policy,
        text_int4=text_int4,
        text_quant=text_quant,
        text_encoder=req.text_encoder,
        prompt_beats=prompt_beats,
        vram_budget_mode=str(cfg.get("vram_budget_mode") or "recommended"),
        vram_budget_custom_gb=float(cfg.get("vram_budget_custom_gb") or 0.0),
    )

    use_window = bool(vplan["use_window"])
    wf = int(vplan["window_frames"])
    wo = int(vplan["window_overlap"])
    actual_windows = int(vplan.get("actual_windows") or 1)

    if use_window and len(all_vid_refs) > 1:
        _add_conflict(
            conflicts,
            cid="multi_video_window_mutex",
            layer="L4",
            severity="error",
            hard=True,
            message="多视频参考 (>1) 在引擎底层禁止启用分窗滑窗 (`--window-frames`)。",
            fix_label="关闭分窗 (单次直出)",
            fix_patch={"window_mode": "off"},
        )
    if use_window and submode == "shots":
        use_window = False
        vplan["use_window"] = False
        actual_windows = 1

    valid_w_blend, w_blend_err = _parse_window_blend(req.window_blend)
    if use_window and w_blend_err:
        _add_conflict(
            conflicts,
            cid="invalid_window_blend",
            layer="L4",
            severity="error",
            hard=True,
            message=w_blend_err,
            fix_label="切回自动融合",
            fix_patch={"window_blend": "auto"},
        )
    elif use_window and valid_w_blend.startswith("warmup") and not tela_version_at_least(tela_ver, (0, 4, 23)):
        _add_conflict(
            conflicts,
            cid="warmup_blend_requires_0423",
            layer="L0",
            severity="warn",
            hard=False,
            message=f"`--window-blend {valid_w_blend}` 需 tela v0.4.23+，当前 {tela_ver} 建议升级引擎或改用 `pin` / `auto`。",
            fix_label="改用 pin 锁定接缝",
            fix_patch={"window_blend": "pin"},
        )

    if req.window_mode == "manual" and (raw_wf != wf or raw_wo != wo):
        _add_conflict(
            conflicts,
            cid="window_phase_snapped",
            layer="L4",
            severity="warn",
            hard=False,
            message=f"手动滑窗参数已自动对齐 MiniMax-H3 17k+5 相位网格：{raw_wf}/{raw_wo} → {wf}/{wo} 帧（防引擎 phase 报错）。",
            fix_label=f"对齐为 {wf}/{wo}",
            fix_patch={"window_frames": wf, "window_overlap": wo},
        )

    if use_window and (eff_cfg > 1.0 or has_dwd):
        if req.window_mode == "manual":
            if has_dwd:
                _add_conflict(
                    conflicts,
                    cid="window_dwd_mutex",
                    layer="L4",
                    severity="error",
                    hard=True,
                    message="长视频分窗 (MultiDiffusion) 与 pi-H3 DWD 适配器引擎级互斥。",
                    fix_label="关闭分窗 (单次直出)",
                    fix_patch={"window_mode": "off"},
                )
            if eff_cfg > 1.0:
                _add_conflict(
                    conflicts,
                    cid="window_cfg_mutex",
                    layer="L4",
                    severity="error",
                    hard=True,
                    message="长视频分窗 (MultiDiffusion) 不支持 CFG > 1.0，必须将 CFG 设为 1.0 或关闭分窗。",
                    fix_label="CFG 归 1.0",
                    fix_patch={"cfg": 1.0},
                )
        else:
            if eff_cfg > 1.0:
                eff_cfg = 1.0
                _add_conflict(
                    conflicts,
                    cid="auto_window_cfg_downgrade",
                    layer="L4",
                    severity="warn",
                    hard=False,
                    message="按 || 分窗渲染不支持 CFG > 1.0，执行时已自动降回 CFG=1.0。",
                    fix_label="同步 CFG=1.0",
                    fix_patch={"cfg": 1.0},
                )
            if has_dwd:
                use_window = False
                vplan["use_window"] = False
                actual_windows = 1

    # Prompt-beat vs Window consistency foolproofing
    if req.window_mode == "auto" and prompt_beats >= 2 and has_dwd:
        _add_conflict(
            conflicts,
            cid="dwd_ignores_prompt_beats",
            layer="L4",
            severity="warn",
            hard=False,
            message=f"提示词包含 {prompt_beats} 段 || 分窗符，但 pi-H3 DWD 模式不支持分窗，将整段一次直出；如需按段分窗请切换 LightX2V / Pika / CZX 流派。",
            fix_label="切回 LightX2V 8步",
            fix_patch={"recipe_id": "builtin_lightx2v8"},
        )
    elif req.window_mode == "off" and prompt_beats >= 2:
        _add_conflict(
            conflicts,
            cid="single_pass_with_prompt_beats",
            layer="L4",
            severity="warn",
            hard=False,
            message=f"提示词包含 {prompt_beats} 段 || 分窗符，但当前选择了「强制单次直出」，不会按 || 分窗；如需分段接力请切回「智能模式」。",
            fix_label="切回智能模式",
            fix_patch={"window_mode": "auto"},
        )
    elif use_window and actual_windows >= 2 and prompt_beats <= 1:
        _add_conflict(
            conflicts,
            cid="window_without_prompt_beats",
            layer="L4",
            severity="warn",
            hard=False,
            message=f"当前手动滑窗会把视频拆成 {actual_windows} 个窗口，但提示词未用 || 分段——所有窗口都会演同一段剧情导致画面重复！建议切回「智能模式（单次整段直出）」，或在提示词中用 || 写出 {actual_windows} 段剧情。",
            fix_label="切回智能整段直出",
            fix_patch={"window_mode": "auto"},
        )
    elif use_window and prompt_beats >= 2 and actual_windows != prompt_beats:
        ideal_wf, ideal_wo = compute_window_for_beats(frames, prompt_beats, wo)
        ideal_cnt = count_h3_windows(frames, ideal_wf, ideal_wo)
        if ideal_cnt == prompt_beats:
            _add_conflict(
                conflicts,
                cid="window_beat_count_mismatch",
                layer="L4",
                severity="warn",
                hard=False,
                message=f"提示词共有 {prompt_beats} 段 || 剧情，但当前滑窗 ({wf}/{wo}f) 会拆成 {actual_windows} 个窗口，段数不匹配。",
                fix_label=f"对齐为 {prompt_beats} 窗 ({ideal_wf}/{ideal_wo}f)",
                fix_patch={"window_frames": ideal_wf, "window_overlap": ideal_wo},
            )
        else:
            _add_conflict(
                conflicts,
                cid="window_beat_count_mismatch",
                layer="L4",
                severity="warn",
                hard=False,
                message=f"当前时长 {frames}f（{frames/24.0:.1f}s）最多拆出 {actual_windows} 个窗口（单窗下限 73f），但提示词写了 {prompt_beats} 段 ||，请拉长视频时长或合并部分 || 分段。",
            )
    elif not use_window and frames / 24.0 > MAX_SAFE_SINGLE_PASS_SECONDS:
        pass  # Evaluated uniformly via _analyze_video_window_safety guards below

    wsafe = _analyze_video_window_safety(req, cfg, vplan, frames, tw, th, use_window, vram_gb)
    dur_s = wsafe["dur"]
    rec_beats = recommend_long_video_beats(dur_s)
    vplan["est_tela_single_pass_gb"] = wsafe["est_tela_sp_gb"]
    vplan["effective_cli_budget_gb"] = wsafe["eff_cli_budget_gb"]
    vplan["single_pass_locked"] = bool(wsafe["single_pass_lock_wf"] > 0)
    vplan["single_pass_lock_wf"] = wsafe["single_pass_lock_wf"]
    vplan["recommended_beats"] = rec_beats

    if not wsafe["is_shots"] and not wsafe["is_inpaint"]:
        if dur_s > MAX_SAFE_SINGLE_PASS_SECONDS:
            if wsafe["has_multi_video"]:
                _add_conflict(
                    conflicts,
                    cid="multi_video_long_duration_risk",
                    layer="L4",
                    severity="warn",
                    hard=False,
                    message=f"当前为多视频参考且时长达 {dur_s:.1f}s，底层禁止多视频滑窗，超过 22 秒极易爆显存或重演，建议降至 20 秒以内或改用故事板。",
                    fix_label="降回 20s 安全时长",
                    fix_patch={"seconds": 20},
                )
            elif wsafe["prompt_beats"] <= 1 and not wsafe["has_explicit_wf_flag"]:
                _add_conflict(
                    conflicts,
                    cid="long_video_requires_prompt_beats",
                    layer="L4",
                    severity="error",
                    hard=True,
                    message=f"当前时长 {dur_s:.1f}s 已超 22 秒单段上限且未用 || 分段，直接生成会触发重复动作或爆显存！请至少拆为 {rec_beats} 段 || 或切换故事板。",
                    fix_label="AI 按时长自动拆 || 分段",
                    fix_patch={"ai_split_beats": rec_beats},
                )
                vplan["level"] = "err"
                vplan["summary"] = f"长视频（{dur_s:.1f}s）需先用 || 拆分为多段剧情，避免触发引擎重复执行单句提示词。"
            elif use_window and wf > HARD_SINGLE_WINDOW_FRAMES:
                _add_conflict(
                    conflicts,
                    cid="window_per_beat_too_long",
                    layer="L4",
                    severity="error",
                    hard=True,
                    message=f"当前 {dur_s:.1f}s 仅拆了 {wsafe['prompt_beats']} 段 ||，单窗长达 {wf/24.0:.1f}s（超过 22 秒上限），仍会重演或爆显存。请扩写为至少 {rec_beats} 段 ||。",
                    fix_label="AI 按时长自动拆 || 分段",
                    fix_patch={"ai_split_beats": rec_beats},
                )
                vplan["level"] = "err"
                vplan["summary"] = f"当前 || 分段过少导致单窗达 {wf/24.0:.1f}s，请增加分段避免重演或爆显存。"
            elif use_window and wf > 362:
                _add_conflict(
                    conflicts,
                    cid="window_per_beat_advisory",
                    layer="L4",
                    severity="warn",
                    hard=False,
                    message=f"当前单窗时长约 {wf/24.0:.1f}s（最佳为 6~10 秒），建议扩写到 {rec_beats} 段 || 以获得更连贯的动作演变与更低显存占用。",
                    fix_label="AI 按时长自动拆 || 分段",
                    fix_patch={"ai_split_beats": rec_beats},
                )
        elif not use_window and not wsafe["can_lock_single_pass"] and wsafe["tela_would_auto_window"] and not vplan.get("stream_floor_tight"):
            auto_beats = max(2, count_h3_windows(frames, 141, 39))
            _add_conflict(
                conflicts,
                cid="tela_auto_window_risk",
                layer="L5",
                severity="warn",
                hard=False,
                message=(
                    f"当前 {dur_s:.1f}s（含 {wsafe['img_cnt']} 张参考图）引擎负载约 {wsafe['est_tela_sp_gb']}G，"
                    f"已高于 {wsafe['eff_cli_budget_gb']:g}G 预算，直接单句运行会触发内部切窗导致剧情重复！请先降分辨率或改用 || 分段。"
                ),
                fix_label="AI 按时长自动拆 || 分段",
                fix_patch={"ai_split_beats": auto_beats},
            )
            if vplan.get("level") == "ok":
                vplan["level"] = "warn"
                vplan["summary"] = f"单次负载（~{wsafe['est_tela_sp_gb']}G）超出 {wsafe['eff_cli_budget_gb']:g}G 预算，可能触发自动分窗导致剧情重复，建议降分辨率或拆 ||。"

    # Spark warmup / dense high-load warning
    mp_sec = (tw * th / 1_000_000.0) * (frames / 24.0)
    if mp_sec >= 6.0 and (spark_off or (req.spark_warmup is not None and req.spark_warmup >= 0.1)):
        _add_conflict(
            conflicts,
            cid="high_load_dense_attn",
            layer="L4",
            severity="warn",
            hard=False,
            message=f"高像素长视频 ({tw}×{th} · {frames}帧) 下关闭 Spark 或开启 spark-warmup={req.spark_warmup} 会让前几步走 O(N²) 稠密注意力，显著推高显存与耗时。",
            fix_label="清空 warmup 走全稀疏加速",
            fix_patch={"spark_mode": "on", "spark_warmup": None},
        )

    # L5: Small-GPU resident=0 activation floor guard (warns before Tela is forced into internal windowing or OOM!)
    if vplan.get("stream_floor_tight"):
        cur_mp = (tw * th) / 1_000_000.0
        target_mp = "0.4" if vram_gb <= 7.0 else "0.5"
        fix_kw = (
            {"fix_label": f"降到 {target_mp} MP 安全档", "fix_patch": {"mp": target_mp}}
            if cur_mp > float(target_mp) + 0.08
            else {}
        )
        _add_conflict(
            conflicts,
            cid="small_vram_single_pass_tight",
            layer="L5",
            severity="warn",
            hard=False,
            message=(
                f"当前 {vram_gb:.0f}G 显存按块流式预算为 {vplan['vram_budget']}，即使 50 层全部流式卸载，"
                f"{cur_mp:.2f}MP × {frames/24.0:.1f}s 的单次激活显存仍约需 ~{vplan['est_stream_floor_gb']}G"
                "（超出预算，可能触发引擎内部强切窗导致剧情重复或爆显存）。建议降低像素档位、换用 INT4 底座，或在提示词用 || 写多段。"
            ),
            **fix_kw,
        )

    # Audio arg resolution (multi-video forced needs standalone audio; inpaint keeps canvas audio when available)
    audio_arg = audio_resolved.strip() if audio_resolved.strip() else (req.audio_mode or "generate")
    if not audio_resolved.strip():
        if audio_arg == "custom_file":
            audio_arg = req.audio_file.strip() if req.audio_file.strip() else "generate"
        elif audio_arg == "forced":
            if submode == "inpaint" and canvas_p:
                audio_arg = canvas_p
            elif len(vid_refs) > 1 and not (aud_refs or req.audio_file.strip()):
                audio_arg = "generate"
                _add_conflict(
                    conflicts,
                    cid="multi_video_forced_audio_fallback",
                    layer="L1",
                    severity="warn",
                    hard=False,
                    message="多视频参考时 `--audio forced` 必须配合独立音轨，已自动切换为 AI 同步音频 (`generate`)。",
                )
            elif not vid_refs:
                audio_arg = "generate"
        elif submode == "inpaint" and audio_arg == "auto":
            audio_arg = canvas_p or "generate"

    # Build real command
    flags = select_quant_and_lora_flags(
        effective_ckpt,
        effective_lora,
        vram_gb,
        policy,
        gpu_cc=gpu_cc,
        text_int4=text_int4,
        text_quant=text_quant,
        gpu_limit=gpu_limit,
        dit_quant=req.dit_quant,
        attn_quant=req.attn_quant,
        vae_enc_quant=req.vae_enc_quant,
        vae_dec_quant=req.vae_dec_quant,
        cuda_graph=req.cuda_graph,
        ref_vlm_drop=req.ref_vlm_drop,
        ref_cache=req.ref_cache,
        lora_strength=req.lora_strength,
        lora_mode=req.lora_mode,
        lora2_file=req.lora2,
        lora2_strength=req.lora2_strength,
        dwd_adapter=resolved_dwd,
        steps=req.steps,
        sampler=req.sampler,
        cfg=eff_cfg,
        shift=req.shift,
        knots=valid_knots,
        spark_mode=req.spark_mode,
        spark_tau=req.spark_tau,
        spark_warmup=req.spark_warmup,
        spark_min_rows=req.spark_min_rows,
        spark_topk=req.spark_topk,
        step_cache=req.step_cache,
        step_cache_thresh=req.step_cache_thresh,
        text_encoder=req.text_encoder,
        is_video=True,
        explicit_vram_budget=vplan["vram_budget"],
    )

    cmd = [
        str(TELA_EXE),
        "render",
        *_device_cli_flags(doc, cfg),
        "--models",
        models_dir,
        "--checkpoint",
        effective_ckpt,
        *flags,
        "--size",
        target_size,
        "--frames",
        str(frames),
        "--audio",
        audio_arg,
        "--crf",
        str(max(0, min(51, int(req.crf if req.crf is not None else 16)))),
        "--pix-fmt",
        req.pix_fmt if req.pix_fmt in ("yuv420p", "yuv444p") else "yuv420p",
        "--seed",
        str(req.seed),
    ]

    if eff_cfg > 1.0 and neg_prompt_arg:
        cmd += ["--prompt-neg", neg_prompt_arg]

    if use_window:
        w_rope = req.window_rope if req.window_rope in ("local", "global") else "local"
        cmd += ["--window-frames", str(wf), "--window-overlap", str(wo), "--window-rope", w_rope, "--window-blend", valid_w_blend]
    elif wsafe.get("single_pass_lock_wf", 0) > 0:
        cmd += ["--window-frames", str(wsafe["single_pass_lock_wf"])]

    for rm in refmod_entries:
        cmd += ["--refmod", rm["spec"]]

    if submode == "fl2va":
        if req.first_frame.strip():
            cmd += ["--first-frame", req.first_frame.strip()]
        if req.last_frame.strip():
            cmd += ["--last-frame", req.last_frame.strip()]
    elif submode == "inpaint":
        cmd += ["--canvas", canvas_p or "<canvas_video>"]
        mask_spec = _build_mask_cli_spec(mask_p, invert=req.mask_invert, grow=req.mask_grow, feather=req.mask_feather)
        if mask_spec:
            cmd += ["--mask", mask_spec]
        cmd += ["--denoise", f"{denoise_val:g}"]
        dd = (req.diff_diffusion or "auto").strip().lower()
        if dd in ("auto", "on", "off") and (dd != "auto" or mask_spec):
            cmd += ["--diff-diffusion", dd]
        if req.facefix:
            cmd += ["--facefix"]
        if img_refs:
            mp_cap = "0.92mp" if len(img_refs) <= 2 else "0.5mp"
            for ip in img_refs:
                cmd += ["--ref", f"{ip}:{mp_cap}"]
    elif submode == "multiref":
        ordered = img_refs + vid_refs + aud_refs
        mp_cap = "0.92mp" if len(img_refs) <= 2 else "0.5mp"
        for it in ordered:
            if _is_video_path(it) or _is_audio_path(it):
                cmd += ["--ref", it]
            else:
                cmd += ["--ref", f"{it}:{mp_cap}"]
    elif submode == "shots":
        if req.first_frame.strip():
            cmd += ["--first-frame", req.first_frame.strip()]
        if req.last_frame.strip():
            cmd += ["--last-frame", req.last_frame.strip()]
        cmd += ["--shots", shots_arg]
    else:
        if img_refs:
            cmd += ["--ref", f"{img_refs[0]}:0.92mp"]

    extra_tokens = parse_extra_cli_args(req.extra_args)
    conflicts.extend(_audit_extra_cli_args(extra_tokens, gpu_cc, tela_version=tela_ver))
    cmd += extra_tokens
    if "--preview" not in cmd:
        cmd += ["--preview", "on"]
    if submode != "shots":
        cmd += ["--prompt", prompt_arg]
    cmd += ["-o", out_path_str]

    has_hard_errors = any(c["severity"] == "error" and c["hard"] for c in conflicts)
    has_errors = any(c["severity"] == "error" for c in conflicts)
    has_warnings = any(c["severity"] == "warn" for c in conflicts)

    return {
        "ok": not has_errors,
        "cmd": cmd,
        "cmd_display": _format_cmd_display(cmd),
        "effective": {
            "checkpoint": effective_ckpt,
            "ckpt_role": infer_ckpt_role(effective_ckpt),
            "ckpt_precision": infer_ckpt_precision(effective_ckpt),
            "lora": effective_lora,
            "lora_family": infer_lora_family(effective_lora),
            "dwd_adapter": resolved_dwd,
            "video_submode": submode,
            "shots_count": len(norm_shots),
            "refmods": [rm["spec"] for rm in refmod_entries],
            "size": target_size,
            "frames": frames,
            "cfg": eff_cfg,
            "use_window": use_window,
            "window_frames": wf,
            "window_overlap": wo,
            "prompt_beats": prompt_beats,
            "actual_windows": actual_windows,
            "vram_budget": vplan["vram_budget"],
            "audio_arg": audio_arg,
            "ref_cache": req.ref_cache,
            "attn_quant": req.attn_quant,
            "gpu_limit": gpu_limit,
            "gpu_device": int(doc.get("gpu_device") or 0),
            "gpu_count": int(doc.get("gpu_count") or 1),
        },
        "vram_plan": vplan,
        "conflicts": conflicts,
        "has_errors": has_errors,
        "has_hard_errors": has_hard_errors,
        "has_warnings": has_warnings,
    }


def compile_swap_plan(
    req: "SwapGenReq",
    cfg: dict[str, Any],
    doc: dict[str, Any],
    *,
    target_size: str = "",
    clip_dur: float = 0.0,
    final_audio: str = "",
    guide_input_path_str: str = "<guide_video>",
    out_path_str: str = "outputs/swaps/preview.mp4",
    prompt_arg: str = "@prompt.txt",
    neg_prompt_arg: str = "",
    is_preview: bool = False,
) -> dict[str, Any]:
    """Single source of truth for Video Swap (L0 -> L6 priority compiler + preview + execution)."""
    models_dir = cfg.get("models_dir", "")
    extra_roots = _fallback_model_roots(cfg, doc)
    gpu_cc = int(doc.get("gpu_cc") or 0)
    tela_ver = str(doc.get("tela_version") or "")
    vram_gb = float(doc.get("vram_total_gb") or 0.0)
    vram_free_gb = float(doc.get("vram_free_gb") or 0.0)
    commit_avail_gb = float(doc.get("commit_avail_gb") or 0.0)
    policy = cfg.get("vram_policy", "auto")
    text_quant = _normalize_text_quant(str(cfg.get("text_quant") or "auto"))
    text_int4 = bool(cfg.get("text_int4", False) or text_quant == "int4")
    gpu_limit = _normalize_gpu_limit(req.gpu_limit if req.gpu_limit is not None else cfg.get("gpu_limit"))

    swap_engine = (req.swap_engine or "ref2va").strip().lower()
    if swap_engine not in ("ref2va", "viggle_swap", "viggle_edit"):
        swap_engine = "ref2va"
    is_remake = swap_engine in ("viggle_swap", "viggle_edit")

    if not target_size:
        asp = req.aspect if req.aspect and req.aspect != "auto" else "9:16"
        default_mp = "0.57" if is_remake else "0.98"
        target_size = resolve_video_size(asp, req.mp or default_mp, "")
    tw, th = [int(x) for x in target_size.split("x")]
    if clip_dur <= 0:
        clip_dur = 5.0 if req.duration_mode == "preview_5s" else 15.0
    frames = max(1, int(round(clip_dur * 24.0))) if is_remake else seconds_to_h3_frames(clip_dur)

    prefer_role = "remake_edit" if swap_engine == "viggle_edit" else ("remake_swap" if swap_engine == "viggle_swap" else "ref2va")
    final_ckpt, final_lora = resolve_auto_checkpoint_and_lora(
        models_dir,
        req.checkpoint,
        "none" if is_remake else req.lora,
        prefer_role,
        gpu_cc=gpu_cc,
        allow_missing_for_preview=is_preview,
        extra_roots=extra_roots,
    )

    conflicts, valid_knots = _validate_l0_l2_l3_common(
        task_kind="swap",
        submode=swap_engine,
        effective_ckpt=final_ckpt,
        effective_lora=final_lora,
        lora2_file="" if is_remake else req.lora2,
        lora_mode=req.lora_mode,
        dwd_adapter="",
        dit_quant=req.dit_quant,
        text_quant=text_quant,
        attn_quant=req.attn_quant,
        vae_dec_quant=req.vae_dec_quant,
        ref_cache=req.ref_cache,
        swap_engine=swap_engine,
        sampler="euler" if is_remake else req.sampler,
        steps=0 if is_remake else req.steps,
        knots_raw=req.knots,
        shift="" if is_remake else req.shift,
        cfg=1.0 if is_remake else float(req.cfg or 1.0),
        step_cache="off" if is_remake else req.step_cache,
        gpu_cc=gpu_cc,
        tela_version=tela_ver,
        models_dir=models_dir,
        expert_override=bool(req.expert_override),
    )

    extra_imgs = [p.strip() for p in req.extra_ref_images if p.strip()][:6]
    role_raw = (req.role_image or "").strip()
    has_role_raw = bool(role_raw)
    raw_ref_imgs = (1 if (has_role_raw and role_raw != "<role_image>") else 0) + len(extra_imgs)
    if is_preview and role_raw == "<role_image>":
        raw_ref_imgs = 1 + len(extra_imgs)

    scan_rm = scan_models_directory(Path(models_dir) if models_dir else None, gpu_cc=gpu_cc, extra_roots=extra_roots) if models_dir else {}
    refmod_entries = _parse_refmod_entries(req.refmods, scan_refmods=scan_rm.get("available_refmods"))
    visual_refmods = sum(1 for rm in refmod_entries if rm["has_visual"])
    total_ref_imgs = raw_ref_imgs + visual_refmods

    if refmod_entries and not tela_version_at_least(tela_ver, (0, 5, 0)):
        _add_conflict(conflicts, cid="refmod_requires_050", layer="L0", severity="error", hard=True, message=f"`--refmod` 潜空间模块需 tela v0.5.0+（当前为 tela {tela_ver}）。")
    if gpu_limit >= 10 and not tela_version_at_least(tela_ver, (0, 4, 25)):
        _add_conflict(conflicts, cid="gpu_limit_requires_0425", layer="L0", severity="warn", hard=False, message=f"GPU 功耗限流 (`--gpu-limit`) 需 tela v0.4.25+，当前引擎 {tela_ver} 将不识别该参数。")

    if not is_preview and (raw_ref_imgs + visual_refmods) == 0:
        _add_conflict(
            conflicts,
            cid="swap_ref_missing",
            layer="L1",
            severity="error",
            hard=True,
            message="请上传至少 1 张角色参考图（或在 v0.5.1+ 中挂载视觉 RefMod 模块）。",
        )

    # Check Viggle Remake model availability & `--pins` validation
    pins_list: list[int] = []
    pins_csv = ""
    eff_keyframe_until = max(0.0, min(1.0, float(req.keyframe_until if req.keyframe_until is not None else 0.9)))
    if is_remake:
        if models_dir:
            has_match = any(d["filename"] == final_ckpt for d in scan_rm.get("available_dit", []))
            if not has_match:
                _add_conflict(
                    conflicts,
                    cid="viggle_remake_ckpt_missing",
                    layer="L1",
                    severity="error",
                    hard=True,
                    message=f"本机未安装 Viggle Remake 底座 `{final_ckpt}`，请先在「模型管家」下载（v0.5.1 已有 11.8G INT4 轻量版）。",
                    fix_label="切回 Ref2VA 经典换人",
                    fix_patch={"swap_engine": "ref2va", "checkpoint": "auto"},
                )
        pins_list, pins_err = parse_and_validate_pins(req.pins)
        if pins_err:
            _add_conflict(
                conflicts,
                cid="invalid_pins",
                layer="L3",
                severity="error",
                hard=True,
                message=pins_err,
                fix_label="清空关键帧号",
                fix_patch={"pins": ""},
            )
        elif pins_list:
            pins_csv = ",".join(str(x) for x in pins_list)
            if len(pins_list) != raw_ref_imgs:
                _add_conflict(
                    conflicts,
                    cid="pins_count_mismatch",
                    layer="L3",
                    severity="error",
                    hard=True,
                    message=f"关键帧号 (--pins {pins_csv}) 共有 {len(pins_list)} 个，但原始参考图共 {raw_ref_imgs} 张（注：RefMod 不占用 --pins 名额）；每个帧号须对应 1 张原始参考图。",
                    fix_label="清空关键帧号",
                    fix_patch={"pins": ""},
                )
            elif frames > 0 and max(pins_list) >= frames:
                fix_kw = (
                    {"fix_label": "切为完整原视频", "fix_patch": {"duration_mode": "full"}}
                    if req.duration_mode == "preview_5s"
                    else {"fix_label": "清空关键帧号", "fix_patch": {"pins": ""}}
                )
                _add_conflict(
                    conflicts,
                    cid="pins_out_of_range",
                    layer="L3",
                    severity="error",
                    hard=True,
                    message=f"关键帧号 {max(pins_list)} 超出当前片段总帧数（约 {frames} 帧，合法范围 0..{max(0, frames - 1)}）。",
                    **fix_kw,
                )
        elif swap_engine == "viggle_edit":
            _add_conflict(
                conflicts,
                cid="viggle_edit_recommend_pins",
                layer="L3",
                severity="info",
                hard=False,
                message="Viggle 视频编辑模式通常配合 `--pins`（如 0 或 12,190）锚定修改后的关键帧；留空则按非锚定模式参考。",
            )
        if pins_csv and eff_keyframe_until > 0.0 and (req.ref_cache or "off").strip().lower() not in ("", "off"):
            _add_conflict(
                conflicts,
                cid="remake_pins_ref_cache_disabled",
                layer="L4",
                severity="info",
                hard=False,
                message="Viggle Remake 启用动态关键帧释放 (`--pins` + `keyframe-until > 0`) 时会自动跳过 `--ref-cache` 以确保画面稳定。",
            )

    spark_off = (req.spark_mode or "auto").strip().lower() == "off" or (
        not is_remake and (req.spark_mode or "auto").strip().lower() == "auto" and policy == "quality"
    )
    eff_cfg = 1.0 if is_remake else float(req.cfg or 1.0)
    raw_wf = int(req.window_frames or 141)
    raw_wo = int(req.window_overlap or 39)

    vplan = evaluate_vram_and_window(
        vram_total_gb=vram_gb,
        vram_free_gb=vram_free_gb,
        commit_avail_gb=commit_avail_gb,
        ckpt_precision=infer_ckpt_precision(final_ckpt),
        dit_quant=req.dit_quant,
        width=tw,
        height=th,
        frames=frames,
        is_image=False,
        is_swap=True,
        has_video_ref=True,
        ref_img_count=total_ref_imgs,
        cfg=eff_cfg,
        spark_off=spark_off,
        spark_warmup=req.spark_warmup,
        has_dwd=False,
        window_mode="off" if is_remake else req.window_mode,
        window_frames=raw_wf,
        window_overlap=raw_wo,
        vram_policy=policy,
        text_int4=text_int4,
        text_quant=text_quant,
        text_encoder=req.text_encoder,
        vram_budget_mode=str(cfg.get("vram_budget_mode") or "recommended"),
        vram_budget_custom_gb=float(cfg.get("vram_budget_custom_gb") or 0.0),
    )

    use_window = bool(vplan["use_window"])
    wf = int(vplan["window_frames"])
    wo = int(vplan["window_overlap"])
    valid_w_blend, w_blend_err = _parse_window_blend(req.window_blend)
    if use_window and w_blend_err:
        _add_conflict(
            conflicts,
            cid="invalid_window_blend",
            layer="L4",
            severity="error",
            hard=True,
            message=w_blend_err,
            fix_label="切回自动融合",
            fix_patch={"window_blend": "auto"},
        )

    if req.window_mode == "manual" and (raw_wf != wf or raw_wo != wo):
        _add_conflict(
            conflicts,
            cid="window_phase_snapped",
            layer="L4",
            severity="warn",
            hard=False,
            message=f"换人手动滑窗已自动对齐 17k+5 网格：{raw_wf}/{raw_wo} → {wf}/{wo} 帧。",
            fix_label=f"对齐为 {wf}/{wo}",
            fix_patch={"window_frames": wf, "window_overlap": wo},
        )

    if use_window and eff_cfg > 1.0:
        if req.window_mode == "manual":
            _add_conflict(
                conflicts,
                cid="window_cfg_mutex",
                layer="L4",
                severity="error",
                hard=True,
                message="长视频分窗换人不支持 CFG > 1.0。",
                fix_label="CFG 归 1.0",
                fix_patch={"cfg": 1.0},
            )
        else:
            eff_cfg = 1.0
            _add_conflict(
                conflicts,
                cid="auto_window_cfg_downgrade",
                layer="L4",
                severity="warn",
                hard=False,
                message="长视频自动分窗不支持 CFG > 1.0，已自动降回 CFG=1.0。",
                fix_label="同步 CFG=1.0",
                fix_patch={"cfg": 1.0},
            )

    # Hard engine rule (tela.dll): windowed MultiDiffusion & Viggle Remake reject codec/pcrg ref_tokens!
    rtok = (req.ref_tokens or "full").strip().lower()
    want_codec = (not is_remake) and (req.use_codecopsd or rtok == "codec")
    want_pcrg = (not is_remake) and rtok.startswith("pcrg")
    eff_ref_tokens = "full"
    codec_file = Path(models_dir) / "loras" / "codecopsd_minimax_h3_ref2va.safetensors" if models_dir else Path()
    if want_codec or want_pcrg:
        if use_window:
            _add_conflict(
                conflicts,
                cid="window_reftokens_mutex",
                layer="L4",
                severity="warn",
                hard=False,
                message="长视频分窗与参考 Token 裁剪（CodecOPSD / PCRG）引擎级互斥，执行时将自动回退全量参考 Token (full)。",
                fix_label="切回 full 参考 Token",
                fix_patch={"ref_tokens": "full"},
            )
            eff_ref_tokens = "full"
        elif want_codec:
            if doc.get("codec_gazer") is False:
                _add_conflict(
                    conflicts,
                    cid="codecopsd_no_gazer",
                    layer="L0",
                    severity="warn",
                    hard=False,
                    message="当前 Windows 版 tela 引擎未内置 CodecOPSD 码流分析器 (codec_gazer=false)，已自动回退 full；建议改用 `--ref-cache auto` 获取 1.45× 加速。",
                    fix_label="改用 DnA 参考缓存 (auto)",
                    fix_patch={"ref_tokens": "full", "ref_cache": "auto"},
                )
                eff_ref_tokens = "full"
            elif codec_file.is_file():
                eff_ref_tokens = "codec"
            else:
                _add_conflict(
                    conflicts,
                    cid="codecopsd_missing",
                    layer="L3",
                    severity="warn",
                    hard=False,
                    message="未安装 codecopsd_minimax_h3_ref2va.safetensors，将回退全量参考 Token (full)。",
                    fix_label="切回 full",
                    fix_patch={"ref_tokens": "full"},
                )
                eff_ref_tokens = "full"
        elif want_pcrg:
            eff_ref_tokens = rtok

    if vplan["anti_wddm_triggered"] and req.window_mode == "off" and frames > wf and eff_cfg <= 1.0:
        _add_conflict(
            conflicts,
            cid="forced_single_pass_wddm_guard",
            layer="L5",
            severity="warn",
            hard=False,
            message=f"换人强制单次直出峰值约 {vplan['est_single_pass_gb']}G 超出安全显存 {vplan['safe_budget_gb']}G，已注入 `--vram-budget {vplan['vram_budget']}` 防 WDDM 假死。",
            fix_label="切回自动滑窗",
            fix_patch={"window_mode": "auto"},
        )
    if vplan.get("stream_floor_tight"):
        cur_mp = (tw * th) / 1_000_000.0
        target_mp = "0.4" if vram_gb <= 7.0 else "0.5"
        fix_kw = (
            {"fix_label": f"降到 {target_mp} MP 安全档", "fix_patch": {"mp": target_mp}}
            if cur_mp > float(target_mp) + 0.08
            else {}
        )
        _add_conflict(
            conflicts,
            cid="small_vram_single_pass_tight",
            layer="L5",
            severity="warn",
            hard=False,
            message=(
                f"当前 {vram_gb:.0f}G 显存按块流式预算为 {vplan['vram_budget']}，"
                f"即使 50 层全流式卸载，换人单次激活仍约需 ~{vplan['est_stream_floor_gb']}G，建议降低分辨率档位。"
            ),
            **fix_kw,
        )

    flags = select_quant_and_lora_flags(
        final_ckpt,
        final_lora,
        vram_gb,
        policy,
        gpu_cc=gpu_cc,
        text_int4=text_int4,
        text_quant=text_quant,
        gpu_limit=gpu_limit,
        dit_quant=req.dit_quant,
        attn_quant=req.attn_quant,
        vae_enc_quant=req.vae_enc_quant,
        vae_dec_quant=req.vae_dec_quant,
        cuda_graph=req.cuda_graph,
        ref_vlm_drop=req.ref_vlm_drop,
        ref_cache=req.ref_cache,
        remake_mode=swap_engine if is_remake else "",
        pins_csv=pins_csv,
        keyframe_until=eff_keyframe_until,
        lora_strength=req.lora_strength,
        lora_mode=req.lora_mode,
        lora2_file=req.lora2,
        lora2_strength=req.lora2_strength,
        steps=req.steps,
        sampler=req.sampler,
        cfg=eff_cfg,
        shift=req.shift,
        knots=valid_knots,
        spark_mode=req.spark_mode,
        spark_tau=req.spark_tau,
        spark_warmup=req.spark_warmup,
        spark_min_rows=req.spark_min_rows,
        step_cache=req.step_cache,
        step_cache_thresh=req.step_cache_thresh,
        text_encoder=req.text_encoder,
        is_video=True,
        explicit_vram_budget=vplan["vram_budget"],
    )

    cmd = [
        str(TELA_EXE),
        "render",
        *_device_cli_flags(doc, cfg),
        "--models",
        models_dir,
        "--checkpoint",
        final_ckpt,
        *flags,
    ]
    if eff_ref_tokens == "codec":
        cmd += ["--lora", "codecopsd_minimax_h3_ref2va.safetensors:1.0:ref", "--ref-tokens", "codec"]
    elif eff_ref_tokens.startswith("pcrg"):
        cmd += ["--ref-tokens", eff_ref_tokens]

    if req.ref_mask and req.ref_mask.strip():
        cmd += ["--ref-mask", req.ref_mask.strip()]

    img_cap = "0.92mp" if not extra_imgs else "0.6mp"
    role_ref = req.role_image.strip()
    out_mp = round((tw * th) / 1_000_000.0, 2)
    guide_mp = _resolve_guide_mp(
        req.guide_mp,
        req.char_type,
        is_remake=is_remake,
        has_pins=bool(pins_csv),
        output_mp=out_mp,
    )
    guide_ref_spec = f"{guide_input_path_str}:{guide_mp}mp" if guide_mp else guide_input_path_str
    eff_audio = final_audio or ("forced" if req.audio_mode in ("auto", "forced", "") else req.audio_mode)

    for rm in refmod_entries:
        cmd += ["--refmod", rm["spec"]]

    if is_remake:
        # Official Viggle Remake `--remake on`: guide first, then optional raw PNG sheets (0 raw sheets OK if visual RefMod present)
        cmd += ["--ref", guide_ref_spec]
        if role_ref:
            cmd += ["--ref", role_ref]
        for ep in extra_imgs:
            cmd += ["--ref", ep]
    else:
        if role_ref:
            cmd += ["--ref", f"{role_ref}:{img_cap}"]
        for ep in extra_imgs:
            cmd += ["--ref", f"{ep}:0.5mp"]
        cmd += ["--ref", guide_ref_spec]

    cmd += [
        "--size",
        target_size,
        "--audio",
        eff_audio,
        "--crf",
        str(max(0, min(51, int(req.crf if req.crf is not None else 16)))),
        "--pix-fmt",
        req.pix_fmt if req.pix_fmt in ("yuv420p", "yuv444p") else "yuv420p",
        "--seed",
        str(req.seed),
    ]

    if eff_cfg > 1.0 and neg_prompt_arg:
        cmd += ["--prompt-neg", neg_prompt_arg]

    if use_window:
        w_rope = req.window_rope if req.window_rope in ("local", "global") else "local"
        cmd += ["--window-frames", str(wf), "--window-overlap", str(wo), "--window-rope", w_rope, "--window-blend", valid_w_blend]
    elif (
        (req.window_mode or "auto").strip().lower() == "off"
        and frames > 22
        and (frames / 24.0) <= MAX_SAFE_SINGLE_PASS_SECONDS
        and not vplan.get("stream_floor_tight")
        and not vplan.get("commit_tight")
        and not any(tok == "--window-frames" for tok in parse_extra_cli_args(req.extra_args))
        and resolve_effective_vram_budget_gb(vram_gb, policy, vplan.get("vram_budget", "")) > 0
    ):
        cmd += ["--window-frames", str(ceil_h3_window_frames(frames))]

    extra_tokens = parse_extra_cli_args(req.extra_args)
    conflicts.extend(_audit_extra_cli_args(extra_tokens, gpu_cc, tela_version=tela_ver))
    cmd += extra_tokens
    if "--preview" not in cmd:
        cmd += ["--preview", "on"]
    cmd += ["--prompt", prompt_arg, "-o", out_path_str]

    has_hard_errors = any(c["severity"] == "error" and c["hard"] for c in conflicts)
    has_errors = any(c["severity"] == "error" for c in conflicts)
    has_warnings = any(c["severity"] == "warn" for c in conflicts)

    return {
        "ok": not has_errors,
        "cmd": cmd,
        "cmd_display": _format_cmd_display(cmd),
        "effective": {
            "checkpoint": final_ckpt,
            "ckpt_role": infer_ckpt_role(final_ckpt),
            "ckpt_precision": infer_ckpt_precision(final_ckpt),
            "lora": final_lora,
            "lora_family": infer_lora_family(final_lora),
            "size": target_size,
            "frames": frames,
            "cfg": eff_cfg,
            "use_window": use_window,
            "window_frames": wf,
            "window_overlap": wo,
            "vram_budget": vplan["vram_budget"],
            "ref_tokens": eff_ref_tokens,
            "ref_cache": req.ref_cache,
            "attn_quant": req.attn_quant,
            "swap_engine": swap_engine,
            "refmods": [rm["spec"] for rm in refmod_entries],
            "pins": pins_csv,
            "keyframe_until": eff_keyframe_until if (is_remake and pins_csv) else 0.0,
            "guide_mp": guide_mp,
            "gpu_limit": gpu_limit,
            "gpu_device": int(doc.get("gpu_device") or 0),
            "gpu_count": int(doc.get("gpu_count") or 1),
        },
        "vram_plan": vplan,
        "conflicts": conflicts,
        "has_errors": has_errors,
        "has_hard_errors": has_hard_errors,
        "has_warnings": has_warnings,
    }


def compile_image_plan(
    req: "ImageGenReq",
    cfg: dict[str, Any],
    doc: dict[str, Any],
    *,
    out_path_str: str = "outputs/images/preview.png",
    prompt_arg: str = "@prompt.txt",
    neg_prompt_arg: str = "",
    is_preview: bool = False,
) -> dict[str, Any]:
    """Single source of truth for Still Image generation & Inpaint (L0 -> L6 priority compiler)."""
    models_dir = cfg.get("models_dir", "")
    extra_roots = _fallback_model_roots(cfg, doc)
    size = IMAGE_SIZE_MAP.get((req.aspect, req.megapixels), "1536x2720")
    tw, th = [int(x) for x in size.split("x")]
    gpu_cc = int(doc.get("gpu_cc") or 0)
    tela_ver = str(doc.get("tela_version") or "")
    vram_gb = float(doc.get("vram_total_gb") or 0.0)
    vram_free_gb = float(doc.get("vram_free_gb") or 0.0)
    commit_avail_gb = float(doc.get("commit_avail_gb") or 0.0)
    policy = cfg.get("vram_policy", "auto")
    text_quant = _normalize_text_quant(str(cfg.get("text_quant") or "auto"))
    text_int4 = bool(cfg.get("text_int4", False) or text_quant == "int4")
    gpu_limit = _normalize_gpu_limit(req.gpu_limit if req.gpu_limit is not None else cfg.get("gpu_limit"))

    submode = (req.image_submode or "standard").strip().lower()
    if submode not in ("standard", "inpaint"):
        submode = "standard"
    canvas_p = (req.canvas_path or "").strip()
    if canvas_p and submode != "inpaint":
        submode = "inpaint"
    is_inpaint = submode == "inpaint"
    prefer_role = "ref2va" if is_inpaint else "image"

    final_ckpt, final_lora = resolve_auto_checkpoint_and_lora(
        models_dir,
        req.checkpoint,
        req.lora,
        prefer_role,
        gpu_cc=gpu_cc,
        allow_missing_for_preview=is_preview,
        extra_roots=extra_roots,
    )
    img_vae = (req.image_vae or "auto").strip()
    refs = [r.strip() for r in req.ref_images if r.strip()]
    if not refs and req.ref_image.strip():
        refs = [req.ref_image.strip()]
    refs = refs[:9]
    refmod_entries = _parse_refmod_entries(req.refmods)

    conflicts, valid_knots = _validate_l0_l2_l3_common(
        task_kind="image",
        submode=submode,
        effective_ckpt=final_ckpt,
        effective_lora=final_lora,
        lora2_file=req.lora2,
        lora_mode=req.lora_mode,
        dwd_adapter="",
        dit_quant=req.dit_quant,
        text_quant=text_quant,
        attn_quant=req.attn_quant,
        vae_dec_quant="int8",
        sampler=req.sampler,
        steps=req.steps,
        knots_raw=req.knots,
        shift=req.shift,
        cfg=float(req.cfg or 1.0),
        step_cache="off",
        gpu_cc=gpu_cc,
        tela_version=tela_ver,
        models_dir=models_dir,
        expert_override=bool(req.expert_override),
    )

    mask_p = (req.mask_path or "").strip()
    denoise_val = float(req.denoise if req.denoise is not None else 0.75)
    if is_inpaint:
        if not tela_version_at_least(tela_ver, (0, 5, 0)):
            _add_conflict(conflicts, cid="inpaint_requires_050", layer="L0", severity="error", hard=True, message=f"静帧局部重绘 (`--canvas`) 需 tela v0.5.0+（当前为 tela {tela_ver}）。")
        if not canvas_p and not is_preview:
            _add_conflict(conflicts, cid="inpaint_canvas_missing", layer="L1", severity="error", hard=True, message="静帧局部重绘模式请上传『待修改原图 (--canvas)』。")
        if req.facefix and not mask_p and not is_preview:
            _add_conflict(conflicts, cid="facefix_mask_missing", layer="L1", severity="error", hard=True, message="启用高清人脸/局部精修 (`--facefix`) 必须上传『黑白遮罩 (--mask)』。")
        if not (0.0 < denoise_val <= 1.0):
            _add_conflict(conflicts, cid="invalid_denoise", layer="L3", severity="error", hard=True, message="重绘强度 (`--denoise`) 必须在 (0, 1] 范围内。", fix_label="设为 0.75", fix_patch={"denoise": 0.75})
        if infer_ckpt_role(final_ckpt) == "image":
            _add_conflict(conflicts, cid="inpaint_image_requires_ref2va", layer="L3", severity="error", hard=False, message="静帧局部重绘 / FaceFix 需使用 `Ref2VA` 底座 + Pika LoRA，不能用 PDD H3-Image 底座。", fix_label="切回自动 Ref2VA 底座", fix_patch={"checkpoint": "auto", "lora": "auto"}, expert_override=bool(req.expert_override))

    if refmod_entries and not tela_version_at_least(tela_ver, (0, 5, 0)):
        _add_conflict(conflicts, cid="refmod_requires_050", layer="L0", severity="error", hard=True, message=f"`--refmod` 潜空间模块需 tela v0.5.0+（当前为 tela {tela_ver}）。")
    if gpu_limit >= 10 and not tela_version_at_least(tela_ver, (0, 4, 25)):
        _add_conflict(conflicts, cid="gpu_limit_requires_0425", layer="L0", severity="warn", hard=False, message=f"GPU 功耗限流 (`--gpu-limit`) 需 tela v0.4.25+。")

    vplan = evaluate_vram_and_window(
        vram_total_gb=vram_gb,
        vram_free_gb=vram_free_gb,
        commit_avail_gb=commit_avail_gb,
        ckpt_precision=infer_ckpt_precision(final_ckpt),
        dit_quant=req.dit_quant,
        width=tw,
        height=th,
        frames=1,
        is_image=True,
        is_swap=False,
        has_video_ref=False,
        ref_img_count=len(refs),
        cfg=float(req.cfg or 1.0),
        spark_off=False,
        spark_warmup=None,
        has_dwd=False,
        window_mode="off",
        window_frames=141,
        window_overlap=39,
        vram_policy=policy,
        text_int4=text_int4,
        text_quant=text_quant,
        text_encoder=req.text_encoder,
        vram_budget_mode=str(cfg.get("vram_budget_mode") or "recommended"),
        vram_budget_custom_gb=float(cfg.get("vram_budget_custom_gb") or 0.0),
    )

    flags = select_quant_and_lora_flags(
        final_ckpt,
        final_lora,
        vram_gb,
        policy,
        gpu_cc=gpu_cc,
        text_int4=text_int4,
        text_quant=text_quant,
        gpu_limit=gpu_limit,
        dit_quant=req.dit_quant,
        attn_quant=req.attn_quant,
        cuda_graph=req.cuda_graph,
        lora_strength=req.lora_strength,
        lora_mode=req.lora_mode,
        lora2_file=req.lora2,
        lora2_strength=req.lora2_strength,
        steps=req.steps,
        sampler=req.sampler,
        cfg=float(req.cfg or 1.0),
        shift=req.shift,
        knots=valid_knots,
        text_encoder=req.text_encoder,
        is_video=False,
        explicit_vram_budget=vplan["vram_budget"],
    )

    cmd = [
        str(TELA_EXE),
        "render",
        *_device_cli_flags(doc, cfg),
        "--models",
        models_dir,
        "--checkpoint",
        final_ckpt,
        "--image-vae",
        img_vae,
        *flags,
        "--size",
        size,
        "--frames",
        "1",
        "--audio",
        "none",
        "--seed",
        str(req.seed),
    ]
    if float(req.cfg or 1.0) > 1.0 and neg_prompt_arg:
        cmd += ["--prompt-neg", neg_prompt_arg]
    for rm in refmod_entries:
        cmd += ["--refmod", rm["spec"]]
    if is_inpaint:
        cmd += ["--canvas", canvas_p or "<canvas_image>"]
        mask_spec = _build_mask_cli_spec(mask_p, invert=req.mask_invert, grow=req.mask_grow, feather=req.mask_feather)
        if mask_spec:
            cmd += ["--mask", mask_spec]
        cmd += ["--denoise", f"{denoise_val:g}"]
        dd = (req.diff_diffusion or "auto").strip().lower()
        if dd in ("auto", "on", "off") and (dd != "auto" or mask_spec):
            cmd += ["--diff-diffusion", dd]
        if req.facefix:
            cmd += ["--facefix"]
    if refs:
        mp_cap = "0.92mp" if len(refs) <= 2 else "0.5mp"
        for rp in refs:
            cmd += ["--ref", f"{rp}:{mp_cap}"]

    extra_tokens = parse_extra_cli_args(req.extra_args)
    conflicts.extend(_audit_extra_cli_args(extra_tokens, gpu_cc, tela_version=tela_ver))
    cmd += extra_tokens
    if "--preview" not in cmd:
        cmd += ["--preview", "on"]
    cmd += ["--prompt", prompt_arg, "-o", out_path_str]

    has_hard_errors = any(c["severity"] == "error" and c["hard"] for c in conflicts)
    has_errors = any(c["severity"] == "error" for c in conflicts)
    has_warnings = any(c["severity"] == "warn" for c in conflicts)

    return {
        "ok": not has_errors,
        "cmd": cmd,
        "cmd_display": _format_cmd_display(cmd),
        "effective": {
            "checkpoint": final_ckpt,
            "ckpt_role": infer_ckpt_role(final_ckpt),
            "ckpt_precision": infer_ckpt_precision(final_ckpt),
            "lora": final_lora,
            "lora_family": infer_lora_family(final_lora),
            "image_submode": submode,
            "refmods": [rm["spec"] for rm in refmod_entries],
            "size": size,
            "frames": 1,
            "cfg": float(req.cfg or 1.0),
            "use_window": False,
            "vram_budget": vplan["vram_budget"],
            "gpu_limit": gpu_limit,
            "gpu_device": int(doc.get("gpu_device") or 0),
            "gpu_count": int(doc.get("gpu_count") or 1),
        },
        "vram_plan": vplan,
        "conflicts": conflicts,
        "has_errors": has_errors,
        "has_hard_errors": has_hard_errors,
        "has_warnings": has_warnings,
    }


# ==============================================================================
# ComfyUI High-Value Parameter Extractor (API JSON + UI Workflow JSON)
# ==============================================================================
def _snap_aspect(raw_aspect: str) -> str:
    low = (raw_aspect or "").lower()
    for asp in ("16:9", "9:16", "4:3", "3:4", "1:1"):
        if asp in low:
            return asp
    return "16:9"


def _snap_mp(raw_mp: float) -> str:
    choices = [0.4, 0.5, 0.7, 0.98, 1.5, 2.0]
    best = min(choices, key=lambda c: abs(c - raw_mp))
    return f"{best:g}"


def _parse_comfy_workflow_json(raw_json: str, models_dir: str = "", gpu_cc: int = 0) -> dict[str, Any]:
    """Extracts ONLY quality-impacting H3 parameters from a ComfyUI API or UI workflow JSON.
    Ignores second-pass latent upscaling, tiny preview VAE (taeh3), VHS muxers, and UI glue nodes.
    """
    try:
        doc = json.loads(raw_json)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"JSON 格式无效，请确认粘贴了完整的 ComfyUI 工作流 JSON：{exc}") from exc

    if not isinstance(doc, dict):
        raise HTTPException(status_code=400, detail="ComfyUI JSON 根节点必须是对象")

    # Normalize BOTH API-format {id: {class_type, inputs, _meta}} AND UI-format {nodes: [...]}
    nodes: dict[str, dict[str, Any]] = {}
    if isinstance(doc.get("nodes"), list):
        for n in doc["nodes"]:
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id", len(nodes)))
            ctype = str(n.get("type") or "")
            wvals = n.get("widgets_values") if isinstance(n.get("widgets_values"), list) else []
            title = str(n.get("title") or ctype)
            inputs: dict[str, Any] = {}
            # Map common UI widget positions to semantic keys
            if ctype == "ManualSigmas" and wvals:
                inputs["sigmas"] = wvals[0]
            elif ctype == "BlockSparseAttention" and len(wvals) >= 5:
                inputs["selection"] = wvals[0]
                inputs["selection.tau"] = wvals[1]
                inputs["start_percent"] = wvals[2]
                inputs["end_percent"] = wvals[3]
                if len(wvals) >= 6:
                    inputs["min_tokens"] = wvals[5]
            elif ctype == "KSamplerSelect" and wvals:
                inputs["sampler_name"] = wvals[0]
            elif ctype == "UNETLoader" and wvals:
                inputs["unet_name"] = wvals[0]
            elif ctype == "CLIPLoader" and wvals:
                inputs["clip_name"] = wvals[0]
            elif ctype in ("LoraLoader", "LoraLoaderModelOnly") and len(wvals) >= 2:
                inputs["lora_name"] = wvals[0]
                inputs["strength_model"] = wvals[1]
            elif ctype == "ResolutionSelector" and len(wvals) >= 2:
                inputs["aspect_ratio"] = wvals[0]
                inputs["megapixels"] = wvals[1]
            elif ctype in ("PrimitiveFloat", "PrimitiveInt") and wvals:
                inputs["value"] = wvals[0]
            elif ctype == "RandomNoise" and wvals:
                inputs["noise_seed"] = wvals[0]
            elif ctype in ("PrimitiveStringMultiline", "CLIPTextEncode") and wvals:
                inputs["value"] = wvals[0]
            elif ctype in ("ModelSamplingAuraFlow", "ModelSamplingSD3") and wvals:
                inputs["shift"] = wvals[0]
            elif ctype == "CFGGuider" and wvals:
                inputs["cfg"] = wvals[0]
            nodes[nid] = {"class_type": ctype, "inputs": inputs, "_meta": {"title": title}}
    else:
        for nid, node in doc.items():
            if isinstance(node, dict) and node.get("class_type"):
                nodes[str(nid)] = node

    if not nodes:
        raise HTTPException(status_code=400, detail="未在 JSON 中识别到有效的 ComfyUI 节点。")

    extracted: dict[str, Any] = {
        "prefer_role": "fl2va",
        "lora": "none",
        "lora_strength": 1.0,
        "sampler": "euler",
        "steps": 15,
        "cfg": 1.0,
        "shift": "",
        "knots": "",
        "spark_mode": "on",
        "spark_tau": None,
        "spark_warmup": None,
        "spark_min_rows": None,
        "step_cache": "off",
        "step_cache_thresh": 0.15,
        "aspect": "16:9",
        "mp": "0.5",
        "seconds": 15,
        "text_encoder": "",
        "seed": -1,
    }
    highlights: list[dict[str, str]] = []
    mapped_notes: list[str] = []
    ignored_notes: list[str] = []
    suggested_name = "导入的 ComfyUI 配方"
    extracted_prompt = ""

    scan = scan_models_directory(Path(models_dir) if models_dir else None, gpu_cc=gpu_cc)
    installed_tes = {t["filename"].lower(): t["filename"] for t in scan.get("available_text_encoders", [])}
    installed_loras = {l["filename"].lower(): l["filename"] for l in scan.get("available_loras", [])}

    def _resolve_scalar(val: Any) -> Any:
        if isinstance(val, list) and len(val) >= 1 and str(val[0]) in nodes:
            src = nodes[str(val[0])]
            s_in = src.get("inputs") or {}
            if "value" in s_in:
                return _resolve_scalar(s_in["value"])
            if "values.a" in s_in:
                return _resolve_scalar(s_in["values.a"])
        return val

    # 1. ManualSigmas (pick primary first-pass starting >= 0.90; ignore 2nd-pass denoise sigmas!)
    sigma_candidates: list[tuple[float, str, str]] = []
    for nid, n in nodes.items():
        if n.get("class_type") == "ManualSigmas":
            raw_s = str((n.get("inputs") or {}).get("sigmas") or "").strip()
            title = str((n.get("_meta") or {}).get("title") or f"节点#{nid}")
            try:
                norm_s = validate_knots_csv(raw_s)
                first_v = float(norm_s.split(",")[0])
                sigma_candidates.append((first_v, norm_s, title))
            except Exception:
                pass
    if sigma_candidates:
        sigma_candidates.sort(key=lambda x: x[0], reverse=True)
        top_first, top_knots, top_title = sigma_candidates[0]
        extracted["knots"] = top_knots
        extracted["steps"] = len(top_knots.split(",")) - 1
        if top_title and top_title != "ManualSigmas":
            suggested_name = top_title.replace("{", "(").replace("}", ")")
        highlights.append({
            "key": "手动 Sigmas (--knots)",
            "value": f"{extracted['steps']} 步渐进曲线 ({top_knots[:42]}{'...' if len(top_knots) > 42 else ''})",
        })
        for fval, _, tname in sigma_candidates[1:]:
            ignored_notes.append(f"已忽略二采/重绘曲线「{tname}」(起始 σ={fval:g}，Tela 单次直出无需二采)")

    # 2. BlockSparseAttention -> Spark params
    for nid, n in nodes.items():
        if n.get("class_type") == "BlockSparseAttention":
            inp = n.get("inputs") or {}
            tau = inp.get("selection.tau")
            warmup = inp.get("start_percent")
            min_tok = inp.get("min_tokens")
            extracted["spark_mode"] = "on"
            if tau is not None:
                extracted["spark_tau"] = float(tau)
            if warmup is not None:
                extracted["spark_warmup"] = float(warmup)
            if min_tok is not None:
                extracted["spark_min_rows"] = int(min_tok)
            highlights.append({
                "key": "Spark 稀疏注意力",
                "value": f"开启 · tau={extracted['spark_tau']} · warmup={extracted['spark_warmup']} · min_rows={extracted['spark_min_rows']}",
            })
            break

    # 3. Sampler & Guider (BasicGuider vs CFGGuider)
    for nid, n in nodes.items():
        ct = n.get("class_type")
        inp = n.get("inputs") or {}
        if ct == "KSamplerSelect":
            raw_samp = str(inp.get("sampler_name") or "").lower()
            if raw_samp in ("lcm", "euler", "piflow"):
                extracted["sampler"] = raw_samp
                highlights.append({"key": "采样器", "value": raw_samp})
            elif raw_samp:
                extracted["sampler"] = "euler"
                mapped_notes.append(f"采样器 `{raw_samp}` 已自动映射为 Tela 原生 `euler`（配合同款 Sigmas 曲线还原节奏）")
                highlights.append({"key": "采样器 (已映射)", "value": f"{raw_samp} -> euler"})
        elif ct == "BasicGuider":
            extracted["cfg"] = 1.0
            highlights.append({"key": "CFG 引导", "value": "1.0 (无负面引导，单次前向)"})
        elif ct == "CFGGuider":
            cval = _resolve_scalar(inp.get("cfg"))
            if isinstance(cval, (int, float)):
                extracted["cfg"] = round(float(cval), 2)
                highlights.append({"key": "CFG 引导", "value": f"{extracted['cfg']}"})
        elif ct in ("ModelSamplingAuraFlow", "ModelSamplingSD3"):
            sval = _resolve_scalar(inp.get("shift"))
            if isinstance(sval, (int, float)):
                extracted["shift"] = f"{float(sval):g}"
                highlights.append({"key": "Shift 偏移", "value": extracted["shift"]})

    # 4. UNETLoader & LoRA & CLIPLoader
    for nid, n in nodes.items():
        ct = n.get("class_type")
        inp = n.get("inputs") or {}
        if ct == "UNETLoader":
            uname = str(inp.get("unet_name") or "")
            ulow = uname.lower()
            if "ref2va" in ulow or "singularity" in ulow:
                extracted["prefer_role"] = "ref2va"
            elif "image" in ulow:
                extracted["prefer_role"] = "image"
            else:
                extracted["prefer_role"] = "fl2va"
            if "fp8" in ulow:
                mapped_notes.append(
                    f"工作流主模型 `{Path(uname).name}` 为 FP8 格式，已自动映射为本机同系列 {extracted['prefer_role'].upper()} 模型 (NVFP4/INT4/INT8)"
                )
            highlights.append({"key": "底座路线", "value": extracted["prefer_role"].upper()})
        elif ct in ("LoraLoader", "LoraLoaderModelOnly"):
            lname = Path(str(inp.get("lora_name") or "")).name
            lstr = inp.get("strength_model", 1.0)
            try:
                lstr_val = round(float(lstr), 2)
            except Exception:
                lstr_val = 1.0
            if lname and lstr_val > 0.0:
                if lname.lower() in installed_loras:
                    extracted["lora"] = installed_loras[lname.lower()]
                else:
                    # Never silently attach an auto distillation LoRA onto a 10+ step native Sigmas workflow!
                    extracted["lora"] = "none" if (extracted.get("knots") and extracted.get("steps", 0) >= 10) else "auto"
                    mapped_notes.append(f"工作流引用 LoRA `{lname}` 本机未安装，已设为 {extracted['lora']}")
                extracted["lora_strength"] = lstr_val
                highlights.append({"key": "加速 LoRA", "value": f"{lname} (强度 {extracted['lora_strength']})"})
            elif lname and lstr_val <= 0.0:
                ignored_notes.append(f"已忽略强度为 0 的旁路 LoRA `{lname}`")
        elif ct == "CLIPLoader":
            cname = Path(str(inp.get("clip_name") or "")).name
            if cname:
                if cname.lower() in installed_tes:
                    extracted["text_encoder"] = installed_tes[cname.lower()]
                    highlights.append({"key": "文本编码器", "value": f"{cname} (本机已就绪)"})
                else:
                    extracted["text_encoder"] = ""
                    mapped_notes.append(f"工作流使用了 `{cname}`，本机暂未安装该变体，将使用默认 Qwen3-VL 编码器")

    # 5. Resolution, Duration, Seed & optional Prompt
    for nid, n in nodes.items():
        ct = n.get("class_type")
        inp = n.get("inputs") or {}
        title = str((n.get("_meta") or {}).get("title") or "")
        if ct == "ResolutionSelector":
            asp = _snap_aspect(str(inp.get("aspect_ratio") or "16:9"))
            try:
                mp_val = float(inp.get("megapixels") or 0.5)
            except Exception:
                mp_val = 0.5
            snapped_mp = _snap_mp(mp_val)
            extracted["aspect"] = asp
            extracted["mp"] = snapped_mp
            highlights.append({
                "key": "推荐画幅与像素",
                "value": f"{asp} · {snapped_mp} MP ({resolve_video_size(asp, snapped_mp)})",
            })
        elif ct == "MiniMaxH3ReferenceToVideo":
            len_val = _resolve_scalar(inp.get("length"))
            if isinstance(len_val, (int, float)):
                # If linked from PrimitiveFloat seconds, len_val is seconds (<= 180); if frames, divide by 24
                sec_est = int(round(len_val)) if len_val <= 180 else int(round(len_val / 24.0))
                if sec_est >= 2:
                    extracted["seconds"] = sec_est
                    highlights.append({"key": "推荐时长", "value": f"{sec_est} 秒 ({seconds_to_h3_frames(sec_est)} 帧)"})
        elif ct == "PrimitiveFloat" and ("时长" in title or "sec" in title.lower() or "duration" in title.lower()):
            v = inp.get("value")
            if isinstance(v, (int, float)) and 1 <= v <= 300:
                extracted["seconds"] = int(round(v))
        elif ct == "RandomNoise":
            sv = inp.get("noise_seed")
            if isinstance(sv, int):
                extracted["seed"] = sv
        elif ct == "PrimitiveStringMultiline" and not extracted_prompt:
            val = str(inp.get("value") or "").strip()
            if len(val) > 10:
                extracted_prompt = val

        # Record cleanly skipped non-Tela ComfyUI nodes
        if ct in ("ModelPreviewOverrideKJ", "ModelAttentionBackend", "VHS_VideoCombine", "LatentUpscale", "LatentUpscaleBy"):
            ignored_notes.append(f"已忽略 ComfyUI 专属节点 `{ct}` ({title})")
        elif "忽略" in ct or "Reroute" in ct:
            pass

    if not any(h["key"].startswith("加速 LoRA") for h in highlights):
        highlights.append({"key": "加速 LoRA", "value": "无 LoRA (原生满血去噪)"})

    return {
        "ok": True,
        "suggested_name": suggested_name,
        "params": extracted,
        "extracted_prompt": extracted_prompt,
        "highlights": highlights,
        "mapped": mapped_notes,
        "ignored": ignored_notes[:8],
    }


# ==============================================================================
# API Request Models
# ==============================================================================
class ComfySetupReq(BaseModel):
    path: str


class NewbieSetupReq(BaseModel):
    path: str


class DownloadBundleReq(BaseModel):
    path: str = ""
    precision: str = "auto"  # auto | nvfp4 | int4 | int8
    playstyles: list[str] = ["swap"]  # swap | image | video


class DownloadReq(BaseModel):
    model_ids: list[str]


class QuantizeReq(BaseModel):
    src_checkpoint: str
    format: str = "int4"  # int4 | nvfp4
    dst_filename: str = ""
    category: str = "diffusion_models"  # diffusion_models | text_encoders


class RefModBuildReq(BaseModel):
    name: str
    ref_items: list[str] = []
    mask_path: str = ""
    concept: str = "character"  # character | object | scene | motion | audio
    description: str = ""
    retention: str = "fully_preserved"
    dtype: str = "bf16"  # bf16 | f16 | f32


class SettingsReq(BaseModel):
    models_dir: str | None = None
    gpu_device: int | None = None
    vram_policy: str | None = None
    vram_budget_mode: str | None = None  # recommended | low | high | custom
    vram_budget_custom_gb: float | None = None
    text_quant: str | None = None  # auto | int8 | int4 | w4a8 | nvfp4 | nvfp4a8
    text_int4: bool | None = None
    gpu_limit: int | None = None  # 0=off | 10..100
    comfyui_fallback: bool | None = None
    user_ui_mode: str | None = None
    llm_api_base: str | None = None
    llm_api_key: str | None = None
    clear_llm_key: bool = False
    llm_model: str | None = None
    llm_auto_analyze: bool | None = None
    auto_check_update: bool | None = None
    update_mirror: str | None = None
    skipped_update_version: str | None = None
    mcp_lan_enabled: bool | None = None
    mcp_lan_port: int | None = None


class UpdatePrepareReq(BaseModel):
    mirror: str | None = None


class UpdateRollbackReq(BaseModel):
    backup_name: str = ""


class UpdateSkipReq(BaseModel):
    version: str = ""


class LlmTestReq(BaseModel):
    llm_api_base: str = ""
    llm_api_key: str = ""
    llm_model: str = ""


class LlmModelsReq(BaseModel):
    llm_api_base: str = ""
    llm_api_key: str = ""


class AnalyzeMediaReq(BaseModel):
    role_image: str = ""
    guide_video: str = ""


class AiWritePromptReq(BaseModel):
    mode: str = "image"  # image | video_standard | video_multiref | video_fl2va
    images: list[str] = []
    frame_role: str = ""
    other_refs: list[str] = []
    user_text: str = ""
    seconds: float = 5.0
    window_beats: int = 1


class PolishPromptReq(BaseModel):
    mode: str  # image | video_base | video_multiref | video_fl2va | swap
    raw_text: str
    has_ref_image: bool = False
    blur_mode: str = "none"
    keep_bg: bool = True
    char_type: str = "realistic"
    prompt_style: str = "concise"
    is_turnaround: bool = False
    extra_ref_count: int = 0
    target_desc: str = ""
    seconds: float = 5.0
    window_beats: int = 1


class ComfyParseReq(BaseModel):
    raw_json: str


class SaveRecipeReq(BaseModel):
    id: str = ""
    name: str
    desc: str = ""
    badge: str = "已保存配方"
    source: str = "custom"
    params: dict[str, Any]


class PromptItemReq(BaseModel):
    kind: str = "video"  # video | swap | image
    text: str = ""
    title: str = ""


class ImageGenReq(BaseModel):
    image_submode: str = "standard"  # standard | inpaint
    checkpoint: str = "auto"
    lora: str = "none"
    lora_strength: float = 1.0
    lora_mode: str = "auto"
    lora2: str = ""
    lora2_strength: float = 1.0
    image_vae: str = "auto"  # auto | off | <filename>
    text_encoder: str = ""
    dit_quant: str = "auto"
    attn_quant: str = "auto"
    cuda_graph: str = "auto"
    prompt: str = ""
    prompt_neg: str = ""
    keep_raw_prompt: bool = False
    aspect: str = "9:16"
    megapixels: str = "4mp"
    ref_image: str = ""
    ref_images: list[str] = []
    canvas_path: str = ""
    mask_path: str = ""
    mask_invert: bool = False
    mask_grow: int = 0
    mask_feather: int = 0
    denoise: float = 0.75
    diff_diffusion: str = "auto"
    facefix: bool = False
    refmods: list[Any] = []
    gpu_limit: int | None = None
    sampler: str = "auto"
    steps: int = 0
    cfg: float = 1.0
    shift: str = ""
    knots: str = ""
    seed: int = -1
    out_name: str = ""
    batch_count: int = 1
    batch_seed_mode: str = "random"  # random | increment | same
    extra_args: str = ""
    expert_override: bool = False


class VideoGenReq(BaseModel):
    checkpoint: str = "auto"
    lora: str = "auto"
    lora_strength: float = 1.0
    lora_mode: str = "auto"
    lora2: str = ""
    lora2_strength: float = 1.0
    dwd_adapter: str = ""
    text_encoder: str = ""
    dit_quant: str = "auto"
    attn_quant: str = "auto"
    vae_enc_quant: str = "auto"
    vae_dec_quant: str = "auto"
    cuda_graph: str = "auto"
    ref_vlm_drop: str = "auto"
    ref_cache: str = "off"  # off | auto | dna
    crf: int = 16
    pix_fmt: str = "yuv420p"
    prompt: str = ""
    prompt_neg: str = ""
    keep_raw_prompt: bool = False
    video_submode: str = "standard"  # standard | multiref | fl2va | inpaint | shots
    ref_image: str = ""
    ref_items: list[str] = []
    first_frame: str = ""
    last_frame: str = ""
    audio_file: str = ""
    canvas_path: str = ""
    mask_path: str = ""
    mask_invert: bool = False
    mask_grow: int = 0
    mask_feather: int = 0
    denoise: float = 0.85
    diff_diffusion: str = "auto"
    facefix: bool = False
    refmods: list[Any] = []
    shots: list[dict[str, Any]] = []
    gpu_limit: int | None = None
    aspect: str = "16:9"
    mp: str = "0.98"
    size: str = ""  # Optional fallback; aspect + mp takes priority when valid
    seconds: float = 5.0
    sampler: str = "auto"
    steps: int = 0
    cfg: float = 1.0
    shift: str = ""
    knots: str = ""
    spark_mode: str = "auto"  # auto | on | off
    spark_tau: float | None = None
    spark_warmup: float | None = None
    spark_min_rows: int | None = None
    spark_topk: float | None = None
    step_cache: str = "off"  # off | tea | taylor | reuse | reuse+tea
    step_cache_thresh: float | None = None
    window_mode: str = "auto"  # auto | off | manual
    window_frames: int = 141
    window_overlap: int = 39
    window_blend: str = "auto"  # auto | pin[:carry] | average | warmup[:steps[:carry]]
    window_rope: str = "local"  # local | global
    audio_mode: str = "generate"  # generate | forced | custom_file | none
    seed: int = -1
    out_name: str = ""
    batch_count: int = 1
    batch_seed_mode: str = "random"  # random | increment | same
    extra_args: str = ""
    expert_override: bool = False


class SwapGenReq(BaseModel):
    swap_engine: str = "ref2va"  # ref2va | viggle_swap | viggle_edit
    checkpoint: str = "auto"
    lora: str = "auto"
    lora_strength: float = 1.0
    lora_mode: str = "auto"
    lora2: str = ""
    lora2_strength: float = 1.0
    text_encoder: str = ""
    dit_quant: str = "auto"
    attn_quant: str = "auto"
    vae_enc_quant: str = "auto"
    vae_dec_quant: str = "auto"
    cuda_graph: str = "auto"
    ref_vlm_drop: str = "auto"
    ref_cache: str = "off"  # off | auto | dna
    pins: str = ""
    keyframe_until: float = 0.9
    crf: int = 16
    pix_fmt: str = "yuv420p"
    use_codecopsd: bool = False
    ref_tokens: str = "full"  # full | codec | pcrg
    ref_mask: str = ""
    role_image: str = ""
    extra_ref_images: list[str] = []
    refmods: list[Any] = []
    gpu_limit: int | None = None
    guide_video: str
    role_desc: str = ""
    target_desc: str = ""
    custom_prompt: str = ""
    prompt_neg: str = ""
    char_type: str = "realistic"
    prompt_style: str = "concise"
    is_turnaround: bool = False
    keep_bg: bool = True
    blur_mode: str = "none"  # none | head_only | full_body
    guide_mp: str = "auto"
    duration_mode: str = "preview_5s"  # preview_5s | full
    start_sec: float = 4.0
    aspect: str = "auto"
    mp: str = "0.98"
    size: str = "auto"
    sampler: str = "auto"
    steps: int = 0
    cfg: float = 1.0
    shift: str = ""
    knots: str = ""
    spark_mode: str = "auto"
    spark_tau: float | None = None
    spark_warmup: float | None = None
    spark_min_rows: int | None = None
    step_cache: str = "off"
    step_cache_thresh: float | None = None
    window_mode: str = "auto"
    window_frames: int = 141
    window_overlap: int = 39
    window_blend: str = "auto"
    window_rope: str = "local"
    audio_mode: str = "auto"
    seed: int = 1489
    out_name: str = ""
    batch_count: int = 1
    batch_seed_mode: str = "random"  # random | increment | same
    extra_args: str = ""
    expert_override: bool = False


class PreviewCmdReq(BaseModel):
    task: str = "video"  # video | swap | image
    mode: str = "pro"  # beginner | pro
    fresh: bool = False  # True for final pre-flight check right before launch
    params: dict[str, Any] = {}


class DeleteGalleryReq(BaseModel):
    kind: str
    name: str
    rel: str = ""


class ExtractLastFrameReq(BaseModel):
    kind: str = "video"  # video | swap
    rel: str = ""
    name: str = ""


class QueuePauseReq(BaseModel):
    paused: bool = False


class QueueReorderReq(BaseModel):
    direction: str = "up"  # up | down | top


class TaskIdsReq(BaseModel):
    ids: list[str] = []


class TaskClearReq(BaseModel):
    confirm: bool = False


class McpConfigReq(BaseModel):
    enabled: bool | None = None
    port: int | None = None


class McpFirewallReq(BaseModel):
    enable: bool = True
    port: int | None = None


# ==============================================================================
# Core Routes: Status, Tasks, Logs, Recipes, Settings
# ==============================================================================
@app.get("/", response_class=HTMLResponse)
def index_page() -> FileResponse:
    return FileResponse(STUDIO_DIR / "static" / "index.html")


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    cfg = load_config()
    models_path = Path(cfg["models_dir"]) if cfg.get("models_dir") else None
    cuda_info = check_cuda_runtime_details()
    gpus = enumerate_nvidia_gpus()
    active_dev = get_active_gpu_device(cfg, gpus=gpus)
    drv_info = inspect_nvidia_driver(device=active_dev)
    ffmpeg_caps = probe_ffmpeg_capabilities()
    ffmpeg_path = ffmpeg_caps["ffmpeg_path"]
    ffprobe_path = ffmpeg_caps["ffprobe_path"]
    doctor = run_tela_doctor(cfg.get("models_dir", ""), device=active_dev)
    scan = scan_models_directory(models_path, gpu_cc=doctor.get("gpu_cc", 0), extra_roots=_fallback_model_roots(cfg, doctor))
    # Never leak API key plaintext unnecessarily while indicating configured status
    safe_cfg = dict(cfg)
    safe_cfg["gpu_device"] = active_dev
    safe_cfg["has_llm_key"] = bool((cfg.get("llm_api_key") or "").strip())
    safe_cfg["llm_api_key"] = ""
    safe_cfg["mcp_lan_token"] = ""
    return {
        "version": STUDIO_VERSION,
        "config": safe_cfg,
        "llm_enabled": _llm_configured(cfg),
        "video_size_map": VIDEO_SIZE_MAP,
        "image_size_map": {f"{a}|{m}": sz for (a, m), sz in IMAGE_SIZE_MAP.items()},
        "env": {
            "root_dir": str(ROOT_DIR),
            "ram_total_gb": doctor["ram_total_gb"],
            "ram_avail_gb": doctor["ram_avail_gb"],
            "commit_total_gb": doctor["commit_total_gb"],
            "commit_avail_gb": doctor["commit_avail_gb"],
            "pagefile_gb": doctor["pagefile_gb"],
            "tela_exe_ok": TELA_EXE.is_file(),
            "cublas_ok": cuda_info["ok"],
            "cuda_missing_dlls": cuda_info["missing_dlls"],
            "driver": drv_info,
            "gpus": gpus,
            "active_gpu_device": active_dev,
            "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES", "").strip(),
            "ffmpeg_ok": bool(ffmpeg_caps["ok"]),
            "ffmpeg_path": ffmpeg_path,
            "ffprobe_path": ffprobe_path,
            "ffmpeg_version": ffmpeg_caps["version"],
            "ffmpeg_full_build": ffmpeg_caps["is_full_build"],
            "ffmpeg_in_path": ffmpeg_caps["in_user_path"],
            "ffmpeg_needs_upgrade": ffmpeg_caps["needs_upgrade"],
            "ffmpeg_has_libx264": ffmpeg_caps["has_libx264"],
            "doctor": doctor,
            "vram_presets": compute_vram_budget_presets(
                float(doctor.get("vram_total_gb") or 0.0),
                float(doctor.get("vram_free_gb") or 0.0),
            ),
            "drives": list_windows_drives(),
        },
        "models": scan,
        "update": _build_update_local_meta(cfg, doctor),
        "queue": QUEUE_CTRL.snapshot(),
        "mcp": _build_mcp_status(cfg),
        "task": {
            "running": TASKS.running,
            "task_type": TASKS.task_type,
            "title": TASKS.title,
            "progress_text": TASKS.progress_text,
            "elapsed_sec": TASKS.elapsed_sec,
            "elapsed_text": fmt_elapsed(TASKS.elapsed_sec) if TASKS.elapsed_sec else "",
            "last_error": TASKS.last_error,
            "last_result": TASKS.last_result,
        },
    }


@app.post("/api/preview-cmd")
def api_preview_cmd(req: PreviewCmdReq) -> dict[str, Any]:
    """Single source of truth preview + L0-L6 conflict & anti-WDDM VRAM diagnostics."""
    cfg = load_config()
    models_dir = cfg.get("models_dir", "")
    doc = run_tela_doctor(models_dir) if req.fresh else get_cached_doctor(models_dir, max_age=8.0)
    raw = dict(req.params or {})
    task_kind = (req.task or "video").strip().lower()
    if task_kind == "video":
        raw.setdefault("prompt", "")
        vreq = VideoGenReq(**{k: v for k, v in raw.items() if k in VideoGenReq.model_fields})
        plan = compile_video_plan(vreq, cfg, doc, is_preview=True)
    elif task_kind == "swap":
        if not str(raw.get("role_image") or "").strip() and not (raw.get("refmods") or []):
            raw["role_image"] = "<role_image>"
        raw.setdefault("guide_video", "<guide_video>")
        clip_dur = float(raw.pop("clip_duration", 0.0) or 0.0)
        sreq = SwapGenReq(**{k: v for k, v in raw.items() if k in SwapGenReq.model_fields})
        plan = compile_swap_plan(sreq, cfg, doc, clip_dur=clip_dur, is_preview=True)
    else:
        raw.setdefault("prompt", "")
        ireq = ImageGenReq(**{k: v for k, v in raw.items() if k in ImageGenReq.model_fields})
        plan = compile_image_plan(ireq, cfg, doc, is_preview=True)
    plan.pop("cmd", None)
    return plan


@app.get("/api/task")
def api_task_state() -> dict[str, Any]:
    return {
        "running": TASKS.running,
        "task_type": TASKS.task_type,
        "title": TASKS.title,
        "progress_text": TASKS.progress_text,
        "elapsed_sec": TASKS.elapsed_sec,
        "elapsed_text": fmt_elapsed(TASKS.elapsed_sec) if TASKS.elapsed_sec else "",
        "last_error": TASKS.last_error,
        "last_result": TASKS.last_result,
        "queue": QUEUE_CTRL.snapshot(),
    }


@app.post("/api/task/cancel")
def api_task_cancel() -> dict[str, Any]:
    TASKS.cancel()
    return {"ok": True}


@app.get("/api/logs/full")
def api_logs_full() -> dict[str, Any]:
    return {"lines": list(TASKS.history), "log_file": str(DEBUG_LOG_FILE)}


@app.get("/api/logs/stream")
async def api_logs_stream() -> StreamingResponse:
    q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=500)
    # Replay only the latest 450 log lines so live HUD frames/status are never evicted by queue.Full
    for old_line in list(TASKS.history)[-450:]:
        try:
            q.put_nowait({"line": old_line})
        except queue.Full:
            break
    if TASKS.hud_lines:
        try:
            q.put_nowait({"hud_lines": list(TASKS.hud_lines)})
        except queue.Full:
            pass
    if TASKS.hud_status:
        try:
            q.put_nowait({"hud_status": TASKS.hud_status})
        except queue.Full:
            pass
    TASKS.subscribers.append(q)

    async def event_gen():
        try:
            while True:
                try:
                    ev = q.get_nowait()
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
                    await asyncio.sleep(0.15)
        finally:
            if q in TASKS.subscribers:
                TASKS.subscribers.remove(q)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.get("/api/prompts")
def api_list_prompts(kind: str = "") -> dict[str, Any]:
    return list_prompts_payload(kind)


@app.post("/api/prompts/temp")
def api_record_temp_prompt(req: PromptItemReq) -> dict[str, Any]:
    item = record_session_prompt(req.kind, req.text)
    payload = list_prompts_payload()
    return {"ok": True, "item": item, **payload}


@app.delete("/api/prompts/temp/{prompt_id}")
def api_delete_temp_prompt(prompt_id: str) -> dict[str, Any]:
    with _SESSION_PROMPTS_LOCK:
        _SESSION_PROMPTS[:] = [p for p in _SESSION_PROMPTS if p.get("id") != prompt_id]
    return {"ok": True, **list_prompts_payload()}


@app.post("/api/prompts/saved")
def api_save_prompt(req: PromptItemReq) -> dict[str, Any]:
    kind = (req.kind or "").strip().lower()
    text = (req.text or "").strip()
    if kind not in _VALID_PROMPT_KINDS:
        raise HTTPException(status_code=400, detail="无效的提示词类型")
    if not text:
        raise HTTPException(status_code=400, detail="请先输入提示词内容")
    saved = load_saved_prompts()
    now_str = datetime.datetime.now().strftime("%m-%d %H:%M")
    existing = next((p for p in saved if p["kind"] == kind and p["text"] == text), None)
    if existing:
        if req.title.strip():
            existing["title"] = req.title.strip()[:48]
        existing["saved_at"] = now_str
        saved = [existing] + [p for p in saved if p["id"] != existing["id"]]
        entry = existing
    else:
        entry = {
            "id": f"prm_{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
            "kind": kind,
            "title": (req.title or "").strip()[:48] or _prompt_short_title(text),
            "text": text,
            "saved_at": now_str,
        }
        saved.insert(0, entry)
    save_saved_prompts(saved)
    return {"ok": True, "item": entry, **list_prompts_payload()}


@app.delete("/api/prompts/saved/{prompt_id}")
def api_delete_saved_prompt(prompt_id: str) -> dict[str, Any]:
    saved = [p for p in load_saved_prompts() if p.get("id") != prompt_id]
    save_saved_prompts(saved)
    return {"ok": True, **list_prompts_payload()}


@app.get("/api/recipes")
def api_list_recipes() -> dict[str, Any]:
    return {"recipes": BUILTIN_RECIPES + load_user_recipes()}


@app.post("/api/recipes")
def api_save_recipe(req: SaveRecipeReq) -> dict[str, Any]:
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="请填写配方名称")
    knots_raw = str(req.params.get("knots") or "").strip()
    if knots_raw:
        try:
            req.params["knots"] = validate_knots_csv(knots_raw)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    user_list = load_user_recipes()
    rid = req.id.strip() or f"custom_{int(time.time() * 1000)}"
    if any(b["id"] == rid for b in BUILTIN_RECIPES):
        rid = f"custom_{int(time.time() * 1000)}"
    entry = {
        "id": rid,
        "name": name,
        "builtin": False,
        "badge": req.badge.strip() or "已保存配方",
        "source": req.source or "custom",
        "desc": req.desc.strip() or "用户自定义/工作流导入采样配方",
        "saved_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "params": req.params,
    }
    user_list = [r for r in user_list if r.get("id") != rid]
    user_list.insert(0, entry)
    save_user_recipes(user_list)
    return {"ok": True, "recipe": entry, "recipes": BUILTIN_RECIPES + user_list}


@app.delete("/api/recipes/{recipe_id}")
def api_delete_recipe(recipe_id: str) -> dict[str, Any]:
    if any(b["id"] == recipe_id for b in BUILTIN_RECIPES):
        raise HTTPException(status_code=400, detail="内置官方配方不可删除")
    user_list = load_user_recipes()
    new_list = [r for r in user_list if r.get("id") != recipe_id]
    save_user_recipes(new_list)
    return {"ok": True, "recipes": BUILTIN_RECIPES + new_list}


@app.post("/api/recipes/parse-comfy")
def api_parse_comfy_recipe(req: ComfyParseReq) -> dict[str, Any]:
    cfg = load_config()
    doc = run_tela_doctor(cfg.get("models_dir", ""))
    return _parse_comfy_workflow_json(req.raw_json, cfg.get("models_dir", ""), gpu_cc=doc.get("gpu_cc", 0))


@app.post("/api/pick-folder")
def api_pick_folder(request: Request) -> dict[str, str]:
    if os.name != "nt":
        return {"path": ""}
    title = message("请选择文件夹", request_language(request.headers.get("accept-language", ""))).replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"$f.Description = '{title}'; "
        "$f.ShowNewFolderButton = $true; "
        "if ($f.ShowDialog() -eq 'OK') { [Console]::Out.Write($f.SelectedPath) }"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Sta", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        return {"path": (proc.stdout or "").strip()}
    except Exception:
        return {"path": ""}


def _resolve_comfy_models_dir(raw_path: str) -> Path:
    p = Path(raw_path.strip().strip('"'))
    if (p / "diffusion_models").is_dir() or (p / "vae").is_dir() or p.name.lower() == "models":
        return p
    if (p / "models").is_dir():
        return p / "models"
    if (p / "ComfyUI" / "models").is_dir():
        return p / "ComfyUI" / "models"
    return p


@app.post("/api/setup-comfyui")
def api_setup_comfyui(req: ComfySetupReq) -> dict[str, Any]:
    if not req.path.strip():
        raise HTTPException(status_code=400, detail="请先选择或输入 ComfyUI 目录路径")
    models_dir = _resolve_comfy_models_dir(req.path)
    if not models_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"找不到目录：{models_dir}")

    for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
        (models_dir / sub).mkdir(parents=True, exist_ok=True)

    linked = flatten_subfolders_with_hardlinks(models_dir)
    set_persistent_env_models(str(models_dir))
    cfg = load_config()
    cfg["onboarding_done"] = True
    cfg["user_mode"] = "comfyui"
    cfg["models_dir"] = str(models_dir)
    save_config(cfg)
    inject_nvidia_cuda_paths()
    doc = run_tela_doctor(str(models_dir))

    return {
        "ok": True,
        "models_dir": str(models_dir),
        "linked_count": len(linked),
        "linked_files": linked[:20],
        "scan": scan_models_directory(models_dir, gpu_cc=doc.get("gpu_cc", 0)),
    }


@app.post("/api/setup-newbie")
def api_setup_newbie(req: NewbieSetupReq) -> dict[str, Any]:
    raw = req.path.strip().strip('"')
    if not raw:
        raise HTTPException(status_code=400, detail="请选择模型存放文件夹路径")
    models_dir = Path(raw)
    try:
        for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
            (models_dir / sub).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"无法创建目录 {models_dir}：{exc}") from exc

    set_persistent_env_models(str(models_dir))
    cfg = load_config()
    cfg["onboarding_done"] = True
    cfg["user_mode"] = "newbie"
    cfg["models_dir"] = str(models_dir)
    save_config(cfg)
    doc = run_tela_doctor(str(models_dir))
    return {
        "ok": True,
        "models_dir": str(models_dir),
        "scan": scan_models_directory(models_dir, gpu_cc=doc.get("gpu_cc", 0)),
    }


@app.post("/api/settings")
def api_save_settings(req: SettingsReq) -> dict[str, Any]:
    cfg = load_config()
    if req.models_dir is not None and req.models_dir.strip():
        mdir = _resolve_comfy_models_dir(req.models_dir)
        for sub in ("diffusion_models", "text_encoders", "vae", "loras", "refmods"):
            (mdir / sub).mkdir(parents=True, exist_ok=True)
        flatten_subfolders_with_hardlinks(mdir)
        set_persistent_env_models(str(mdir))
        cfg["models_dir"] = str(mdir)
    if req.gpu_device is not None:
        cfg["gpu_device"] = max(0, int(req.gpu_device))
        _invalidate_gpu_caches()
    if req.vram_policy is not None:
        cfg["vram_policy"] = req.vram_policy
    if req.vram_budget_mode in ("recommended", "low", "high", "custom"):
        cfg["vram_budget_mode"] = req.vram_budget_mode
    if req.vram_budget_custom_gb is not None:
        cfg["vram_budget_custom_gb"] = max(0.0, round(float(req.vram_budget_custom_gb), 1))
    if req.text_quant is not None:
        cfg["text_quant"] = _normalize_text_quant(req.text_quant)
        cfg["text_int4"] = cfg["text_quant"] == "int4"
    elif req.text_int4 is not None:
        cfg["text_int4"] = bool(req.text_int4)
        cfg["text_quant"] = "int4" if cfg["text_int4"] else "auto"
    if req.gpu_limit is not None:
        cfg["gpu_limit"] = _normalize_gpu_limit(req.gpu_limit)
    if req.comfyui_fallback is not None:
        cfg["comfyui_fallback"] = bool(req.comfyui_fallback)
        _invalidate_gpu_caches()
    if req.user_ui_mode in ("beginner", "pro"):
        cfg["user_ui_mode"] = req.user_ui_mode
    if req.llm_api_base is not None:
        cfg["llm_api_base"] = req.llm_api_base.strip()
    if req.clear_llm_key:
        cfg["llm_api_key"] = ""
    elif req.llm_api_key is not None and req.llm_api_key.strip():
        cfg["llm_api_key"] = req.llm_api_key.strip()
    if req.llm_model is not None:
        cfg["llm_model"] = req.llm_model.strip()
    if req.llm_auto_analyze is not None:
        cfg["llm_auto_analyze"] = bool(req.llm_auto_analyze)
    if req.auto_check_update is not None:
        cfg["auto_check_update"] = bool(req.auto_check_update)
    if req.update_mirror is not None:
        try:
            cfg["update_mirror"] = normalize_update_mirror(req.update_mirror)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if req.skipped_update_version is not None:
        cfg["skipped_update_version"] = req.skipped_update_version.strip().lstrip("vV")[:32]
    mcp_touched = False
    if req.mcp_lan_port is not None:
        port_val = int(req.mcp_lan_port)
        if not (1024 <= port_val <= 65535):
            raise HTTPException(status_code=400, detail="端口号必须在 1024-65535 之间")
        if int(cfg.get("mcp_lan_port") or DEFAULT_MCP_PORT) != port_val:
            cfg["mcp_lan_port"] = port_val
            mcp_touched = True
    if req.mcp_lan_enabled is not None:
        want_mcp = bool(req.mcp_lan_enabled)
        if bool(cfg.get("mcp_lan_enabled")) != want_mcp:
            cfg["mcp_lan_enabled"] = want_mcp
            mcp_touched = True
    if cfg.get("mcp_lan_enabled") and not str(cfg.get("mcp_lan_token") or "").strip():
        cfg["mcp_lan_token"] = generate_mcp_token()
    save_config(cfg)
    mcp_res = _sync_mcp_server_from_config(cfg) if mcp_touched else _build_mcp_status(cfg)
    return {"ok": True, "config": cfg, "mcp": mcp_res}


# ==============================================================================
# Tela Studio Self-Updater & Compatible Tela Engine Metadata (Plan A)
# ==============================================================================
def _build_update_local_meta(cfg: dict[str, Any], doctor: dict[str, Any] | None = None) -> dict[str, Any]:
    paths = get_update_paths(ROOT_DIR)
    cached = load_cached_check(ROOT_DIR, max_age_sec=0)
    last_res = read_last_result(ROOT_DIR)
    unseen_res = last_res if (last_res and not last_res.get("seen")) else None
    git_managed = is_git_repo(ROOT_DIR)
    supervised = os.environ.get("TELA_SUPERVISED") == "1"
    pending_apply = paths["pending_file"].is_file()
    local_tela = (doctor or {}).get("tela_version") if isinstance(doctor, dict) else get_tela_version()
    tela_exists = (doctor or {}).get("tela_exists") if isinstance(doctor, dict) else TELA_EXE.is_file()
    min_tela = (
        str(cached.get("min_tela_version") or RECOMMENDED_TELA_VERSION)
        if (cached and cached.get("update_available"))
        else RECOMMENDED_TELA_VERSION
    )
    best_tela = (
        str(cached.get("best_tela_version") or BEST_TELA_VERSION)
        if (cached and cached.get("update_available"))
        else BEST_TELA_VERSION
    )
    tela_compat = evaluate_tela_compatibility(
        str(local_tela or ""),
        bool(tela_exists),
        min_tela_version=min_tela,
        best_tela_version=best_tela,
    )
    return {
        "current_version": STUDIO_VERSION,
        "git_managed": git_managed,
        "supervised": supervised,
        "pending_apply": pending_apply,
        "auto_check_update": cfg.get("auto_check_update", True) is not False,
        "update_mirror": cfg.get("update_mirror", ""),
        "skipped_update_version": cfg.get("skipped_update_version", ""),
        "backups": list_backups(ROOT_DIR),
        "unseen_result": unseen_res,
        "tela_compat": tela_compat,
        "releases_url": GITHUB_RELEASES_URL,
        "tela_releases_url": TELA_RELEASES_URL,
    }


def _enrich_update_check_response(
    raw: dict[str, Any],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    res = dict(raw)
    git_managed = is_git_repo(ROOT_DIR)
    supervised = os.environ.get("TELA_SUPERVISED") == "1"
    skipped_ver = str(cfg.get("skipped_update_version") or "").strip().lstrip("vV")
    latest_ver = str(res.get("latest_version") or "").strip().lstrip("vV")
    update_avail = bool(res.get("update_available"))
    has_sha = bool(res.get("has_verified_sha256"))
    has_asset = bool(res.get("asset_url"))

    local_tela = get_tela_version()
    tela_exists = TELA_EXE.is_file()
    min_tela = str(res.get("min_tela_version") or RECOMMENDED_TELA_VERSION)
    best_tela = str(res.get("best_tela_version") or BEST_TELA_VERSION)
    if not update_avail:
        min_tela = RECOMMENDED_TELA_VERSION
        best_tela = BEST_TELA_VERSION

    res["current_version"] = STUDIO_VERSION
    res["git_managed"] = git_managed
    res["supervised"] = supervised
    res["skipped"] = bool(update_avail and skipped_ver and latest_ver == skipped_ver)
    res["can_self_update"] = bool(update_avail and not git_managed and has_sha and has_asset)
    if update_avail and git_managed:
        res["block_reason"] = "检测到当前目录为 Git 仓库，请使用 git pull 更新，避免覆盖本地代码库。"
    elif update_avail and not has_asset:
        res["block_reason"] = "该版本未附带标准 Release 压缩包，请前往 GitHub Releases 手动下载。"
    elif update_avail and not has_sha:
        res["block_reason"] = "缺少官方 SHA-256 校验值，已拒绝自动覆盖，请前往 GitHub Releases 手动核对下载。"
    else:
        res["block_reason"] = ""
    res["pending_apply"] = get_update_paths(ROOT_DIR)["pending_file"].is_file()
    res["backups"] = list_backups(ROOT_DIR)
    res["tela_compat"] = evaluate_tela_compatibility(
        local_tela,
        tela_exists,
        min_tela_version=min_tela,
        best_tela_version=best_tela,
    )
    return res


@app.get("/api/update/status")
def api_update_status() -> dict[str, Any]:
    cfg = load_config()
    meta = _build_update_local_meta(cfg)
    cached = load_cached_check(ROOT_DIR, max_age_sec=0)
    if cached and cached.get("current_version") == STUDIO_VERSION:
        meta["last_check"] = _enrich_update_check_response(cached, cfg)
    else:
        meta["last_check"] = None
    return meta


@app.get("/api/update/check")
def api_update_check(force: bool = False) -> dict[str, Any]:
    cfg = load_config()
    mirror = str(cfg.get("update_mirror") or "")
    if not force:
        cached = load_cached_check(ROOT_DIR)
        if cached and cached.get("ok") and cached.get("current_version") == STUDIO_VERSION:
            return _enrich_update_check_response(cached, cfg)
    res = check_remote_release(
        current_version=STUDIO_VERSION,
        default_min_tela=RECOMMENDED_TELA_VERSION,
        default_best_tela=BEST_TELA_VERSION,
        mirror=mirror,
        timeout=8.0,
    )
    if res.get("ok"):
        save_cached_check(ROOT_DIR, res)
    return _enrich_update_check_response(res, cfg)


def _worker_prepare_studio_update(mirror_override: str | None) -> dict[str, Any]:
    if is_git_repo(ROOT_DIR):
        raise RuntimeError("检测到当前目录为 Git 仓库，请使用 git pull 更新，避免覆盖本地代码库。")

    cfg = load_config()
    mirror = normalize_update_mirror(
        mirror_override if mirror_override is not None else str(cfg.get("update_mirror") or "")
    )
    TASKS.log("→ 正在核对 GitHub 最新正式版元数据与官方 SHA-256 校验值...")
    info = check_remote_release(
        current_version=STUDIO_VERSION,
        default_min_tela=RECOMMENDED_TELA_VERSION,
        default_best_tela=BEST_TELA_VERSION,
        mirror=mirror,
        timeout=12.0,
    )
    if not info.get("ok"):
        raise RuntimeError(info.get("error") or "暂时无法连接 GitHub 获取更新信息。")
    if not info.get("update_available"):
        TASKS.log(f"✓ 当前已是最新版本 v{STUDIO_VERSION}，无需更新。")
        return {
            "kind": "update",
            "ready_to_restart": False,
            "already_latest": True,
            "from_version": STUDIO_VERSION,
            "to_version": info.get("latest_version") or STUDIO_VERSION,
        }
    if not info.get("asset_url") or not info.get("asset_name"):
        raise RuntimeError("最新版本缺少标准 Release 压缩包，请前往 GitHub 手动下载。")
    if not info.get("has_verified_sha256"):
        raise RuntimeError("缺少官方 SHA-256 校验值，已拒绝自动覆盖，请前往 GitHub Releases 手动核对下载。")

    latest_ver = str(info["latest_version"])
    expected_sha = str(info["expected_sha256"])
    paths = get_update_paths(ROOT_DIR)
    archive_path = paths["updates_dir"] / Path(str(info["asset_name"])).name

    download_release_archive(
        str(info["asset_url"]),
        archive_path,
        mirror=mirror,
        log_cb=TASKS.log,
        cancel_cb=lambda: TASKS.cancel_flag,
    )

    TASKS.log(f"→ 正在校验压缩包 SHA-256 与白名单路径安全 ({expected_sha[:12]}…)...")
    validate_update_archive(archive_path, expected_sha256=expected_sha, require_core_files=True)
    TASKS.log("  ✓ SHA-256 与白名单路径校验通过！")

    TASKS.log(f"→ 正在备份当前版本 v{STUDIO_VERSION}（不触碰配置文件、模型与输出作品）...")
    backup_zip = create_backup(ROOT_DIR, STUDIO_VERSION)
    TASKS.log(f"  ✓ 旧版备份已保存：{backup_zip.name}")

    TASKS.log("→ 正在安全解压到更新暂存区...")
    pending = stage_archive_for_apply(
        ROOT_DIR,
        archive_path,
        action="apply_update",
        from_version=STUDIO_VERSION,
        to_version=latest_ver,
        backup_zip=backup_zip,
        expected_sha256=expected_sha,
    )
    TASKS.log(f"✓ 更新包 v{latest_ver} 已校验并准备就绪，即将安全重启应用更新...")
    return {
        "kind": "update",
        "ready_to_restart": True,
        "from_version": STUDIO_VERSION,
        "to_version": latest_ver,
        "backup_name": backup_zip.name,
        "file_count": pending["file_count"],
        "requirements_changed": pending["requirements_changed"],
        "supervised": os.environ.get("TELA_SUPERVISED") == "1",
    }


@app.post("/api/update/prepare")
def api_update_prepare(req: UpdatePrepareReq | None = None) -> dict[str, Any]:
    if TASKS.running or QUEUE_CTRL.is_any_busy():
        raise HTTPException(status_code=409, detail="当前有任务正在运行，请等待完成后再更新。")
    if is_git_repo(ROOT_DIR):
        raise HTTPException(
            status_code=400,
            detail="检测到当前目录为 Git 仓库，请使用 git pull 更新，避免覆盖本地代码库。",
        )
    mirror_override = req.mirror if req is not None else None
    if mirror_override is not None:
        try:
            normalize_update_mirror(mirror_override)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    TASKS.start_task(
        "update",
        "下载并校验 Tela Studio 新版本",
        _worker_prepare_studio_update,
        mirror_override,
    )
    return {"ok": True}


@app.post("/api/update/rollback")
def api_update_rollback(req: UpdateRollbackReq) -> dict[str, Any]:
    if TASKS.running or QUEUE_CTRL.is_any_busy():
        raise HTTPException(status_code=409, detail="当前有任务正在运行，请等待完成后再回滚。")
    if is_git_repo(ROOT_DIR):
        raise HTTPException(
            status_code=400,
            detail="检测到当前目录为 Git 仓库，请直接使用 git 命令切换版本。",
        )
    raw_name = Path((req.backup_name or "").strip()).name
    if not raw_name or not BACKUP_NAME_RE.match(raw_name):
        raise HTTPException(status_code=400, detail="备份文件名无效。")
    paths = get_update_paths(ROOT_DIR)
    backup_path = (paths["backups_dir"] / raw_name).resolve()
    if not backup_path.is_file() or not backup_path.is_relative_to(paths["backups_dir"].resolve()):
        raise HTTPException(status_code=404, detail="找不到指定的历史版本备份。")

    m = BACKUP_NAME_RE.match(raw_name)
    target_ver = m.group(1) if m else "0.0.0"
    try:
        safety_backup = create_backup(ROOT_DIR, STUDIO_VERSION)
        pending = stage_archive_for_apply(
            ROOT_DIR,
            backup_path,
            action="rollback",
            from_version=STUDIO_VERSION,
            to_version=target_ver,
            backup_zip=safety_backup,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"准备回滚包失败：{exc}") from exc

    return {
        "ok": True,
        "ready_to_restart": True,
        "from_version": STUDIO_VERSION,
        "to_version": target_ver,
        "file_count": pending["file_count"],
        "supervised": os.environ.get("TELA_SUPERVISED") == "1",
    }


def _schedule_server_exit(exit_code: int, delay_sec: float = 0.35) -> None:
    global _EXIT_CODE_OVERRIDE
    _EXIT_CODE_OVERRIDE = int(exit_code)

    def _trigger() -> None:
        time.sleep(delay_sec)
        try:
            MCP_SERVER.stop()
        except Exception:
            pass
        srv = _UVICORN_SERVER
        if srv is not None:
            srv.should_exit = True
            time.sleep(5.0)
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(int(exit_code))

    threading.Thread(target=_trigger, daemon=True).start()


@app.post("/api/update/restart")
def api_update_restart() -> dict[str, Any]:
    if TASKS.running or QUEUE_CTRL.is_any_busy() or QUEUE_CTRL.snapshot().get("pending_count", 0) > 0:
        raise HTTPException(status_code=409, detail="当前有任务正在运行，请等待完成后再重启应用更新。")
    paths = get_update_paths(ROOT_DIR)
    if not paths["pending_file"].is_file():
        raise HTTPException(status_code=400, detail="没有已校验就绪的待应用更新。")

    supervised = os.environ.get("TELA_SUPERVISED") == "1"
    if supervised:
        _schedule_server_exit(UPDATE_RESTART_EXIT_CODE, delay_sec=0.35)
        return {
            "ok": True,
            "restarting": True,
            "supervised": True,
            "message": "正在应用更新并重启 Tela Studio，页面将自动刷新...",
        }

    # Unsupervised launch (e.g. `python -m studio.app` directly): apply files safely right now, then stop.
    res = apply_pending_update(ROOT_DIR, skip_pip=False)
    if not res.get("ok"):
        raise HTTPException(status_code=500, detail=res.get("error") or "应用更新失败。")
    _schedule_server_exit(0, delay_sec=0.45)
    return {
        "ok": True,
        "restarting": False,
        "supervised": False,
        "applied": True,
        "to_version": res.get("to_version") or "",
        "message": "更新已安装完成，请重新启动 Tela Studio 后刷新页面。",
    }


@app.post("/api/update/skip")
def api_update_skip(req: UpdateSkipReq) -> dict[str, Any]:
    cfg = load_config()
    cfg["skipped_update_version"] = (req.version or "").strip().lstrip("vV")[:32]
    save_config(cfg)
    return {"ok": True, "skipped_update_version": cfg["skipped_update_version"]}


@app.post("/api/update/ack-result")
def api_update_ack_result() -> dict[str, Any]:
    mark_last_result_seen(ROOT_DIR)
    return {"ok": True}


# ==============================================================================
# Environment Auto-Fixers (Official CUDA 12 pip/PATH + Portable FFmpeg)
# ==============================================================================
def _local_ai_search_roots() -> list[Path]:
    roots: list[Path] = []
    for p in (
        os.environ.get("CONDA_PREFIX", ""),
        str(Path(sys.executable).resolve().parent),
        r"C:\AIGC",
        r"D:\AIGC",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
        os.path.join(os.environ.get("USERPROFILE", ""), "anaconda3"),
        os.path.join(os.environ.get("USERPROFILE", ""), "miniconda3"),
        r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA",
    ):
        if p and Path(p).is_dir():
            roots.append(Path(p))
    return roots


def _try_borrow_ffmpeg_from_paths(extra_roots: list[Path]) -> bool:
    if os.name != "nt":
        return probe_ffmpeg_capabilities()["ok"]
    caps = probe_ffmpeg_capabilities()
    if caps["ok"] and caps["has_libx264"]:
        return True
    for r in extra_roots:
        if not r or not r.is_dir():
            continue
        try:
            candidates = list(r.rglob("ffmpeg.exe"))
        except OSError:
            candidates = []
        for cand_ff in candidates:
            cand_probe = cand_ff.with_name("ffprobe.exe")
            if not cand_probe.is_file():
                continue
            ok_v, _ = _probe_exe_output(str(cand_ff), ["-version"])
            ok_e, enc_out = _probe_exe_output(str(cand_ff), ["-hide_banner", "-encoders"])
            ok_p, _ = _probe_exe_output(str(cand_probe), ["-version"])
            if not (ok_v and ok_p and ok_e and "libx264" in enc_out):
                continue
            tmp_ff = BIN_DIR / "ffmpeg.exe.tmp_borrow"
            tmp_fp = BIN_DIR / "ffprobe.exe.tmp_borrow"
            try:
                shutil.copy2(str(cand_ff), str(tmp_ff))
                shutil.copy2(str(cand_probe), str(tmp_fp))
                # Verify standalone portability in BIN_DIR (catches DLL-dependent non-static builds)
                ok_standalone, enc_standalone = _probe_exe_output(str(tmp_ff), ["-hide_banner", "-encoders"])
                ok_probe_standalone, _ = _probe_exe_output(str(tmp_fp), ["-version"])
                if ok_standalone and ok_probe_standalone and "libx264" in enc_standalone:
                    os.replace(str(tmp_ff), str(BIN_DIR / "ffmpeg.exe"))
                    os.replace(str(tmp_fp), str(BIN_DIR / "ffprobe.exe"))
                    return True
            finally:
                for leftover in (tmp_ff, tmp_fp):
                    if leftover.exists():
                        try:
                            leftover.unlink()
                        except OSError:
                            pass
    return False


def _worker_fix_cublas() -> dict[str, Any]:
    details = check_cuda_runtime_details()
    if details["ok"]:
        TASKS.log("✓ CUDA 12 核心运行库 (cudart / cublas / cublasLt) 已就绪！")
        return {"ok": True, "source": "already_installed"}

    missing = details["missing_dlls"]
    pkgs: list[str] = []
    if "cudart64_12.dll" in missing:
        pkgs.append("nvidia-cuda-runtime-cu12")
    if "cublas64_12.dll" in missing or "cublasLt64_12.dll" in missing:
        pkgs.append("nvidia-cublas-cu12")

    TASKS.log(f"⬇ 正在通过 pip 安装 NVIDIA 官方 CUDA 12 运行库包 ({', '.join(pkgs)})...")
    rc = TASKS.run_cmd([
        sys.executable,
        "-m",
        "pip",
        "install",
        "--only-binary=:all:",
        *pkgs,
        "-i",
        "https://pypi.tuna.tsinghua.edu.cn/simple",
    ])
    if rc != 0:
        TASKS.log("清华源响应超时，切换官方 PyPI 源重试...")
        rc = TASKS.run_cmd([
            sys.executable,
            "-m",
            "pip",
            "install",
            "--only-binary=:all:",
            *pkgs,
        ])
    if rc != 0:
        raise RuntimeError("自动安装 CUDA 12 运行库失败，请检查网络连接或手动安装 NVIDIA CUDA Toolkit 12。")

    importlib.invalidate_caches()
    injected = inject_nvidia_cuda_paths()
    if not check_cuda_runtime_details()["ok"]:
        raise RuntimeError("安装已完成但仍未检测到 CUDA 12 DLL，请重启程序后重试。")

    TASKS.log(f"✓ CUDA 12 运行库已就位：{', '.join(str(p) for p in injected)}")
    return {"ok": True, "packages": pkgs, "paths": [str(p) for p in injected]}


@app.post("/api/fix-cublas")
def api_fix_cublas() -> dict[str, Any]:
    TASKS.start_task("env_fix", "自动补齐 CUDA 12 运行库", _worker_fix_cublas)
    return {"ok": True}


def _download_file_stream(url: str, dst: Path, label: str, *, min_bytes: int = 10 * 1024 * 1024) -> bool:
    tmp = dst.with_suffix(dst.suffix + ".part")
    try:
        headers = {"User-Agent": "Tela-Studio/0.4"}
        with requests.get(url, stream=True, timeout=30, headers=headers) as resp:
            if not resp.ok:
                TASKS.log(f"  ⚠ 源返回状态 {resp.status_code} ({label})")
                return False
            total_bytes = int(resp.headers.get("content-length") or 0)
            done_bytes = 0
            last_report_mb = -10
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 512):
                    if TASKS.cancel_flag:
                        raise RuntimeError("任务已取消")
                    if not chunk:
                        continue
                    f.write(chunk)
                    done_bytes += len(chunk)
                    done_mb = int(done_bytes / (1024 * 1024))
                    if done_mb - last_report_mb >= 10:
                        last_report_mb = done_mb
                        if total_bytes > 0:
                            TASKS.log(f"  → 正在下载 {label}: {done_mb} MB / {total_bytes // (1024 * 1024)} MB")
                        else:
                            TASKS.log(f"  → 正在下载 {label}: {done_mb} MB")
        if tmp.is_file() and tmp.stat().st_size >= min_bytes:
            if dst.exists():
                dst.unlink()
            tmp.replace(dst)
            return True
    except RuntimeError:
        raise
    except Exception as exc:
        TASKS.log(f"  ⚠ 镜像直连提示 ({label}): {exc}")
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return False


FFMPEG_FULL_WINDOWS_SOURCES: tuple[tuple[str, str], ...] = (
    (
        "gh-proxy 镜像 (BtbN Full GPL)",
        "https://gh-proxy.com/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    ),
    (
        "GitHub 官方 (BtbN Full GPL)",
        "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    ),
    (
        "Gyan.dev 官方 (FFmpeg Release Essentials)",
        "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    ),
)


def _extract_ffmpeg_zip_to_bin(zip_path: Path, bin_dir: Path) -> bool:
    """Safely extract ffmpeg.exe, ffprobe.exe (and optional ffplay.exe) from an official zip archive."""
    wanted = ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe")
    staged: dict[str, Path] = {}
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members: dict[str, zipfile.ZipInfo] = {}
            for info in zf.infolist():
                if info.is_dir():
                    continue
                norm_name = info.filename.replace("\\", "/")
                if norm_name.startswith("/") or ".." in Path(norm_name).parts:
                    continue
                base = Path(norm_name).name.lower()
                if base in wanted and (base not in members or "/bin/" in norm_name.lower()):
                    members[base] = info
            if "ffmpeg.exe" not in members or "ffprobe.exe" not in members:
                return False
            bin_dir.mkdir(parents=True, exist_ok=True)
            for base, info in members.items():
                tmp_exe = bin_dir / f"{base}.new"
                with zf.open(info, "r") as src, open(tmp_exe, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                staged[base] = tmp_exe

        ok_enc, enc_out = _probe_exe_output(str(staged["ffmpeg.exe"]), ["-hide_banner", "-encoders"])
        ok_probe, _ = _probe_exe_output(str(staged["ffprobe.exe"]), ["-version"])
        if not (ok_enc and ok_probe and "libx264" in enc_out):
            return False

        for base, tmp_exe in staged.items():
            os.replace(str(tmp_exe), str(bin_dir / base))
        return True
    finally:
        for tmp_exe in staged.values():
            if tmp_exe.exists():
                try:
                    tmp_exe.unlink()
                except OSError:
                    pass


def _worker_fix_ffmpeg(force_upgrade: bool = False) -> dict[str, Any]:
    caps = probe_ffmpeg_capabilities()
    if not force_upgrade and caps["ok"] and caps["has_libx264"] and caps["ffprobe_path"]:
        ff_dir = Path(caps["ffmpeg_path"]).resolve().parent
        path_added = add_dir_to_persistent_windows_path(ff_dir)
        TASKS.log(
            f"✓ FFmpeg 与 FFprobe 已就绪 ({caps['version'] or ff_dir})"
            + ("，并已确认写入系统用户 PATH。" if path_added else "。")
        )
        return {"ok": True, **probe_ffmpeg_capabilities()}

    if not force_upgrade and _try_borrow_ffmpeg_from_paths(_local_ai_search_roots()):
        add_dir_to_persistent_windows_path(BIN_DIR)
        caps_after = probe_ffmpeg_capabilities()
        TASKS.log(f"✓ 已从本机现有环境自动关联完整 FFmpeg，并写入用户 PATH：{BIN_DIR}")
        return {"ok": True, **caps_after}

    if os.name == "nt":
        archive_path = BIN_DIR / "ffmpeg_latest_win64.zip"
        try:
            for src_label, url in FFMPEG_FULL_WINDOWS_SOURCES:
                TASKS.log(f"⬇ 正在下载最新完整版 FFmpeg ({src_label})...")
                if _download_file_stream(url, archive_path, src_label, min_bytes=20 * 1024 * 1024):
                    TASKS.log("⚙ 正在解压校验 ffmpeg.exe / ffprobe.exe / libx264 编码器...")
                    if _extract_ffmpeg_zip_to_bin(archive_path, BIN_DIR):
                        add_dir_to_persistent_windows_path(BIN_DIR)
                        caps_new = probe_ffmpeg_capabilities()
                        TASKS.log(f"✓ 最新完整版 FFmpeg 安装完成 ({caps_new['version']})，并已自动写入 Windows 用户 PATH！")
                        return {"ok": True, **caps_new}
                    TASKS.log("  ⚠ 解压校验未通过，尝试下一镜像源...")
        finally:
            if archive_path.exists():
                try:
                    archive_path.unlink()
                except OSError:
                    pass

    TASKS.log("尝试调用 winget 兜底安装 FFmpeg ...")
    rc = TASKS.run_cmd([
        "winget",
        "install",
        "--id",
        "Gyan.FFmpeg",
        "-e",
        "--accept-source-agreements",
        "--accept-package-agreements",
    ])
    refresh_windows_path()
    caps_winget = probe_ffmpeg_capabilities()
    if rc == 0 or caps_winget["ok"]:
        if caps_winget.get("ffmpeg_path"):
            add_dir_to_persistent_windows_path(Path(caps_winget["ffmpeg_path"]).resolve().parent)
        caps_final = probe_ffmpeg_capabilities()
        if caps_final["ok"]:
            TASKS.log(f"✓ FFmpeg 安装就绪并已加入 PATH：{caps_final['ffmpeg_path']}")
            return {"ok": True, **caps_final}
    raise RuntimeError("自动配置完整版 FFmpeg 未成功，请检查网络连接后重试。")


@app.post("/api/fix-ffmpeg")
def api_fix_ffmpeg(force: bool = Query(default=False)) -> dict[str, Any]:
    title = "升级最新完整版 FFmpeg 并写入 PATH" if force else "自动配置完整版 FFmpeg 与 PATH"
    TASKS.start_task("env_fix", title, lambda: _worker_fix_ffmpeg(force_upgrade=force))
    return {"ok": True}


def _worker_fix_all_env() -> dict[str, Any]:
    _worker_fix_cublas()
    _worker_fix_ffmpeg()
    return {"ok": True}


@app.post("/api/fix-all-env")
def api_fix_all_env() -> dict[str, Any]:
    TASKS.start_task("env_fix", "一键自动补齐 CUDA 12 运行库与 FFmpeg", _worker_fix_all_env)
    return {"ok": True}


# ==============================================================================
# Smart Dual-Source Model Downloader + Header Completeness Verification
# ==============================================================================
def _ensure_download_sdks() -> None:
    missing: list[str] = []
    for mod, pkg in (("modelscope", "modelscope"), ("huggingface_hub", "huggingface_hub")):
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if missing:
        TASKS.log(f"正在通过清华镜像准备下载引擎 ({', '.join(missing)}) ...")
        rc = TASKS.run_cmd([
            sys.executable,
            "-m",
            "pip",
            "install",
            "-U",
            *missing,
            "-i",
            "https://pypi.tuna.tsinghua.edu.cn/simple",
        ])
        if rc != 0:
            raise RuntimeError("安装下载组件失败，请检查网络连接。")


def _is_valid_downloaded_model(file_path: Path, category: str, gpu_cc: int = 0) -> bool:
    if not file_path.is_file() or file_path.stat().st_size < 5 * 1024 * 1024:
        return False
    if category == "diffusion_models":
        return bool(inspect_safetensors_header(file_path, gpu_cc=gpu_cc).get("valid"))
    if category == "text_encoders":
        return bool(inspect_text_encoder_header(file_path).get("valid"))
    hdr, _ = _read_safetensors_header(file_path)
    return hdr is not None


def _worker_download_models(model_ids: list[str], models_dir: Path, gpu_cc: int = 0) -> dict[str, Any]:
    if not check_cuda_runtime_details()["ok"]:
        TASKS.log("▶ [前置自检 1/2] 检测到缺少 CUDA 12 运行库，正在自动补齐...")
        _worker_fix_cublas()
    if not (find_tool("ffmpeg") and find_tool("ffprobe")):
        TASKS.log("▶ [前置自检 2/2] 检测到缺少 FFmpeg，正在自动配齐...")
        _worker_fix_ffmpeg()
    if not model_ids:
        TASKS.log("✓ 所选模型已全部齐备！")
        return {"ok": True, "completed": []}
    _ensure_download_sdks()
    catalog_by_id = {m["id"]: m for m in MODEL_CATALOG}
    targets = [catalog_by_id[mid] for mid in model_ids if mid in catalog_by_id]
    if not targets:
        raise RuntimeError("未选择有效的模型项")

    total = len(targets)
    completed: list[str] = []
    tmp_dl = models_dir / "_studio_dl_tmp"

    for idx, item in enumerate(targets, start=1):
        if TASKS.cancel_flag:
            break
        cat_dir = models_dir / item["category"]
        cat_dir.mkdir(parents=True, exist_ok=True)
        final_dst = cat_dir / item["filename"]

        if _is_valid_downloaded_model(final_dst, item["category"], gpu_cc=gpu_cc):
            TASKS.log(f"[{idx}/{total}] ✓ 校验完整，自动跳过：{item['name']} ({item['filename']})")
            completed.append(item["filename"])
            continue
        elif final_dst.is_file():
            TASKS.log(f"[{idx}/{total}] ⚠ 检测到不完整残缺文件，将重新下载：{item['filename']}")

        TASKS.log(f"[{idx}/{total}] ⬇ 准备下载：{item['name']} (约 {item['size_gb']} GB)")
        downloaded_ok = False

        # Priority 1: ModelScope Domestic Aliyun CDN
        if item.get("ms_repo") and item.get("ms_path"):
            TASKS.log(f"  → 优先连接阿里云 ModelScope 源：{item['ms_repo']} ...")
            ms_script = (
                "import sys, traceback, logging\n"
                "logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')\n"
                "try:\n"
                "    from modelscope.hub.file_download import model_file_download\n"
                "    p = model_file_download(model_id=sys.argv[1], file_path=sys.argv[2], local_dir=sys.argv[3])\n"
                "    print('MS_DOWNLOADED_PATH=' + str(p), flush=True)\n"
                "except Exception:\n"
                "    traceback.print_exc()\n"
                "    sys.exit(1)"
            )
            stage_dir = models_dir if "/" in item["ms_path"] else cat_dir
            rc = TASKS.run_cmd([
                sys.executable, "-u", "-c", ms_script, item["ms_repo"], item["ms_path"], str(stage_dir)
            ])
            cand_in_stage = stage_dir / item["ms_path"]
            if rc == 0 and _is_valid_downloaded_model(final_dst, item["category"], gpu_cc=gpu_cc):
                downloaded_ok = True
            elif rc == 0 and _is_valid_downloaded_model(cand_in_stage, item["category"], gpu_cc=gpu_cc):
                shutil.move(str(cand_in_stage), str(final_dst))
                downloaded_ok = True
            else:
                TASKS.log("  ⚠ ModelScope 源未完成，切换至 HF-Mirror 国内镜像源兜底...")

        # Priority 2: HF-Mirror with HF_HUB_DISABLE_XET=1
        if not downloaded_ok and item.get("hf_repo") and item.get("hf_path"):
            TASKS.log(f"  → 连接 HF-Mirror 镜像高速直连：{item['hf_repo']} ...")
            tmp_dl.mkdir(parents=True, exist_ok=True)
            hf_script = (
                "import os, sys, traceback\n"
                "os.environ['HF_HUB_DISABLE_XET'] = '1'\n"
                "os.environ['HF_ENDPOINT'] = 'https://hf-mirror.com'\n"
                "try:\n"
                "    from huggingface_hub import hf_hub_download\n"
                "    p = hf_hub_download(repo_id=sys.argv[1], filename=sys.argv[2], local_dir=sys.argv[3])\n"
                "    print('HF_DOWNLOADED_PATH=' + str(p), flush=True)\n"
                "except Exception:\n"
                "    traceback.print_exc()\n"
                "    sys.exit(1)"
            )
            rc = TASKS.run_cmd(
                [sys.executable, "-u", "-c", hf_script, item["hf_repo"], item["hf_path"], str(tmp_dl)],
                env={"HF_HUB_DISABLE_XET": "1", "HF_ENDPOINT": "https://hf-mirror.com"},
            )
            staged_file = tmp_dl / item["hf_path"]
            if rc == 0 and _is_valid_downloaded_model(staged_file, item["category"], gpu_cc=gpu_cc):
                if final_dst.exists():
                    final_dst.unlink(missing_ok=True)
                shutil.move(str(staged_file), str(final_dst))
                downloaded_ok = _is_valid_downloaded_model(final_dst, item["category"], gpu_cc=gpu_cc)

        if not downloaded_ok:
            raise RuntimeError(f"下载失败或文件校验未通过：{item['name']} ({item['filename']})，支持重新点击断点续传。")

        TASKS.log(f"  ✓ 下载并校验就位：{final_dst}")
        completed.append(item["filename"])

    # Clean up temporary HF cache only after the whole batch finishes successfully
    if not TASKS.cancel_flag and tmp_dl.is_dir():
        shutil.rmtree(str(tmp_dl), ignore_errors=True)
    flatten_subfolders_with_hardlinks(models_dir)
    return {"ok": True, "completed": completed}


@app.post("/api/download-models")
def api_download_models(req: DownloadReq) -> dict[str, Any]:
    cfg = load_config()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="请先完成模型存放目录设置")
    mdir = Path(cfg["models_dir"])
    doc = run_tela_doctor(str(mdir))
    TASKS.start_task(
        "download",
        f"环境自检 + 智能双源下载 ({len(req.model_ids)} 项模型)",
        _worker_download_models,
        req.model_ids,
        mdir,
        doc.get("gpu_cc", 0),
    )
    return {"ok": True}


@app.post("/api/download-bundle")
def api_download_bundle(req: DownloadBundleReq) -> dict[str, Any]:
    cfg = load_config()
    raw = req.path.strip().strip('"') or cfg.get("models_dir", "")
    if not raw:
        raise HTTPException(status_code=400, detail="请先选择模型存放目录")
    models_dir = Path(raw)
    try:
        for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
            (models_dir / sub).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"无法创建目录 {models_dir}：{exc}") from exc

    set_persistent_env_models(str(models_dir))
    cfg["onboarding_done"] = True
    cfg["models_dir"] = str(models_dir)
    save_config(cfg)

    doc = run_tela_doctor(str(models_dir))
    gpu_cc = doc.get("gpu_cc", 0)
    prec = req.precision
    if prec == "auto":
        prec = doc.get("recommended_precision", "int4")

    target_ids = build_bundle_model_ids(prec, req.playstyles, gpu_cc=gpu_cc)
    scan = scan_models_directory(models_dir, gpu_cc=gpu_cc)
    installed_map = {c["id"]: c["installed"] for c in scan["catalog"]}
    missing_ids = [mid for mid in target_ids if not installed_map.get(mid, False)]

    TASKS.start_task(
        "download",
        f"一键配齐 ({prec.upper()} · {len(missing_ids)} 项待下载)",
        _worker_download_models,
        missing_ids,
        models_dir,
        gpu_cc,
    )
    return {"ok": True, "models_dir": str(models_dir), "precision": prec, "queued_models": len(missing_ids), "model_ids": missing_ids}


# ==============================================================================
# Local INT4 / NVFP4 Quantizer
# ==============================================================================
def _auto_quant_dst_name(src_ckpt: str, fmt: str) -> str:
    stem = Path(src_ckpt).stem
    stem = re.sub(r"[_-]?(int8|bf16|convrot|pruned)$", "", stem, flags=re.I)
    return f"{stem}-local-{fmt}.safetensors"


def _worker_quantize(
    models_dir: Path,
    src_ckpt: str,
    fmt: str,
    dst_name: str,
    gpu_device: int = 0,
    gpu_count: int = 1,
    category: str = "diffusion_models",
) -> dict[str, Any]:
    cat_sub = "text_encoders" if category == "text_encoders" else "diffusion_models"
    src_path = models_dir / cat_sub / src_ckpt
    if not src_path.is_file():
        raise RuntimeError(f"找不到源模型：{src_path}")
    qfmt = "nvfp4" if fmt.lower().strip() == "nvfp4" else "int4"
    final_name = (dst_name or "").strip() or _auto_quant_dst_name(src_ckpt, qfmt)
    if not final_name.endswith(".safetensors"):
        final_name += ".safetensors"
    dst_dir = models_dir / cat_sub
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_path = dst_dir / final_name
    dev_flags = ["--device", str(max(0, int(gpu_device)))] if (gpu_device > 0 or gpu_count > 1) else []
    cmd = [
        str(TELA_EXE),
        "quantize",
        *dev_flags,
        "--models",
        str(models_dir),
        "--in",
        str(src_path),
        "--format",
        qfmt,
        "-o",
        str(dst_path),
    ]
    TASKS.log(f"执行本机 {qfmt.upper()} 权重压制 ({cat_sub})：{src_ckpt} -> {final_name}")
    rc = TASKS.run_cmd(cmd)
    if rc != 0 or not dst_path.is_file():
        raise RuntimeError(f"本机压制 {qfmt.upper()} 未成功：{TASKS.last_tela_error() or '请查看实时日志'}")
    return {"ok": True, "output_model": final_name, "format": qfmt, "category": cat_sub}


@app.post("/api/quantize")
@app.post("/api/quantize-int4")
def api_quantize(req: QuantizeReq) -> dict[str, Any]:
    cfg = load_config()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="尚未配置模型目录")
    qfmt = "nvfp4" if (req.format or "").lower().strip() == "nvfp4" else "int4"
    cat = "text_encoders" if (req.category or "").strip().lower() == "text_encoders" else "diffusion_models"
    doc = run_tela_doctor(cfg["models_dir"])
    if qfmt == "nvfp4" and doc["gpu_cc"] > 0 and doc["gpu_cc"] < 120:
        raise HTTPException(status_code=400, detail=f"NVFP4 仅支持 RTX 50 系 (sm_120+)，当前显卡为 sm_{doc['gpu_cc']}，请选择 INT4。")
    dst_name = req.dst_filename.strip() or _auto_quant_dst_name(req.src_checkpoint, qfmt)
    TASKS.start_task(
        "quantize",
        f"本机压制 {qfmt.upper()} 权重 ({dst_name})",
        _worker_quantize,
        Path(cfg["models_dir"]),
        req.src_checkpoint,
        qfmt,
        dst_name,
        int(doc.get("gpu_device") or 0),
        int(doc.get("gpu_count") or 1),
        cat,
    )
    return {"ok": True, "dst_filename": dst_name, "category": cat}


def _worker_build_refmod(req: RefModBuildReq, cfg: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    models_dir = Path(cfg["models_dir"])
    refmod_dir = models_dir / "refmods"
    refmod_dir.mkdir(parents=True, exist_ok=True)
    raw_name = re.sub(r"[^A-Za-z0-9_.-]", "_", (req.name or "").strip())
    if not raw_name:
        raise RuntimeError("请填写有效的 RefMod 模块名称（英文、数字或下划线）。")
    stem = raw_name[:-12] if raw_name.lower().endswith(".safetensors") else raw_name
    out_file = refmod_dir / f"{stem}.safetensors"

    items = [x.strip() for x in (req.ref_items or []) if x.strip()]
    if not items:
        raise RuntimeError("请至少选择 1 个参考图像、视频或音频来编译 RefMod。")
    for it in items:
        if not Path(it).is_file():
            raise RuntimeError(f"找不到参考素材：{it}")

    cmd = [
        str(TELA_EXE),
        "refmod",
        *_device_cli_flags(doc, cfg),
        "--models",
        str(models_dir),
    ]
    for it in items:
        if _is_video_path(it) or _is_audio_path(it):
            cmd += ["--ref", it]
        else:
            cmd += ["--ref", f"{it}:1mp"]
    if req.mask_path and req.mask_path.strip():
        cmd += ["--mask", req.mask_path.strip()]
    concept = (req.concept or "").strip().lower()
    if concept in ("character", "object", "scene", "motion", "audio"):
        cmd += ["--concept", concept]
    if req.description and req.description.strip():
        cmd += ["--description", req.description.strip()]
    retention = (req.retention or "").strip()
    if retention:
        cmd += ["--retention", retention]
    dtype = (req.dtype or "bf16").strip().lower()
    if dtype in ("f32", "f16", "bf16"):
        cmd += ["--dtype", dtype]
    cmd += ["--name", stem, "-o", stem]

    TASKS.log(f"正在预编码 RefMod 潜空间模块：{stem} (素材={len(items)}) ...")
    rc = TASKS.run_cmd(cmd, env=_tela_runtime_env(cfg))
    if rc != 0 or not out_file.is_file():
        raise RuntimeError(f"编译 RefMod 失败：{TASKS.last_tela_error() or '请查看实时日志'}")
    return {"ok": True, "refmod_name": stem, "filename": out_file.name}


@app.post("/api/refmod")
def api_build_refmod(req: RefModBuildReq) -> dict[str, Any]:
    cfg = load_config()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="尚未配置模型目录")
    doc = run_tela_doctor(cfg["models_dir"])
    if not tela_version_at_least(str(doc.get("tela_version") or ""), (0, 5, 0)):
        raise HTTPException(status_code=400, detail="构建 RefMod 潜空间模块需 tela v0.5.0+。")
    if not [x for x in (req.ref_items or []) if x.strip()]:
        raise HTTPException(status_code=400, detail="请至少选择 1 个参考素材。")
    TASKS.start_task(
        "refmod",
        f"编译 RefMod 模块 ({req.name.strip()})",
        _worker_build_refmod,
        req,
        cfg,
        doc,
    )
    return {"ok": True}


# ==============================================================================
# File Upload, Output Sidecar Metadata, Gallery & LLM Assistants
# ==============================================================================
@app.post("/api/upload")
async def api_upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
    raw_ext = Path(file.filename or "upload.bin").suffix.lower()
    ext = re.sub(r"[^a-z0-9.]", "", raw_ext)
    if not ext or not ext.startswith("."):
        ext = ".bin"
    if ext == ".aac":
        raise HTTPException(status_code=400, detail="Tela 暂不支持裸 .aac 音频文件，请转换为 .wav / .mp3 / .m4a / .flac / .ogg 后上传。")
    safe_stem = re.sub(r"[^a-zA-Z0-9_-]", "_", Path(file.filename or "media").stem).strip("_")[:40] or "media"
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    nonce = uuid.uuid4().hex[:6]
    out_name = f"{ts}_{nonce}_{safe_stem}{ext}"
    dst = OUTPUT_DIR / "uploads" / out_name
    content = await file.read()
    dst.write_bytes(content)
    if ext in (".mp4", ".mov", ".mkv", ".webm", ".avi"):
        media_type = "video"
        meta = probe_media_file(dst)
    elif ext in (".wav", ".mp3", ".m4a", ".flac", ".ogg"):
        media_type = "audio"
        meta = probe_media_file(dst)
    else:
        media_type = "image"
        meta = {}
    return {
        "ok": True,
        "path": str(dst),
        "url": f"/outputs/uploads/{out_name}",
        "filename": out_name,
        "orig_name": file.filename or out_name,
        "media_type": media_type,
        "meta": meta,
    }


def _write_output_meta(out_path: Path, payload: dict[str, Any]) -> None:
    try:
        meta_path = out_path.with_suffix(".meta.json")
        meta_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


@app.get("/api/gallery")
def api_gallery(kind: str = "") -> dict[str, Any]:
    want = (kind or "").strip().lower()
    per_kind_limit = 40 if want in ("swap", "video", "image") else 24
    items: list[dict[str, Any]] = []
    for folder, item_kind in (("swaps", "swap"), ("videos", "video"), ("images", "image")):
        if want in ("swap", "video", "image") and item_kind != want:
            continue
        d = OUTPUT_DIR / folder
        if not d.is_dir():
            continue
        folder_items: list[dict[str, Any]] = []
        base_resolved = d.resolve()
        for p in d.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in (".png", ".jpg", ".webp", ".mp4"):
                continue
            if p.name.endswith("_orig_ref.mp4") or _SEG_TMP_RE.search(p.name):
                continue
            try:
                rel_posix = p.resolve().relative_to(base_resolved).as_posix()
            except (ValueError, OSError):
                continue
            sub = "" if p.parent == d else p.parent.relative_to(d).as_posix() + "/"
            orig_pair = p.parent / f"{p.stem}_orig_ref.mp4"
            meta_file = p.with_suffix(".meta.json")
            meta_obj: dict[str, Any] = {}
            if meta_file.is_file():
                try:
                    meta_obj = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    meta_obj = {}
            folder_items.append({
                "kind": item_kind,
                "name": p.name,
                "rel": rel_posix,
                "path": str(p),
                "url": f"/outputs/{folder}/{rel_posix}",
                "orig_url": f"/outputs/{folder}/{sub}{orig_pair.name}" if orig_pair.is_file() else "",
                "mtime": p.stat().st_mtime,
                "time_str": datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%m-%d %H:%M"),
                "size_mb": round(p.stat().st_size / (1024**2), 2),
                "meta": meta_obj,
            })
        folder_items.sort(key=lambda x: x["mtime"], reverse=True)
        items.extend(folder_items[:per_kind_limit])
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"items": items}


@app.post("/api/gallery/delete")
def api_gallery_delete(req: DeleteGalleryReq) -> dict[str, Any]:
    folder_map = {"swap": "swaps", "video": "videos", "image": "images"}
    folder = folder_map.get(req.kind)
    if not folder:
        raise HTTPException(status_code=400, detail="无效的作品类型")
    rel_target = (req.rel or req.name or "").strip()
    if not rel_target or ".." in rel_target or rel_target.startswith(("/", "\\")) or Path(rel_target).is_absolute():
        raise HTTPException(status_code=400, detail="无效的文件名")
    base_dir = (OUTPUT_DIR / folder).resolve()
    target = (base_dir / rel_target).resolve()
    if not target.is_relative_to(base_dir) or target == base_dir or not target.is_file():
        raise HTTPException(status_code=404, detail="找不到指定作品文件")
    deleted: list[str] = []
    try:
        target.unlink()
        deleted.append(target.name)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"删除文件失败：{exc}") from exc
    meta_sidecar = target.with_suffix(".meta.json")
    if meta_sidecar.is_file():
        meta_sidecar.unlink(missing_ok=True)
    if req.kind == "swap":
        orig_pair = (target.parent / f"{target.stem}_orig_ref.mp4").resolve()
        if orig_pair.is_relative_to(base_dir) and orig_pair.is_file():
            orig_pair.unlink(missing_ok=True)
            deleted.append(orig_pair.name)
    return {"ok": True, "deleted": deleted}


@app.post("/api/open-folder")
def api_open_folder() -> dict[str, Any]:
    if os.name == "nt":
        subprocess.Popen(["explorer", str(OUTPUT_DIR)])
    return {"ok": True, "path": str(OUTPUT_DIR)}


def _llm_is_local(base_url: str) -> bool:
    try:
        host = (urlparse(base_url.strip()).hostname or "").lower()
    except Exception:
        return False
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local")


def _llm_configured(cfg: dict[str, Any]) -> bool:
    base = (cfg.get("llm_api_base") or "").strip()
    key = (cfg.get("llm_api_key") or "").strip()
    return bool(base) and (bool(key) or _llm_is_local(base))


def _llm_chat_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    return url


def _llm_models_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        url = url[: -len("/chat/completions")]
    if not url.endswith("/models"):
        url = url + "/models"
    return url


def _post_chat_completion(url: str, *, headers: dict[str, str], payload: dict[str, Any], timeout: int | float) -> requests.Response:
    """Adapt once per rejected option (max_completion_tokens / temperature); other errors return unchanged."""
    body = dict(payload)
    if (
        urlparse(url).hostname == "api.openai.com"
        and "max_tokens" in body
        and re.match(r"^(?:gpt-[5-9]|o[1-9])(?:[.-]|$)", str(body.get("model", "")))
    ):
        body["max_completion_tokens"] = body.pop("max_tokens")
    while True:
        response = requests.post(url, headers=headers, json=body, timeout=timeout)
        if response.status_code != 400:
            return response
        try:
            data = response.json()
        except ValueError:
            return response
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict):
            return response
        param = error.get("param")
        message_text = str(error.get("message", "")).lower()
        if param == "max_tokens" and param in body and "max_completion_tokens" in message_text:
            body["max_completion_tokens"] = body.pop(param)
        elif param == "temperature" and param in body and (
            error.get("code") in ("unsupported_parameter", "unsupported_value")
            or "not supported" in message_text
            or "does not support" in message_text
        ):
            body.pop(param)
        else:
            return response


def _llm_headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    k = api_key.strip()
    if k:
        headers["Authorization"] = f"Bearer {k}"
    return headers


def _extract_llm_content(data: dict[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(parts).strip()
    return ""


def _parse_llm_json(raw: str) -> dict[str, Any]:
    txt = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S | re.I).strip()
    m_fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.S | re.I)
    if m_fence:
        txt = m_fence.group(1).strip()
    else:
        s_idx = txt.find("{")
        e_idx = txt.rfind("}")
        if s_idx != -1 and e_idx > s_idx:
            txt = txt[s_idx : e_idx + 1]
    obj = json.loads(txt)
    if not isinstance(obj, dict):
        raise ValueError("JSON root is not an object")
    return obj


def _ensure_upload_path(raw_path: str) -> Path:
    """Allows uploaded media as well as outputs/images|videos|swaps for seamless cross-panel handoff."""
    p = Path(raw_path.strip()).resolve()
    allowed_roots = [
        (OUTPUT_DIR / "uploads").resolve(),
        (OUTPUT_DIR / "images").resolve(),
        (OUTPUT_DIR / "videos").resolve(),
        (OUTPUT_DIR / "swaps").resolve(),
    ]
    if not any(_is_within(p, r) for r in allowed_roots):
        raise HTTPException(status_code=400, detail="仅支持当前工作台已上传或已生成的素材文件")
    if not p.is_file():
        raise HTTPException(status_code=404, detail="找不到指定的素材文件，请重新上传")
    return p


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _image_to_data_uri(img_path: Path, max_side: int = 1024) -> str:
    ffmpeg = find_tool("ffmpeg")
    ext = img_path.suffix.lower()
    need_resize = bool(ffmpeg) and (img_path.stat().st_size > 900_000 or ext not in (".jpg", ".jpeg", ".png", ".webp"))
    if need_resize:
        tmp_jpg = OUTPUT_DIR / "cache" / f"_vlm_{os.getpid()}_{int(time.time() * 1000)}.jpg"
        try:
            proc = subprocess.run(
                [
                    ffmpeg, "-y", "-v", "error", "-i", str(img_path),
                    "-vf", f"scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))'",
                    "-q:v", "4", "-frames:v", "1", str(tmp_jpg),
                ],
                capture_output=True,
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if proc.returncode == 0 and tmp_jpg.is_file() and tmp_jpg.stat().st_size > 0:
                return "data:image/jpeg;base64," + base64.b64encode(tmp_jpg.read_bytes()).decode("ascii")
        except Exception:
            pass
        finally:
            tmp_jpg.unlink(missing_ok=True)
    mime = mimetypes.guess_type(str(img_path))[0] or "image/jpeg"
    if not mime.startswith("image/"):
        mime = "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(img_path.read_bytes()).decode("ascii")


def _video_frames_to_data_uri(video_path: Path) -> str:
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=400, detail="抽取视频画面需要 FFmpeg，请先在顶部『模型管家』一键配置。")
    meta = probe_media_file(video_path)
    width, height = int(meta.get("width") or 0), int(meta.get("height") or 0)
    cell_w, cell_h = (288, 512) if height > width else (512, 288)
    full_dur = float(meta.get("duration") or 0.0)
    stamps = [max(0.0, full_dur * r) for r in (0.2, 0.5, 0.8)] if full_dur > 1.5 else [0.0]
    inputs: list[str] = []
    for ts in stamps:
        inputs += ["-ss", f"{ts:.2f}", "-i", str(video_path)]
    fit = f"scale={cell_w}:{cell_h}:force_original_aspect_ratio=decrease,pad={cell_w}:{cell_h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    graph = "".join(f"[{i}:v]{fit}[f{i}];" for i in range(len(stamps)))
    graph += "".join(f"[f{i}]" for i in range(len(stamps))) + f"hstack=inputs={len(stamps)}"
    tmp_jpg = OUTPUT_DIR / "cache" / f"_vlm_{os.getpid()}_{int(time.time() * 1000)}.jpg"
    try:
        proc = subprocess.run(
            [ffmpeg, "-y", "-v", "error", *inputs, "-filter_complex", graph, "-q:v", "4", "-frames:v", "1", str(tmp_jpg)],
            capture_output=True,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if proc.returncode != 0 or not tmp_jpg.is_file() or tmp_jpg.stat().st_size == 0:
            raise HTTPException(status_code=500, detail="从原视频抽取画面失败，请确认视频文件完整。")
        return "data:image/jpeg;base64," + base64.b64encode(tmp_jpg.read_bytes()).decode("ascii")
    finally:
        tmp_jpg.unlink(missing_ok=True)


_VISION_MODEL_HINT = "请到右上角『设置』换成支持看图的模型（如 qwen-vl-max、glm-4.5v、gpt-4o-mini）。"


def _vision_error(resp: requests.Response, model_name: str) -> HTTPException:
    snippet = resp.text[:200].strip()
    if resp.status_code in (400, 404, 422):
        return HTTPException(
            status_code=400,
            detail=f"当前模型「{model_name}」不支持看图或名称有误。{_VISION_MODEL_HINT}（返回 {resp.status_code}：{snippet}）",
        )
    return HTTPException(status_code=502, detail=f"视觉模型返回错误 ({resp.status_code})：{snippet}")


@app.post("/api/llm/test")
def api_llm_test(req: LlmTestReq) -> dict[str, Any]:
    cfg = load_config()
    base = (req.llm_api_base or cfg.get("llm_api_base") or "").strip()
    key = (req.llm_api_key if req.llm_api_key != "" else (cfg.get("llm_api_key") or "")).strip()
    model = (req.llm_model or cfg.get("llm_model") or "").strip()
    if not base:
        raise HTTPException(status_code=400, detail="请先填写接口地址（Base URL）")
    if not key and not _llm_is_local(base):
        raise HTTPException(status_code=400, detail="请填写 API Key（本地 Ollama / LM Studio 可留空）")
    if not model:
        raise HTTPException(status_code=400, detail="请先填写模型名称")

    t0 = time.monotonic()
    try:
        resp = _post_chat_completion(
            _llm_chat_url(base),
            headers=_llm_headers(key),
            payload={"model": model, "messages": [{"role": "user", "content": "Reply with OK only."}], "max_tokens": 64, "temperature": 0},
            timeout=30,
        )
    except requests.exceptions.Timeout as exc:
        raise HTTPException(status_code=504, detail="连接超时（30秒），请检查网络或接口地址。") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"无法连接到接口：{exc}") from exc

    latency_ms = int((time.monotonic() - t0) * 1000)
    if resp.status_code == 401:
        raise HTTPException(status_code=502, detail="鉴权失败 (401)：API Key 无效或已过期。")
    if resp.status_code == 404:
        raise HTTPException(status_code=502, detail="路径或模型不存在 (404)：请检查 Base URL 和模型名。")
    if not resp.ok:
        raise HTTPException(status_code=502, detail=f"接口返回错误 ({resp.status_code})：{resp.text[:200].strip()}")
    try:
        data = resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail="接口返回的不是有效 JSON。") from exc
    return {"ok": True, "model": data.get("model") or model, "reply": _extract_llm_content(data)[:60], "latency_ms": latency_ms}


@app.post("/api/llm/models")
def api_llm_models(req: LlmModelsReq) -> dict[str, Any]:
    cfg = load_config()
    base = (req.llm_api_base or cfg.get("llm_api_base") or "").strip()
    key = (req.llm_api_key if req.llm_api_key != "" else (cfg.get("llm_api_key") or "")).strip()
    if not base:
        raise HTTPException(status_code=400, detail="请先填写接口地址（Base URL）")
    if not key and not _llm_is_local(base):
        raise HTTPException(status_code=400, detail="请先填写 API Key")
    try:
        resp = requests.get(_llm_models_url(base), headers=_llm_headers(key), timeout=15)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"拉取模型列表失败：{exc}") from exc
    if not resp.ok:
        raise HTTPException(status_code=502, detail=f"该服务商不支持拉取模型列表 ({resp.status_code})，请手动填写模型名称。")
    try:
        data = resp.json()
        raw_items = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        ids = {str(m.get("id") or m.get("name") or "").strip() for m in raw_items if isinstance(m, dict)}
        models = sorted(i for i in ids if i)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"解析模型列表失败：{exc}") from exc
    return {"ok": True, "models": models[:300]}


@app.post("/api/analyze-media")
def api_analyze_media(req: AnalyzeMediaReq) -> dict[str, Any]:
    cfg = load_config()
    if not _llm_configured(cfg):
        raise HTTPException(status_code=400, detail="尚未配置大模型接口，请到右上角『设置』填写支持看图的模型。")
    model_name = (cfg.get("llm_model") or "").strip()
    has_role = bool(req.role_image.strip())
    has_video = bool(req.guide_video.strip())
    if not model_name:
        raise HTTPException(status_code=400, detail="请先在『设置』填写模型名称。")
    if not has_role and not has_video:
        raise HTTPException(status_code=400, detail="请先上传角色参考图或原动作视频。")

    strict = "Return STRICT JSON only — no markdown fences, no commentary. "
    if has_role:
        path = _ensure_upload_path(req.role_image)
        image_uri = _image_to_data_uri(path)
        sys_prompt = (
            "You help fill in a character-swap form for a video generation model. The image is the reference of the NEW "
            "character that will replace a person in a video. " + strict +
            "Keys:\n"
            '- "role_desc": concise English description (20-40 words) of the visible traits that distinguish this character: '
            "gender and age impression, hair or headwear, every clothing layer with its color, notable accessories, body type. "
            "For cartoons, mascots or anime also give proportions and rendering style. "
            "Only describe what is visible; do not describe the background; do not write tags like <Picture 1>.\n"
            '- "char_type": "realistic", "cartoon_3d" or "anime".\n'
            '- "is_turnaround": true only if the image is a multi-view character sheet showing the same character several times.\n'
            '- "crop_warning": if the image looks like an uncropped phone screenshot, a short Chinese tip; otherwise "".'
        )
        user_content: Any = [
            {"type": "text", "text": "Describe the character in this reference image."},
            {"type": "image_url", "image_url": {"url": image_uri}},
        ]
    else:
        path = _ensure_upload_path(req.guide_video)
        image_uri = _video_frames_to_data_uri(path)
        sys_prompt = (
            "You help fill in a character-swap form. The image shows frames from the SOURCE video where ONE person will be replaced. "
            + strict +
            "Keys:\n"
            '- "target_desc": an English phrase, without a leading article, singling out the person to replace (clothing, colors, position). '
            'If only one person appears, return "".\n'
            '- "shot_note": one short Chinese sentence (40 chars max) naming who you picked, or "单人镜头，替换对象留空即可".'
        )
        user_content = [
            {"type": "text", "text": "Who in these source-video frames should be replaced?"},
            {"type": "image_url", "image_url": {"url": image_uri}},
        ]

    try:
        resp = _post_chat_completion(
            _llm_chat_url(cfg["llm_api_base"]),
            headers=_llm_headers(cfg.get("llm_api_key", "")),
            payload={
                "model": model_name,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_content},
                ],
                "temperature": 0.2,
                "max_tokens": 1200,
            },
            timeout=60,
        )
    except requests.exceptions.Timeout as exc:
        raise HTTPException(status_code=504, detail="看图识别超时（60秒），请重试。") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"调用大模型接口失败：{exc}") from exc
    if not resp.ok:
        raise _vision_error(resp, model_name)

    raw_text = _extract_llm_content(resp.json())
    try:
        parsed = _parse_llm_json(raw_text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="模型返回内容不是有效 JSON，请重试或更换视觉模型。") from exc

    if has_role:
        char_type = str(parsed.get("char_type") or "").strip().lower()
        return {
            "ok": True,
            "model": model_name,
            "role_desc": str(parsed.get("role_desc") or "").strip(),
            "char_type": char_type if char_type in ("realistic", "cartoon_3d", "anime") else "realistic",
            "is_turnaround": str(parsed.get("is_turnaround")).strip().lower() in ("true", "1", "yes"),
            "crop_warning": str(parsed.get("crop_warning") or "").strip(),
        }
    target_desc = str(parsed.get("target_desc") or "").strip()
    return {
        "ok": True,
        "model": model_name,
        "target_desc": re.sub(r"^(the|a|an)\s+", "", target_desc, flags=re.I) if target_desc else "",
        "shot_note": str(parsed.get("shot_note") or "").strip(),
    }


def _clean_model_output(text: str) -> str:
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I).strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    return t.strip()


def _build_h3_video_prompt_rules(seconds: float, req_beats: int, *, is_multiref: bool = False) -> str:
    """Official MiniMax-H3 (sfumato-ai/tela) prompt rules: duration pacing, [Shot N], verbatim <d> dialogue, N/A music, and strict || beat control."""
    sec_val = max(1.0, float(seconds or 5.0))
    eff_sec = seconds_to_h3_frames(sec_val) / 24.0
    body_field = "detailed_description" if is_multiref else "integrated_multimodal_description"
    if req_beats >= 2:
        beat_dur = sec_val / float(req_beats)
        window_rule = (
            f"Multi-window rule: output EXACTLY {req_beats} sequential window prompts separated by ' || ' "
            f"(~{beat_dur:.1f}s each). Each beat must be a complete self-contained prompt block continuing seamlessly "
            "from where the previous beat ended—NEVER repeat events or scenes from earlier beats."
        )
    else:
        window_rule = (
            f"Single-pass rule: output ONE continuous prompt for the entire {sec_val:g}s video. "
            "Do NOT insert '||' separators and do NOT split the prompt into separate windows."
        )
    return (
        f"Target duration: {sec_val:g}s (actual {eff_sec:.2f}s at 24fps). Pace camera motion, physical actions, and dialogue naturally for this exact duration without repeating scenes. "
        f"Start {body_field} with '[Shot 1]' stating the visual style and opening framing (no timestamp on Shot 1). "
        f"If an intra-clip scene cut happens, write '[Shot 2] At 00:xx.xxx, the camera cuts to ...' with a strictly increasing timestamp within {eff_sec:.2f}s. "
        "Dialogue rule: assign stable speaker IDs like (S1), (S2) and format spoken lines as: (S1) says: <d>[Language] verbatim line</d> "
        "(e.g., <d>[Chinese] 报警！</d> or <d>[English] Wait!</d>). Keep spoken dialogue ONLY in its original language verbatim—"
        "NEVER translate it, NEVER append parenthetical English translations like (\"Call the police!\"), and NEVER repeat the line. "
        "overall_soundscape: 1–3 concise English sentences for ambient sound and physical foley only (do not repeat dialogue). "
        "non_diegetic_music: write 'N/A' UNLESS the user explicitly requests background music / BGM / score. "
        + window_rule
    )


@app.post("/api/ai-write-prompt")
def api_ai_write_prompt(req: AiWritePromptReq) -> dict[str, Any]:
    cfg = load_config()
    if not _llm_configured(cfg):
        raise HTTPException(status_code=400, detail="尚未配置大模型接口，请到右上角『设置』填写支持看图的模型。")
    model_name = (cfg.get("llm_model") or "").strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="请先在『设置』填写模型名称。")
    if req.mode not in ("image", "video_standard", "video_multiref", "video_fl2va"):
        raise HTTPException(status_code=400, detail=f"无效的写词模式：{req.mode}")
    image_uris = [_image_to_data_uri(_ensure_upload_path(p)) for p in req.images[:9] if p.strip()]
    if not image_uris:
        raise HTTPException(status_code=400, detail="没有参考图时请先写几句草稿，再点「AI 扩写」。")

    pics = ", ".join(f"<Picture {i}>" for i in range(1, len(image_uris) + 1))
    unseen = [t.strip() for t in req.other_refs if re.fullmatch(r"<(?:Video|Audio) \d+>", t.strip())]
    notes = (req.user_text or "").strip()
    sec_val = max(1.0, float(req.seconds or 5.0))
    eff_sec = seconds_to_h3_frames(sec_val) / 24.0
    req_beats = _detect_requested_window_beats(notes, sec_val, req.window_beats)
    notes_line = (
        f" The user's notes: \"{notes[:1200]}\". Use them for scene, action, mood and spoken lines."
        if notes
        else " The user wrote no notes: choose a natural scene and action fitting the pictures."
    )
    unseen_line = (
        " Also reference unseen attachments: " + ", ".join(unseen) + "."
        if unseen
        else ""
    )
    only = " Output ONLY the prompt text: no explanations, no markdown fences."
    headers_3 = "integrated_multimodal_description:\noverall_soundscape:\nnon_diegetic_music:\n"

    if req.mode == "video_multiref":
        rules = _build_h3_video_prompt_rules(sec_val, req_beats, is_multiref=True)
        sys_prompt = (
            "You write prompts for MiniMax-H3 Ref2VA video generation (sfumato-ai/tela). "
            f"The attached pictures are {pics}. Write the exact 6-section English H3 format:\n"
            "subject_definitions:\nsummary:\nretention_analysis:\ndetailed_description:\noverall_soundscape:\nnon_diegetic_music:\n"
            f"Keep all <Picture N> tags consistent.{unseen_line} {rules}{notes_line}{only}"
        )
    elif req.mode == "video_fl2va":
        rules = _build_h3_video_prompt_rules(sec_val, req_beats, is_multiref=False)
        if len(image_uris) >= 2:
            align_line = (
                "Start the output with this exact first line followed by one blank line (replace N with the final shot number):\n"
                f"How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; Picture 2 (from Shot N) aligns with the {eff_sec:.2f}-second mark of the target video.\n"
                "Describe a smooth continuous physical path from Picture 1 to Picture 2. "
            )
        elif req.frame_role == "last":
            align_line = (
                "Start the output with this exact first line followed by one blank line (replace N with the final shot number):\n"
                f"How the reference pictures align with the target video — <Picture 1> (from [Shot N]) aligns with the {eff_sec:.2f}-second mark of the target video.\n"
                "Infer a plausible opening state and converge smoothly onto <Picture 1> at the end. "
            )
        else:
            align_line = (
                "Start the output with this exact first line followed by one blank line:\n"
                "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n"
                "Anchor on <Picture 1> and carry the action forward naturally. "
            )
        sys_prompt = (
            "You write prompts for MiniMax-H3 FL2VA/I2VA/L2VA video generation (sfumato-ai/tela). "
            + align_line
            + "Then write the exact 3-section English H3 format:\n" + headers_3
            + f"{rules}{notes_line}{only}"
        )
    elif req.mode == "video_standard":
        rules = _build_h3_video_prompt_rules(sec_val, req_beats, is_multiref=False)
        sys_prompt = (
            "You write prompts for MiniMax-H3 I2VA image-to-video generation (sfumato-ai/tela). <Picture 1> is the starting frame. "
            "Start the output with this exact first line followed by one blank line:\n"
            "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n"
            "Then write the exact 3-section English H3 format:\n" + headers_3
            + f"Anchor [Shot 1] on the subjects, clothing, composition, and scene in <Picture 1> before moving forward. {rules}{notes_line}{only}"
        )
    else:
        sys_prompt = (
            "You write prompts for MiniMax-H3-Image photography (sfumato-ai/tela). "
            f"Attached references: {pics}. Write ONE photographic English prompt (40-100 words) citing <Picture N>, "
            f"with framing, outfit fabric, lighting, lens and natural texture. No tag spam.{notes_line}{only}"
        )

    content: list[dict[str, Any]] = [{"type": "text", "text": (f"Notes: {notes}" if notes else "No notes.") + " Write the prompt."}]
    for i, uri in enumerate(image_uris, 1):
        content.append({"type": "text", "text": f"<Picture {i}>:"})
        content.append({"type": "image_url", "image_url": {"url": uri}})

    try:
        resp = _post_chat_completion(
            _llm_chat_url(cfg["llm_api_base"]),
            headers=_llm_headers(cfg.get("llm_api_key", "")),
            payload={
                "model": model_name,
                "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": content}],
                "temperature": 0.35,
                "max_tokens": 3000,
            },
            timeout=90,
        )
    except requests.exceptions.Timeout as exc:
        raise HTTPException(status_code=504, detail="AI 写词超时（90秒），请重试。") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"调用大模型接口失败：{exc}") from exc
    if not resp.ok:
        raise _vision_error(resp, model_name)

    out = _clean_model_output(_extract_llm_content(resp.json()))
    if not out:
        raise HTTPException(status_code=502, detail="模型返回了空内容，请重试。")
    return {"ok": True, "prompt": out, "model": model_name, "window_beats": req_beats}


@app.post("/api/polish-prompt")
def api_polish_prompt(req: PolishPromptReq) -> dict[str, Any]:
    cfg = load_config()
    text = req.raw_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="请先输入画面或角色要点，再调用 AI 扩写")
    if not _llm_configured(cfg):
        raise HTTPException(status_code=400, detail="尚未在右上角『设置』配置大模型接口；无 AI 接口时可直接手写或使用模板。")

    base_url = _llm_chat_url(cfg["llm_api_base"])
    sec_val = max(1.0, float(req.seconds or 5.0))
    req_beats = _detect_requested_window_beats(text, sec_val, req.window_beats)

    if req.mode == "swap":
        target_raw = req.target_desc.strip()
        if target_raw:
            target_subject = f"the blurred {target_raw}" if req.blur_mode != "none" else f"the {target_raw}"
        else:
            target_subject = "the blurred person" if req.blur_mode != "none" else "the main person"
        turnaround_hint = (
            "<Picture 1> is a multi-view character sheet of ONE character; render only ONE character. "
            if req.is_turnaround
            else ""
        )
        extra_hint = (
            f"Reference additional details from {', '.join(f'<Picture {i}>' for i in range(2, req.extra_ref_count + 2))}. "
            if req.extra_ref_count > 0
            else ""
        )
        type_hint = {
            "cartoon_3d": "The character is a 3D cartoon/chibi mascot: preserve original head-to-body ratio and compact cartoon proportions. ",
            "anime": "The character is a stylized anime character: keep anime facial proportions, hair, outfit and shading. ",
        }.get(req.char_type, "The character is a realistic human: keep concrete face, hair and clothing fabric traits. ")
        bg_clause = (
            "Preserve the scene background, camera motion, and lighting from <Video 1>."
            if req.keep_bg
            else "Preserve the motion rhythm and camera movement from <Video 1>."
        )
        if req.prompt_style == "h3_6section":
            sys_prompt = (
                "You are the official MiniMax-H3 Ref2VA character-swap prompt engineer. "
                "Rewrite into the exact 6-section English H3 Ref2VA format:\n"
                "subject_definitions:\nsummary:\nretention_analysis:\ndetailed_description:\noverall_soundscape:\nnon_diegetic_music:\n"
                f"{type_hint}{turnaround_hint}{extra_hint}Replace {target_subject} with <Subject 1> from <Picture 1>. {bg_clause} Output ONLY the prompt."
            )
        else:
            sys_prompt = (
                "You are the official prompt engineer for sfumato-ai/tela character swap. "
                f"{type_hint}{turnaround_hint}{extra_hint}"
                f"Start with 'Replace {target_subject} in <Video 1> with the character from <Picture 1>', repeating the same actions. {bg_clause} Output ONLY the prompt."
            )
    elif req.mode == "viggle_edit":
        extra_hint = (
            f"Reference additional details from {', '.join(f'<Picture {i}>' for i in range(2, req.extra_ref_count + 2))}. "
            if req.extra_ref_count > 0
            else ""
        )
        sys_prompt = (
            "You are a video editing prompt engineer for Viggle Remake (sfumato-ai/tela). "
            f"{extra_hint}Rewrite the user's video edit instruction into a clear, concise English instruction "
            "describing the exact visual edit while preserving camera motion, lighting consistency, and any <Picture N> / <Video 1> tags. "
            "Output ONLY the prompt text with no markdown fences."
        )
    elif req.mode == "image":
        sys_prompt = (
            "You are the official prompt engineer for sfumato-ai/tela MiniMax-H3-Image photography. "
            "Rewrite into a concrete, photographic English prompt (framing, fabric textures, lighting, optical lens, natural skin pores). "
            "Avoid tag spam like 'masterpiece, 8k'. Keep any <Picture N> tags intact. Output ONLY the prompt."
        )
    elif req.mode == "video_multiref":
        rules = _build_h3_video_prompt_rules(sec_val, req_beats, is_multiref=True)
        sys_prompt = (
            "You are the official MiniMax-H3 Ref2VA prompt writer (sfumato-ai/tela). "
            "Rewrite into the exact 6-section English H3 Ref2VA format:\n"
            "subject_definitions:\nsummary:\nretention_analysis:\ndetailed_description:\noverall_soundscape:\nnon_diegetic_music:\n"
            f"Keep <Picture N>, <Video N>, <Audio N> tags consistent. {rules} Output ONLY the prompt text with no markdown fences."
        )
    else:
        rules = _build_h3_video_prompt_rules(sec_val, req_beats, is_multiref=False)
        sys_prompt = (
            "You are the official MiniMax-H3 T2VA/I2VA/FL2VA prompt writer (sfumato-ai/tela). "
            "Rewrite into the exact 3-section English H3 Base format:\n"
            "integrated_multimodal_description:\noverall_soundscape:\nnon_diegetic_music:\n"
            f"Describe concrete camera moves and continuous physical actions, preserving any <Picture N> tags verbatim. {rules} Output ONLY the prompt text with no markdown fences."
        )

    try:
        resp = _post_chat_completion(
            base_url,
            headers=_llm_headers(cfg.get("llm_api_key", "")),
            payload={
                "model": cfg.get("llm_model") or "deepseek-chat",
                "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": text}],
                "temperature": 0.35,
            },
            timeout=60,
        )
        if not resp.ok:
            raise HTTPException(status_code=502, detail=f"大模型接口返回错误 ({resp.status_code}): {resp.text[:160]}")
        return {"prompt": _clean_model_output(_extract_llm_content(resp.json())), "engine": "llm", "window_beats": req_beats}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"调用大模型 API 失败: {exc}") from exc


# ==============================================================================
# Three Generation Pipelines: Image, Video+Audio, and Character Swap
# ==============================================================================
def _write_utf8_prompt_file(prefix: str, prompt_text: str) -> Path:
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S_%f")
    pfile = OUTPUT_DIR / "cache" / f"{prefix}_{ts}_prompt.txt"
    pfile.write_text(prompt_text.strip(), encoding="utf-8")
    TASKS.log(f"[PROMPT UTF-8] {prompt_text.strip()[:500]}")
    return pfile


_COMPLETE_PROMPT_RE = re.compile(
    r"<Video\s+\d+>|<Audio\s+\d+>|^\s*(subject_definitions:|integrated_multimodal_description:|For the target video|How the reference pictures align|#\s*H3|##\s*【)",
    re.IGNORECASE | re.MULTILINE,
)
_SWAP_WRAP_HEAD = "replace the "
_SWAP_WRAP_MID = " in <video 1> with a single character ("


def _is_complete_prompt(text: str) -> bool:
    return bool(_COMPLETE_PROMPT_RE.search(text or ""))


def _build_swap_prompt(
    *,
    role_desc: str,
    target_desc: str = "",
    char_type: str = "realistic",
    prompt_style: str = "concise",
    is_turnaround: bool = False,
    keep_bg: bool = True,
    blur_mode: str = "none",
    keep_audio: bool = True,
    extra_count: int = 0,
) -> str:
    desc = role_desc.strip()
    has_desc = bool(desc)
    if not has_desc:
        desc = "the character"
    target_raw = target_desc.strip()
    blurred = blur_mode != "none"
    if target_raw:
        target_short = f"the blurred {target_raw}" if blurred else f"the {target_raw}"
    else:
        target_short = "the blurred person" if blurred else "the main person"
    lead = {"cartoon_3d": "the 3D cartoon character", "anime": "the anime character"}.get(char_type, "the character")
    turnaround_note = (
        " (which is a multi-view character turnaround sheet of a single character; render only ONE character)"
        if is_turnaround
        else ""
    )
    extra_tags = ", ".join(f"<Picture {i}>" for i in range(2, extra_count + 2))
    extra_clause = f", incorporating details from {extra_tags}," if extra_tags else ","

    if char_type == "cartoon_3d":
        retained = (
            "the 3D cartoon design, head-to-body proportions, limb length, surface texture and expression style "
            "from <Picture 1> are retained, without stretching into human proportions"
        )
        motion_tail = " onto its original compact cartoon body"
    elif char_type == "anime":
        retained = "the anime character design, facial style, hair, outfit and stylized proportions from <Picture 1> are retained"
        motion_tail = ""
    else:
        retained = "the face, hairstyle and outfit from <Picture 1> are retained"
        motion_tail = ""
    others = "other people, scene background, camera movement and lighting" if keep_bg else "other people and camera movement"

    if prompt_style == "h3_6section":
        lines = ["subject_definitions:", f"<Subject 1> is {lead} {desc} from <Picture 1>{turnaround_note}."]
        lines += [
            f"<Picture {i}> provides supplementary outfit/prop/scene details for <Subject 1>."
            for i in range(2, extra_count + 2)
        ]
        lines += [
            f"<Subject 2> is {target_short} in <Video 1>, the one being replaced.",
            f"<Subject 3> is everything else in <Video 1>: the {others}.",
            "<Video 1> is the source video for the target video edit.",
        ]
        if keep_audio:
            lines.append("<Audio 1> is the synchronized audio track of <Video 1> and is reused in the target video.")
        compact_note = ", keeping its whole compact cartoon body in proportion" if char_type == "cartoon_3d" else ""
        lines += [
            "",
            "summary:",
            f"[video editing + reference generation{' + audio reuse' if keep_audio else ''}] The target video is an edited "
            "version of <Video 1>. <Subject 2> is fully replaced by <Subject 1>, who stands in the same position and "
            "performs the same actions. Everything else in <Subject 3> stays as it is in <Video 1>.",
            "",
            "retention_analysis:",
            f"<Subject 1> (appears in [Shot 1]): fully_preserved - {retained}.",
            "<Subject 2> (position, actions and blocking): attribute_transfer - the exact position, posture, movements "
            f"and timing of <Subject 2> are transferred onto <Subject 1>{motion_tail}.",
            f"<Subject 3> (appears in [Shot 1]): fully_preserved - the {others} stay exactly as in <Video 1>.",
        ]
        if keep_audio:
            lines.append("<Audio 1>: fully_copy - <Audio 1> is reused 1:1 as the target video's complete final audio track.")
        lines += [
            "",
            "detailed_description:",
            f"[Shot 1] In the same framing as <Video 1>, <Subject 1> ({desc}) stands exactly where {target_short} stood "
            f"and repeats the same actions with the same timing{compact_note}{extra_clause} {target_short} is fully "
            f"replaced by <Subject 1>. The {others} stay exactly as in <Video 1>.",
            "",
            "overall_soundscape:",
            "The audio of <Audio 1> continues unchanged throughout the video." if keep_audio else "Natural ambient sound matching the scene.",
            "",
            "non_diegetic_music:",
            "N/A",
        ]
        return "\n".join(lines)

    if not has_desc:
        return (
            f"Replace {target_short} in <Video 1> with the character shown in <Picture 1>{turnaround_note}{extra_clause} "
            f"keeping the exact face, hairstyle, skin tone, and clothing from <Picture 1> consistent in every frame "
            f"(never reverting to the original subject or a generic figure), repeating the same actions and timing, "
            f"keeping the {others} from <Video 1>."
        )

    return (
        f"Replace {target_short} in <Video 1> with a single character ({desc}) from <Picture 1>{turnaround_note}, "
        f"with {retained} consistently in every frame{extra_clause} repeating the same actions and timing, keeping the {others} from <Video 1>."
    )


def _unwrap_nested_swap_prompt(prompt: str) -> str:
    text = (prompt or "").strip()
    low = text.lower()
    if not low.startswith(_SWAP_WRAP_HEAD):
        return text
    mid = low.find(_SWAP_WRAP_MID)
    if mid == -1:
        return text
    open_idx = mid + len(_SWAP_WRAP_MID) - 1
    depth = 0
    close_idx = -1
    for i in range(open_idx, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                close_idx = i
                break
    if close_idx == -1 or not text[close_idx + 1 :].lstrip().lower().startswith("from <picture 1>"):
        return text
    inner = text[open_idx + 1 : close_idx].strip()
    return inner if _is_complete_prompt(inner) else text


def _is_video_path(p: str) -> bool:
    return Path(p).suffix.lower() in (".mp4", ".mov", ".mkv", ".webm", ".avi")


def _is_audio_path(p: str) -> bool:
    return Path(p).suffix.lower() in (".wav", ".mp3", ".m4a", ".flac", ".ogg")


GUIDE_MP_CARTOON = "0.46"


def _resolve_guide_mp(
    guide_mp: str,
    char_type: str,
    *,
    is_remake: bool = False,
    has_pins: bool = False,
    output_mp: float = 0.98,
) -> str:
    val = (guide_mp or "auto").strip().lower()
    if val in ("1:1", "full", "native"):
        return "" if is_remake else f"{max(0.23, min(2.0, output_mp)):g}"
    if val in ("", "auto"):
        if is_remake:
            return "" if (has_pins or output_mp <= 0.45) else "0.28"
        val = GUIDE_MP_CARTOON if char_type == "cartoon_3d" else "0.23"
    val = val[:-2] if val.endswith("mp") else val
    try:
        num = float(val)
    except ValueError as exc:
        raise ValueError(f"参考视频精细度必须是数字（如 0.46）：{guide_mp!r}") from exc
    if not (0.05 <= num <= 4.0):
        raise ValueError(f"参考视频精细度超出合理范围 (0.05~4)：{guide_mp!r}")
    if is_remake:
        return f"{num:g}"
    return "" if abs(num - 0.23) < 1e-6 else f"{num:g}"


def _raise_if_plan_blocked(plan: dict[str, Any]) -> None:
    errs = [c["message"] for c in plan.get("conflicts", []) if c.get("severity") == "error"]
    if errs:
        raise RuntimeError("参数冲突拦截（防呆保护）：" + "；".join(errs))
    for c in plan.get("conflicts", []):
        if c.get("severity") == "warn":
            TASKS.log(f"⚠ [{c['layer']}] {c['message']}")
    vp = plan.get("vram_plan") or {}
    if vp.get("summary"):
        TASKS.log(f"▶ 显存调度：{vp['summary']}")


def _worker_gen_image(req: ImageGenReq, cfg: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    size = IMAGE_SIZE_MAP.get((req.aspect, req.megapixels), "1536x2720")
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    auto_name = f"img_{ts}_{size}.png"
    img_root = OUTPUT_DIR / "images"
    out_path = resolve_out_path(img_root, req.out_name, auto_name, ".png")
    out_rel = out_path.resolve().relative_to(img_root.resolve()).as_posix()
    out_url = outputs_url(out_path, OUTPUT_DIR) or f"/outputs/images/{out_rel}"

    refs = [r.strip() for r in req.ref_images if r.strip()]
    if not refs and req.ref_image.strip():
        refs = [req.ref_image.strip()]
    refs = refs[:9]

    prompt = req.prompt.strip()
    if not prompt and (req.image_submode or "").strip().lower() == "inpaint" and req.facefix:
        prompt = "Restore crisp natural facial details matching surrounding skin tone and lighting"
    if refs and not req.keep_raw_prompt and "<Picture" not in prompt and not _is_complete_prompt(prompt):
        if len(refs) == 1:
            prompt = f"Portrait of the character from <Picture 1>, {prompt}"
        else:
            pic_tags = " and ".join(f"<Picture {i}>" for i in range(1, len(refs) + 1))
            prompt = f"Compose scene combining {pic_tags}: {prompt}"

    pfile = _write_utf8_prompt_file("img", prompt)
    neg_arg = ""
    if float(req.cfg or 1.0) > 1.0 and req.prompt_neg.strip():
        neg_file = _write_utf8_prompt_file("img_neg", req.prompt_neg)
        neg_arg = f"@{neg_file}"

    plan = compile_image_plan(
        req,
        cfg,
        doc,
        out_path_str=str(out_path),
        prompt_arg=f"@{pfile}",
        neg_prompt_arg=neg_arg,
        is_preview=False,
    )
    _raise_if_plan_blocked(plan)

    eff = plan["effective"]
    final_ckpt = eff["checkpoint"]
    final_lora = eff["lora"]
    is_h3_img = "image" in final_ckpt.lower()
    if is_h3_img:
        TASKS.log(f"执行超清生图 ({size}, 命中原生 H3-Image 底座: {final_ckpt}, 参考图={len(refs)}) ...")
    elif (req.image_submode or "standard").strip().lower() == "inpaint":
        TASKS.log(f"执行静帧局部重绘 / FaceFix ({size}, 底座: {final_ckpt}, denoise={req.denoise:g}) ...")
    else:
        TASKS.log(f"执行超清生图 ({size}, 底座: {final_ckpt}, 参考图={len(refs)}) ...")
    rc = TASKS.run_cmd(plan["cmd"], env=_tela_runtime_env(cfg), capture_tela_hud=True)
    if rc != 0 or not out_path.is_file():
        raise RuntimeError(f"生图失败：{TASKS.last_tela_error() or '请点击上方日志查看详情'}")

    _write_output_meta(out_path, {
        "kind": "image",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "checkpoint": final_ckpt,
        "lora": final_lora,
        "used_h3_image_dit": is_h3_img,
        "size": size,
        "aspect": req.aspect,
        "megapixels": req.megapixels,
        "seed": req.seed,
        "prompt": req.prompt.strip(),
        "params": req.model_dump(),
    })
    return {
        "kind": "image",
        "path": str(out_path),
        "url": out_url,
        "name": out_path.name,
        "rel": out_rel,
        "output_rel": out_rel,
        "size": size,
        "used_h3_image_dit": is_h3_img,
    }


def _worker_gen_video(req: VideoGenReq, cfg: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    target_size = resolve_video_size(req.aspect, req.mp, req.size)
    frames = seconds_to_h3_frames(req.seconds)
    sec_tag = f"{req.seconds:g}"
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    auto_name = f"vid_{ts}_{sec_tag}s_{target_size}.mp4"
    vid_root = OUTPUT_DIR / "videos"
    out_path = resolve_out_path(vid_root, req.out_name, auto_name, ".mp4")
    out_rel = out_path.resolve().relative_to(vid_root.resolve()).as_posix()
    out_url = outputs_url(out_path, OUTPUT_DIR) or f"/outputs/videos/{out_rel}"

    submode = (req.video_submode or "standard").strip().lower()
    items = [x.strip() for x in req.ref_items if x.strip()]
    canvas_p = (req.canvas_path or "").strip()

    # Audio resolution with multi-video, inpaint canvas, and short-video forced-audio protection
    eff_req = req
    audio_resolved = ""
    if req.audio_mode == "custom_file":
        if req.audio_file.strip() and Path(req.audio_file.strip()).is_file():
            if Path(req.audio_file.strip()).suffix.lower() == ".aac":
                raise RuntimeError("外挂音轨不支持 .aac，请换用 .wav / .mp3 / .m4a / .flac / .ogg。")
        else:
            eff_req = req.model_copy(update={"audio_mode": "generate"})
    elif submode == "inpaint" and req.audio_mode in ("auto", "forced"):
        if canvas_p and Path(canvas_p).is_file() and probe_media_file(Path(canvas_p)).get("has_audio"):
            audio_resolved = canvas_p
        else:
            eff_req = req.model_copy(update={"audio_mode": "generate"})
            TASKS.log("提示：重绘底板无音轨，已自动切换为 AI 同步音频 (generate)。")
    elif req.audio_mode == "forced":
        cand_vids = [p for p in items if _is_video_path(p)]
        cand_auds = [p for p in items if _is_audio_path(p)]
        if len(cand_vids) > 1 and not cand_auds:
            TASKS.log("提示：多视频参考下未指定独立音轨，已自动切换为 AI 同步音频 (generate)。")
            eff_req = req.model_copy(update={"audio_mode": "generate"})
        elif cand_vids:
            vmeta = probe_media_file(Path(cand_vids[0]))
            if not vmeta.get("has_audio"):
                TASKS.log("提示：参考视频无音轨，已自动切换为 AI 同步立体声 (generate)。")
                eff_req = req.model_copy(update={"audio_mode": "generate"})
            elif vmeta.get("duration", 0.0) > 0 and vmeta["duration"] + 1.5 < req.seconds:
                TASKS.log(f"提示：参考视频时长 ({vmeta['duration']:.1f}s) 短于目标时长 ({req.seconds}s)，已自动切换为 AI 音频生成 (generate) 避免截断。")
                eff_req = req.model_copy(update={"audio_mode": "generate"})
        else:
            TASKS.log("提示：未检测到参考视频音轨，已自动切换为 AI 同步立体声 (generate)。")
            eff_req = req.model_copy(update={"audio_mode": "generate"})

    prompt = req.prompt.strip()
    if submode == "multiref":
        img_refs = [x for x in items if not _is_video_path(x) and not _is_audio_path(x)][:9]
        vid_refs = [x for x in items if _is_video_path(x)][:16]
        aud_refs = [x for x in items if _is_audio_path(x)][:1]
        if not req.keep_raw_prompt and "<Picture" not in prompt and "<Video" not in prompt and "<Audio" not in prompt and not _is_complete_prompt(prompt):
            tags = [f"<Picture {i}>" for i in range(1, len(img_refs) + 1)]
            tags += [f"<Video {i}>" for i in range(1, len(vid_refs) + 1)]
            if aud_refs:
                tags.append("<Audio 1>")
            prompt = f"Using multimodal references ({', '.join(tags)}): {prompt}"
    elif submode == "standard" and req.ref_image.strip():
        if not req.keep_raw_prompt and "<Picture 1>" not in prompt and not _is_complete_prompt(prompt):
            prompt = f"Animate <Picture 1>: {prompt}"

    shots_arg = "@storyboard.json"
    prompt_arg = "@prompt.txt"
    if submode == "shots":
        norm_shots, shot_errs = _normalize_shots_payload(req.shots)
        if shot_errs or not norm_shots:
            raise RuntimeError("故事板参数无效：" + ("；".join(shot_errs) if shot_errs else "至少需要 1 个分镜"))
        shots_file = OUTPUT_DIR / "cache" / f"vid_{ts}_shots.json"
        shots_file.write_text(json.dumps({"shots": norm_shots}, ensure_ascii=False, indent=2), encoding="utf-8")
        shots_arg = f"@{shots_file}"
        TASKS.log(f"[SHOTS JSON] 已生成 {len(norm_shots)} 镜连续故事板：{shots_file.name}")
    else:
        pfile = _write_utf8_prompt_file("vid", prompt)
        prompt_arg = f"@{pfile}"

    neg_arg = ""
    if float(req.cfg or 1.0) > 1.0 and req.prompt_neg.strip():
        neg_file = _write_utf8_prompt_file("vid_neg", req.prompt_neg)
        neg_arg = f"@{neg_file}"

    plan = compile_video_plan(
        eff_req,
        cfg,
        doc,
        out_path_str=str(out_path),
        prompt_arg=prompt_arg,
        neg_prompt_arg=neg_arg,
        shots_arg=shots_arg,
        audio_resolved=audio_resolved,
        is_preview=False,
    )
    _raise_if_plan_blocked(plan)

    eff = plan["effective"]
    effective_ckpt = eff["checkpoint"]
    effective_lora = eff["lora"]
    if eff["use_window"]:
        TASKS.log(f"▶ 启用长视频 Context Window 分窗渲染 (窗口={eff['window_frames']}帧, 重叠={eff['window_overlap']}帧)")

    TASKS.log(f"执行视频渲染 (子模式={submode}, 底座={effective_ckpt}, 尺寸={target_size}, 目标={req.seconds:g}秒 → 对齐 {frames}帧/{frames/24.0:.2f}秒) ...")
    rc = TASKS.run_cmd(plan["cmd"], env=_tela_runtime_env(cfg), capture_tela_hud=True)
    if rc != 0 or not out_path.is_file():
        raise RuntimeError(f"视频生成失败：{TASKS.last_tela_error() or '请点击上方日志查看详情'}")

    _write_output_meta(out_path, {
        "kind": "video",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "checkpoint": effective_ckpt,
        "lora": effective_lora,
        "size": target_size,
        "seconds": req.seconds,
        "frames": frames,
        "seed": req.seed,
        "prompt": req.prompt.strip(),
        "params": req.model_dump(),
    })
    return {
        "kind": "video",
        "path": str(out_path),
        "url": out_url,
        "name": out_path.name,
        "rel": out_rel,
        "output_rel": out_rel,
        "size": target_size,
        "seconds": req.seconds,
    }


def _worker_gen_swap(req: SwapGenReq, cfg: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未检测到 FFmpeg，请先在顶部『模型管家』一键配置 FFmpeg。")

    role_raw = (req.role_image or "").strip()
    role_p = Path(role_raw) if role_raw else None
    guide_p = Path(req.guide_video.strip())
    has_visual_refmod = any(rm.get("has_visual") for rm in _parse_refmod_entries(req.refmods))
    if role_raw:
        if not role_p or not role_p.is_file():
            raise RuntimeError(f"找不到角色参考图：{role_raw}")
    elif not has_visual_refmod:
        raise RuntimeError("请上传角色参考图（或在 v0.5.1+ 中挂载视觉 RefMod 模块）。")
    if not guide_p.is_file():
        raise RuntimeError(f"找不到原动作视频：{guide_p}")

    meta = probe_media_file(guide_p)
    if req.aspect and req.aspect != "auto":
        target_size = resolve_video_size(req.aspect, req.mp, meta["suggested_size"])
    elif req.size and req.size != "auto" and "x" in req.size:
        ws, hs = req.size.split("x", 1)
        target_size = f"{align32(int(ws))}x{align32(int(hs))}"
    else:
        target_size = resolve_video_size(meta["suggested_aspect"], req.mp or "0.98", meta["suggested_size"])
    tw, th = [int(x) for x in target_size.split("x")]

    # Pre-flight validation BEFORE spending time on FFmpeg preprocessing!
    est_dur = 5.0 if req.duration_mode == "preview_5s" else float(meta.get("duration") or 15.0)
    pre_plan = compile_swap_plan(req, cfg, doc, target_size=target_size, clip_dur=est_dur, is_preview=True)
    if pre_plan["has_errors"]:
        _raise_if_plan_blocked(pre_plan)

    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    stem = f"swap_{ts}_{'5s' if req.duration_mode == 'preview_5s' else 'full'}"
    swap_root = OUTPUT_DIR / "swaps"
    out_path = resolve_out_path(swap_root, req.out_name, f"{stem}.mp4", ".mp4")
    out_rel = out_path.resolve().relative_to(swap_root.resolve()).as_posix()
    out_url = outputs_url(out_path, OUTPUT_DIR) or f"/outputs/swaps/{out_rel}"
    orig_ref_path = out_path.with_name(f"{out_path.stem}_orig_ref.mp4")
    orig_url = outputs_url(orig_ref_path, OUTPUT_DIR)
    guide_input_path = OUTPUT_DIR / "cache" / f"{stem}_guide_in.mp4"

    time_args: list[str] = []
    if req.duration_mode == "preview_5s":
        start_s = max(0.0, float(req.start_sec))
        if meta["duration"] > 0 and start_s >= meta["duration"]:
            start_s = 0.0
        time_args = ["-ss", f"{start_s:.2f}", "-t", "5.1"]

    crop_fit = f"scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th},setsar=1"

    TASKS.log("第 1/2 步：正在使用 FFmpeg 无变形居中裁切并对齐 24fps 帧率...")
    rc_orig = TASKS.run_cmd([
        ffmpeg, "-y", *time_args, "-i", str(guide_p),
        "-r", "24", "-vf", crop_fit,
        "-c:v", "libx264", "-crf", "18", "-c:a", "aac", "-b:a", "192k",
        str(orig_ref_path),
    ])
    if rc_orig != 0 or not orig_ref_path.is_file():
        raise RuntimeError("FFmpeg 预处理原视频失败。")

    if req.blur_mode == "none":
        shutil.copy2(str(orig_ref_path), str(guide_input_path))
    else:
        if req.blur_mode == "full_body":
            vf = f"{crop_fit},split[main][tmp];[tmp]crop=iw*0.68:ih*0.76:iw*0.16:ih*0.10,avgblur=22[blur];[main][blur]overlay=W*0.16:H*0.10"
        else:
            vf = f"{crop_fit},split[main][tmp];[tmp]crop=iw*0.56:ih*0.42:iw*0.22:ih*0.08,avgblur=26[blur];[main][blur]overlay=W*0.22:H*0.08"
        rc_ff = TASKS.run_cmd([
            ffmpeg, "-y", *time_args, "-i", str(guide_p),
            "-r", "24", "-vf", vf,
            "-c:v", "libx264", "-crf", "18", "-c:a", "aac", "-b:a", "192k",
            str(guide_input_path),
        ])
        if rc_ff != 0 or not guide_input_path.is_file():
            raise RuntimeError("FFmpeg 模糊预处理原视频失败。")

    in_meta = probe_media_file(guide_input_path)
    if req.audio_mode in ("auto", "forced"):
        if in_meta["has_audio"]:
            final_audio = "forced"
        else:
            final_audio = "generate"
            TASKS.log("提示：原动作视频不含音轨，已自动切换为 AI 同步配音 (generate)。")
    else:
        final_audio = req.audio_mode

    extra_imgs = [Path(p.strip()) for p in req.extra_ref_images if p.strip() and Path(p.strip()).is_file()][:6]

    custom_prompt = _unwrap_nested_swap_prompt(req.custom_prompt)
    is_viggle_edit = (req.swap_engine or "ref2va").strip().lower() == "viggle_edit"
    if custom_prompt.strip():
        final_prompt = custom_prompt.strip()
    elif is_viggle_edit:
        final_prompt = (req.role_desc or req.target_desc or "Edit the video according to the reference keyframes.").strip()
    elif _is_complete_prompt(req.role_desc):
        final_prompt = req.role_desc.strip()
    else:
        final_prompt = _build_swap_prompt(
            role_desc=req.role_desc,
            target_desc=req.target_desc,
            char_type=req.char_type,
            prompt_style=req.prompt_style,
            is_turnaround=req.is_turnaround,
            keep_bg=req.keep_bg,
            blur_mode=req.blur_mode,
            keep_audio=final_audio == "forced",
            extra_count=len(extra_imgs),
        )

    clip_dur = float(in_meta.get("duration") or (5.0 if req.duration_mode == "preview_5s" else 15.0))
    pfile = _write_utf8_prompt_file("swap", final_prompt)
    neg_arg = ""
    if float(req.cfg or 1.0) > 1.0 and req.prompt_neg.strip():
        neg_file = _write_utf8_prompt_file("swap_neg", req.prompt_neg)
        neg_arg = f"@{neg_file}"

    plan = compile_swap_plan(
        req,
        cfg,
        doc,
        target_size=target_size,
        clip_dur=clip_dur,
        final_audio=final_audio,
        guide_input_path_str=str(guide_input_path),
        out_path_str=str(out_path),
        prompt_arg=f"@{pfile}",
        neg_prompt_arg=neg_arg,
        is_preview=False,
    )
    _raise_if_plan_blocked(plan)

    eff = plan["effective"]
    final_ckpt = eff["checkpoint"]
    final_lora = eff["lora"]
    if eff["guide_mp"]:
        TASKS.log(f"参考视频精细度：guide_megapixels={eff['guide_mp']} (默认 0.23)")
    if eff["use_window"]:
        TASKS.log(f"▶ 启用长视频分窗换人 (时长={clip_dur:.1f}s, 窗口={eff['window_frames']}帧, 重叠={eff['window_overlap']}帧)")

    eng_tag = "Viggle 视频编辑" if is_viggle_edit else ("Viggle 换人" if (req.swap_engine or "").strip().lower() == "viggle_swap" else "Tela 角色替换")
    TASKS.log(f"第 2/2 步：启动 {eng_tag} ({target_size}, 片段={clip_dur:.1f}s) ...")
    rc = TASKS.run_cmd(plan["cmd"], env=_tela_runtime_env(cfg), capture_tela_hud=True)
    if rc != 0 or not out_path.is_file():
        raise RuntimeError(f"换人渲染失败：{TASKS.last_tela_error() or '请点击上方日志查看详情'}")

    _write_output_meta(out_path, {
        "kind": "swap",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "checkpoint": final_ckpt,
        "lora": final_lora,
        "size": target_size,
        "duration": round(clip_dur, 1),
        "seed": req.seed,
        "prompt": final_prompt,
        "params": req.model_dump(),
    })
    return {
        "kind": "swap",
        "path": str(out_path),
        "url": out_url,
        "orig_url": orig_url if orig_ref_path.is_file() else "",
        "name": out_path.name,
        "rel": out_rel,
        "output_rel": out_rel,
        "size": target_size,
    }


# ==============================================================================
# Batch Queue, Persisted History, Last-Frame Extraction & Hardened LAN MCP
# ==============================================================================
def _render_task_base_title(kind: str, req: Any) -> str:
    if kind == "image":
        if (getattr(req, "image_submode", "standard") or "standard").strip().lower() == "inpaint":
            return "局部重绘 / FaceFix 图像"
        return "生成超清图像"
    if kind == "video":
        vsub = (getattr(req, "video_submode", "standard") or "standard").strip().lower()
        if vsub == "shots":
            return f"多镜头故事板连拍 ({len(getattr(req, 'shots', None) or [])}镜)"
        if vsub == "inpaint":
            return f"视频局部重绘 ({req.seconds:g}秒)"
        frames = seconds_to_h3_frames(req.seconds)
        return f"生成 {req.seconds:g} 秒 ({frames}帧) 有声视频"
    eng = (getattr(req, "swap_engine", "ref2va") or "ref2va").strip().lower()
    prefix = "Viggle 视频编辑" if eng == "viggle_edit" else ("Viggle 换人" if eng == "viggle_swap" else "视频换人")
    return f"{prefix} (5秒试片)" if getattr(req, "duration_mode", "preview_5s") == "preview_5s" else f"{prefix} (全长输出)"


def _enqueue_render_batch(
    kind: str,
    req: ImageGenReq | VideoGenReq | SwapGenReq,
    cfg: dict[str, Any],
    doc: dict[str, Any],
    source: str = "webui",
) -> dict[str, Any]:
    worker_map = {
        "image": _worker_gen_image,
        "video": _worker_gen_video,
        "swap": _worker_gen_swap,
    }
    worker_fn = worker_map[kind]
    seeds = expand_batch_seeds(int(req.seed), int(req.batch_count or 1), str(req.batch_seed_mode or "random"))
    total = len(seeds)
    batch_group = uuid.uuid4().hex[:8] if total > 1 else ""
    base_title = _render_task_base_title(kind, req)
    prompt_preview = (
        getattr(req, "prompt", "")
        or getattr(req, "custom_prompt", "")
        or getattr(req, "role_desc", "")
        or ""
    ).strip()

    queued_tasks: list[dict[str, Any]] = []
    for idx, seed_val in enumerate(seeds, 1):
        item_req = req.model_copy(
            update={
                "seed": seed_val,
                "batch_count": 1,
                "batch_seed_mode": req.batch_seed_mode,
            }
        )
        title = base_title
        if total > 1:
            seed_tag = f"seed={seed_val}" if seed_val >= 0 else "随机种子"
            title = f"{base_title} [{idx}/{total} · {seed_tag}]"
        try:
            entry = QUEUE_CTRL.enqueue_render(
                kind=kind,
                title=title,
                target_fn=worker_fn,
                target_args=(item_req, cfg, doc),
                params=item_req.model_dump(mode="json"),
                prompt=prompt_preview,
                out_name=str(item_req.out_name or ""),
                seed=seed_val,
                seed_mode=str(req.batch_seed_mode or "random"),
                batch_group=batch_group,
                batch_index=idx,
                batch_total=total,
                source=source,
            )
        except RuntimeError as exc:
            if source == "webui":
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise
        queued_tasks.append(entry)

    return {
        "ok": True,
        "queued": len(queued_tasks),
        "tasks": queued_tasks,
        "queue": QUEUE_CTRL.snapshot(),
    }


@app.post("/api/generate/image")
def api_gen_image(req: ImageGenReq) -> dict[str, Any]:
    cfg = load_config()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="请先配置模型目录")
    record_session_prompt("image", req.prompt)
    doc = run_tela_doctor(cfg["models_dir"])
    return _enqueue_render_batch("image", req, cfg, doc, source="webui")


@app.post("/api/generate/video")
def api_gen_video(req: VideoGenReq) -> dict[str, Any]:
    cfg = load_config()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="请先配置模型目录")
    record_session_prompt("video", req.prompt)
    doc = run_tela_doctor(cfg["models_dir"])
    return _enqueue_render_batch("video", req, cfg, doc, source="webui")


@app.post("/api/generate/swap")
def api_gen_swap(req: SwapGenReq) -> dict[str, Any]:
    cfg = load_config()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="请先配置模型目录")
    if (req.custom_prompt or "").strip():
        record_session_prompt("swap", req.custom_prompt)
    doc = run_tela_doctor(cfg["models_dir"])
    return _enqueue_render_batch("swap", req, cfg, doc, source="webui")


@app.post("/api/extract-last-frame")
def api_extract_last_frame(req: ExtractLastFrameReq) -> dict[str, Any]:
    ffmpeg_bin = find_tool("ffmpeg")
    if not ffmpeg_bin:
        raise HTTPException(status_code=400, detail="未检测到 FFmpeg，请先在顶部『模型管家』一键配置 FFmpeg。")
    rel_target = (req.rel or req.name or "").strip()
    try:
        return extract_video_last_frame(
            OUTPUT_DIR,
            UPLOAD_DIR,
            req.kind,
            rel_target,
            ffmpeg_bin=ffmpeg_bin,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/queue")
def api_get_queue() -> dict[str, Any]:
    return QUEUE_CTRL.snapshot()


@app.post("/api/queue/pause")
def api_queue_pause(req: QueuePauseReq) -> dict[str, Any]:
    paused = QUEUE_CTRL.set_paused(bool(req.paused))
    return {"ok": True, "paused": paused, "queue": QUEUE_CTRL.snapshot()}


@app.post("/api/queue/{task_id}/reorder")
def api_queue_reorder(task_id: str, req: QueueReorderReq) -> dict[str, Any]:
    moved = QUEUE_CTRL.reorder_pending(task_id, req.direction)
    return {"ok": moved, "queue": QUEUE_CTRL.snapshot()}


@app.delete("/api/queue/{task_id}")
def api_queue_remove(task_id: str) -> dict[str, Any]:
    snap = QUEUE_CTRL.snapshot()
    active = snap.get("active")
    if active and active.get("id") == task_id:
        TASKS.cancel()
        return {"ok": True, "action": "canceling_active", "queue": QUEUE_CTRL.snapshot()}
    removed = QUEUE_CTRL.remove_pending(task_id)
    if removed is None:
        raise HTTPException(status_code=404, detail="队列中找不到指定任务")
    return {"ok": True, "action": "removed_pending", "task": removed, "queue": QUEUE_CTRL.snapshot()}


@app.post("/api/queue/clear")
def api_queue_clear() -> dict[str, Any]:
    cleared = QUEUE_CTRL.clear_pending()
    return {"ok": True, "cleared": cleared, "queue": QUEUE_CTRL.snapshot()}


@app.get("/api/history")
def api_get_history(kind: str = "", status: str = "", search: str = "", limit: int = 200) -> dict[str, Any]:
    items = TASK_HISTORY.list_items(kind=kind, status=status, search=search, limit=min(max(1, limit), 500))
    return {"items": items, "total": TASK_HISTORY.count()}


@app.get("/api/history/{task_id}")
def api_get_history_detail(task_id: str) -> dict[str, Any]:
    item = QUEUE_CTRL.get_task(task_id, sanitize_paths=False)
    if item is None:
        raise HTTPException(status_code=404, detail="找不到指定任务记录")
    return {"ok": True, "task": item}


@app.post("/api/history/{task_id}/rerun")
def api_history_rerun(task_id: str) -> dict[str, Any]:
    item = QUEUE_CTRL.get_task(task_id, sanitize_paths=False)
    if item is None:
        raise HTTPException(status_code=404, detail="找不到指定任务记录")
    kind = str(item.get("kind") or "").strip().lower()
    raw_params = item.get("params")
    if kind not in ("image", "video", "swap") or not isinstance(raw_params, dict):
        raise HTTPException(status_code=400, detail="该历史记录缺少可重跑参数")
    cfg = load_config()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="请先配置模型目录")
    doc = run_tela_doctor(cfg["models_dir"])
    if kind == "image":
        req_obj: ImageGenReq | VideoGenReq | SwapGenReq = ImageGenReq(
            **{k: v for k, v in raw_params.items() if k in ImageGenReq.model_fields}
        )
    elif kind == "video":
        req_obj = VideoGenReq(**{k: v for k, v in raw_params.items() if k in VideoGenReq.model_fields})
    else:
        req_obj = SwapGenReq(**{k: v for k, v in raw_params.items() if k in SwapGenReq.model_fields})
    return _enqueue_render_batch(kind, req_obj, cfg, doc, source="webui")


@app.delete("/api/history/{task_id}")
def api_history_delete_one(task_id: str) -> dict[str, Any]:
    deleted = TASK_HISTORY.delete_one(task_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="找不到指定任务记录")
    return {"ok": True, "total": TASK_HISTORY.count()}


@app.post("/api/history/delete-many")
def api_history_delete_many(req: TaskIdsReq) -> dict[str, Any]:
    removed = TASK_HISTORY.delete_many(req.ids)
    return {"ok": True, "deleted": removed, "total": TASK_HISTORY.count()}


@app.post("/api/history/clear")
def api_history_clear(req: TaskClearReq) -> dict[str, Any]:
    if not req.confirm:
        raise HTTPException(status_code=400, detail="清空历史任务需要二次确认")
    removed = TASK_HISTORY.clear()
    return {"ok": True, "cleared": removed, "total": 0}


def _build_mcp_bridge() -> McpBridge:
    def _resolve_id(mid: str) -> str:
        return str(resolve_opaque_media_id(mid, UPLOAD_DIR, OUTPUT_DIR))

    def _get_caps() -> dict[str, Any]:
        cfg = load_config()
        models_dir = cfg.get("models_dir", "")
        doc = get_cached_doctor(models_dir, max_age=10.0)
        scan = scan_models_directory(
            Path(models_dir) if models_dir else None,
            gpu_cc=doc.get("gpu_cc", 0),
            extra_roots=_fallback_model_roots(cfg, doc),
        )
        q = QUEUE_CTRL.snapshot(sanitize_paths=True)
        return {
            "studio_version": STUDIO_VERSION,
            "gpu_name": doc.get("gpu_name", ""),
            "gpu_cc": doc.get("gpu_cc", 0),
            "vram_total_gb": doc.get("vram_total_gb", 0.0),
            "vram_free_gb": doc.get("vram_free_gb", 0.0),
            "tela_version": doc.get("tela_version", ""),
            "tela_caps": doc.get("tela_caps") or {},
            "ready_for_image": bool(scan.get("ready_for_image")),
            "ready_for_video": bool(scan.get("ready_for_video")),
            "ready_for_swap": bool(scan.get("ready_for_swap")),
            "has_h3_image_dit": bool(scan.get("has_h3_image_dit")),
            "has_viggle_remake_swap": bool(scan.get("has_viggle_remake_swap")),
            "has_viggle_remake_edit": bool(scan.get("has_viggle_remake_edit")),
            "checkpoints": [d.get("filename", "") for d in (scan.get("available_dit") or []) if d.get("filename")],
            "text_encoders": [t.get("filename", "") for t in (scan.get("available_text_encoders") or []) if t.get("filename")],
            "loras": [l.get("filename", "") for l in (scan.get("available_loras") or []) if l.get("filename")],
            "refmods": [r.get("name", "") for r in (scan.get("available_refmods") or []) if r.get("name")],
            "queue_active": q.get("active") is not None,
            "queue_pending_count": q.get("pending_count", 0),
            "queue_paused": bool(q.get("paused")),
        }

    def _submit_image(args: dict[str, Any]) -> dict[str, Any]:
        cfg = load_config()
        if not cfg.get("models_dir"):
            raise RuntimeError("请先在宿主机 Tela Studio 配置模型目录")
        doc = run_tela_doctor(cfg["models_dir"])
        refs = [_resolve_id(mid) for mid in (args.get("ref_media_ids") or [])[:9]]
        canvas_p = _resolve_id(str(args["canvas_media_id"])) if args.get("canvas_media_id") else ""
        mask_p = _resolve_id(str(args["mask_media_id"])) if args.get("mask_media_id") else ""
        req = ImageGenReq(
            image_submode="inpaint" if canvas_p or args.get("submode") == "inpaint" else "standard",
            prompt=str(args.get("prompt") or "").strip(),
            aspect=str(args.get("aspect") or "9:16"),
            megapixels=str(args.get("megapixels") or "4mp"),
            checkpoint=str(args.get("checkpoint") or "auto"),
            lora=str(args.get("lora") or "none"),
            lora_strength=float(args.get("lora_strength") if args.get("lora_strength") is not None else 1.0),
            steps=int(args.get("steps") or 0),
            cfg=float(args.get("cfg") if args.get("cfg") is not None else 1.0),
            seed=int(args.get("seed") if args.get("seed") is not None else -1),
            out_name=str(args.get("out_name") or ""),
            batch_count=int(args.get("count") or 1),
            batch_seed_mode=str(args.get("seed_mode") or "random"),
            ref_images=refs,
            canvas_path=canvas_p,
            mask_path=mask_p,
            mask_invert=bool(args.get("mask_invert", False)),
            mask_grow=int(args.get("mask_grow") or 0),
            mask_feather=int(args.get("mask_feather") or 0),
            denoise=float(args.get("denoise") if args.get("denoise") is not None else 0.75),
            diff_diffusion=str(args.get("diff_diffusion") or "auto"),
            facefix=bool(args.get("facefix", False)),
            refmods=list(args.get("refmods") or []),
            gpu_limit=int(args["gpu_limit"]) if args.get("gpu_limit") is not None else None,
            extra_args="",
        )
        res = _enqueue_render_batch("image", req, cfg, doc, source="mcp")
        return {
            "ok": True,
            "queued": res["queued"],
            "task_ids": [t["id"] for t in res["tasks"]],
        }

    def _submit_video(args: dict[str, Any]) -> dict[str, Any]:
        cfg = load_config()
        if not cfg.get("models_dir"):
            raise RuntimeError("请先在宿主机 Tela Studio 配置模型目录")
        doc = run_tela_doctor(cfg["models_dir"])
        submode_raw = str(args.get("submode") or "single").strip().lower()
        submode = "standard" if submode_raw == "single" else submode_raw
        if submode not in ("standard", "multiref", "fl2va", "inpaint", "shots"):
            submode = "standard"
        single_p = _resolve_id(args["single_media_id"]) if args.get("single_media_id") else ""
        first_p = _resolve_id(args["first_media_id"]) if args.get("first_media_id") else ""
        last_p = _resolve_id(args["last_media_id"]) if args.get("last_media_id") else ""
        canvas_p = _resolve_id(str(args["canvas_media_id"])) if args.get("canvas_media_id") else ""
        mask_p = _resolve_id(str(args["mask_media_id"])) if args.get("mask_media_id") else ""
        ref_items = [_resolve_id(mid) for mid in (args.get("ref_media_ids") or [])[:26]]
        req = VideoGenReq(
            prompt=str(args.get("prompt") or "").strip(),
            video_submode=submode,
            aspect=str(args.get("aspect") or "16:9"),
            mp=str(args.get("megapixels") or "0.98"),
            seconds=float(args.get("seconds") if args.get("seconds") is not None else 5.0),
            checkpoint=str(args.get("checkpoint") or "auto"),
            lora=str(args.get("lora") or "auto"),
            lora_strength=float(args.get("lora_strength") if args.get("lora_strength") is not None else 1.0),
            steps=int(args.get("steps") or 0),
            cfg=float(args.get("cfg") if args.get("cfg") is not None else 1.0),
            seed=int(args.get("seed") if args.get("seed") is not None else -1),
            out_name=str(args.get("out_name") or ""),
            batch_count=int(args.get("count") or 1),
            batch_seed_mode=str(args.get("seed_mode") or "random"),
            ref_image=single_p,
            first_frame=first_p,
            last_frame=last_p,
            ref_items=ref_items,
            canvas_path=canvas_p,
            mask_path=mask_p,
            mask_invert=bool(args.get("mask_invert", False)),
            mask_grow=int(args.get("mask_grow") or 0),
            mask_feather=int(args.get("mask_feather") or 0),
            denoise=float(args.get("denoise") if args.get("denoise") is not None else 0.85),
            diff_diffusion=str(args.get("diff_diffusion") or "auto"),
            facefix=bool(args.get("facefix", False)),
            refmods=list(args.get("refmods") or []),
            window_blend=str(args.get("window_blend") or "auto"),
            gpu_limit=int(args["gpu_limit"]) if args.get("gpu_limit") is not None else None,
            extra_args="",
        )
        res = _enqueue_render_batch("video", req, cfg, doc, source="mcp")
        return {
            "ok": True,
            "queued": res["queued"],
            "task_ids": [t["id"] for t in res["tasks"]],
        }

    def _submit_swap(args: dict[str, Any]) -> dict[str, Any]:
        cfg = load_config()
        if not cfg.get("models_dir"):
            raise RuntimeError("请先在宿主机 Tela Studio 配置模型目录")
        doc = run_tela_doctor(cfg["models_dir"])
        role_p = _resolve_id(str(args["role_media_id"])) if str(args.get("role_media_id") or "").strip() else ""
        vid_p = _resolve_id(str(args.get("video_media_id") or ""))
        extra_p = [_resolve_id(mid) for mid in (args.get("extra_media_ids") or [])[:6]]
        req = SwapGenReq(
            swap_engine=str(args.get("swap_engine") or "ref2va"),
            role_image=role_p,
            guide_video=vid_p,
            extra_ref_images=extra_p,
            refmods=list(args.get("refmods") or []),
            target_desc=str(args.get("target_desc") or ""),
            role_desc=str(args.get("role_desc") or ""),
            custom_prompt=str(args.get("custom_prompt") or ""),
            aspect=str(args.get("aspect") or "auto"),
            mp=str(args.get("megapixels") or "0.98"),
            duration_mode=str(args.get("duration_mode") or "preview_5s"),
            start_sec=float(args.get("start_sec") if args.get("start_sec") is not None else 4.0),
            seed=int(args.get("seed") if args.get("seed") is not None else 1489),
            out_name=str(args.get("out_name") or ""),
            batch_count=int(args.get("count") or 1),
            batch_seed_mode=str(args.get("seed_mode") or "random"),
            pins=str(args.get("pins") or ""),
            keyframe_until=float(args.get("keyframe_until") if args.get("keyframe_until") is not None else 0.9),
            window_blend=str(args.get("window_blend") or "auto"),
            gpu_limit=int(args["gpu_limit"]) if args.get("gpu_limit") is not None else None,
            extra_args="",
        )
        res = _enqueue_render_batch("swap", req, cfg, doc, source="mcp")
        return {
            "ok": True,
            "queued": res["queued"],
            "task_ids": [t["id"] for t in res["tasks"]],
        }

    def _extract_last(kind: str, rel: str) -> dict[str, Any]:
        ffmpeg_bin = find_tool("ffmpeg")
        if not ffmpeg_bin:
            raise RuntimeError("宿主机未检测到 FFmpeg")
        res = extract_video_last_frame(OUTPUT_DIR, UPLOAD_DIR, kind, rel, ffmpeg_bin=ffmpeg_bin)
        return {
            "ok": True,
            "media_id": f"upload:{res['name']}",
            "name": res["name"],
            "width": res["width"],
            "height": res["height"],
        }

    def _get_status(task_id: str) -> dict[str, Any] | None:
        it = QUEUE_CTRL.get_task(task_id, sanitize_paths=True)
        if not it:
            return None
        kind = str(it.get("kind") or "")
        out_rel = str(it.get("output_rel") or it.get("output_name") or "")
        if it.get("status") == "done" and kind in KIND_TO_FOLDER and out_rel:
            it["output_id"] = f"{kind}:{out_rel}"
            it["artifact_path"] = f"/artifacts/{kind}/{out_rel}"
        return it

    def _cancel(task_id: str) -> dict[str, Any]:
        snap = QUEUE_CTRL.snapshot(sanitize_paths=True)
        active = snap.get("active")
        if active and active.get("id") == task_id:
            TASKS.cancel()
            return {"ok": True, "task_id": task_id, "action": "canceling_active"}
        removed = QUEUE_CTRL.remove_pending(task_id)
        if removed is not None:
            return {"ok": True, "task_id": task_id, "action": "removed_pending"}
        raise ValueError("队列中找不到指定任务")

    def _list_hist(kind: str, status: str, limit: int) -> list[dict[str, Any]]:
        raw = TASK_HISTORY.list_items(kind=kind, status=status, limit=min(max(1, limit), 100))
        sanitized: list[dict[str, Any]] = []
        for it in raw:
            pub = BatchQueueController.public_task(it, include_params=False, sanitize_paths=True)
            k = str(pub.get("kind") or "")
            out_rel = str(pub.get("output_rel") or pub.get("output_name") or "")
            if pub.get("status") == "done" and k in KIND_TO_FOLDER and out_rel:
                pub["output_id"] = f"{k}:{out_rel}"
                pub["artifact_path"] = f"/artifacts/{k}/{out_rel}"
            sanitized.append(pub)
        return sanitized

    return McpBridge(
        studio_version=STUDIO_VERSION,
        output_dir=OUTPUT_DIR,
        upload_dir=UPLOAD_DIR,
        get_capabilities=_get_caps,
        submit_image=_submit_image,
        submit_video=_submit_video,
        submit_swap=_submit_swap,
        extract_last_frame=_extract_last,
        list_queue=lambda: QUEUE_CTRL.snapshot(sanitize_paths=True),
        get_task_status=_get_status,
        cancel_task=_cancel,
        list_history=_list_hist,
    )


def _build_mcp_status(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    c = cfg if cfg is not None else load_config()
    st = MCP_SERVER.status()
    port = int(c.get("mcp_lan_port") or DEFAULT_MCP_PORT)
    token = str(c.get("mcp_lan_token") or "")
    enabled = bool(c.get("mcp_lan_enabled"))
    if not st["running"]:
        st["port"] = port
        local_url = f"http://127.0.0.1:{port}/mcp"
        lan_urls = [u.replace(f":{MCP_SERVER.status()['port']}/", f":{port}/") for u in st["lan_urls"]]
        st["local_url"] = local_url
        st["lan_urls"] = lan_urls
        primary_url = lan_urls[0] if lan_urls else local_url
        st["client_config_json"] = json.dumps(
            {
                "mcpServers": {
                    "tela-studio": {
                        "url": primary_url,
                        "headers": {"Authorization": f"Bearer {token or '<YOUR_MCP_TOKEN>'}"},
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        )
    return {
        **st,
        "enabled": enabled,
        "token": token,
        "has_token": bool(token),
    }


def _sync_mcp_server_from_config(cfg: dict[str, Any]) -> dict[str, Any]:
    enabled = bool(cfg.get("mcp_lan_enabled"))
    port = int(cfg.get("mcp_lan_port") or DEFAULT_MCP_PORT)
    if not enabled:
        MCP_SERVER.stop()
        return _build_mcp_status(cfg)
    token = str(cfg.get("mcp_lan_token") or "").strip()
    if not token:
        token = generate_mcp_token()
        cfg["mcp_lan_token"] = token
        save_config(cfg)
    res = MCP_SERVER.start(_build_mcp_bridge(), port, token)
    if not res.get("ok"):
        cfg["mcp_lan_enabled"] = False
        save_config(cfg)
    return _build_mcp_status(cfg)


@app.get("/api/mcp/status")
def api_mcp_status() -> dict[str, Any]:
    return _build_mcp_status()


@app.post("/api/mcp/config")
def api_mcp_config(req: McpConfigReq) -> dict[str, Any]:
    cfg = load_config()
    if req.port is not None:
        port_val = int(req.port)
        if not (1024 <= port_val <= 65535):
            raise HTTPException(status_code=400, detail="端口号必须在 1024-65535 之间")
        cfg["mcp_lan_port"] = port_val
    if req.enabled is not None:
        cfg["mcp_lan_enabled"] = bool(req.enabled)
    if cfg.get("mcp_lan_enabled") and not str(cfg.get("mcp_lan_token") or "").strip():
        cfg["mcp_lan_token"] = generate_mcp_token()
    save_config(cfg)
    st = _sync_mcp_server_from_config(cfg)
    if cfg.get("mcp_lan_enabled") and not st.get("running"):
        raise HTTPException(status_code=500, detail=st.get("last_error") or "启动局域网 MCP 服务失败")
    return {"ok": True, "mcp": st}


@app.post("/api/mcp/rotate-token")
def api_mcp_rotate_token() -> dict[str, Any]:
    cfg = load_config()
    new_token = generate_mcp_token()
    cfg["mcp_lan_token"] = new_token
    save_config(cfg)
    MCP_SERVER.update_token(new_token)
    return {"ok": True, "mcp": _build_mcp_status(cfg)}


@app.post("/api/mcp/firewall")
def api_mcp_firewall(req: McpFirewallReq) -> dict[str, Any]:
    cfg = load_config()
    port = int(req.port if req.port is not None else (cfg.get("mcp_lan_port") or DEFAULT_MCP_PORT))
    res = configure_lan_firewall_rule(port, enable=bool(req.enable))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message") or "配置防火墙失败")
    return res


# ==============================================================================
# Standalone Window Launcher & Entrypoint
# ==============================================================================
def _find_free_port(preferred: int = 17860) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def _resolve_listen_port() -> int:
    raw = (os.environ.get("TELA_PORT") or "").strip()
    if raw.isdigit():
        pinned = int(raw)
        if 1024 <= pinned <= 65535:
            # During supervised restart, wait briefly for the previous worker socket to close
            deadline = time.monotonic() + 3.5
            while time.monotonic() < deadline:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    if s.connect_ex(("127.0.0.1", pinned)) != 0:
                        return pinned
                time.sleep(0.15)
            return _find_free_port(pinned)
    return _find_free_port(17860)


def _open_app_window(url: str) -> None:
    time.sleep(1.2)
    if os.name == "nt":
        browser_candidates = [
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Microsoft\Edge\Application\msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Microsoft\Edge\Application\msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
        ]
        for b in browser_candidates:
            if b.is_file():
                try:
                    subprocess.Popen([str(b), f"--app={url}", "--window-size=1400,920"])
                    return
                except Exception:
                    pass
    webbrowser.open(url)


def main() -> None:
    global _UVICORN_SERVER
    import uvicorn

    port = _resolve_listen_port()
    url = f"http://127.0.0.1:{port}"
    cfg = load_config()
    mcp_st = _sync_mcp_server_from_config(cfg) if cfg.get("mcp_lan_enabled") else None
    print(f"\n========================================================")
    print(f"  Tela Studio v{STUDIO_VERSION} {message('console.started')} / {message('console.started', 'en')}: {url}")
    if mcp_st and mcp_st.get("running"):
        for lu in (mcp_st.get("lan_urls") or [mcp_st.get("local_url")]):
            print(f"  [LAN MCP] {lu} (Bearer Token Auth)")
    print(f"  ({message('console.keep_open')} / {message('console.keep_open', 'en')})")
    print(f"========================================================\n")
    if os.environ.get("TELA_NO_BROWSER") != "1":
        threading.Thread(target=_open_app_window, args=(url,), daemon=True).start()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    _UVICORN_SERVER = server
    try:
        server.run()
    finally:
        try:
            MCP_SERVER.stop()
        except Exception:
            pass
    if _EXIT_CODE_OVERRIDE:
        sys.exit(_EXIT_CODE_OVERRIDE)


if __name__ == "__main__":
    main()
