<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner_cn.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/banner_cn.svg" />
  <img alt="WakeMe — 全网盯梢情报官 Agent" src="assets/banner_cn.png" width="100%" />
</picture>

<br />

[English](README.md) · **简体中文** · [📖 保姆级中文用户手册](docs/USER_GUIDE_CN.md) · [📖 User Guide (EN)](docs/USER_GUIDE.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg?style=flat-square)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-06B6D4.svg?style=flat-square)](pyproject.toml)
[![MCP Ready](https://img.shields.io/badge/MCP-原生接入-8B5CF6.svg?style=flat-square)](#-mcp-接入与-openaimcpfs-沙盒原生兼容)
[![Local First](https://img.shields.io/badge/隐私安全-本地优先%20%26%20自带Key-F59E0B.svg?style=flat-square)](#-安全与隐私设计)

<h3>说一句人话，7×24 小时帮你盯紧全网动态。<br />过滤 95% 噪音，只在真正发生重要变化时叫醒你。</h3>

</div>

---

## 为什么做 WakeMe？

传统 RSS、网页变动监控工具和自己写的定时爬虫，最大的问题不是“抓不到”，而是**噪音太吵**——页脚年份变了、广告横幅换了、时间戳跳了一秒、CSS 改了个类名，一天弹几十条垃圾提醒，不出三天你就会把它彻底静音。

**WakeMe（全网盯梢情报官）** 用**双层情报漏斗**彻底解决通知疲劳：

<p align="center">
  <img alt="传统爬虫噪音轰炸 vs WakeMe 语义去噪" src="assets/comparison_cn.svg" width="100%" />
</p>

- **没实质变化 = 0 Token 消耗**：L1 结构化 Diff 门控自动剥离页脚/导航/广告、动态时间戳、相对时间、CSRF 随机串和空白排版抖动；页面无实质变化直接静默跳过，**一分钱大模型费用都不花**。
- **懂你意图的语义情报官**：只有发生真正变化时，才唤醒 L2 大模型结合你的自然语言盯梢目标进行研判，直接输出结构化简报：**紧急度 · 核心摘要 · 为什么重要 · 建议行动 · 原文证据**。
- **零 API Key 也能开箱即用**：不仅内置离线启发式引擎，更支持**直接复用本机已登录的 AI CLI 订阅**（Claude Code / Codex / Gemini / 通义 Qwen Code / Kimi / iFlow / CodeBuddy / OpenCode / Grok），以及国内外 **14 个 API 预设**一键环境变量接入。
- **为 Agent 时代而生**：自带支持 **EN / 中文一键切换**的雷达 **Web 监控大屏**（`wakeme ui`）和**零依赖 stdio MCP Server**（`wakeme mcp`），一行配置接入 Claude Code、Codex、Antigravity、Cursor 或 OpenClaw。

---

## 架构设计：双层情报漏斗

<p align="center">
  <img alt="WakeMe 双层情报漏斗架构图" src="assets/architecture_cn.svg" width="100%" />
</p>

| 层级 | 核心职责 | Token 消耗 |
| :--- | :--- | :---: |
| **多源抓取器** | 通用网页（自动去噪）、GitHub Releases/Tags、Hacker News、Reddit、X（Twitter）账号、RSS/Atom、本地文件 | `0` |
| **L1 结构化门控** | 清洗时间戳 / 相对时间 / CSRF 哈希 / 空白抖动，提取价格、版本号与数量信号，计算指纹与 Diff | `0`（拦掉 ~95% 噪音） |
| **L2 语义研判 Agent** | 兼容 OpenAI / Claude / DeepSeek / Ollama（自带 Key）或离线启发式引擎，过滤水贴并输出结构化 JSON 情报 | 仅实质变动时调用 |
| **触达与控制平面** | 本机桌面弹窗、ntfy、Bark、微信（Server酱）、飞书（支持加签）、钉钉（支持加签）、Telegram、Slack、Discord、通用 Webhook、终端卡片、Markdown 日报、Web 雷达大屏、MCP | `0` |

---

## 30 秒快速上手

> 📖 **不会用命令行、想一步步跟着点？** 直接看 **[保姆级中文用户手册](docs/USER_GUIDE_CN.md)** · **[English User Guide](docs/USER_GUIDE.md)**。

```bash
git clone https://github.com/SongqiZhou/wakeme.git
cd wakeme
pip install -e .
```

### 不想用终端？双击即可

打开 [`launchers/`](launchers) 文件夹，双击对应系统的文件。首次运行会自动安装 WakeMe（需要 Python 3.10+），随后浏览器自动打开控制台，其余的在 **⚙ 设置** 里点选完成。

| 系统 | 双击 / 启动方式 |
| :--- | :--- |
| macOS | `launchers/start_wakeme.command` *（若通过浏览器下载 ZIP 被系统拦截：系统设置 → 隐私与安全性 → 仍要打开；或在终端运行 `bash launchers/start_wakeme.sh` 免弹窗）* |
| Windows | `launchers/start_wakeme.bat` *（若出现蓝屏保护提示：更多信息 → 仍要运行）* |
| Linux | `launchers/start_wakeme.sh` *（右键属性允许作为程序执行，或运行 `bash launchers/start_wakeme.sh`）* |

### 1. 先打个招呼，再让向导帮你配好

```bash
wakeme          # 欢迎卡片：当前大脑、监控数与告警数，外加 4 条可直接复制的下一步命令
wakeme init     # 3 个问题 · 每一步直接回车即可采用推荐默认值
```

`wakeme init` 会依次带你完成：

1. **🧠 选大脑**：自动检测你已登录的**零 API Key 本地 AI CLI**（Claude Code、Codex、Gemini、通义 Qwen Code、Kimi、心流 iFlow、腾讯 CodeBuddy、OpenCode、Grok）以及环境变量里已有的 API Key；也可以选任意 API 预设：DeepSeek / 通义千问 / Kimi / 智谱 GLM / OpenAI / Anthropic / Grok / Gemini……（粘贴 Key，输入不回显）、本地 Ollama，或离线启发式判官。
2. **📣 选叫醒方式**：终端 + 每日 Markdown 简报，或追加飞书 / 钉钉 / Telegram / Slack / Discord。
3. **🌱 种一个入门监控**（可选）：`hn-ai` 或 `github-releases`。

向导会写出一份带注释的 `~/.wakeme/config.yaml`，文件权限为 **`600`**（可能包含密钥），覆盖旧配置前自动保留 `.bak` 备份。需要自动化？`wakeme init --yes` 不问任何问题，直接写出干净的默认配置。

### 2. 一条命令体验 3 秒钟完整 Demo（无需 API Key）

```bash
wakeme demo
```

演示会在临时沙盒中实时跑完三步：
1. **基线采集**：抓取模拟竞品定价与更新日志页；
2. **注入 7 类常见噪音**（时间戳、在线人数、相对时间、CSRF token、版权年份、空白重排等）→ **被 L1 门控直接拦截（0 Token 消耗）**；
3. **真实变化发生（Pro 套餐 $99 → $49 五折降价 + v2.0.0 大版本发布）** → **穿过 L1 → 输出 `HIGH` 级结构化情报简报卡片**。

### 3. 部署盯梢任务：用模板，或用一句人话

不想写提示词？直接从精选模板开始：

```bash
wakeme templates --lang zh                                  # 浏览全部入门模板（中文说明）
wakeme add --template hn-ai                                 # Hacker News 上 100+ 分的 AI Agent 热帖
wakeme add --template github-releases --url astral-sh/uv    # 任意仓库的重要发版
wakeme add --template price-drop --url https://linear.app/pricing
```

| 模板 | 盯什么 | 默认目标 | 频率 |
| :--- | :--- | :--- | :---: |
| `github-releases` | 大版本、破坏性变更、安全修复 | `github://openai/codex` | 30 分钟 |
| `hn-ai` | Hacker News 上高价值的 AI / Agent 发布 | `hn://search?q=ai+agent&points=100` | 2 小时 |
| `price-drop` | 降价、涨价、新增或下架套餐 | 你的定价页（`--url`） | 6 小时 |
| `job-radar` | 招聘页出现的新工程类职位 | 你的招聘页（`--url`） | 1 天 |
| `rss-digest` | 技术博客的重磅文章，小更新自动过滤 | `https://github.blog/feed/` | 6 小时 |

每个模板都支持 `--url`、`--interval 30m`、`--channel feishu`，也可以把你自己的描述作为第一个参数。更喜欢自己写？一句话就行：

```bash
wakeme add "盯紧 github://openai/codex 发新版本叫醒我"
wakeme add "盯紧 hn://search?q=ai+agents&points=100 有重磅开源发布就提醒，每1小时一次"
wakeme add "盯紧 https://example.com/pricing 只要降价或推出新套餐就发飞书，每30分钟一次"
```

**盯住一个 X（Twitter）账号**：写 `x://@OpenAI`、`https://x.com/OpenAI` 或 `https://twitter.com/OpenAI` 都可以：

```bash
wakeme add "盯紧 x://@OpenAI，宣布新模型就叫醒我，每1小时一次"
```

X 没有公开的订阅源，所以要先选一种数据来源，在 **⚙ 设置 → 叫醒渠道与信息源** 里填写，或设置环境变量。WakeMe 不会去爬 x.com 网页。两种都配置时，优先使用官方 API。

| 来源 | 配置 | 说明 |
| :--- | :--- | :--- |
| RSS 桥 | `WAKEME_X_RSS_BASE=https://rsshub.example.com` | 自己部署的 [RSSHub](https://docs.rsshub.app/zh/)，或你信任的 Nitter 站点。其他地址格式可写成 `https://host/{username}/rss` |
| 官方 X API v2 | `X_BEARER_TOKEN=...` | 需要 X 开发者账号，X 会按自己的价目表对读取收费 |

点赞数和转发数不参与比对，因此不会触发提醒。

忘了写 URL？WakeMe 会直接告诉你该补什么，而不是甩给你一屏报错堆栈。

### 4. 单次巡检 / 7×24 守护 / 打开雷达 Web 大屏

```bash
wakeme run                 # 立即巡检一次
wakeme daemon              # 启动 7×24 小时后台自动盯梢
wakeme alerts              # 查看历史情报简报
wakeme status              # 查看巡检统计与 L1 省下的 Token 数
wakeme ui                  # 启动雷达 Web 控制台 http://127.0.0.1:8765
```

也可以一键导入预置盯梢模板 [`examples/watches.example.yaml`](examples/watches.example.yaml)：

```bash
wakeme import examples/watches.example.yaml
```

### 雷达 Web 大屏：点一下就能看到效果

`wakeme ui` 在本机启动一个单文件、零 CDN 依赖的控制台：

- **▶ 一键体验 Demo**：直接在你的控制台里跑完离线三步演示，KPI、监控舰队和实时情报流立刻亮起：采集基线 → L1 以 0 Token 拦截噪音 → `$99 → $49` 降价 + `v2.0.0` 被标记为 **HIGH**。重复点击只会替换上一次的演示数据，演示监控跑完后自动暂停。
- **快速开始预设**：位于「部署新监控」下方，点一下就填好描述、URL 和检查频率。在任意监控上点 **★ 收藏** 即可存为预设，点 **+ 添加常用** 可以自己写，点 **×** 可以移除任何一个（包括内置的）。**恢复默认** 会找回内置预设，你自己的会保留。
- **💬 问情报官**：就全部监控和最近的提醒提问；点提醒卡片上的 **追问详情**，则围绕那一条提醒对话，自带完整差异和页面的最新存档。由当前大脑作答；没有连接大脑时，会直接摘录本地存档里的相关内容。对话按提醒分别保存在本地，点 **清空** 即可删除。
- **🧠 大脑状态胶囊**：显示当前大脑（`Heuristic` / `Claude CLI` / `DeepSeek`……），点开即可看到本机检测到的所有 CLI 与 API 预设，并附可一键复制的切换命令；只展示可用状态，绝不返回任何密钥。
- **⚙ 设置中心**：全程无需终端。改动保存到 `~/.wakeme/config.yaml`（权限 `600`，旧版本保留为 `.bak`）并在控制台里立即生效，无需重启（单独运行的 `wakeme daemon` 会在启动时读取）：
  - **💻 本地免 Key CLI**：一眼看清 10 个 CLI 是否已安装、已登录。没装？点 **一键安装** 即可，实时显示进度，全程无需终端（基于 npm 的 CLI 需先装 [Node.js](https://nodejs.org/)）。Claude Code、Codex、Kimi 可直接在页面内登录（官方登录链接 + 设备码）；Gemini、Qwen Code、iFlow、CodeBuddy、OpenCode、Grok 提供分步指引。
  - **🌐 大模型 API 配置**：14 家预设任选，粘贴 Key、选模型、**测试连通**、**保存并生效**。
  - **🔔 叫醒渠道与信息源**：最简单的排在最前：本机桌面弹窗、ntfy、Bark、微信，然后是飞书、钉钉、Telegram、Slack、Discord、通用 Webhook、Markdown。每个渠道都有 **开关**、简短的获取步骤和 **发送测试**。关闭渠道不会删除已保存的地址和密钥。新建的监控会自动使用已配置的渠道，已有监控保持原样。X（Twitter）的数据来源也在这里配置。
- **EN | 中文**、**浅色 / 深色主题** 一键切换（默认浅色，按浏览器记忆）；所有接口数据都以纯文本渲染，不拼接 HTML。

---

## 配置模型（自带 Key / 本地模型）与通知渠道

**14 个 API 预设 + 10 个本地 AI CLI。** **一个环境变量即可接入一家模型**（Base URL 与默认模型自动补全），也可以**零 API Key** 直接复用你已登录的本地 AI CLI（Claude Code、Codex、Gemini CLI、通义 Qwen Code、Kimi CLI、心流 iFlow、腾讯 CodeBuddy、OpenCode、Grok CLI）。国内模型全部内置预设：**DeepSeek、通义千问、Kimi、智谱 GLM、MiniMax、豆包、硅基流动**；海外另有 **OpenAI、Anthropic、xAI Grok、Google Gemini、OpenRouter、Groq**。不想记这些？运行 `wakeme init` 按向导选择即可：

```bash
wakeme providers                           # 一览当前大脑、全部预设、本机已安装的 AI CLI

export DEEPSEEK_API_KEY="sk-..."           # DeepSeek 深度求索 → deepseek-chat
export DASHSCOPE_API_KEY="sk-..."          # 通义千问 DashScope → qwen-plus
export MOONSHOT_API_KEY="sk-..."           # Kimi 月之暗面 → moonshot-v1-8k（也可用 KIMI_API_KEY）
export ZHIPU_API_KEY="..."                 # 智谱 GLM → glm-4-flash
export MINIMAX_API_KEY="..."               # MiniMax → MiniMax-Text-01
export ARK_API_KEY="..."                   # 豆包 · 火山方舟 → doubao-1-5-pro-32k
export SILICONFLOW_API_KEY="sk-..."        # 硅基流动 → Qwen/Qwen2.5-72B-Instruct
export OPENAI_API_KEY="sk-..."             # 或 OpenAI / ANTHROPIC_API_KEY（Claude）
export XAI_API_KEY="xai-..."               # xAI Grok → grok-4.3（也可用 GROK_API_KEY）
export GEMINI_API_KEY="..."                # Google Gemini → gemini-3.5-flash-lite（也可用 GOOGLE_API_KEY）
export OPENROUTER_API_KEY="sk-or-..."      # OpenRouter → anthropic/claude-sonnet-4.5
export GROQ_API_KEY="gsk_..."              # Groq → openai/gpt-oss-120b
export WAKEME_LLM_MODEL="..."              # 可选：覆盖当前提供方的模型

# 零 API Key：一个参数切换大脑（子进程调用 + 超时保护，不经过 shell）
wakeme --provider qwen-cli run             # 也支持 claude-cli / codex-cli / kimi-cli / iflow-cli / codebuddy-cli / gemini-cli / opencode-cli / grok-cli
wakeme --provider ollama run               # 本地 Ollama，无需 Key
```

本地 CLI 只有在你显式指定时才会被调用（`--provider` / `WAKEME_LLM_PROVIDER` / `llm.provider`）。`provider: auto` 默认不会启动任何子进程，需要时可设置 `WAKEME_CLI_AUTO=1` 开启。CLI 失败或超时会自动回退到离线启发式判官。完整示例见 [`examples/config.example.yaml`](examples/config.example.yaml)。

```bash
# 最简单的渠道（可多选组合）
export WAKEME_DESKTOP=1                                   # 本机桌面弹窗，无需其他配置
export NTFY_TOPIC="wakeme-mysecret99"                     # ntfy App（苹果 / 安卓），免注册
export BARK_URL="https://api.day.app/你的key"             # Bark App（iPhone）
export SERVERCHAN_SENDKEY="SCT..."                        # 微信推送（Server酱）

# 团队聊天工具
export FEISHU_WEBHOOK_URL="https://open.feishu.cn/open-apis/bot/v2/hook/..."
export DINGTALK_WEBHOOK_URL="https://oapi.dingtalk.com/robot/send?access_token=..."
export TELEGRAM_BOT_TOKEN="123456:ABC..."
export TELEGRAM_CHAT_ID="987654321"
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
```

ntfy 的主题名称请起得别人猜不到：知道名称的人都能看到你的提醒。使用自建服务器或受保护的主题时，再设置 `NTFY_SERVER` 和 `NTFY_TOKEN`。

桌面弹窗在 macOS 上使用 `osascript`，Linux 上使用 `notify-send`，Windows 上使用 PowerShell，并显示在运行 WakeMe 的那台电脑上。

想暂停某个渠道又保留配置？在 ⚙ 设置里关掉它的开关，或在配置文件里写 `channels.disabled_channels: [slack]`。

所有触发的情报同时支持按日期归档为本地 Markdown 简报（`briefings/YYYY-MM-DD.md`）。

---

## MCP 接入与 `openai/mcpfs` 沙盒原生兼容

内置零外部依赖的 stdio JSON-RPC 2.0 MCP Server，直接暴露 **5 个标准工具**（`add_watch`、`list_watches`、`run_check`、`list_alerts`、`get_status`）、**4 个只读 MCP 资源**（`wakeme://alerts/latest.md`、`alerts/latest.json`、`watches.json`、`status.json`），并在仓库根目录提供标准 [`SKILL.md`](SKILL.md)：

```json
{
  "mcpServers": {
    "wakeme": {
      "command": "wakeme",
      "args": ["mcp"]
    }
  }
}
```

偏好 Shell 的 Agent 也可以读取 [`SKILL.md`](SKILL.md)，直接调用 `wakeme templates --json` / `wakeme add --template …`。配置后你可以直接对 **Claude Code / Codex / Antigravity / Cursor / OpenClaw** 说：
> *“帮我用 WakeMe 盯紧 `github://anthropics/claude-code`，顺便查一下今天有没有高优先级的情报。”*

**原生适配 [`openai/mcpfs`](https://github.com/openai/mcpfs) 文件系统沙盒：**
- 用 `mcpfs` 将 WakeMe 挂载进隔离沙盒后，任何纯 Shell Agent 都能直接 `cat` 阅读 `alerts/latest.md` 并调用 `tools/run_check`，零上下文膨胀，且宿主机上的 API Key 与飞书/钉钉密钥完全隔离不泄露；
- 反向同理：借助 WakeMe 内置的本地文件抓取器，你也可以直接盯梢其他 `mcpfs` 挂载出来的外部 MCP 资源变动。

---

## 安全与隐私设计

- **本地优先（Local-First）**：所有盯梢配置、网页快照与情报记录均保存在本地 SQLite 数据库。
- **凭证自动脱敏**：API Key、Webhook 密钥与自定义请求头在配置输出与 Web API 中均自动遮蔽，绝不泄露。
- **配置文件私有**：`wakeme init` 生成的 `~/.wakeme/config.yaml` 从写入第一个字节起就是 `600` 权限。
- **本地跨源写拦截**：Web 控制台拒绝所有非本机同源的写入请求（返回 `403`），防止浏览外部网页时被恶意跨站操控本地任务。
- **对话内容**：提问时，只会把相关的提醒、差异和页面存档发给你选择的 AI 大脑；没有连接大脑时不会发送任何内容。自定义请求头和密钥绝不会包含在内。对话接口只响应本机访问。
- **设置仅限本机**：设置、CLI 登录与 CLI 安装接口决定了 WakeMe 会运行哪个程序，因此只响应本机访问，并拒绝公网域名（防 DNS 重绑定）。若部署在你自己的鉴权代理之后，可设置 `WAKEME_UI_TRUST_REMOTE=1`。
- **密钥只写不读**：已保存的 Key、Token 与 Webhook 在界面中始终打码；登录只会执行固定的官方命令，其输出会自动抹除令牌。
- **安装白名单**：「一键安装」只会提交 CLI 的名称，WakeMe 执行的是内置写死的官方安装命令（不经过 shell，最长 5 分钟），并且不会把你的 API Key 与 Webhook 密钥传给安装程序。
- **抓取安全护栏**：内置超时控制与 2 MB 流式响应体硬上限，避免异常大文件拖垮进程。

---

## 开发与测试

```bash
PYTHONPATH=src pytest -v
```

全部 **567 项单元与集成测试**均在完全离线环境下约 30 秒跑完（内置断网保护夹具，确保测试零外网依赖）。

---

## 开源协议

基于 [MIT License](LICENSE) 开源。如果 WakeMe 帮你从信息噪音里解放了出来，欢迎点一颗 ⭐ Star！
