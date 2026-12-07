# 跨机器运行与可选 CLI

复制整个 Skill 目录到目标 Agent 的 skills 根目录，文件夹名为 scroll2learn；从 scroll2learn-skill 仓库 ZIP 解压后需将安装文件夹命名为 scroll2learn。Codex 使用已配置的 skills 目录，常见位置包括 ~/.agents/skills 或 ~/.codex/skills。不要只复制 SKILL.md，不需携带本机媒体、模型缓存和登录态。

获取层可替换：目标宿主有浏览器控制能力就读网页，没有也可使用本地音视频/截图。账号列表在目标机器正常登录，不复制凭据。图文正文阅读不需要 ASR、FFmpeg、App 或 CLI。

## 学习页的跨机器阅读

学习产物默认是单文件 learning-page.html，图片、SVG 与样式已嵌入。可以通过用户选择的文件传输方式复制到其他电脑，再用普通浏览器打开；离线阅读无需 App、Python、HTTP 服务器或账号。核验原始分享链接时才需要联网，平台是否允许打开仍取决于权限与访问状态。

生成页面只需 Python 标准库，安装 Skill 时须保留 assets/learning-page.html 模板和 scripts/render_learning_page.py。HTML 可以独立迁移，但重生成/追问仍需原始材料或原机器缓存；不把成品页当成全文口播。

## 音视频环境

辅助媒体脚本 Python 3.9+；ASR 建议 Python 3.12。FFmpeg 优先 PATH，其次 imageio-ffmpeg，或 --ffmpeg 指定已有路径。ASR 默认 faster-whisper small 多语言模型、CPU int8、beam 1、VAD，支持模型缓存/本地 CTranslate2 目录；不承诺未实测速度。

有 uv 时按需运行，后续复用环境：

```text
uv run --python 3.12 --with imageio-ffmpeg <skill-dir>/scripts/video_workflow.py --help
python <skill-dir>/scripts/transcribe_audio.py --help
```

适用于这些依赖支持的 macOS/Linux/Windows 平台；PowerShell 用引号包住有空格的路径，不照搬 Bash 换行符。没有 uv 则用已有 Python 虚拟环境安装同名依赖，或已有本地 ASR。遵守宿主安装权限和公司软件策略；不能下载依赖时可在别的机器生成时间戳文本再带过来。

第一次按模型名会下载模型，以后复用；--model 可指定本地 CTranslate2 模型离线运行。HF Transformers 的 model.safetensors 目录不能直接当 CTranslate2 模型。使用已有可信镜像/模型，不反复重下。可替换已配置、实测可用的更快本地后端。大模型只用于确有必要的难词/低质量段，不作为每条视频默认依赖。

ASR脚本带PEP 723依赖约束，使用 `uv run --python 3.12 <skill-dir>/scripts/transcribe_audio.py ...` 自动准备已实测组合 `faster-whisper==1.2.1` 和 `av>=11,<17`。2026-12-06实测未约束PyAV 19会报metadata_errors错误，因此不再推荐只加--with faster-whisper。普通Python环境需安装同样约束；不兼容会在模型加载前提示。PCM16/16k单声道WAV直接传数组，不通过文件解码接口。

## 操作示例

以 --help 为准。媒体 URL 须来自实际内容页已观察资源，也可以用本地文件；从 ingest 输出取 cache_dir/audio.wav。

```text
uv run --python 3.12 --with imageio-ffmpeg <skill-dir>/scripts/video_workflow.py ingest <ID> --platform douyin --audio-file <已有音轨>
uv run --python 3.12 <skill-dir>/scripts/transcribe_audio.py --audio <cache-dir>/audio.wav --output-dir <cache-dir>/asr-end --start 878 --end 998
python <skill-dir>/scripts/video_workflow.py outline <cache-dir>/asr-end/transcript.json
python <skill-dir>/scripts/video_workflow.py read <cache-dir>/asr-end/transcript.json --start 878 --end 998
```

时间来自实际视频，不照搬例子。通篇梳理时省略 ASR 范围，全文仍留在文件按索引读。多个局部范围用不同 output-dir，不能覆盖后称整片。小红书默认图文不执行这段；明确视频才用 --platform xiaohongshu。

read 默认按约2000字文本预算读取，短ASR句子不会因只有12段预算而被提前截断；若truncated为true，用next_offset继续同一稳定范围。ingest校验缓存SHA，显式--refresh可替换所提供媒体；截图文件按视频SHA区分，避免刷新后复用旧画面。

可选 --hotwords 仅传标题/实际材料已确定的少量术语，不传整段预期答案。它只能部分减少同音字错误，不替代关键数字/公式/术语的核验；不同提示分别缓存，默认无提示兼容已有同版本缓存。

## 可选：抖音官方 CLI

只有用户要用当前真正支持的官方账号接口时才安装/使用；主讲解流程不依赖它。先看已有 --help，再判断是否适用。

可信入口：[官方安装指南](https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md)。macOS/Linux 下载该指南引用的 install.sh，读取后按宿主权限执行；Windows 用同目录 install.ps1 按指南运行。安装器选架构并校验版本化包，不能跳过校验或覆盖用户维护的同名 Skill。

默认 CLI 在 ~/.local/bin/douyin-open-cli，官方 Skill 在 ~/.agents/skills/douyin-open-cli；Windows 用指南的用户应用目录。官方二维码登录与浏览器会话分别判断，用户扫码，本 Skill 不读取或迁移认证文件。
