# Tela Studio v0.3.9

[![多语言支持 / Language Support: English · 简体中文](https://img.shields.io/badge/Language-English%20%7C%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-blue)](#多语言支持--language-support)
[![Release: v0.3.9](https://img.shields.io/badge/Release-v0.3.9-2563EB)](https://github.com/panxxpan/Tela-H3-Studio/releases)
[![最佳兼容引擎: tela v0.4.23](https://img.shields.io/badge/Best%20Engine-tela%20v0.4.23-10B981)](https://github.com/sfumato-ai/tela/releases)

[English](./README.md) | **简体中文** | [完整更新日志](./CHANGELOG.zh-CN.md)

Tela Studio 是 [sfumato-ai/tela](https://github.com/sfumato-ai/tela) 的第三方图形界面。`tela` 是在本机用 MiniMax-H3（Ref2VA / FL2VA / H3-Image）与 Viggle Remake 系列模型生成视频、人物替换、视频编辑与超清图像的纯 C++/CUDA 引擎，Tela Studio 将它封装为简洁的本地工作台，提供**新手模式**与**专业模式**双工作区、**中英文双语一键切换**以及**多显卡设备选择（`--device`）**。

![Tela Studio v0.3.9 主界面](./docs/screenshots/tela-studio-main.png)

> 本仓库仅包含界面层代码：`studio/` 文件夹、`启动Tela创作中台.bat`、双语词典与构建工具。`tela` 主程序、CUDA 运行库和模型权重都不在里面，请按下方步骤准备。本项目为非官方独立作品，与 Sfumato AI 无隶属关系。

---

## 多语言支持 / Language Support

Tela Studio 的**新手模式**和**专业模式**均支持简体中文与英文，覆盖**视频换人、视频生成和超清生图**。

- 在顶部点击 **中文** 或 **English** 即可即时切换，无需重启，默认简体中文。
- 语言偏好保存在当前浏览器（`tela.ui.language`）中，下次打开同一工作台地址时自动恢复。
- 语言切换仅影响界面显示，模型标识、用户提示词、CLI 参数和推理载荷保持完全一致。
- 了解本地化架构、上游更新后的翻译审计流程及添加新语言的方法，请参阅[本地化文档](./docs/I18N.md)。

## 最新更新（v0.3.9）

- **任务中心双列表（批量任务队列 + 历史任务）、连跑抽卡与自定义输出路径**：顶栏新增「任务队列」抽屉入口，清晰分离「批量任务（执行中/排队中、上移下移、暂停恢复排队、`+ 加入队列`、`×1~×10` 随机抽卡 / 递增种子 / 固定同种子、自定义子目录文件名）」与「历史任务（持久化 `studio_task_history.json`、筛选搜索、一键重跑、参数回填、批量删除）」，并与系统下载/更新任务严格互斥隔离。
- **一键「尾帧 → 续拍首帧」（[Issue #6](https://github.com/panxxpan/Tela-H3-Studio/issues/6)）**：在视频舞台、换人对比舞台及历史任务视频行新增尾帧提取按钮，通过两级 FFmpeg 尾段反转精准抽取最后一帧并直接填入下一段视频首帧（兼容单图与 FL2VA 首尾帧模式）。
- **默认关闭、强鉴权隔离的独立局域网 MCP 算力服务**：WebUI 始终锁死本机 `127.0.0.1`，在「设置」中按需开启独立端口（默认 `17890`）MCP 服务供局域网 AI Agent 远程调算力，强制 256-bit Bearer Token 鉴权、抗 DNS 重绑定 Host/Origin 校验、仅开放 10 个受控渲染/队列/尾帧/产物工具（彻底屏蔽设置、API Key、更新、`extra_args` 与任意本地路径）并支持一键复制客户端配置 JSON 与单端口防火墙放行。

> 更多历史更新（含 `v0.3.8` Windows `\r\n` / Viggle 实时日志与提示词复用、`v0.3.7` 真彩色预览 HUD 与 `@` 补全、`v0.3.6` 安全自动更新等）：请查看 **[CHANGELOG.zh-CN.md](./CHANGELOG.zh-CN.md)**（[English Changelog](./CHANGELOG.md)）。

## 需要准备什么

- **系统与显卡**：Windows 10 或 11，NVIDIA 显卡，显存 6GB 起步。`tela` 预编译包面向 `sm_86`、`sm_89`、`sm_120` 架构（RTX 30、40、50 系），多卡主机（如 40 系 + 50 系混插）可直接在界面内指定目标显卡。
- **显卡驱动**：支持 CUDA 12.8 或更高版本（Windows 推荐 `572+` 驱动）。
- **磁盘空间**：预留 45GB 以上空间放模型（4 个核心底座文件直省 4.8 GB）。电脑里已有 ComfyUI 模型的，可在「模型管家」中零空间安全复用（仅硬链接 MiniMax-H3 / Viggle Remake 文件，不污染其他模型）。
- **系统内存**：物理内存不超过 32GB 的电脑，建议把 Windows 虚拟内存设为 45GB–65GB（放在固态硬盘上），界面会自动读取本机真实可用提交内存给出防爆提醒。
- **Python**：Python 3.9 以上。没装也没关系，首次启动会自动下载免安装版 Python 3.12。
- **Tela 引擎**：到 [tela Releases](https://github.com/sfumato-ai/tela/releases) 下载 `tela-windows-x86_64.zip` 并解压。最佳兼容 **tela v0.4.23**（完整功能最低要求 **v0.4.21**；通过自动版本门禁兼容 `v0.4.7+`）。

## 安装

1. 前往 [Releases](https://github.com/panxxpan/Tela-H3-Studio/releases) 下载 `Tela-H3-Studio-v0.3.9.zip`（或点 Code → Download ZIP）并解压。
2. 把 `studio/` 文件夹、`run_tela.py` 和 `启动Tela创作中台.bat` 放进 `tela` 解压目录，与 `bin` 同级：

   ```text
   D:\Tela\
   ├── bin\tela.exe           官方包自带
   ├── assets\                官方包自带
   ├── presets\               官方包自带
   ├── studio\                本仓库
   ├── run_tela.py            本仓库
   └── 启动Tela创作中台.bat    本仓库
   ```

3. 双击 `启动Tela创作中台.bat`。它会自动查找或下载便携 Python、安装界面依赖并打开窗口。工作期间请保持黑色命令行窗口开启。
4. 点击顶部的「模型管家」：
   - **多卡用户**：先在「运行显卡设备 (`--device`)」选中目标显卡，界面会自动按该卡架构给出精度推荐（如 RTX 50 系自动高亮 `NVFP4`）。
   - **已有 ComfyUI**：填入 ComfyUI 目录并点「关联 / 扫描目录」，零空间复用已有 H3 模型。
   - **全新部署**：选择存放目录，按显卡与玩法勾选组合（50 系首选 NVFP4，30/40 系首选 INT4；依托 50 层按块流式机制，小显存同样可选 21GB 魔搭直连原版 INT8），点击「一键下载所选组合」即可自动补齐 CUDA 12 运行库、FFmpeg 与模型。

## 主要功能

- **双工作区互通与 L0–L6 防冲突门禁**：右上角一键切换**新手模式**（三步直出，与专业模式流派实时同步）与**专业模式**（01 流派与底座 → 02 素材剧本 → 03 画布与滑窗 → 04 采样防冲突），内置等宽 6 格推理流派快捷切换（LightX2V 8步 / Pika 6步 / CZX 15步 / 原生 25步 TeaCache / pi-H3 4步 DWD / 自动重置），含 L0–L6 实时防呆拦截与运行前最终参数体检弹窗。
- **多显卡选择与 `CUDA_VISIBLE_DEVICES` 感知**：支持在「模型管家」与「设置」随时切换 CUDA 显卡，自动为 `doctor` / `render` / `quantize` 注入 `--device N`，实时同步该卡的推荐精度与显存安全线。
- **单次整段直出 + 全系显卡按块流式安全线**：视频生成默认**整段一次直出不主动切窗**（避免无 `||` 时剧情重复），显存吃紧时自动按 6G / 8G / 10G / 12G / 16G / 24G / 32G+ 档位注入 `--vram-budget` 50 层按块流式护航（6G–12G 自动配套 `--preload-codecs off`）；右上角「设置」支持手动切换**最低保守 / 推荐安全 / 最高激进 / 自定义 GB** 显存安全线；仅当提示词明确写出 `||` 分段时才按段数精准匹配完整单窗。
- **视频换人与 Viggle Remake 编辑**：同时支持 **Ref2VA 经典换人**与 **Viggle Remake 6 步换人 / 视频编辑**（`--remake on`、`--pins`、`--keyframe-until`、`0.38/0.57 MP` 档位与 `0.28 MP` 引导提速），支持 AI 识别目标与新角色、5 秒试片或完整原片输出、等比居中裁剪不拉伸、并排锁帧与拖拽卷帘实时对比。
- **视频生成**：支持文生/单图、多参（最多 9 图 + 1 视频 + 1 音频）、首尾帧（FL2VA）；提供官方标准比例 × `0.4 / 0.5 / 0.7 / 0.98 / 1.5 / 2.0 MP` 像素档位；支持 `2.5s` 等小数秒自动贴合最近 `17k+5` 帧网格及不限 60 秒的长视频 Context Window 分窗生成；专业模式支持 `v0.4.21` 的 `--ref-cache`、`attn=fp4`、无接缝羽化 `vae-video-dec=int8|int8:bf16`、`--crf`、`--pix-fmt`、`--cuda-graph` 细粒度控制。
- **采样配方与 ComfyUI 导入**：支持手动 `--knots` Sigma 曲线编辑与可视化，并可从 ComfyUI API / 工作流 JSON 中提取高价值画质参数（自动忽略 `strength=0` 绕过节点）并永久保存。
- **超清生图**：默认优先使用原生 **H3-Image**（6 步 PDD 直出 `4MP / 8MP / 16MP`，自动补齐 `--audio none` 与 Ostris 2D 去网格 VAE），仅本机未安装 H3-Image 时才自动向下兼容降级为视频底座出单帧；成图可一键「→ 送去换人」或「→ 送去生视频」。
- **AI 视觉写词辅助（可选）**：点右上角「设置」填写 OpenAI 兼容接口（智谱、DeepSeek、通义、OpenAI、Ollama 等）后，按官方 MiniMax-H3 规范结合目标时长与段数生成提示词（保留原语言台词不附英文重复翻译、默认 `non_diegetic_music: N/A`）；不配置也可离线使用全部渲染功能。

生成的结果保存在 `outputs\` 目录，并附带 `.meta.json` 参数元数据，支持画廊一键回看与复用参数。

## 致谢

感谢社区伙伴与上游项目对 Tela Studio 的贡献与支持：

- **爱鼓捣的大白（微信一群）** — 贡献多项实测稳定性与交互优化并合入 `v0.3.5` 与 `v0.3.7`：`run_tela.py` 解决 ComfyUI 便携包 `._pth` 启动隔离、日志 SSE 重连与贴底滚动、任务总耗时、自动 LoRA 白名单、`runtime_mixed` 隔离、空描述换人防退回提示词、专业模式顶部横向管线条、`@` 素材引用补全、参考图灯箱预览及分栏作品墙思路。
- **[@xiyunyun](https://github.com/xiyunyun)** — 贡献 Windows 上传中文/非 ASCII 文件名纯 ASCII 化修复，彻底避免 `ffprobe` 与 `tela` 路径解析报错（[PR #3](https://github.com/panxxpan/Tela-H3-Studio/pull/3)）。
- **[@aigc-unclejoel](https://github.com/aigc-unclejoel)** — 贡献完整中英文双语界面、本地化自动化测试套件及 `tools/audit_i18n.py` 翻译审计工具（[PR #2](https://github.com/panxxpan/Tela-H3-Studio/pull/2)）。
- **[@jammyjaccy](https://github.com/jammyjaccy)** — 提出并详述多显卡设备选择（`--device`）与 `CUDA_VISIBLE_DEVICES` 需求建议（[Issue #1](https://github.com/panxxpan/Tela-H3-Studio/issues/1)）。
- **[sfumato-ai/tela](https://github.com/sfumato-ai/tela)** — 提供上游原生 C++/CUDA 推理引擎，让本地流畅运行 MiniMax-H3 与 Viggle Remake 成为可能。

## 许可

[Source-Available Community License v1.0](./LICENSE)。个人非商业使用免费；年营收或累计融资达到 100 万美元的组织需要商业授权；再分发要保留协议并注明改动。
