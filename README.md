<div align="center">

<img src="assets/hero.png" alt="碎片成课 · Scroll2Learn：收藏的内容整理成可以理解的知识" width="100%" />

<h1>碎片成课 · Scroll2Learn</h1>

<p>手机上先收集；有空时，让 AI 沿着作者的推理和例子，帮你把一条或一批内容讲明白。</p>

<p><strong>An Agent Skill for learning from Douyin videos and Xiaohongshu notes.</strong><br />For Codex and Claude Code: real transcripts and note text, relevant image checks, illustrated offline HTML lessons, batch inboxes, topic-based explanations, and opt-in learning alerts.</p>

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-67b99a?style=flat-square" alt="MIT License" /></a>
  <a href="https://github.com/LISAooo1234/scroll2learn-skill/actions/workflows/ci.yml"><img src="https://github.com/LISAooo1234/scroll2learn-skill/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
</p>

<p>
  <a href="#30-秒开始">快速开始</a> ·
  <a href="#安装">安装</a> ·
  <a href="#支持与边界">支持与边界</a>
</p>

</div>

## 刷到时觉得有道理，关掉后却讲不明白

博主讲得很好，你也觉得值得学。但刷手机的那几分钟里，没来得及消化他的推理、例子和背景，手指已经划到了下一条。先收藏起来，过了几天，又积累了一批还没真正理解的内容。

这个 Skill 让你在有空的时候把链接交给 AI。它以作者**实际口播或正文**为依据，顺着作者的讲述解释，用你熟悉的例子补上理解，再通过追问把没想清楚的地方讲透。视频介绍和论文原文可以辅助定位、核验，但不能替代博主真正讲的内容。

Scroll2Learn helps you turn saved knowledge videos, interview write-ups, and fragmented posts into focused learning sessions. Share one link or a batch; the Agent explains the author's reasoning and examples, connects related ideas, and supports follow-up questions. Source access and optional notifications depend on your configured host and permissions.

你可以发来一条，也可以发来这周积累的一批。相关内容会串成一条主线，方便你集中学习、比较观点，然后选择值得深入的部分。它可以安装到 Codex、Claude Code 等能加载 Skill 的 Agent 中。

把碎片化的知识输入，组织成一次能理解、能追问的学习：抖音知识视频、小红书图文面经、批量分享，都围绕你真正想弄懂的问题展开。

## 发来一条，或者一批

| 你交给它的内容 | 它怎么帮你 |
| --- | --- |
| **一条讲得很好的知识视频** | 顺着作者的口播讲清推理和例子，围绕你卡住的地方解释；图表影响理解时再核对对应画面。当前支持抖音网页或本地视频。 |
| **一篇值得回看的图文、面经** | 读小红书正文与有关配图，把题目放回知识背景，讲清机制、适用条件和可能的追问。 |
| **几天或一周积累的一批分享** | 找出共同主题，把观点和例子串起来，形成一次有主线的讲解；不同作者的分歧也会保留来源。 |

<img src="assets/workflow.png" alt="流程插画：手机分享、口播或正文、疑点核对与知识讲解" width="100%" />

正式学习默认交付一份可直接打开的 **HTML 学习页**：正文讲推理，图解展示机制和关系，具体例子帮助理解，并带可展开答案的自测。图、SVG 与样式都嵌在文件里，复制到其他电脑也能离线阅读；原文链接用于核验。你明确需要 Markdown 或 Obsidian 时仍可使用对应格式。

[Docker HTML 教学样例](examples/learning-page/docker.html) 展示了容器与内核的结构对照、镜像变成进程的步骤、具体场景和自测。它是依据官方资料编写的教学补充，不是博主口播实测；下载该 HTML 后可直接用浏览器打开。

你随时可以打断讲解：“这里我没听懂。”“换一个我做项目时会遇到的例子。”“这和上一条视频有什么关系？”

## 30 秒开始

安装后，像平时聊天一样发给 Agent：

```text
用 $scroll2learn 帮我讲懂这条视频。
我最想知道：作者这个例子为什么能说明结论？
<粘贴抖音分享消息或链接>
```

小红书图文可以这样问：

```text
帮我读这篇面经，按知识点归类。
先讲我最容易答不清的地方，再给一个参考答法。
<粘贴小红书原始分享链接>
```

一批内容也可以直接一起发，不用先整理成表格：

```text
这些是我这周积累的分享，先收集去重。
周末我想用 20 分钟学一遍，重点关注 Agent 的记忆和评测。
<粘贴多条分享消息、Markdown 链接或 URL 清单>
```

Codex 可以用 `$scroll2learn` 显式调用；Claude Code 可以用 `/scroll2learn`。也可以直接描述想完成的阅读任务。

## 一批内容，可以怎样学

先看这一批涉及哪些主题，找出能串起主线的内容，再围绕具体例子展开。作者之间有分歧时保留分歧，同一篇论文的多次转述也会明确来源。

<img src="assets/learning-demo.png" alt="学习关联示意：视频与图文连接记忆和检索，落到多服务测试案例；不是平台截图" width="100%" />

<p align="center"><sub>主题学习结果示意，不是抖音或小红书的真实界面截图。</sub></p>

你可以继续问：“这个概念能用我的项目举例吗？”“这些观点分别适用于什么情况？”“出两道题，看看我有没有理解。”

## 可选：有值得学习的新内容，再提醒你

可以为自己已授权的关注更新、新点赞／收藏或指定博主配置检测。先看列表的标题、描述与必要线索；明确值得学习才形成一条提醒，再由你选择要深入讲哪条。首次检查默认只建基线，历史内容不会突然刷屏。

