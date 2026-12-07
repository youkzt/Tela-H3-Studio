# Changelog

[简体中文](./CHANGELOG.zh-CN.md) | **English**

All notable changes to **Tela Studio** are documented in this file.

---

## v0.4.1 (2026-12-07)

### Fixed & Improved
- **Full-Duration (`5s–120s+`) Multi-Ref Anti-Repetition Fix**:
  - **Root cause**: When `--window-frames` was omitted under `--vram-budget` (either auto-injected on 6–16 GB GPUs or triggered dynamically by 5+ reference images + `15–20s` frames), `tela.exe` silently enabled internal MultiDiffusion context windowing and repeated the single-beat prompt across every window (`using the full prompt for all N windows`).
  - **Fix (`≤22s`)**: Accurately calibrated multi-ref load (`estimate_tela_single_pass_gb`, `resolve_effective_vram_budget_gb`), passed an explicit single-window lock `--window-frames <ceil_17k+5>` whenever block streaming fits safely (eliminating silent engine auto-windowing while preserving `--vram-budget` offloading and keeping multi-video / inpaint / shots untouched), and downgraded optimistic green banners when single-pass VRAM cannot fit.
  - **Fix (`>22s`, `30s–120s+`)**: Updated `_detect_requested_window_beats` & frontend `aiVideoPrompt` to automatically plan progressive `||` beats (`recommend_long_video_beats`, `≤209f` / ~8.7s per window), upgraded L4 `>22s` single-beat renders and oversized windows (`wf > 532f`) to preflight guards with one-click `"AI 按时长自动拆 || 分段"`, and added runtime `TaskManager.log` alerts if `tela.exe` triggers auto-windowing.
