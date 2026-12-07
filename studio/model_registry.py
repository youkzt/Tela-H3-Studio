# -*- coding: utf-8 -*-
"""Model registry, safetensors compatibility inspector, and bundle resolver for Tela Studio v0.4.1 (tela v0.5.1 / abi v4)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import struct
from typing import Any

# Complete verified model catalog with ModelScope priority + HF-Mirror fallback.
# Core base stack (4 files, ~18.7-19.7 GB with v0.5.1 4-bit Qwen3-VL, or ~31.1 GB with INT8):
# video_vae_int8_convrot bundles full FP16/F32 encoder weights, so video_vae_fp16 (4.8 GB) is optional.
MODEL_CATALOG: list[dict[str, Any]] = [
    # ---------- CORE BASE STACK (Text Encoders & VAEs) ----------
    {
        "id": "qwen3vl_int4",
        "name": "Qwen3-VL 32B 文本编码器 (INT4 W4A8 · 轻量首推)",
        "category": "text_encoders",
        "filename": "qwen3vl_32b_minimax_h3_int4.safetensors",
        "alt_filenames": [],
        "size_gb": 14.73,
        "group": "core",
        "precision": "int4",
        "badge": "轻量首推",
        "desc": "tela v0.5.1+ 官方 4-bit (W4A8) 编码器，体积相比 INT8 减半且 RTX 30/40/50 全卡通用。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/MiniMax-H3-INT4",
        "hf_path": "text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors",
    },
    {
        "id": "qwen3vl_nvfp4_awq",
        "name": "Qwen3-VL 32B 文本编码器 (NVFP4 AWQ · 50系极速)",
        "category": "text_encoders",
        "filename": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "alt_filenames": ["qwen3vl_32b_minimax_h3_nvfp4.safetensors"],
        "size_gb": 15.69,
        "group": "core",
        "precision": "nvfp4",
        "badge": "50系极速",
        "desc": "Blackwell RTX 50 系 (sm_120+) 专属原生 NVFP4 编码器，提示词编码速度约快 2 倍（0.25s）。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    },
    {
        "id": "qwen3vl_int8",
        "name": "Qwen3-VL 32B 多模态文本编码器 (INT8 ConvRot)",
        "category": "text_encoders",
        "filename": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "alt_filenames": [],
        "size_gb": 27.1,
        "group": "core",
        "precision": "int8",
        "badge": "经典全卡",
        "desc": "经典 27.1 GB INT8 ConvRot 编码器；v0.5.1+ 更建议用体积减半的 INT4 W4A8 或 50 系 NVFP4 AWQ，也可在模型管家本地量化减半。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
    },
    {
        "id": "video_vae_int8",
        "name": "3D 视频编解码器 VAE (INT8 · 无缝羽化)",
        "category": "vae",
        "filename": "minimax_h3_video_vae_int8_convrot.safetensors",
        "alt_filenames": [],
        "size_gb": 2.4,
        "group": "core",
        "badge": "必装核心",
        "desc": "默认 2D 像素无缝羽化解码，并内置完整 FP16/F32 编码权重（可省去 4.8 GB FP16 VAE）。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "vae/minimax_h3_video_vae_int8_convrot.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "vae/minimax_h3_video_vae_int8_convrot.safetensors",
    },
    {
        "id": "video_vae_fp16",
        "name": "3D 视频独立编码器 VAE (FP16 · 可选)",
        "category": "vae",
        "filename": "minimax_h3_video_vae_fp16.safetensors",
        "alt_filenames": [],
        "size_gb": 4.8,
        "group": "optional",
        "badge": "可选画质",
        "desc": "可选独立 FP16 编码覆盖权重；未安装时 tela 自动复用 INT8 ConvRot 内置编码权重。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "vae/minimax_h3_video_vae_fp16.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "vae/minimax_h3_video_vae_fp16.safetensors",
    },
    {
        "id": "audio_vae_fp32",
        "name": "BigVGAN 32kHz 立体声音频 VAE",
        "category": "vae",
        "filename": "minimax_h3_audio_vae_fp32.safetensors",
        "alt_filenames": [],
        "size_gb": 0.5,
        "group": "core",
        "badge": "必装核心",
        "desc": "原生同步生成立体声环境音、音乐与人物口型语音。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "vae/minimax_h3_audio_vae_fp32.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "vae/minimax_h3_audio_vae_fp32.safetensors",
    },
    {
        "id": "image_vae_2d",
        "name": "Ostris 2D 高清生图专用 VAE",
        "category": "vae",
        "filename": "ostris_h3_image_vae_fp16.safetensors",
        "alt_filenames": ["minimax_h3_image_vae_fp16.safetensors"],
        "size_gb": 1.11,
        "group": "core",
        "badge": "生图首选",
        "desc": "4MP–16MP 静态图自动启用，消除 16px 网格纹且解码快 8 倍。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "ostris/ostris_h3_image_vae",
        "hf_path": "ostris_h3_image_vae_fp16.safetensors",
    },
    # ---------- NVFP4 BLACKWELL DIT (sm_120 / sm_121) ----------
    {
        "id": "dit_ref2va_nvfp4",
        "name": "Ref2VA 换人/多参主模型 (Blackwell NVFP4)",
        "category": "diffusion_models",
        "filename": "minimax-h3-ref2va-nvfp4.safetensors",
        "alt_filenames": [],
        "size_gb": 12.83,
        "group": "dit_nvfp4",
        "role": "ref2va",
        "precision": "nvfp4",
        "badge": "50系首选",
        "desc": "RTX 50 系原生 FP4 Tensor Core 校准版（24.7–25.4 dB PSNR），比 INT8 省 ~8 GB 显存。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/MiniMax-H3-NVFP4",
        "hf_path": "dit/minimax-h3-ref2va-nvfp4.safetensors",
    },
    {
        "id": "dit_fl2va_nvfp4",
        "name": "FL2VA 文生/首尾帧主模型 (Blackwell NVFP4)",
        "category": "diffusion_models",
        "filename": "minimax-h3-fl2va-nvfp4.safetensors",
        "alt_filenames": [],
        "size_gb": 12.83,
        "group": "dit_nvfp4",
        "role": "fl2va",
        "precision": "nvfp4",
        "badge": "50系首选",
        "desc": "专攻纯文生视频、首尾帧过渡、口型说话与 CZX 15步渐进流（50 系原生 FP4）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/MiniMax-H3-NVFP4",
        "hf_path": "dit/minimax-h3-fl2va-nvfp4.safetensors",
    },
    {
        "id": "dit_image_nvfp4",
        "name": "H3-Image 原生 16MP 生图底座 (Blackwell NVFP4)",
        "category": "diffusion_models",
        "filename": "minimax-h3-image-nvfp4.safetensors",
        "alt_filenames": [],
        "size_gb": 12.84,
        "group": "dit_nvfp4",
        "role": "image",
        "precision": "nvfp4",
        "badge": "50系16MP专用",
        "desc": "原生 6 步 PDD 极速直出 4MP–16.8MP 商业级超清大图（免 LoRA，50 系 ~8 秒出图）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/MiniMax-H3-NVFP4",
        "hf_path": "dit/minimax-h3-image-nvfp4.safetensors",
    },
    # ---------- INT4 UNIVERSAL DIT (sm_86 / sm_89 / sm_120 / sm_121) ----------
    {
        "id": "dit_ref2va_int4",
        "name": "Ref2VA 换人/多参主模型 (通用 INT4 · W4A8)",
        "category": "diffusion_models",
        "filename": "minimax-h3-ref2va-int4.safetensors",
        "alt_filenames": ["minimax-h3-ref2va-v1.3-int4.safetensors"],
        "size_gb": 11.77,
        "group": "dit_int4",
        "role": "ref2va",
        "precision": "int4",
        "badge": "30/40系推荐",
        "desc": "校准 W4A8 通用版，6G–24G 显卡均适用，1.1 秒极速加载。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/MiniMax-H3-INT4",
        "hf_path": "dit/minimax-h3-ref2va-int4.safetensors",
    },
    {
        "id": "dit_fl2va_int4",
        "name": "FL2VA 文生/首尾帧主模型 (通用 INT4 · W4A8)",
        "category": "diffusion_models",
        "filename": "minimax-h3-fl2va-int4.safetensors",
        "alt_filenames": [],
        "size_gb": 11.78,
        "group": "dit_int4",
        "role": "fl2va",
        "precision": "int4",
        "badge": "30/40系推荐",
        "desc": "专攻纯文生、首尾帧、口型说话与 CZX 15步渐进流，24G 卡可单次直出 15–25s。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/MiniMax-H3-INT4",
        "hf_path": "dit/minimax-h3-fl2va-int4.safetensors",
    },
    {
        "id": "dit_image_int4",
        "name": "H3-Image 原生 16MP 生图底座 (通用 INT4 · W4A8)",
        "category": "diffusion_models",
        "filename": "minimax-h3-image-int4.safetensors",
        "alt_filenames": [],
        "size_gb": 11.79,
        "group": "dit_int4",
        "role": "image",
        "precision": "int4",
        "badge": "16MP超清专用",
        "desc": "原生 6 步 PDD 极速直出 4MP–16.8MP 商业级超清大图，支持单图与多图合拍。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/MiniMax-H3-INT4",
        "hf_path": "dit/minimax-h3-image-int4.safetensors",
    },
    # ---------- INT8 ORACLE / FULL DIT (Block-streaming supported on ALL 30/40/50 GPUs) ----------
    {
        "id": "dit_singularity_int8",
        "name": "Singularity v1.3 换人增强底座 (INT8 · 魔搭直连)",
        "category": "diffusion_models",
        "filename": "Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors",
        "alt_filenames": [],
        "size_gb": 21.0,
        "group": "dit_int8",
        "role": "ref2va",
        "precision": "int8",
        "badge": "换人满血神卡",
        "desc": "魔搭阿里云直连！远景人脸与动态还原极强；小显存亦可通过 Tela 分块流式运行（需足额内存）。",
        "ms_repo": "zhouwenbin1994/Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8",
        "ms_path": "Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors",
        "hf_repo": None,
        "hf_path": None,
    },
    {
        "id": "dit_ref2va_int8",
        "name": "官方 Ref2VA 剪枝原版底座 (INT8 · 魔搭直连)",
        "category": "diffusion_models",
        "filename": "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        "alt_filenames": [],
        "size_gb": 21.0,
        "group": "dit_int8",
        "role": "ref2va",
        "precision": "int8",
        "badge": "官方原版",
        "desc": "官方剪枝满血版，可在本机 20 秒自压出 INT4 或 50 系 NVFP4。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    },
    {
        "id": "dit_fl2va_int8",
        "name": "官方 FL2VA 剪枝原版底座 (INT8 · 魔搭直连)",
        "category": "diffusion_models",
        "filename": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        "alt_filenames": [],
        "size_gb": 21.0,
        "group": "dit_int8",
        "role": "fl2va",
        "precision": "int8",
        "badge": "满血/pi-H3必选",
        "desc": "官方剪枝满血文生/首尾帧底座，同时支持 LightX2V、Pika、CZX 15步及 pi-H3 1.5。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    },
    # ---------- VIGGLE REMAKE DIT (tela v0.4.19+ INT8 & v0.5.1+ INT4/NVFP4) ----------
    {
        "id": "dit_viggle_remake_swap_int4",
        "name": "Viggle Remake 6步换人底座 (INT4 · 全通用轻量)",
        "category": "diffusion_models",
        "filename": "viggle-remake-swap-int4.safetensors",
        "alt_filenames": [],
        "size_gb": 11.78,
        "group": "remake",
        "role": "remake_swap",
        "precision": "int4",
        "badge": "换人轻量",
        "desc": "v0.5.1 新增！官方 W4A8/INT4 Viggle Remake 换人底座（11.8 GB，RTX 30/40/50 全通用）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/Viggle-Remake-INT4",
        "hf_path": "dit/viggle-remake-swap-int4.safetensors",
    },
    {
        "id": "dit_viggle_remake_edit_int4",
        "name": "Viggle Remake 6步视频编辑底座 (INT4 · 全通用轻量)",
        "category": "diffusion_models",
        "filename": "viggle-remake-edit-int4.safetensors",
        "alt_filenames": [],
        "size_gb": 11.78,
        "group": "remake",
        "role": "remake_edit",
        "precision": "int4",
        "badge": "编辑轻量",
        "desc": "v0.5.1 新增！官方 W4A8/INT4 Viggle Remake 视频编辑底座（11.8 GB，支持 --pins 锚定重绘）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/Viggle-Remake-INT4",
        "hf_path": "dit/viggle-remake-edit-int4.safetensors",
    },
    {
        "id": "dit_viggle_remake_swap_nvfp4",
        "name": "Viggle Remake 6步换人底座 (NVFP4 · 50系极速)",
        "category": "diffusion_models",
        "filename": "viggle-remake-swap-nvfp4.safetensors",
        "alt_filenames": [],
        "size_gb": 12.83,
        "group": "remake",
        "role": "remake_swap",
        "precision": "nvfp4",
        "badge": "50系换人",
        "desc": "v0.5.1 新增！Blackwell RTX 50 系专属 NVFP4 换人底座（12.8 GB，无需额外 LoRA）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/Viggle-Remake-NVFP4",
        "hf_path": "dit/viggle-remake-swap-nvfp4.safetensors",
    },
    {
        "id": "dit_viggle_remake_edit_nvfp4",
        "name": "Viggle Remake 6步视频编辑底座 (NVFP4 · 50系极速)",
        "category": "diffusion_models",
        "filename": "viggle-remake-edit-nvfp4.safetensors",
        "alt_filenames": [],
        "size_gb": 12.83,
        "group": "remake",
        "role": "remake_edit",
        "precision": "nvfp4",
        "badge": "50系编辑",
        "desc": "v0.5.1 新增！Blackwell RTX 50 系专属 NVFP4 视频编辑底座（12.8 GB，支持 --pins 锚定重绘）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "sfumato-ai/Viggle-Remake-NVFP4",
        "hf_path": "dit/viggle-remake-edit-nvfp4.safetensors",
    },
    {
        "id": "dit_viggle_remake_swap_int8",
        "name": "Viggle Remake 6步换人底座 (INT8)",
        "category": "diffusion_models",
        "filename": "viggle_remake_swap_pruned_int8_convrot.safetensors",
        "alt_filenames": [],
        "size_gb": 19.53,
        "group": "remake",
        "role": "remake_swap",
        "precision": "int8",
        "badge": "Viggle换人",
        "desc": "官方 Viggle Remake 6 步角色替换底座（支持三视图自由换人与 --pins 关键帧锚定，需 tela v0.4.19+）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "Viggle/Viggle-Remake",
        "hf_path": "int8/viggle_remake_swap_pruned_int8_convrot.safetensors",
    },
    {
        "id": "dit_viggle_remake_edit_int8",
        "name": "Viggle Remake 6步视频编辑底座 (INT8)",
        "category": "diffusion_models",
        "filename": "viggle_remake_edit_pruned_int8_convrot.safetensors",
        "alt_filenames": [],
        "size_gb": 19.53,
        "group": "remake",
        "role": "remake_edit",
        "precision": "int8",
        "badge": "Viggle编辑",
        "desc": "官方 Viggle Remake 6 步视频编辑底座（支持 --pins 关键帧锚定去物体/改场景，需 tela v0.4.19+）。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "Viggle/Viggle-Remake",
        "hf_path": "int8/viggle_remake_edit_pruned_int8_convrot.safetensors",
    },
    # ---------- LORAS & ADAPTERS ----------
    {
        "id": "lora_pika_ref2va_6step",
        "name": "Pika Flex 6 步极速换人/图生 LoRA",
        "category": "loras",
        "filename": "pika_h3_flex_ref2va_v1_bf16.safetensors",
        "alt_filenames": ["pika_h3_flex_turbo_8step_hd_ref2va.safetensors"],
        "size_gb": 1.96,
        "group": "lora",
        "role": "ref2va",
        "badge": "换人必装",
        "desc": "将 Ref2VA 换人与图生视频压缩至 6 步极速出片，魔搭阿里云直连。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "loras/pika_h3_flex_ref2va_v1_bf16.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "loras/pika_h3_flex_ref2va_v1_bf16.safetensors",
    },
    {
        "id": "lora_lightx2v_fl2va_8step",
        "name": "LightX2V 8 步文生/首尾帧加速 LoRA (官方首推)",
        "category": "loras",
        "filename": "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
        "alt_filenames": ["minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors"],
        "size_gb": 1.96,
        "group": "lora",
        "role": "fl2va",
        "badge": "文生首推",
        "desc": "上游官方首选 FL2VA 加速 LoRA，配合 euler + shift 6/3 + 8步官方 Sigmas 画质极稳。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
    },
    {
        "id": "lora_pika_fl2va_6step",
        "name": "Pika Flex 6 步文生视频加速 LoRA",
        "category": "loras",
        "filename": "pika_h3_flex_fl2va_v1_bf16.safetensors",
        "alt_filenames": ["pika_h3_flex_turbo_8step_hd_fl2va.safetensors"],
        "size_gb": 1.96,
        "group": "lora",
        "role": "fl2va",
        "badge": "6步备选",
        "desc": "配合 FL2VA 主模型实现 6 步极速文生有声视频。",
        "ms_repo": "Comfy-Org/MiniMax-H3",
        "ms_path": "loras/pika_h3_flex_fl2va_v1_bf16.safetensors",
        "hf_repo": "Comfy-Org/MiniMax-H3",
        "hf_path": "loras/pika_h3_flex_fl2va_v1_bf16.safetensors",
    },
    {
        "id": "lora_codecopsd",
        "name": "CodecOPSD 换人参考 Token 裁剪加速器",
        "category": "loras",
        "filename": "codecopsd_minimax_h3_ref2va.safetensors",
        "alt_filenames": [],
        "size_gb": 2.6,
        "group": "advanced",
        "role": "codecopsd",
        "badge": "进阶提速",
        "desc": "自动剪除 70% 冗余参考 Token，让单次前向换人去噪提速约 1.8 倍。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "HikariDawn/CodecOPSD-H3-Ref2VA",
        "hf_path": "codecopsd_minimax_h3_ref2va.safetensors",
    },
    {
        "id": "adapter_pih3_4step_dwd",
        "name": "pi-H3 1.5 4步 DWD 免解码适配器",
        "category": "loras",
        "filename": "pi_h3_1_5_4step_dwd_adapter_int8_convrot.safetensors",
        "alt_filenames": [],
        "size_gb": 1.4,
        "group": "advanced",
        "role": "dwd_adapter",
        "badge": "pi-H3 4步",
        "desc": "配合 FL2VA INT8 + piflow 4步极速生成，直接绕过 Video VAE 解码器。",
        "ms_repo": None,
        "ms_path": None,
        "hf_repo": "Lakonik/pi-H3",
        "hf_path": "pi_h3_1_5_4step_dwd_adapter_int8_convrot.safetensors",
    },
]

NON_H3_MODEL_KEYWORDS = (
    "flux",
    "klein",
    "wan2",
    "wan_",
    "ltx",
    "hunyuan",
    "qwen_image",
    "qwen-image",
    "qwen2",
    "qwen3.5",
    "z_image",
    "z-image",
    "sdxl",
    "sd3",
    "sd15",
    "cosmos",
    "mochi",
    "cogvideo",
    "ace_step",
    "music3",
    "controlnet",
    "pony",
    "illustrious",
    "relayvsr",
    "seedvr",
    "taeh3",
)

H3_FILENAME_HINTS = (
    "minimax",
    "h3",
    "singularity",
    "pika",
    "ref2v",
    "fl2v",
    "codecopsd",
    "ostris_h3",
    "pi_h3",
    "viggle",
    "remake",
)

LEGAL_TELA_LORA_SUFFIXES = (
    ".lora_A.weight",
    ".lora_B.weight",
    ".lora_down.weight",
    ".lora_up.weight",
    ".alpha",
)


def is_h3_related_filename(name_low: str) -> bool:
    if any(kw in name_low for kw in NON_H3_MODEL_KEYWORDS):
        return False
    return any(h in name_low for h in H3_FILENAME_HINTS)


def is_non_h3_safetensors(file_name_low: str, keys: list[str]) -> bool:
    if any(kw in file_name_low for kw in NON_H3_MODEL_KEYWORDS):
        return True
    has_h3_name = any(w in file_name_low for w in H3_FILENAME_HINTS)
    has_h3_keys = any(
        ("adaln_t_table" in k or "audio_proj" in k or "blocks.40." in k or "dwd_pixel_refiner" in k)
        for k in keys
    )
    if has_h3_keys:
        return False
    sample_keys = keys[:80]
    # Note: Diffusers-format H3 LoRAs (including pi-H3) can contain `transformer_blocks.`,
    # so only reject `transformer_blocks.` when filename is NOT clearly H3-family.
    if any(
        ("double_blocks." in k or "single_blocks." in k or "down_blocks." in k or "up_blocks." in k or "input_blocks." in k or "lora_te" in k)
        for k in sample_keys
    ):
        return True
    if not has_h3_name and any("transformer_blocks." in k for k in sample_keys):
        return True
    return not has_h3_name


def _read_safetensors_header(file_path: Path) -> tuple[dict[str, Any] | None, str]:
    try:
        st_size = file_path.stat().st_size
        if st_size < 16:
            return None, "文件损坏或未下载完整"
        with open(file_path, "rb") as f:
            raw_len = f.read(8)
            if len(raw_len) < 8:
                return None, "文件损坏或未下载完整"
            header_len = struct.unpack("<Q", raw_len)[0]
            if header_len <= 0 or header_len > 100 * 1024 * 1024 or 8 + header_len > st_size:
                return None, "safetensors 文件头损坏或下载残缺"
            header = json.loads(f.read(header_len).decode("utf-8", errors="replace"))
        if not isinstance(header, dict):
            return None, "非标准 safetensors 文件头"
        # Quick truncation sanity check on max data_offsets end
        max_end = 0
        for k, meta in header.items():
            if k == "__metadata__" or not isinstance(meta, dict):
                continue
            offs = meta.get("data_offsets")
            if isinstance(offs, list) and len(offs) == 2 and isinstance(offs[1], int):
                if offs[1] > max_end:
                    max_end = offs[1]
        if max_end > 0 and (8 + header_len + max_end) > st_size:
            return None, "文件未下载完整（截断残件，请重新下载）"
        return header, ""
    except Exception as exc:
        return None, f"读取头部失败: {exc}"


def inspect_h3_lora_header(file_path: Path) -> dict[str, Any]:
    """Validates MiniMax-H3 LoRAs and pi-H3 adapters (<2ms)."""
    res = {
        "valid_tela_lora": False,
        "is_dwd_adapter": False,
        "is_h3_family": False,
        "role": "any",
        "reason": "",
    }
    name_low = file_path.name.lower()
    rel_low = str(file_path.parent.name).lower() + "/" + name_low

    header, err = _read_safetensors_header(file_path)
    if header is None:
        if is_h3_related_filename(rel_low):
            res["is_h3_family"] = True
            res["reason"] = err
        return res

    keys = [k for k in header.keys() if k != "__metadata__"]
    if not keys:
        return res

    # Detect pi-H3 1.5 DWD adapter (544 tensors + dwd_pixel_refiner)
    if "dwd_adapter" in name_low or any("dwd_pixel_refiner" in k for k in keys[:120]):
        res["is_h3_family"] = True
        res["is_dwd_adapter"] = True
        res["role"] = "dwd_adapter"
        # Tela v0.4.2+ also allows loading DWD adapter via --lora in Video VAE mode!
        res["valid_tela_lora"] = True
        return res

    # Detect pi-H3 1.5 standalone Video VAE adapter (e.g. pi_h3_1_5_4step_adapter/diffusion_pytorch_model.safetensors)
    if "pi_h3" in rel_low or "pih3" in rel_low:
        res["is_h3_family"] = True
        res["role"] = "fl2va"
        res["valid_tela_lora"] = True
        return res

    if is_non_h3_safetensors(name_low, keys):
        return res
    res["is_h3_family"] = True

    bad_keys = [k for k in keys if not k.endswith(LEGAL_TELA_LORA_SUFFIXES)]
    if bad_keys:
        res["reason"] = f"含非标准 LoRA 权重层 ({bad_keys[0]})，属 ComfyUI 专属 Patch，Tela 暂不支持"
        return res

    if "codecopsd" in name_low:
        res["role"] = "codecopsd"
    elif "fl2v" in name_low:
        res["role"] = "fl2va"
    elif "ref2v" in name_low:
        res["role"] = "ref2va"
    else:
        res["role"] = "any"
    res["valid_tela_lora"] = True
    return res


def inspect_safetensors_header(file_path: Path, gpu_cc: int = 0) -> dict[str, Any]:
    """Reads safetensors JSON header (<2ms) to check completeness, format, and Tela compatibility."""
    info: dict[str, Any] = {
        "valid": False,
        "is_tela_compatible": False,
        "is_h3_family": False,
        "has_adaln_table": False,
        "precision": "other",
        "is_pdd_image": False,
        "reason": "",
    }
    name_low = file_path.name.lower()
    header, err = _read_safetensors_header(file_path)
    if header is None:
        info["is_h3_family"] = is_h3_related_filename(name_low)
        info["reason"] = err
        return info

    info["valid"] = True
    keys = [k for k in header.keys() if k != "__metadata__"]
    meta = header.get("__metadata__") if isinstance(header.get("__metadata__"), dict) else {}
    info["is_h3_family"] = not is_non_h3_safetensors(name_low, keys)
    if not info["is_h3_family"]:
        return info

    has_adaln_table = any(("adaln_t_table" in k or "time_embedder.table" in k) for k in keys)
    has_time_embedder = any(("time_embedder." in k and "time_embedder.table" not in k) for k in keys)
    has_nvfp4_scales = any("weight_scale_2" in k for k in keys[:150])
    has_int4_qweight = any(("q_weight" in k or "qweight" in k) for k in keys[:150])
    has_audio_proj = any("audio_proj" in k or "audio_out" in k for k in keys)
    pdd_steps = int(meta.get("pdd_steps") or 0) if str(meta.get("pdd_steps", "")).isdigit() else 0

    info["has_adaln_table"] = has_adaln_table
    info["is_pdd_image"] = (pdd_steps > 1 and not has_audio_proj) or ("image" in name_low and not has_audio_proj)

    # Determine quantization precision
    if "fp8" in name_low:
        precision = "fp8"
    elif "nvfp4" in name_low or has_nvfp4_scales:
        precision = "nvfp4"
    elif "int4" in name_low or "w4a4" in name_low or "w4a8" in name_low or has_int4_qweight:
        precision = "int4"
    elif "int8" in name_low or "convrot" in name_low:
        precision = "int8"
    elif "bf16" in name_low:
        precision = "bf16"
    else:
        precision = "other"
    info["precision"] = precision

    if precision == "fp8":
        info["reason"] = "ComfyUI FP8 格式，Tela 引擎不支持（请用同底座 NVFP4 / INT4 / INT8）"
        return info

    if precision in ("int4", "nvfp4") and not has_adaln_table:
        info["reason"] = "仅含 Block Sidecar（缺 adaln_t_table），非自包含权重；请下载完整版或用 tela quantize 导出"
        return info

    if has_time_embedder and not has_adaln_table and precision not in ("int4", "nvfp4"):
        info["reason"] = "未剪枝原版（缺 adaln_t_table），Tela 不支持；请使用带 pruned / int4 / nvfp4 的权重"
        return info

    if precision == "nvfp4" and gpu_cc > 0 and gpu_cc < 120:
        info["reason"] = f"Blackwell RTX 50 系专属 (sm_120+)，当前显卡 (sm_{gpu_cc}) 无法运行，请用 INT4 或 INT8"
        return info

    if precision not in ("nvfp4", "int4", "int8", "bf16"):
        info["reason"] = "未知量化格式，Tela 仅支持 NVFP4 / INT4 / INT8 / BF16"
        return info

    info["is_tela_compatible"] = True
    return info


def inspect_text_encoder_header(file_path: Path, gpu_cc: int = 0) -> dict[str, Any]:
    """Checks if a text_encoders/*.safetensors file is a compatible H3 Qwen3-VL encoder (INT8/W4A8/NVFP4)."""
    name_low = file_path.name.lower()
    res: dict[str, Any] = {"valid": False, "is_h3": False, "precision": "other", "reason": ""}
    if not ("qwen3" in name_low and ("h3" in name_low or "minimax" in name_low)):
        return res
    res["is_h3"] = True
    if "8b" in name_low or "recovered" in name_low:
        res["reason"] = "ComfyUI 魔改 8B 编码器，纯 C++ 引擎 Tela 不支持"
        return res
    header, err = _read_safetensors_header(file_path)
    if header is None:
        res["reason"] = err
        return res

    keys = [k for k in header.keys() if k != "__metadata__"]
    sample_keys = keys[:150]
    is_nvfp4 = (
        "nvfp4" in name_low
        or "awq" in name_low
        or any("weight_scale_2" in k or ".qzeros" in k for k in sample_keys)
    )
    is_w4a8 = (not is_nvfp4) and (
        "int4" in name_low
        or "w4a8" in name_low
        or any(("q_weight" in k or "qweight" in k) for k in sample_keys)
    )
    if is_nvfp4:
        res["precision"] = "nvfp4_awq" if "awq" in name_low else "nvfp4"
        if gpu_cc > 0 and gpu_cc < 120:
            res["reason"] = f"Blackwell RTX 50 系专属 (sm_120+)，当前显卡 (sm_{gpu_cc}) 无法运行 NVFP4 文本编码器，请改用 INT4 W4A8 或 INT8"
            return res
    elif is_w4a8:
        res["precision"] = "w4a8"
    else:
        res["precision"] = "int8"

    res["valid"] = True
    return res


def flatten_subfolders_with_hardlinks(models_dir: Path) -> list[str]:
    """Safely maps ONLY MiniMax-H3 .safetensors inside nested subfolders to category root via 0-byte hardlinks.
    Never touches Flux/Wan/SDXL/Qwen-Image files and never copies multi-GB files on hardlink failure.
    """
    linked: list[str] = []
    for sub in ("vae", "loras", "diffusion_models", "text_encoders", "refmods"):
        cat_dir = models_dir / sub
        if not cat_dir.is_dir():
            continue
        for p in cat_dir.rglob("*.safetensors"):
            if p.parent == cat_dir:
                continue
            rel_low = str(p.relative_to(cat_dir)).lower()
            # Preserve pi-H3 adapter subfolder intact (tela loads it via relative path)
            if "pi_h3" in rel_low and p.name.lower() == "diffusion_pytorch_model.safetensors":
                continue
            if sub != "refmods" and not is_h3_related_filename(rel_low):
                continue
            dst = cat_dir / p.name
            if dst.exists():
                continue
            try:
                os.link(str(p), str(dst))
                linked.append(f"{sub}/{p.name} <- {p.relative_to(cat_dir)}")
            except OSError:
                pass
    return linked


def build_bundle_model_ids(precision: str, playstyles: list[str], gpu_cc: int = 0) -> list[str]:
    """Resolves user-selected playstyles (swap/image/video/remake) + precision (nvfp4/int4/int8) to catalog IDs."""
    prec = precision.lower().strip()
    if prec == "nvfp4" and gpu_cc > 0 and gpu_cc < 120:
        prec = "int4"
    if prec not in ("nvfp4", "int4", "int8"):
        prec = "nvfp4" if gpu_cc >= 120 else "int4"

    if prec == "nvfp4":
        text_enc_id = "qwen3vl_nvfp4_awq"
    elif prec == "int4":
        text_enc_id = "qwen3vl_int4"
    else:
        text_enc_id = "qwen3vl_int8"

    ids: list[str] = [
        text_enc_id,
        "video_vae_int8",
        "audio_vae_fp32",
        "image_vae_2d",
    ]
    chosen = set(playstyles or ["swap"])
    if "all" in chosen:
        chosen = {"swap", "image", "video", "remake"}

    if "swap" in chosen:
        if prec == "nvfp4":
            ids.append("dit_ref2va_nvfp4")
        elif prec == "int8":
            ids.append("dit_singularity_int8")
        else:
            ids.append("dit_ref2va_int4")
        ids.append("lora_pika_ref2va_6step")

    if "image" in chosen:
        # H3-Image has official NVFP4 (50-series) and universal INT4; INT8 mode uses universal INT4 H3-Image
        ids.append("dit_image_nvfp4" if (prec == "nvfp4" and (gpu_cc == 0 or gpu_cc >= 120)) else "dit_image_int4")

    if "video" in chosen:
        if prec == "nvfp4":
            ids.append("dit_fl2va_nvfp4")
        elif prec == "int8":
            ids.append("dit_fl2va_int8")
        else:
            ids.append("dit_fl2va_int4")
        ids.append("lora_lightx2v_fl2va_8step")

    if "remake" in chosen:
        if prec == "nvfp4":
            ids.extend(["dit_viggle_remake_swap_nvfp4", "dit_viggle_remake_edit_nvfp4"])
        elif prec == "int4":
            ids.extend(["dit_viggle_remake_swap_int4", "dit_viggle_remake_edit_int4"])
        else:
            ids.extend(["dit_viggle_remake_swap_int8", "dit_viggle_remake_edit_int8"])

    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for mid in ids:
        if mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


def _collect_search_roots(models_dir: Path | None, extra_roots: list[Path] | None = None) -> list[tuple[Path, bool]]:
    roots: list[tuple[Path, bool]] = []
    seen: set[str] = set()
    if models_dir and models_dir.is_dir():
        norm = os.path.normcase(str(models_dir.resolve()))
        seen.add(norm)
        roots.append((models_dir, False))
    for r in extra_roots or []:
        if not r or not r.is_dir():
            continue
        try:
            norm = os.path.normcase(str(r.resolve()))
        except OSError:
            norm = os.path.normcase(str(r))
        if norm not in seen:
            seen.add(norm)
            roots.append((r, True))
    return roots


def scan_models_directory(
    models_dir: Path | None,
    gpu_cc: int = 0,
    extra_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Scans primary + read-only fallback roots for valid H3 checkpoints, LoRAs, RefMods, Text Encoders, and VAEs."""
    search_roots = _collect_search_roots(models_dir, extra_roots)
    result: dict[str, Any] = {
        "models_dir": str(models_dir) if models_dir else "",
        "exists": bool(models_dir and models_dir.is_dir()),
        "search_roots": [{"path": str(r), "fallback": fb} for r, fb in search_roots],
        "catalog": [],
        "available_dit": [],
        "incompatible_dit": [],
        "available_loras": [],
        "available_dwd_adapters": [],
        "available_text_encoders": [],
        "available_image_vaes": [],
        "available_refmods": [],
        "core_ready": False,
        "ready_for_image": False,
        "ready_for_video": False,
        "ready_for_swap": False,
        "has_h3_image_dit": False,
        "has_viggle_remake_swap": False,
        "has_viggle_remake_edit": False,
    }
    if not search_roots:
        for item in MODEL_CATALOG:
            entry = dict(item)
            entry["installed"] = False
            entry["matched_file"] = ""
            entry["from_fallback"] = False
            result["catalog"].append(entry)
        return result

    # 1. Inspect catalog entries across primary + fallback roots
    for item in MODEL_CATALOG:
        candidates = [item["filename"]] + list(item.get("alt_filenames", []))
        matched = ""
        matched_fb = False
        for root, is_fb in search_roots:
            cat_dir = root / item["category"]
            for cand in candidates:
                p = cat_dir / cand
                if not p.is_file():
                    continue
                if item["category"] == "diffusion_models":
                    h = inspect_safetensors_header(p, gpu_cc=gpu_cc)
                    if not h["is_tela_compatible"]:
                        continue
                elif item["category"] == "text_encoders":
                    th = inspect_text_encoder_header(p, gpu_cc=gpu_cc)
                    if not th["valid"]:
                        continue
                else:
                    hdr, _ = _read_safetensors_header(p)
                    if hdr is None:
                        continue
                matched = cand
                matched_fb = is_fb
                break
            if matched:
                break
        entry = dict(item)
        entry["installed"] = bool(matched)
        entry["matched_file"] = matched
        entry["from_fallback"] = matched_fb
        result["catalog"].append(entry)

    # 2. Scan diffusion_models across roots (primary overrides fallback by filename)
    seen_dit: set[str] = set()
    for root, is_fb in search_roots:
        dit_dir = root / "diffusion_models"
        if not dit_dir.is_dir():
            continue
        for p in sorted(dit_dir.glob("*.safetensors")):
            key_name = p.name.lower()
            if key_name in seen_dit or p.stat().st_size < 10 * 1024 * 1024:
                continue
            h = inspect_safetensors_header(p, gpu_cc=gpu_cc)
            if not h.get("is_h3_family", False):
                continue
            seen_dit.add(key_name)
            if "viggle" in key_name or "remake" in key_name:
                role = "remake_edit" if "edit" in key_name else "remake_swap"
            elif "ref2va" in key_name or "singularity" in key_name:
                role = "ref2va"
            elif "fl2va" in key_name:
                role = "fl2va"
            elif h.get("is_pdd_image") or "image" in key_name:
                role = "image"
            else:
                role = "general"
            if "runtime_mixed" in key_name and h.get("is_tela_compatible", False):
                h = dict(h)
                h["is_tela_compatible"] = False
                h["reason"] = "混合 runtime 量化底模：comfy_quant 布局与 Tela 不兼容，加载会直接退出"
            rec = {
                "filename": p.name,
                "size_gb": round(p.stat().st_size / (1024**3), 2),
                "role": role,
                "precision": h["precision"],
                "compatible": h["is_tela_compatible"],
                "reason": h["reason"],
                "from_fallback": is_fb,
                "source_root": str(root),
            }
            if rec["compatible"]:
                result["available_dit"].append(rec)
            else:
                result["incompatible_dit"].append(rec)

    prec_order = {"nvfp4": 0, "int4": 1, "int8": 2, "bf16": 3} if gpu_cc >= 120 else {"int4": 0, "int8": 1, "bf16": 2, "nvfp4": 9}
    role_order = {"ref2va": 0, "fl2va": 1, "remake_swap": 2, "remake_edit": 3, "general": 4, "image": 5}
    result["available_dit"].sort(
        key=lambda d: (role_order.get(d["role"], 9), prec_order.get(d["precision"], 9), d["filename"].lower())
    )

    # 3. Scan loras/ (including pi_h3_1_5_4step_adapter/ subfolder!)
    seen_loras: set[str] = set()
    for root, is_fb in search_roots:
        lora_dir = root / "loras"
        if not lora_dir.is_dir():
            continue
        lora_paths = list(sorted(lora_dir.glob("*.safetensors")))
        for sub_adapter in sorted(lora_dir.glob("*pi_h3*/*.safetensors")):
            lora_paths.append(sub_adapter)
        for p in lora_paths:
            rel_name = str(p.relative_to(lora_dir)).replace("\\", "/")
            rel_key = rel_name.lower()
            if rel_key in seen_loras or p.stat().st_size <= 1024 * 1024:
                continue
            lh = inspect_h3_lora_header(p)
            if lh["valid_tela_lora"]:
                seen_loras.add(rel_key)
                rec = {
                    "filename": rel_name,
                    "size_gb": round(p.stat().st_size / (1024**3), 2),
                    "role": lh["role"],
                    "is_dwd_adapter": lh["is_dwd_adapter"],
                    "from_fallback": is_fb,
                }
                result["available_loras"].append(rec)
                if lh["is_dwd_adapter"]:
                    result["available_dwd_adapters"].append(rec)
            elif lh["is_h3_family"] and lh["reason"]:
                seen_loras.add(rel_key)
                result["incompatible_dit"].append({
                    "filename": f"loras/{rel_name}",
                    "size_gb": round(p.stat().st_size / (1024**3), 2),
                    "role": "lora",
                    "precision": "other",
                    "compatible": False,
                    "reason": lh["reason"],
                })
    result["available_loras"].sort(
        key=lambda x: (
            0 if "pika_h3_flex" in x["filename"].lower() else (1 if "fl2v_turbo_8step" in x["filename"].lower() else 2),
            x["filename"].lower(),
        )
    )

    # 4. Scan text_encoders/ (v0.5.1+ supports INT8, INT4 W4A8, NVFP4, NVFP4_AWQ & community variants)
    seen_te: set[str] = set()
    te_labels = {
        "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors": "官方 Qwen3-VL 32B NVFP4 AWQ (50系极速)",
        "qwen3vl_32b_minimax_h3_nvfp4.safetensors": "Qwen3-VL 32B NVFP4 (本地量化)",
        "qwen3vl_32b_minimax_h3_int4.safetensors": "官方 Qwen3-VL 32B INT4 W4A8 (轻量首推)",
        "qwen3vl_32b_minimax_h3_int8_convrot.safetensors": "官方 Qwen3-VL 32B INT8",
    }
    te_prec_order = (
        {"nvfp4_awq": 0, "nvfp4": 1, "w4a8": 2, "int8": 3}
        if gpu_cc >= 120
        else {"w4a8": 0, "int8": 1, "nvfp4_awq": 9, "nvfp4": 9}
    )
    for root, is_fb in search_roots:
        te_dir = root / "text_encoders"
        if not te_dir.is_dir():
            continue
        for p in sorted(te_dir.glob("*.safetensors")):
            te_key = p.name.lower()
            if te_key in seen_te or p.stat().st_size < 100 * 1024 * 1024:
                continue
            th = inspect_text_encoder_header(p, gpu_cc=gpu_cc)
            if th["valid"]:
                seen_te.add(te_key)
                is_official = te_key in te_labels and te_key != "qwen3vl_32b_minimax_h3_nvfp4.safetensors"
                result["available_text_encoders"].append({
                    "filename": p.name,
                    "size_gb": round(p.stat().st_size / (1024**3), 2),
                    "precision": th["precision"],
                    "is_official": is_official,
                    "label": te_labels.get(te_key, p.name),
                    "from_fallback": is_fb,
                })
            elif th["is_h3"] and th["reason"]:
                seen_te.add(te_key)
                result["incompatible_dit"].append({
                    "filename": f"text_encoders/{p.name}",
                    "size_gb": round(p.stat().st_size / (1024**3), 2),
                    "role": "text_encoder",
                    "precision": th.get("precision", "other"),
                    "compatible": False,
                    "reason": th["reason"],
                })
    result["available_text_encoders"].sort(
        key=lambda x: (te_prec_order.get(x["precision"], 8), 0 if x["is_official"] else 1, x["filename"].lower())
    )

    # 5. Scan 2D Image VAEs
    seen_vaes: set[str] = set()
    for root, is_fb in search_roots:
        vae_dir = root / "vae"
        if not vae_dir.is_dir():
            continue
        for fname, label in (
            ("ostris_h3_image_vae_fp16.safetensors", "Ostris 2D Image VAE (推荐去网格)"),
            ("minimax_h3_image_vae_fp16.safetensors", "官方 MiniMax H3 Image 2D VAE"),
        ):
            if fname in seen_vaes:
                continue
            p = vae_dir / fname
            if p.is_file() and _read_safetensors_header(p)[0] is not None:
                seen_vaes.add(fname)
                result["available_image_vaes"].append({
                    "filename": fname,
                    "label": label,
                    "size_gb": round(p.stat().st_size / (1024**3), 2),
                    "from_fallback": is_fb,
                })

    # 6. Scan refmods/ (tela v0.5.1+ reusable latent RefMod modules)
    seen_refmods: set[str] = set()
    for root, is_fb in search_roots:
        rm_dir = root / "refmods"
        if not rm_dir.is_dir():
            continue
        for p in sorted(rm_dir.glob("*.safetensors")):
            rm_key = p.stem.lower()
            if rm_key in seen_refmods:
                continue
            hdr, _ = _read_safetensors_header(p)
            if hdr is None:
                continue
            seen_refmods.add(rm_key)
            meta = hdr.get("__metadata__") if isinstance(hdr.get("__metadata__"), dict) else {}
            keys = [k.lower() for k in hdr.keys() if k != "__metadata__"]
            has_audio = any("audio" in k for k in keys) or str(meta.get("has_audio", "")).lower() in ("1", "true")
            has_visual = any(("image" in k or "video" in k or "visual" in k or "latent" in k) for k in keys) or not has_audio
            result["available_refmods"].append({
                "name": p.stem,
                "filename": p.name,
                "size_mb": round(p.stat().st_size / (1024**2), 2),
                "concept": str(meta.get("concept") or ""),
                "retention": str(meta.get("retention") or ""),
                "label": str(meta.get("name") or p.stem),
                "has_audio": has_audio,
                "has_visual": has_visual,
                "from_fallback": is_fb,
                "source_root": str(root),
            })

    cat_map = {c["id"]: c["installed"] for c in result["catalog"]}
    qwen_ok = len(result["available_text_encoders"]) > 0
    # tela v0.4.6+/v0.5.1 bundles full FP16/F32 encoder inside video_vae_int8_convrot (saves 4.8 GB)
    vid_vae_ok = cat_map.get("video_vae_int8", False)
    audio_vae_ok = cat_map.get("audio_vae_fp32", False)
    core_ready = qwen_ok and vid_vae_ok and audio_vae_ok

    has_any_dit = len(result["available_dit"]) > 0
    has_ref2va_dit = any(d["role"] in ("ref2va", "general", "remake_swap", "remake_edit") for d in result["available_dit"])
    has_h3_image = any(d["role"] == "image" for d in result["available_dit"])
    has_viggle_swap = any(d["role"] == "remake_swap" for d in result["available_dit"])
    has_viggle_edit = any(d["role"] == "remake_edit" for d in result["available_dit"])

    result["core_ready"] = core_ready
    result["has_h3_image_dit"] = has_h3_image
    result["has_viggle_remake_swap"] = has_viggle_swap
    result["has_viggle_remake_edit"] = has_viggle_edit
    # tela Codecs constructor always validates video_vae + audio_vae even for stills!
    result["ready_for_image"] = core_ready and has_any_dit
    result["ready_for_video"] = core_ready and has_any_dit
    result["ready_for_swap"] = core_ready and has_ref2va_dit
    return result
