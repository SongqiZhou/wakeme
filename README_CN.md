<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner_cn.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/banner_cn.svg" />
  <img alt="Watchhound — 全网盯梢情报官 Agent" src="assets/banner_cn.png" width="100%" />
</picture>

<br />

[English](README.md) · **简体中文**

[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg?style=flat-square)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-06B6D4.svg?style=flat-square)](pyproject.toml)
[![MCP Ready](https://img.shields.io/badge/MCP-原生接入-8B5CF6.svg?style=flat-square)](#-mcp-接入claude-code--cursor--openclaw)
[![Local First](https://img.shields.io/badge/隐私安全-本地优先%20%26%20自带Key-F59E0B.svg?style=flat-square)](#-安全与隐私设计)

<h3>说一句人话，7×24 小时帮你盯紧全网动态。<br />过滤 95% 噪音，只在真正发生重要变化时叫醒你。</h3>

</div>

---

## 为什么做 Watchhound？

传统 RSS、网页变动监控工具和自己写的定时爬虫，最大的问题不是“抓不到”，而是**噪音太吵**——页脚年份变了、广告横幅换了、时间戳跳了一秒、CSS 改了个类名，一天弹几十条垃圾提醒，不出三天你就会把它彻底静音。

**Watchhound（全网盯梢情报官）** 用**双层情报漏斗**彻底解决通知疲劳：

<p align="center">
  <img alt="传统爬虫噪音轰炸 vs Watchhound 语义去噪" src="assets/comparison_cn.svg" width="100%" />
</p>

- **没实质变化 = 0 Token 消耗**：L1 结构化 Diff 门控自动剥离页脚/导航/广告、动态时间戳、相对时间、CSRF 随机串和空白排版抖动；页面无实质变化直接静默跳过，**一分钱大模型费用都不花**。
- **懂你意图的语义情报官**：只有发生真正变化时，才唤醒 L2 大模型结合你的自然语言盯梢目标进行研判，直接输出结构化简报：**紧急度 · 核心摘要 · 为什么重要 · 建议行动 · 原文证据**。
- **零 API Key 也能开箱即用**：不仅内置离线启发式引擎，更支持**直接复用本机已登录的 AI CLI 订阅**（Claude Code / Codex / Gemini / 通义 Qwen Code / Kimi / iFlow / CodeBuddy），以及国内外 10 大模型一键环境变量接入。
- **为 Agent 时代而生**：自带支持 **EN / 中文一键切换**的暗黑雷达 **Web 监控大屏**（`watchhound ui`）和**零依赖 stdio MCP Server**（`watchhound mcp`），一行配置接入 Claude Code、Codex、Antigravity、Cursor 或 OpenClaw。

---

## 架构设计：双层情报漏斗

<p align="center">
  <img alt="Watchhound 双层情报漏斗架构图" src="assets/architecture_cn.svg" width="100%" />
</p>

| 层级 | 核心职责 | Token 消耗 |
| :--- | :--- | :---: |
| **多源抓取器** | 通用网页（自动去噪）、GitHub Releases/Tags、Hacker News、Reddit、RSS/Atom、本地文件 | `0` |
| **L1 结构化门控** | 清洗时间戳 / 相对时间 / CSRF 哈希 / 空白抖动，提取价格、版本号与数量信号，计算指纹与 Diff | `0`（拦掉 ~95% 噪音） |
| **L2 语义研判 Agent** | 兼容 OpenAI / Claude / DeepSeek / Ollama（自带 Key）或离线启发式引擎，过滤水贴并输出结构化 JSON 情报 | 仅实质变动时调用 |
| **触达与控制平面** | 飞书（支持加签）、钉钉（支持加签）、Telegram、Slack、Discord、通用 Webhook、终端卡片、Markdown 日报、Web 雷达大屏、MCP | `0` |

---

## 30 秒快速上手

```bash
git clone https://github.com/SongqiZhou/watchhound.git
cd watchhound
pip install -e .
```

### 1. 一条命令体验 3 秒钟完整 Demo（无需 API Key）

```bash
watchhound demo
```

演示会在临时沙盒中实时跑完三步：
1. **基线采集**：抓取模拟竞品定价与更新日志页；
2. **注入 7 类常见噪音**（时间戳、在线人数、相对时间、CSRF token、版权年份、空白重排等）→ **被 L1 门控直接拦截（0 Token 消耗）**；
3. **真实变化发生（Pro 套餐 $99 → $49 五折降价 + v2.0.0 大版本发布）** → **穿过 L1 → 输出 `HIGH` 级结构化情报简报卡片**。

### 2. 用一句人话部署盯梢任务

```bash
# 盯紧 GitHub 仓库发版
watchhound add "盯紧 github://openai/codex 只要发新版本就通知我，每30分钟一次"

# 盯紧 Hacker News 上关于 AI Agent 的高赞讨论
watchhound add "盯紧 hn://search?q=ai+agents&points=100 有重磅开源发布就提醒，每1小时一次"

# 盯紧竞品定价页并通过飞书告警
watchhound add "盯紧 https://example.com/pricing 只要降价或推出新套餐就发飞书，每30分钟一次"
```

### 3. 单次巡检 / 7×24 守护 / 打开暗黑雷达大屏

```bash
watchhound run                 # 立即巡检一次
watchhound daemon              # 启动 7×24 小时后台自动盯梢
watchhound alerts              # 查看历史情报简报
watchhound status              # 查看巡检统计与 L1 省下的 Token 数
watchhound ui                  # 启动暗黑雷达 Web 控制台 http://127.0.0.1:8765
```

也可以一键导入预置盯梢模板 [`examples/watches.example.yaml`](examples/watches.example.yaml)：

```bash
watchhound import examples/watches.example.yaml
```

---

## 配置模型（自带 Key / 本地模型）与通知渠道

**一个环境变量即可接入一家模型**（Base URL 与默认模型自动补全），也可以**零 API Key** 直接复用你已登录的本地 AI CLI（Claude Code、Codex、Gemini CLI、通义 Qwen Code、Kimi CLI、心流 iFlow、腾讯 CodeBuddy）：

```bash
watchhound providers                       # 一览当前大脑、全部预设、本机已安装的 AI CLI

export DEEPSEEK_API_KEY="sk-..."           # DeepSeek 深度求索 → deepseek-chat
export DASHSCOPE_API_KEY="sk-..."          # 通义千问 DashScope → qwen-plus
export MOONSHOT_API_KEY="sk-..."           # Kimi 月之暗面 → moonshot-v1-8k（也可用 KIMI_API_KEY）
export ZHIPU_API_KEY="..."                 # 智谱 GLM → glm-4-flash
export MINIMAX_API_KEY="..."               # MiniMax → MiniMax-Text-01
export ARK_API_KEY="..."                   # 豆包 · 火山方舟 → doubao-1-5-pro-32k
export SILICONFLOW_API_KEY="sk-..."        # 硅基流动 → Qwen/Qwen2.5-72B-Instruct
export OPENAI_API_KEY="sk-..."             # 或 OpenAI / ANTHROPIC_API_KEY（Claude）
export WATCHHOUND_LLM_MODEL="..."          # 可选：覆盖当前提供方的模型

# 零 API Key：一个参数切换大脑（子进程调用 + 超时保护，不经过 shell）
watchhound --provider qwen-cli run         # 也支持 claude-cli / codex-cli / kimi-cli / iflow-cli / codebuddy-cli / gemini-cli
watchhound --provider ollama run           # 本地 Ollama，无需 Key
```

本地 CLI 只有在你显式指定时才会被调用（`--provider` / `WATCHHOUND_LLM_PROVIDER` / `llm.provider`）。`provider: auto` 默认不会启动任何子进程，需要时可设置 `WATCHHOUND_CLI_AUTO=1` 开启。CLI 失败或超时会自动回退到离线启发式判官。完整示例见 [`examples/config.example.yaml`](examples/config.example.yaml)。

```bash
# 按需配置推送渠道（可多选组合）
export FEISHU_WEBHOOK_URL="https://open.feishu.cn/open-apis/bot/v2/hook/..."
export DINGTALK_WEBHOOK_URL="https://oapi.dingtalk.com/robot/send?access_token=..."
export TELEGRAM_BOT_TOKEN="123456:ABC..."
export TELEGRAM_CHAT_ID="987654321"
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
```

所有触发的情报同时支持按日期归档为本地 Markdown 简报（`briefings/YYYY-MM-DD.md`）。

---

## MCP 接入与 `openai/mcpfs` 沙盒原生兼容

内置零外部依赖的 stdio JSON-RPC 2.0 MCP Server，直接暴露 **5 个标准工具**（`add_watch`、`list_watches`、`run_check`、`list_alerts`、`get_status`）、**4 个只读 MCP 资源**（`watchhound://alerts/latest.md`、`alerts/latest.json`、`watches.json`、`status.json`），并在仓库根目录提供标准 [`SKILL.md`](SKILL.md)：

```json
{
  "mcpServers": {
    "watchhound": {
      "command": "watchhound",
      "args": ["mcp"]
    }
  }
}
```

配置后你可以直接对 **Claude Code / Codex / Antigravity / Cursor / OpenClaw** 说：
> *“帮我用 Watchhound 盯紧 `github://anthropics/claude-code`，顺便查一下今天有没有高优先级的情报。”*

**原生适配 [`openai/mcpfs`](https://github.com/openai/mcpfs) 文件系统沙盒：**
- 用 `mcpfs` 将 Watchhound 挂载进隔离沙盒后，任何纯 Shell Agent 都能直接 `cat` 阅读 `alerts/latest.md` 并调用 `tools/run_check`，零上下文膨胀，且宿主机上的 API Key 与飞书/钉钉密钥完全隔离不泄露；
- 反向同理：借助 Watchhound 内置的本地文件抓取器，你也可以直接盯梢其他 `mcpfs` 挂载出来的外部 MCP 资源变动。

---

## 安全与隐私设计

- **本地优先（Local-First）**：所有盯梢配置、网页快照与情报记录均保存在本地 SQLite 数据库。
- **凭证自动脱敏**：API Key、Webhook 密钥与自定义请求头在配置输出与 Web API 中均自动遮蔽，绝不泄露。
- **本地跨源写拦截**：Web 控制台拒绝所有非本机同源的写入请求（返回 `403`），防止浏览外部网页时被恶意跨站操控本地任务。
- **抓取安全护栏**：内置超时控制与 2 MB 流式响应体硬上限，避免异常大文件拖垮进程。

---

## 开发与测试

```bash
PYTHONPATH=src pytest -v
```

全部 **266 项单元与集成测试**均在完全离线环境下 ~4 秒跑完（内置断网保护夹具，确保测试零外网依赖）。

---

## 开源协议

基于 [MIT License](LICENSE) 开源。如果 Watchhound 帮你从信息噪音里解放了出来，欢迎点一颗 ⭐ Star！