- **Beginner Mode Swap Anti-Bleed Softening (`blur_mode`)**: Added the `Source Anti-Bleed Softening` (`原片防残留柔化`) selector into Beginner Mode Swap, kept bidirectionally synchronized with Pro Mode (`syncSwapField`), Ref2VA/Viggle visibility, AI polish payloads, and `.meta.json` preset reuse.
- **Drag-and-Drop Asset Upload Fix ([Issue #12](https://github.com/panxxpan/Tela-H3-Studio/issues/12))**: Prevented global browser `file://` navigation when dragging images, videos, audio, RefMods, or ComfyUI JSON files onto the UI, and bound dashed drop zones directly to `/api/upload` with type validation. Special thanks to **[@eokoo](https://github.com/eokoo)** for reporting Issue #12.

## v0.4.0 (2026-12-07)

- **Full `tela v0.4.22–v0.5.1 (ABI v4)` Feature Integration & Conflict Guards**:
  - **4-bit Qwen3-VL Text Encoders & Local Quantization**: Added `qwen3vl_int4` (14.73 GB W4A8, RTX 30/40/50) and `qwen3vl_nvfp4_awq` (15.69 GB, Blackwell) to **Models**, header inspection (`w4a8`, `nvfp4`, `nvfp4_awq` with `sm_120+` gate), Settings `text_quant` selector (`auto | w4a8 | int4 | int8 | nvfp4a8`), and `text_encoders` support in local INT4/NVFP4 quantization.
  - **Viggle Remake Light Weights & Zero-PNG RefMod**: Added `dit_viggle_remake_swap/edit` `INT4` (`11.78 GB`) and `NVFP4` (`12.83 GB`) checkpoints with automatic precision-matched bundling, and allowed running RefMod (`--refmod`) on Viggle Swap/Edit without raw PNG uploads while enforcing raw-PNG `--pins` count alignment.
  - **Multi-Video Co-Star (`<Video 1..16>`), Video/Still Inpaint + `--facefix` & `--shots` Storyboard**: Added 5-mode Video switcher (`Text/Single`, `Multi-Ref`, `FL2VA`, `Storyboard --shots`, `Inpaint`), 2-mode Image switcher (`Text/Multi-Ref`, `Inpaint / FaceFix`), automatic canvas audio preservation on Video Inpaint, automatic `Ref2VA` + `Pika` routing for Still Inpaint, `warmup[:steps[:carry]]` window blending, and L0–L4 mutual-exclusion checks.
  - **RefMod Module Compiler & ComfyUI Multi-Root Discovery**: Added `POST /api/refmod` modal compiler, `refmods/*.safetensors` scanning, `--gpu-limit` power duty selector, `tela doctor --json` ABI v4 parsing, and MCP schema extensions with bare-name security guards.
- **Latest Full GPL FFmpeg Upgrade & Persistent Windows `PATH`**: Replaced older FFmpeg binaries with the latest `BtbN/FFmpeg-Builds` `win64-gpl` static archive (`ffmpeg`, `ffprobe`, `libx264`, `libx265`, `aac`) via mirrored multi-source streaming extraction and automatic `HKCU\Environment\Path` registration + `WM_SETTINGCHANGE` broadcast.
- **Dark Mode, Tabbed Settings & Traditional Chinese UI ([PR #11](https://github.com/panxxpan/Tela-H3-Studio/pull/11))**: Added an accessible **Light / Dark / Follow System** theme engine with top-bar toggle (`tela.ui.theme`), reorganized the long Global Settings dialog into 4 focused tabs (**Models & VRAM**, **AI & FFmpeg**, **MCP & Theme**, **Updates**), and merged **繁體中文** localization expanded to full `v0.4.0` coverage (`简体 | 繁體 | EN`).
- **Upstream Community Fixes ([Issue #7](https://github.com/panxxpan/Tela-H3-Studio/issues/7), [PR #10](https://github.com/panxxpan/Tela-H3-Studio/pull/10), [PR #11](https://github.com/panxxpan/Tela-H3-Studio/pull/11))**: Fixed `lora_lightx2v_fl2va_8step` primary filename (`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`), added `max_completion_tokens` / `temperature` compatibility across all 4 LLM endpoints, ensured Swap AI prompt expansion placement and video autoplay controls, and added Traditional Chinese localization support (`@BIGWOO`).

---

## v0.3.9 (2026-12-06)

- **Two-List Task Center (`Batch Queue` + `History`), Multi-Draw Seed Modes & Custom Output Subfolders**: Added modular `studio/task_queue.py` and a slide-over **Task Center** drawer (`Queue` pill in the top bar) separating active/queued renders (**Batch Queue**: serial single-GPU worker, move up/down, pause/resume subsequent items, stop active, clear pending, `+ Queue` button, `×1..×10` batch draw with **Random / Incremental / Locked Same Seed** strategies, and optional sanitized `out_name` subfolder naming with `_1/_2` auto-increment) from persisted **History** (`studio_task_history.json`, up to 500 atomic records, filter/search, 1-click rerun, unified parameter refill into workspace, batch delete/clear). System maintenance tasks (`download`, `env_fix`, `quantize`, `update`) stay strictly mutually exclusive from renders, and `studio_task_history.json` is protected in `.gitignore`, `studio/updater.py`, and `tools/build_release.py`.
- **1-Click Last Frame → Next Video Continuation ([Issue #6](https://github.com/panxxpan/Tela-H3-Studio/issues/6))**: Added `POST /api/extract-last-frame` (path-scoped to `outputs/videos` & `outputs/swaps`, two-stage FFmpeg `-sseof -1.0` + `reverse` exact tail extraction to ASCII PNG in `outputs/uploads`) and **Last Frame → Next Clip** buttons in the Video stage, Character Swap stage, and completed History entries (plus MCP tool `extract_last_frame`), loading the extracted frame directly into Video Generation (FL2VA first frame or Single-Image).
- **Hardened Opt-In LAN MCP Compute Server (`studio/mcp_server.py`)**: Keeps the WebUI strictly bound to `127.0.0.1` while adding a disabled-by-default dedicated-port **LAN MCP Compute Server** (`Settings`, default port `17890`, zero new pip dependencies) implementing MCP Streamable HTTP (`POST /mcp` JSON-RPC 2.0) with mandatory 256-bit Bearer Token auth + live rotation, Host/Origin anti-DNS-rebinding validation (RFC1918 + Tailscale `100.64.0.0/10`), 10 strictly whitelisted compute-only tools (`get_capabilities`, `upload_media`, `submit_image`, `submit_video`, `submit_swap`, `extract_last_frame`, `list_queue`, `get_task_status`, `cancel_task`, `list_history` — blocking settings, API keys, updates, `extra_args`, and raw disk paths), authenticated `/artifacts/{kind}/{rel_path}` download, opt-in single-port `LocalSubnet` Windows Firewall controls, and ready-to-paste MCP client config JSON.

---

## v0.3.8 (2026-12-06)

- **Fixed Windows CRLF (`\r\n`) Silent Logs & Viggle Remake Live Progress**: Fixed a Windows line-ending bug in `TelaHudParser` where `\r\n` swallowed normal `tela.exe` log lines and wiped HUD rows to blank strings; added deduplicated phase/step milestone logs (`[Tela] loading / encode / step / decode / done`) into `#termBox` and `outputs/latest_debug.log`, auto-opened `#logPanel` when HUD status ticks arrive (making Viggle Remake model loading and sampling visible), and capped SSE replay to the latest 450 lines so HUD frames are never evicted on reconnect.
- **Compact Collapsible Prompt Reuse Library (`Temp` + `Saved`)**: Added a collapsible **Prompt Reuse** panel under every prompt box (Video, Character Swap / Viggle Edit, and High-Resolution Images) with one-click fill (`Fill` or click text). Drafts and submitted/AI-written prompts auto-save in session memory (`Temp`, automatically cleared on next Tela Studio restart), while explicitly saved prompts (`+ Save Current` / `Save`) persist in `studio_prompts.json` (protected from updates and Git commits).
- **Restored Copy Logs, De-duplicated Task Banner & Reopen Log Button**: Restored the 1-click **Copy Logs** button (`GET /api/logs/full` with clipboard fallback), eliminated the duplicate collapse buttons by changing the dismiss control to **Dismiss** (`关闭提示条`), fixed `#btnToggleLog` label sync on error auto-expand, and added a compact **Run Logs** button beside **Open Outputs** to reopen the last task's logs after dismissing the banner.
- **Workbench Audit & Stability Fixes**: Fixed Beginner Viggle Edit `@` reference autocomplete target ID (`bSwapEditPrompt`), Pro Swap `03` summary pill (`durMode`), Pro Video `04` Sigmas step pill (`N steps (Sigmas)`), Swap `applyFixPatch()` missing `steps`, `0`/empty numeric parsing (`crf`, `seed`, `loraStr`, `startSec`), per-folder gallery retention (up to 24 recent items per tab instead of global 40 truncation), FL2VA first/last frame **Clear** buttons, full `reuseActiveStageMeta()` parameter restoration, `Escape` modal dismissal, and `I18n.sourceText()` button restoration.

---

## v0.3.7 (2026-12-06)

- **Restored Live 24-bit TrueColor Denoising Preview HUD**: Restored the full `ansiToHtml()` 24-bit TrueColor (`38;2;R;G;B` / `48;2;R;G;B`) renderer and live `#hudStatusBar` in the log panel (fixing the `v0.3.1` regression that stripped color codes from `▀` half-block frames), set seamless `line-height: 1`, auto-opens the preview panel on render start unless manually collapsed, and replaced the backend HUD capture loop with a stateful `TelaHudParser` virtual screen buffer that handles `tela v0.4.x` in-place single-row patches (`\x1b[NA\r...\x1b[NB\r`) and full-frame redraws without wiping frames.
- **`@` Media Reference Autocomplete & Lightbox Preview**: Typing `@` in Video, Character Swap, or Image prompts pops up a searchable thumbnail picker (`<Picture N>`, `<Video 1>`, `<Audio 1>`) with keyboard navigation (`↑↓`, `Enter`/`Tab`, `Esc`). Uploaded reference images now support 1-click full-size Lightbox inspection and a corner **Replace** pill.
- **Horizontal Pro Pipeline Rail, Collapsible Summary Cards & Per-Tab Gallery**: Moved the Pro Mode pipeline rail into a sticky top horizontal bar for a wider preview stage, made steps `01–04` collapsible with live collapsed summary pills (model, media status, resolution/steps), auto-expands missing required cards on submit, and filters the gallery cleanly per active tab (`swap` / `video` / `image`) via safe `data-*` bindings.
- **Concise Homepage & Dedicated Changelog**: Kept the README homepage focused on the latest 3 highlights and moved full release history into `CHANGELOG.md` / `CHANGELOG.zh-CN.md`.

---

## v0.3.6 (2026-12-06)

- **Verified Self-Updater & 1-Click Rollback**: Added asynchronous startup update check against GitHub Releases (6-hour local cache, offline-safe, toggleable in **Settings**) with a non-intrusive top-bar pill (`↑ vX.Y.Z`). Clicking **Download, Update & Restart** downloads the release archive (with optional mirror prefix), enforces SHA-256 + path-whitelist + Zip-Slip verification, automatically backs up the previous version (keeping 3 backups for 1-click rollback), atomically applies the update via `run_tela.py` supervisor without touching `studio_config.json`, `bin/`, `presets/`, or `outputs/`, and auto-reloads on the exact same port. Automatically protects `.git/` repos and blocks updates during active tasks.
- **Best-Compatible Tela Engine Hint**: Clickable top-bar version tag opens the Updates & Compatibility modal comparing local `bin/tela.exe` against the release's verified best-compatible Tela version (`v0.4.23`, minimum `v0.4.21` for full features).
- **Release Sidecars**: `tools/build_release.py` now generates `SHA256SUMS.txt` and `update-manifest.json` alongside every release zip.

---

## v0.3.5 (2026-12-06)

- **Viggle Remake 6-Step Swap & Video Editing (`tela >= 0.4.19`)**: Added 3-way swap/edit engine switcher (**Ref2VA Classic Swap** / **Viggle Swap (6-Step)** / **Viggle Video Edit**) synced across Beginner and Pro modes, with `--pins`, `--keyframe-until`, automatic `[guide, sheets]` ordering, `0.38 / 0.57 MP` ladder + `0.28 MP` guide speedup, live frame-range validation, and optional 4th **Viggle Remake** card in **Models**.
- **DnA Reference KV Cache (`--ref-cache off | auto | dna`, `tela >= 0.4.9`)**: Stacks with Spark-H3; detects Windows `codec_gazer=false` and offers a 1-click switch from `--ref-tokens codec` to `--ref-cache auto`.
- **Blackwell Native NVFP4 Attention (`--quant attn=fp4`, `tela >= 0.4.11`)**: Exposed RTX 50 series (`sm_120+`) NVFP4 Dense + Spark attention in Pro Video & Pro Swap with strict L0 gating.
- **Feathered Seamless Video VAE + `int8:bf16` + 4-File Core (`tela >= 0.4.16`)**: Default feathered `vae-video-dec=int8`, opt-in `int8:bf16`, hard-block on removed `:tile` flags, and moved `minimax_h3_video_vae_fp16.safetensors` to optional (saves 4.8 GB).
- **Windows ASCII Upload Filenames ([PR #3](https://github.com/panxxpan/Tela-H3-Studio/pull/3))**: Normalizes uploaded media filenames to ASCII + 6-hex nonce to prevent `ffprobe` / `tela` failures on non-ASCII paths.
- **Engine Version Gating & Community Stability Fixes**: Added `run_tela.py` for ComfyUI portable `python_embeded` (`._pth` isolated mode), SSE log auto-reconnect & smart scrolling, task elapsed timer, `is_accel_lora` style-LoRA guard, `runtime_mixed` checkpoint filtering, and empty-description anti-revert swap prompt hardening.

---

## v0.3.4 (2026-12-05)

- **Full English / Simplified Chinese Bilingual UI ([PR #2](https://github.com/panxxpan/Tela-H3-Studio/pull/2))**: Instant language switching in the top bar without restarting, automated localization audit (`tools/audit_i18n.py`), and bilingual test suite.
- **Multi-GPU Device Selection ([Issue #1](https://github.com/panxxpan/Tela-H3-Studio/issues/1))**: `--device N` selection in **Models** and **Settings** with `CUDA_VISIBLE_DEVICES` awareness, aligning hardware checks, precision recommendations, and VRAM budgets to the selected GPU.
- **Reproducible Release Packager**: Added `tools/build_release.py` and English homepage README with main UI screenshot.

---

## v0.3.3 (2026-12-04)

- **L0–L6 Pipeline Conflict Guard & Pre-Flight Check**: Real-time diagnostics with one-click fixes and mandatory pre-flight verification before every render.
- **Single-Pass Default & Adaptive 6 GB–32 GB+ Block Streaming**: Video generation renders in one continuous pass unless explicit `||` beats are written; added manual **Conservative / Recommended / Aggressive / Custom GB** VRAM safety lines in **Settings**.

---

## v0.3.1 (2026-12-05)

- **Dual-Mode Workbench (Beginner + Pro)**: Unified 6-card inference presets, `tela v0.4.7` alignment, fractional duration grid (`17k+5`), real physical + commit memory OOM guard, SVG `--knots` editor, and ComfyUI JSON recipe importer.
