# 更新日志（Changelog）

[English](./CHANGELOG.md) | **简体中文**

本文件记录 **Tela Studio** 的完整版本更新历史。

---

## v0.3.9 (2026-12-06)

- **任务中心双列表（批量任务队列 + 持久化历史）、多策略连跑抽卡与自定义输出路径**：新增独立模块 `studio/task_queue.py` 与顶栏右侧滑出式「任务中心」抽屉，清晰拆分为**批量任务队列**（单 GPU 串行排单、上移/下移、暂停/恢复后续排队、停止当前、清空待跑、`+ 加入队列`、`×1~×10` 连跑配合**随机抽卡 / 递增种子 / 固定同种子**三种策略，以及安全清洗的 `out_name` 自定义子目录文件名与重名 `_1/_2` 顺延）和**历史任务列表**（原子落盘 `studio_task_history.json` 最多 500 条，支持筛选搜索、一键重跑、统一回填工作台修改与批量删除/清空）；系统维护任务与创作渲染严格互斥，`studio_task_history.json` 已加入 `.gitignore`、自动更新保护白名单与打包防泄漏检查。
- **一键「尾帧 → 续拍首帧」（[Issue #6](https://github.com/panxxpan/Tela-H3-Studio/issues/6)）**：新增 `POST /api/extract-last-frame`（严格限定 `outputs/videos` 与 `outputs/swaps` 目录，两级 FFmpeg `-sseof -1.0` + `reverse` 精准抽取严格最后一帧并存为纯 ASCII PNG），在视频舞台、换人对比舞台及历史任务视频行均提供快捷按钮，一键填入下一段视频的起始首帧图（兼容单图与 FL2VA 模式）。
- **默认关闭、强鉴权隔离的独立局域网 MCP 算力服务（`studio/mcp_server.py`）**：WebUI 始终锁死本机 `127.0.0.1`，在「设置」中按需开启独立端口（默认 `17890`，零新增三方依赖）的标准 MCP Streamable HTTP 服务（`POST /mcp` JSON-RPC 2.0），强制 256-bit Bearer Token 鉴权与不停服实时轮换、抗 DNS 重绑定 Host/Origin 校验（兼容 RFC1918 私网与 Tailscale `100.64.0.0/10`）、仅暴露 10 个受控算力工具（彻底禁用设置、API Key、更新、`extra_args` 与任意本地磁盘路径）、提供鉴权产物下载 `/artifacts/...`、按需单端口 `LocalSubnet` 防火墙放行按钮及一键复制 MCP 客户端接入配置 JSON。

---

## v0.3.8 (2026-12-06)

- **修复 Windows `\r\n` 吞日志与 Viggle Remake 运行无日志问题**：彻底修复 `TelaHudParser` 在 Windows 下因 `\r\n` 换行导致吞掉全部 `tela.exe` 普通日志并将 HUD 行清空的致命问题；新增去重阶段/步数里程碑日志（`[Tela] loading / encode / step / decode / done`）同步写入日志框与 `outputs/latest_debug.log`，收到实时状态条时自动展开日志面板（Viggle 加载模型与 6 步采样全程可见），并将 SSE 历史回放限制为最近 450 行避免挤掉 HUD 预览。
- **新增可折叠「提示词复用」面板（临时会话 + 永久收藏双层）**：在视频、换人/Viggle 编辑、超清生图的所有提示词框下方新增紧凑可折叠的「提示词复用」列表，支持点击内容或「填入」一键填充。写过、生成过或 AI 改写过的提示词自动暂存于本轮会话内存（标为「临时」，**未单独保存则下次启动自动清空**）；点击「+ 保存当前」或「保存」后写入 `studio_prompts.json` 永久保留（自动更新与打包白名单隔离保护）。
- **恢复「复制日志」、消除双收起按钮冲突并支持随时回看日志**：恢复任务横幅「复制日志」按钮（拉取 `/api/logs/full` 完整日志并带兼容剪贴板回退）；将易混淆的第二个「收起」更名为「关闭提示条」并修复报错自动展开时的按钮文字同步；在右侧舞台「打开输出目录」旁新增「运行日志」按钮，关闭横幅后仍可随时回看或复制上一次任务日志。
- **全面巡检与体验细节修复**：修复新手模式 Viggle 视频编辑 `@` 素材引用自动补全目标 ID 笔误（`bSwapEditPrompt`）、专业换人 `03` 摘要胶囊时长读取（`durMode`）、专业视频 `04` 摘要胶囊 Sigmas 步数显示、换人防冲突 `applyFixPatch()` 漏写 `steps`、`crf/seed/loraStr/startSec` 填 `0` 或清空的解析回退、画廊改为按 `swaps/videos/images` 分目录各保留最新 24 条（不再被单品类挤掉）、FL2VA 首尾帧新增「清除」按钮、作品回看「复用参数」补全全部核心字段、按 `Esc` 关闭已打开弹窗及异步按钮双语文案恢复。

---

## v0.3.7 (2026-12-06)

- **恢复日志区 24-bit 真彩色实时生成预览（HUD）**：前端完整恢复 `ansiToHtml()` 真彩色渲染器（修复 `v0.3.1` 改版误剥离 `▀` 半块像素 RGB 转义码导致预览变空白/纯色块的问题）与 `#hudStatusBar` 实时单行状态条，调整 `line-height: 1` 消除行缝，并在收到首帧预览时自动展开面板；后端升级为带虚拟屏幕缓冲区的 `TelaHudParser`，正确处理 `tela v0.4.x` 局部单行覆写序列（`\x1b[NA\r...\x1b[NB\r`）与整帧重绘，不再清空已渲染预览画面。
- **`@` 素材引用自动补全与参考图 Lightbox 预览**：在视频生成、视频换人、超清生图的新手/专业提示词框输入 `@` 即可弹出带缩略图的素材引用菜单（`<Picture N>` / `<Video 1>` / `<Audio 1>`），支持方向键筛选、`Enter/Tab` 插入与 `Esc` 取消；所有上传缩略图支持点击弹出全屏灯箱查看大图，并附角落「更换」快捷胶囊。
- **专业模式顶部横向管线条、卡片摘要胶囊折叠与分栏作品墙**：将左侧 `168px` 竖排管线栏改为吸顶横向「管线执行顺序」条，为右侧预览对比舞台释放更大宽度；01–04 卡片支持手风琴折叠且折叠态自动展示关键参数摘要胶囊（底模/流派、素材就绪态、分辨率/步数），提交缺必填项时自动展开定位；作品墙按当前页签（换人/视频/生图）过滤并采用安全 `data-*` 绑定。
- **主页更新精简与独立日志**：GitHub 主页 README 仅展示最新 3 条亮点，完整历史归档至 `CHANGELOG.md` 与 `CHANGELOG.zh-CN.md`。

---

## v0.3.6 (2026-12-06)

- **内置安全自动更新与一键回滚**：启动时异步检查 GitHub Releases 新版本（6 小时本地缓存，离线静默跳过，可在「设置」关闭），有新版时顶栏亮起 `↑ 新版本` 提示胶囊。点击「一键下载并更新重启」自动从 GitHub 下载（支持可选加速前缀）、强制校验官方 SHA-256 + 路径白名单 + Zip-Slip 防穿越、自动备份旧版（保留最近 3 版支持一键回滚），通过 `run_tela.py` 托管进程原子替换程序文件并同端口重启自动刷新，绝不触碰 `studio_config.json`、`bin/`、`presets/` 与 `outputs/`；检测到 `.git/` 仓库或有运行中任务时自动拦截保护。
- **最佳兼容 Tela 引擎提示**：点击顶栏版本号随时核对本机 `bin/tela.exe` 与最佳兼容 Tela 版本（`v0.4.23`，完整功能最低要求 `v0.4.21`）的兼容状态。
- **发版校验清单**：`tools/build_release.py` 发版自动生成 `SHA256SUMS.txt` 与 `update-manifest.json`。

---

## v0.3.5 (2026-12-06)

- **Viggle Remake 6 步换人与视频编辑（`tela >= 0.4.19`）**：换人页新增三段引擎切换（Ref2VA 经典换人 / Viggle 换人 6 步 / Viggle 视频编辑），新手/专业模式同步，支持 `--pins`、`--keyframe-until`、自动 `[guide, sheets]` 排序、`0.38 / 0.57 MP` 档位与 `0.28 MP` 引导提速、帧号范围校验及模型管家第 4 张 Viggle 功能卡。
- **DnA 参考缓存加速（`--ref-cache off | auto | dna`，`tela >= 0.4.9`）**：自动识别 Windows `codec_gazer=false` 并一键引导切换至 `--ref-cache auto`。
- **RTX 50 系 Blackwell 原生 NVFP4 注意力（`--quant attn=fp4`，`tela >= 0.4.11`）**：在专业模式视频与换人开放 `attn=fp4` 并配严格 L0 门禁。
- **无接缝羽化 Video VAE + `int8:bf16` + 4 文件核心包（`tela >= 0.4.16`）**：默认启用羽化 INT8 解码、新增 `int8:bf16`、强拦截已移除 `:tile` 参数，并将 `minimax_h3_video_vae_fp16.safetensors` 移至可选（直省 4.8 GB）。
- **Windows 中文文件名上传修复（[PR #3](https://github.com/panxxpan/Tela-H3-Studio/pull/3)）**：上传文件自动纯 ASCII 化落盘，避免 `ffprobe` / `tela` 路径解析报错。
- **引擎版本门禁与社区稳定性修复**：新增 `run_tela.py` 解决 ComfyUI 便携包 `python_embeded`（`._pth` 隔离模式）启动报错、刷新页面日志 SSE 重连与贴底滚动、任务总耗时、自动 LoRA 白名单防误挂风格 LoRA、`runtime_mixed` 隔离与空描述换人防退回提示词加固。

---

## v0.3.4 (2026-12-05)

- **完整中英双语界面（[PR #2](https://github.com/panxxpan/Tela-H3-Studio/pull/2)）**：顶栏一键切换中文/English 无需重启，配套 `tools/audit_i18n.py` 翻译审计与双语自动化测试。
- **多显卡设备选择（[Issue #1](https://github.com/panxxpan/Tela-H3-Studio/issues/1)）**：支持 `--device N` 切换与 `CUDA_VISIBLE_DEVICES` 对齐。
- **标准化打包与英文主页**：新增 `tools/build_release.py` 及英文主页文档与主界面截图。

---

## v0.3.3 (2026-12-04)

- **L0–L6 防冲突门禁与运行前体检**：实时参数冲突诊断、一键修复与渲染前体检弹窗。
- **单次整段直出与全系 6G–32G+ 按块流式安全线**：无 `||` 时默认整段直出避免剧情重复，设置页新增保守/推荐/激进/自定义 GB 显存安全线。

---

## v0.3.1 (2026-12-05)

- **新手/专业双模式工作台**：统一 6 格推理流派预设、对齐 `tela v0.4.7`、小数秒 `17k+5` 帧网格、真实物理+提交内存防爆评估、SVG `--knots` 编辑器与 ComfyUI JSON 配方导入。