- 没有学习候选，不生成消息正文、不调用发送接口。
- 读取失败不会被当成“没有新增”；候选和错误状态留在本地。
- 同一内容已成功提醒后，换个来源再出现也不会重发。
- 支持宿主当前聊天消费提醒文件；可选通过已配置的 `lark-cli` 推送到明确的飞书用户或会话，默认只预览。

**目前提供的是增量状态、候选筛选协议和通知适配器。** 平台列表读取由具备浏览器能力的 Agent 执行；具体账号、定时宿主与飞书目标需要先配置并验证，不是安装后就自动扫描账号的服务。

AI 客户端可能自带“运行完成”的系统通知，这由宿主控制，不能把它与条件化的学习消息混为一谈。真实启用前要验证空运行通知行为。

配置示意见 [watch-config.example.json](examples/watch-config.example.json)，接入流程见 [learning-watch.md](references/learning-watch.md)。示例默认关闭，不携带任何账号或登录票据。

## 安装

### 使用 skills CLI

```bash
npx skills add LISAooo1234/scroll2learn-skill --skill scroll2learn -g
```

安装工具会让你选择目标 Agent。Node.js 版本与完整参数以 [skills 官方安装说明](https://github.com/vercel-labs/skills#install-a-skill) 为准。

### 手动安装，不需要 Node.js

1. [下载仓库 ZIP](https://github.com/LISAooo1234/scroll2learn-skill/archive/refs/heads/main.zip)，或克隆仓库：

   ```bash
   git clone https://github.com/LISAooo1234/scroll2learn-skill.git
   ```

2. 将整个仓库目录复制到目标 Agent 的 skills 目录，并将文件夹命名为 `scroll2learn`。

   | Agent | 常用用户级位置 |
   | --- | --- |
   | Codex | `~/.agents/skills/scroll2learn/`，或你的 Codex 已配置 skills 目录 |
   | Claude Code | `~/.claude/skills/scroll2learn/` |

3. 确认 `SKILL.md` 位于该文件夹第一层，保留 `scripts/`、`references/`、`assets/` 和 `agents/`，让 Agent 重新发现技能。

安装位置也可参考 [skills 支持的 Agent 列表](https://github.com/vercel-labs/skills/blob/main/docs/agents.md)。

## 轻量运行

**无需安装抖音或小红书桌面 App，也不默认安装平台 CLI。** Agent 需要能访问目标网页；没有浏览器访问能力时，可以提供本地音视频或截图。

| 处理什么 | 按需准备什么 |
| --- | --- |
| 图文正文、链接收集与去重 | 正文可通过网页读取；本地收件脚本只需 Python 标准库。 |
| 音轨提取、对应时间截图 | Python 与 FFmpeg；也可由 `imageio-ffmpeg` 提供 FFmpeg。 |
| HTML 学习页生成 | Python 标准库；图和样式内嵌，无需 Node.js、前端构建或在线 CDN。 |
| 本地口播转录 | 默认 `small` 多语言模型、CPU `int8`；脚本内固定实测兼容的 `faster-whisper` / PyAV 依赖。模型首次下载，后续复用。 |

已有 Python、FFmpeg 或转录环境可以直接复用。使用 `uv` 时，也可以只为当前步骤准备依赖：

```bash
uv run --python 3.12 --with imageio-ffmpeg scripts/video_workflow.py --help
python scripts/transcribe_audio.py --help
```

详细环境与跨机器说明在 [runtime-portability.md](references/runtime-portability.md)。迁移 Skill 不需要携带账号登录态；本地收件箱与缓存也不会自动跨设备同步。

实际转录可直接运行 `uv run --python 3.12 scripts/transcribe_audio.py --audio <音轨.wav> --output-dir <私有输出目录>`，无需手工猜依赖组合。

## 支持与边界

**当前可用**：单篇阅读、指定范围口播、按需看配图或截图、本地缓存、批量入箱去重、主题学习，以及可选的增量候选与通知状态工具。

**后续可选择接入**：Raindrop、Readwise Reader、个人表单或收件机器人，再由定时任务处理已收集内容。需要先选入口并授权，当前项目没有默认开启这些服务或云定时任务。

- 项目不是平台官方工具，不提供“自动抓取账号所有新增点赞”的承诺。
- 以作者正文、真实字幕或机器口播为依据。视频介绍用于定位，论文原文用于核验；只处理部分内容时会说明范围。
- 小红书优先原始单篇分享链接，保留必要参数并串行读取。遇到验证码、浏览器异常或访问限制时停止该路径，由用户正常协助。
- 机器转录可能有错字；数字、术语和关键图表有疑点时回到对应材料核对。
- 真实媒体流程已在 macOS 验证。Windows/Linux 尚未完成真实平台流程的实机验证，能否访问内容也取决于网页和账号状态。

阅读路径见 [web-acquisition.md](references/web-acquisition.md)，批量与可选收件箱见 [batch-learning.md](references/batch-learning.md)。

真实实例中的效果、修复与限制见 [VALIDATION.md](VALIDATION.md)。单元测试通过与真实平台能读取是两件事，报告分别记录。

## 开发与验证

```bash
python -m unittest discover -s tests -v
python -m compileall -q scripts
```

辅助脚本负责本地收件、媒体与片段读取、口播转录、增量状态和通知计划，均可先通过 `--help` 查看接口：

```bash
python scripts/knowledge_inbox.py --help
python scripts/video_workflow.py --help
python scripts/transcribe_audio.py --help
python scripts/watch_state.py --help
python scripts/notification_plan.py --help
```

欢迎通过 [Issues](https://github.com/LISAooo1234/scroll2learn-skill/issues) 反馈真实阅读场景，或提交改进。请用公开示例或脱敏材料复现问题。

## License

[MIT](LICENSE)
