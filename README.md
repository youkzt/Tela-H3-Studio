# Tela Studio v0.4.1

[![Language: English | 简体中文 | 繁體中文](https://img.shields.io/badge/Language-EN%20%7C%20%E7%AE%80%E4%BD%93%20%7C%20%E7%B9%81%E9%AB%94-blue)](#language-support--多语言支持)
[![Release: v0.4.1](https://img.shields.io/badge/Release-v0.4.1-2563EB)](https://github.com/panxxpan/Tela-H3-Studio/releases)
[![Engine: tela v0.5.1](https://img.shields.io/badge/Best%20Engine-tela%20v0.5.1-10B981)](https://github.com/sfumato-ai/tela/releases)

**English** | [简体中文](./README.zh-CN.md) | [Changelog](./CHANGELOG.md)

Tela Studio is an unofficial local web workbench for [sfumato-ai/tela](https://github.com/sfumato-ai/tela). `tela` is a native C++/CUDA CLI engine for running MiniMax-H3 (Ref2VA, FL2VA, H3-Image) and Viggle Remake models locally. Tela Studio wraps it in a clean desktop UI with dedicated **Beginner Mode** and **Pro Mode** workspaces, **Light / Dark Theme** switching, **English / Simplified Chinese / Traditional Chinese**, and **Multi-GPU** selection.

![Tela Studio v0.4.1 Main Interface](./docs/screenshots/tela-studio-main.png)

> This repository contains only the interface layer (`studio/`, `启动Tela创作中台.bat`, localization assets, and tools). The `tela` engine, CUDA runtime libraries, and model weights are not bundled. This project is independent and not affiliated with Sfumato AI.

---

## Language Support / 多语言支持

**English, 简体中文, and 繁體中文** are built into both **Beginner** and **Pro** workspaces across **Character Swap, Video Generation, and High-Resolution Images**.

- Click **简体**, **繁體**, or **EN** in the top bar to switch instantly without restarting.
- Your preference is stored in the browser (`tela.ui.language`) and restored automatically on future visits.
- Switching languages affects presentation only — model identifiers, user prompts, CLI flags, and generation payloads stay 100% identical.
- See the [localization guide](./docs/I18N.md) for the i18n architecture, `tools/audit_i18n.py` maintenance workflow, and adding new languages.

## What's New in v0.4.1

- **Long-Video & Multi-Ref Anti-Repetition Guard (`5s–120s+`)**: Fixed silent `tela.exe` MultiDiffusion context windowing when using 5+ reference images at `15–20s` under `--vram-budget` (explicitly locks single-window `--window-frames` when VRAM allows block streaming), and added automatic `||` multi-beat AI prompt splitting + L4/L5 preflight guards for `>22s` (`30s–120s+`) renders and unexpected runtime window warnings.
- **Beginner Mode Swap Anti-Bleed Softening (`blur_mode`)**: Added the `Source Anti-Bleed Softening` selector to Beginner Mode Swap, cleanly synced with Pro Mode, Ref2VA/Viggle visibility, AI prompt polishing, and `.meta.json` reuse.
- **Global Drag-and-Drop Asset Upload Fix ([Issue #12](https://github.com/panxxpan/Tela-H3-Studio/issues/12))**: Prevented Edge/Chrome from navigating to dropped local files (`file://...`) and wired direct drop-zone uploads with file-type validation (reported by **[@eokoo](https://github.com/eokoo)**).
- **Previously in `v0.4.0`**: Eye-friendly **Light / Dark / Follow System** theme, 4-tab Global Settings, **繁體中文** localization ([PR #11](https://github.com/panxxpan/Tela-H3-Studio/pull/11)), and full `tela v0.5.1` (`ABI v4`) + BtbN GPL FFmpeg `PATH` support.

> Full release history: see **[CHANGELOG.md](./CHANGELOG.md)** ([中文更新日志](./CHANGELOG.zh-CN.md)).

## Requirements

- **OS & GPU**: Windows 10 or 11 with an NVIDIA GPU (6 GB VRAM minimum). Prebuilt `tela` binaries target `sm_86`, `sm_89`, and `sm_120` (RTX 30, 40, and 50 series). Multi-GPU systems (e.g., RTX 40 + RTX 50) are supported via the built-in `--device` selector.
- **Driver**: NVIDIA driver supporting CUDA 12.8+ (`572+` recommended on Windows).
- **Disk Space**: 40 GB+ free space for models (4-bit Qwen3-VL & Viggle INT4 cut footprint roughly in half; existing ComfyUI models can be reused read-only via zero-space discovery in **Settings** / **Models**).
- **System Memory**: On machines with 32 GB RAM or less, set a 45–65 GB Windows page file on SSD. Tela Studio reads real available commit memory and VRAM for live OOM protection.
- **Python**: Python 3.9+ (portable Python 3.12 is downloaded automatically on first launch if missing).
- **Tela Engine**: Download `tela-windows-x86_64.zip` from [tela Releases](https://github.com/sfumato-ai/tela/releases) and extract it. Best compatible with **tela v0.5.1** (backward compatible with `v0.4.7+` via automatic L0 version gating).

## Installation

1. Download `Tela-H3-Studio-v0.4.1.zip` from [Releases](https://github.com/panxxpan/Tela-H3-Studio/releases) (or click **Code → Download ZIP**) and extract it.
2. Copy `studio/`, `run_tela.py`, and `启动Tela创作中台.bat` into your extracted `tela` folder alongside `bin`:

   ```text
   D:\Tela\
   ├── bin\tela.exe           from the official tela release
   ├── assets\                from the official tela release
   ├── presets\               from the official tela release
   ├── studio\                from this repository
   ├── run_tela.py            from this repository
   └── 启动Tela创作中台.bat    from this repository
   ```

3. Double-click `启动Tela创作中台.bat`. Keep the background console window open while using the workbench.
4. Click **Models** (模型管家) in the top bar:
   - **Multi-GPU users**: Pick your preferred GPU from **Active GPU Device (`--device`)** first so precision recommendations (e.g., `NVFP4` on RTX 50 series vs. `INT4` on RTX 30/40 series) match that card.
   - **Existing ComfyUI users**: Point to your ComfyUI models folder and click **Link / Scan** to reuse MiniMax-H3 weights with zero extra disk usage.
   - **Fresh setup**: Pick a model directory, select the features you want, and click **Download Bundle** to automatically set up CUDA 12 runtime libraries, FFmpeg, and model weights.

## Key Features

- **Dual Workspaces & L0–L6 Pipeline Guard**: Seamless sync between **Beginner Mode** and **Pro Mode** (`01 Pipeline & Models → 02 Media & Audio → 03 Canvas & Windowing → 04 Sampling & Checks`), uniform 6-card pipeline presets (LightX2V 8-step, Pika Flex 6-step, CZX 15-step, Native 25-step + TeaCache, pi-H3 4-step DWD, Auto Reset), live conflict diagnostics with one-click fixes, and a mandatory Pre-Flight Check before every render.
- **Multi-GPU Selection & `CUDA_VISIBLE_DEVICES` Support**: Switch GPUs on the fly from **Models** or **Settings**. Automatically passes `--device N` to `tela doctor`, `render`, and `quantize`, and aligns hardware checks, precision recommendations, and VRAM budgets to the selected GPU.
- **Single-Pass Default & Adaptive 6 GB–32 GB+ Block Streaming**: Video generation renders in one continuous pass by default (only splitting into windows when explicit `||` beats are written, avoiding unwanted scene repetition). Adaptive `--vram-budget` 50-layer block streaming protects 6 GB–32 GB+ GPUs (with `--preload-codecs off` on ≤12 GB cards), plus manual **Conservative / Recommended / Aggressive / Custom GB** VRAM safety lines in **Settings**.
- **Character Swap & Viggle Remake Editing**: Supports both **Ref2VA Classic Swap** and **Viggle Remake 6-step Swap / Video Edit** (`--remake on`, `--pins`, `--keyframe-until`, `0.38/0.57 MP` ladder, `0.28 MP` guide speedup), frame-locked side-by-side and draggable curtain comparison, aspect-preserving center crop, 5-second preview or unlimited full-length output, and anti-bleed controls.
- **Video Generation**: Standard T2V/I2V, Multi-Reference (`≤9 images + 1 video + 1 audio`), and First/Last Frame (FL2VA). Official `0.4 / 0.5 / 0.7 / 0.98 / 1.5 / 2.0 MP` resolution ladder, fractional durations (e.g. `2.5s`) snapping to `17k+5` frames, prompt-driven `||` Context Window beat sizing, and `v0.4.21` `--ref-cache`, `attn=fp4`, feathered `vae-video-dec=int8|int8:bf16`, `--crf`, `--pix-fmt`, and `--cuda-graph` controls.
- **Sampling Recipes, ComfyUI Importer & Official H3 AI Prompting**: Interactive SVG `--knots` Sigmas editor, ComfyUI JSON parameter extractor (ignoring bypassed `strength=0` nodes), and optional OpenAI-compatible AI prompt assistant following official MiniMax-H3 formatting (`[Shot 1]`, verbatim `<d>` dialogue, `N/A` default music).
- **16 MP Still Images**: Uses native **H3-Image** by default (6-step PDD with `--audio none` and Ostris 2D Image VAE), gracefully falling back to single-frame video checkpoints only if H3-Image is absent; supports `4 MP / 8 MP / 16 MP` grids and one-click handoff to Swap or Video.

Generated outputs are saved under `outputs/` alongside `.meta.json` parameter snapshots for one-click gallery playback and parameter reuse.

## Acknowledgments

Thank you to the community members and upstream authors who helped shape Tela Studio:

- **[@eokoo](https://github.com/eokoo)** — Reported the global drag-and-drop browser navigation bug fixed in `v0.4.1` ([Issue #12](https://github.com/panxxpan/Tela-H3-Studio/issues/12)).
- **[@BIGWOO](https://github.com/BIGWOO)** — Contributed Traditional Chinese (`繁體中文`) localization support ([PR #11](https://github.com/panxxpan/Tela-H3-Studio/pull/11)).
- **爱鼓捣的大白（微信一群）** — Contributed real-world stability and UX improvements adopted in `v0.3.5` and `v0.3.7`: `run_tela.py` ComfyUI `python_embeded` (`._pth`) fix, SSE log auto-reconnect & smart scrolling, elapsed timer, `is_accel_lora` & `runtime_mixed` guards, empty-description swap prompt hardening, horizontal Pro pipeline rail, `@` reference autocomplete, Lightbox preview, and per-tab gallery filtering.
- **[@xiyunyun](https://github.com/xiyunyun)** — Fixed Windows `ffprobe` / `tela` path issues with non-ASCII / Chinese uploaded filenames ([PR #3](https://github.com/panxxpan/Tela-H3-Studio/pull/3)).
- **[@aigc-unclejoel](https://github.com/aigc-unclejoel)** — Contributed the full Simplified Chinese / English bilingual UI, automated localization tests, and `tools/audit_i18n.py` ([PR #2](https://github.com/panxxpan/Tela-H3-Studio/pull/2)).
- **[@jammyjaccy](https://github.com/jammyjaccy)** — Proposed and detailed the multi-GPU device selection (`--device`) and `CUDA_VISIBLE_DEVICES` workflow ([Issue #1](https://github.com/panxxpan/Tela-H3-Studio/issues/1)).
- **[sfumato-ai/tela](https://github.com/sfumato-ai/tela)** — Built the upstream native C++/CUDA inference engine powering MiniMax-H3 and Viggle Remake.

## License

[Source-Available Community License v1.0](./LICENSE). Free for personal, non-commercial use. Organizations at or above USD 1 million in annual revenue or cumulative funding require a commercial license. Redistributions must retain the license and document modifications.
