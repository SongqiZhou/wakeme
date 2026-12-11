<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/banner.svg" />
  <img alt="Watchhound — Autonomous Web Intelligence Agent" src="assets/banner.png" width="100%" />
</picture>

<br />

**English** · [简体中文](README_CN.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg?style=flat-square)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-06B6D4.svg?style=flat-square)](pyproject.toml)
[![MCP Ready](https://img.shields.io/badge/MCP-Native%20Server-8B5CF6.svg?style=flat-square)](#-mcp-integration-claude-code--cursor--openclaw)
[![Local First](https://img.shields.io/badge/Privacy-Local--First%20%26%20BYOK-F59E0B.svg?style=flat-square)](#-security--privacy)

<h3>Tell it what to watch in plain English.<br />It prowls the web 24/7 — and only wakes you up when something actually matters.</h3>

</div>

---

## Why Watchhound?

Traditional RSS feeds, page-diff SaaS tools, and brittle web scrapers drown you in **98% noise** — rotated ad banners, timestamp ticks, CSS tweaks, and irrelevant posts — until you mute every alert within three days.

**Watchhound** replaces fragile selectors and noisy feeds with a **two-stage web intelligence funnel**:

<p align="center">
  <img alt="Traditional Scrapers vs Watchhound Agent" src="assets/comparison.svg" width="100%" />
</p>

- **Zero wasted LLM tokens on idle checks**: An L1 structural diff gate strips boilerplate, timestamps, CSRF tokens, and whitespace before computing a fingerprint. Unchanged pages stop dead at **0 tokens**.
- **Intent-aware intelligence**: Only genuine changes reach the L2 LLM Judge, which evaluates the diff against your plain-English goal and produces a crisp briefing: **Urgency · Summary · Why it matters · Recommended action · Evidence quotes**.
- **Works out of the box (even with zero API keys)**: Built-in deterministic heuristic planner & judge let you run demos, tests, and rule-based price/release/CVE tracking completely offline.
- **Built for the Agent era**: Ships with a **Dark Radar Web Command Center** (`watchhound ui`) and a **zero-dependency stdio MCP Server** (`watchhound mcp`) so Claude Code, Cursor, or OpenClaw can deploy watches and read briefings natively.

---

## Architecture — Two-Stage Intelligence Funnel

<p align="center">
  <img alt="Watchhound Two-Stage Web Intelligence Funnel Architecture" src="assets/architecture.svg" width="100%" />
</p>

| Stage | What it does | Token Cost |
| :--- | :--- | :---: |
| **Multi-Source Fetchers** | Web HTML (boilerplate stripped), GitHub Releases/Tags, Hacker News, Reddit JSON, RSS/Atom, Local Files | `0` |
| **L1 Structural Diff Gate** | Normalizes dynamic timestamps, relative times, CSRF hashes & whitespace; extracts price/version/count signals | `0` (~95% filtered) |
| **L2 Intelligence Judge** | OpenAI / Claude / DeepSeek / Ollama (BYOK) or Offline Heuristic evaluates diff vs. your intent → structured JSON | Only on real deltas |
| **Delivery & Control Plane** | Feishu (Lark), DingTalk, Slack, Discord, Telegram, Generic Webhook, Rich Terminal, Markdown Digests, Web UI, MCP | `0` |

---

## 30-Second Quickstart

```bash
git clone https://github.com/SongqiZhou/watchhound.git
cd watchhound
pip install -e .
```

### 1. Watch the 3-second live demo (no API key required!)

```bash
watchhound demo
```

Watchhound spins up an isolated sandbox and walks through:
1. **Baseline capture** of a competitor's pricing & changelog page
2. **7 injected noise mutations** (timestamps, live viewer counts, CSRF token, copyright year, whitespace) → **Blocked by L1 Gate (0 tokens spent)**
3. **Real 50% price slash ($99 → $49) + v2.0.0 release** → **Passes L1 → Emits a `HIGH` structured Intel Briefing Card**

### 2. Deploy a watch in plain English (or Chinese)

```bash
# Track a GitHub repository's releases
watchhound add "Watch github://openai/codex and alert me on new major releases every 30m"

# Track Hacker News discussions on AI agents
watchhound add "Watch hn://search?q=ai+agents&points=100 for major open-source launches every 1h"

# Track a competitor pricing page in Chinese and notify Feishu
watchhound add "盯紧 https://example.com/pricing 只要降价或推出新套餐就发飞书，每30分钟一次"
```

### 3. Sweep once, run 24/7, or launch the Radar Web UI

```bash
watchhound run                 # Run one sweep across all due watches
watchhound daemon              # Run 24/7 autonomous surveillance loop
watchhound alerts              # Inspect structured intelligence briefings
watchhound status              # View KPIs & tokens saved by L1 gate
watchhound ui                  # Launch Dark Radar Command Center at http://127.0.0.1:8765
```

Or import ready-made blueprints from [`examples/watches.example.yaml`](examples/watches.example.yaml):

```bash
watchhound import examples/watches.example.yaml
```

---

## Bring Your Own Model (BYOK) & Channels

Watchhound works with **one env var per provider** — base URL and default model are filled in for you — and with the **AI coding CLIs you already pay for**, with zero API keys. No vendor SDKs required.

```bash
watchhound providers                       # see the active brain, every preset, and which CLIs are on your PATH

# One key = fully configured (provider: auto picks the first key it finds)
export OPENAI_API_KEY="sk-..."             # OpenAI        → gpt-4o-mini
export ANTHROPIC_API_KEY="sk-ant-..."      # Anthropic     → claude-opus-5-5
export DEEPSEEK_API_KEY="sk-..."           # DeepSeek      → deepseek-chat
export DASHSCOPE_API_KEY="sk-..."          # Qwen 通义千问 → qwen-plus
export MOONSHOT_API_KEY="sk-..."           # Kimi 月之暗面 → moonshot-v1-8k   (KIMI_API_KEY also works)
export ZHIPU_API_KEY="..."                 # GLM 智谱      → glm-4-flash
export MINIMAX_API_KEY="..."               # MiniMax       → MiniMax-Text-01
export ARK_API_KEY="..."                   # Doubao 豆包   → doubao-1-5-pro-32k
export SILICONFLOW_API_KEY="sk-..."        # SiliconFlow   → Qwen/Qwen2.5-72B-Instruct
export WATCHHOUND_LLM_MODEL="..."          # optional: override the model for whichever provider is active

# Zero API key: reuse a logged-in local AI CLI (run as a subprocess with a timeout, never via a shell)
watchhound --provider claude-cli run       # Claude Code   · also: codex-cli, gemini-cli, qwen-cli,
watchhound --provider ollama run           # local Ollama  ·       kimi-cli, iflow-cli, codebuddy-cli, custom-cli

# Any other OpenAI-compatible endpoint (OpenRouter, vLLM, LM Studio, …)
export OPENAI_API_KEY="sk-..." OPENAI_BASE_URL="https://openrouter.ai/api/v1" OPENAI_MODEL="..."
```

Local CLIs only run when you pick one explicitly (`--provider`, `WATCHHOUND_LLM_PROVIDER`, or `llm.provider`). `provider: auto` never starts one unless you opt in with `WATCHHOUND_CLI_AUTO=1`. If a CLI fails or times out, the offline heuristic judge takes over. See [`examples/config.example.yaml`](examples/config.example.yaml) for every option.

```bash
# Optional notification webhooks (use any combination)
export FEISHU_WEBHOOK_URL="https://open.feishu.cn/open-apis/bot/v2/hook/..."
export DINGTALK_WEBHOOK_URL="https://oapi.dingtalk.com/robot/send?access_token=..."
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
export TELEGRAM_BOT_TOKEN="123456:ABC..."
export TELEGRAM_CHAT_ID="987654321"
```

Every alert can also be archived locally to clean daily Markdown digests in `briefings/YYYY-MM-DD.md`.

---

## MCP Integration & `openai/mcpfs` Sandbox Support

Watchhound ships with a **zero-dependency stdio MCP server** exposing **5 native tools** (`add_watch`, `list_watches`, `run_check`, `list_alerts`, `get_status`), **4 read-only MCP resources** (`watchhound://alerts/latest.md`, `alerts/latest.json`, `watches.json`, `status.json`), and a standard [`SKILL.md`](SKILL.md) file:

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

Now you can simply ask **Claude Code, Codex, Antigravity, Cursor, or OpenClaw**:
> *"Deploy a Watchhound surveillance job on `github://anthropics/claude-code` and show me any high-urgency alerts from today."*

**Works natively with [`openai/mcpfs`](https://github.com/openai/mcpfs):**
- Mount `watchhound mcp` as a read-only filesystem inside an isolated agent sandbox: shell agents read `alerts/latest.md` via `cat` and invoke `tools/run_check` without bloating context or touching host API/webhook secrets.
- In reverse, Watchhound's `LocalFetcher` can watch files exposed by *other* `mcpfs` mounts — bringing zero-token L1 diff gating + L2 LLM alerting to any MCP server.

---

## Why Not Just Use `cron` or RSS?

| Capability | Traditional RSS / Scrapers | Generic LLM Cron Script | **Watchhound** |
| :--- | :---: | :---: | :---: |
| Plain-English surveillance intent | No | Manual prompts | **Built-in NL Planner** |
| Zero-token noise suppression | No (breaks on CSS/timestamps) | Burns tokens every tick | **L1 Diff Gate (~95% saved)** |
| Structured `why_it_matters` + action | No | DIY | **Typed JSON Intel Cards** |
| Offline / zero-API-key fallback | N/A | Breaks without key | **Deterministic Heuristic Judge** |
| Local Radar Web UI (EN / 中文) + SQLite | No | No | **Built-in (`watchhound ui`)** |
| Zero-API-Key AI CLI backends (Claude/Codex/Qwen/Kimi) | No | No | **8 CLIs + 10 API presets** |
| Native MCP server for AI agents | No | No | **Built-in (`watchhound mcp`)** |
| Feishu / DingTalk / Slack / Discord / Telegram | Extra glue | DIY | **Out of the box** |

---

## Security & Privacy

- **Local-First by default**: All watches, snapshots, and briefings stay in your local SQLite database.
- **Secret redaction**: API keys, webhook tokens, and custom request headers are masked in config output and never exposed by the Web API.
- **Localhost CSRF protection**: Write endpoints on the Web UI reject cross-origin browser requests (`403 Forbidden`).
- **Hard fetch guardrails**: Enforced request timeouts and a strict 2 MB streaming response size cap prevent runaway fetches.

---

## Development & Testing

```bash
PYTHONPATH=src pytest -v
```

All **266 unit & integration tests** run completely offline in ~4 seconds with a hard network kill-switch enabled.

---

## License

Released under the [MIT License](LICENSE). If Watchhound saves you from notification fatigue, consider dropping a ⭐ on GitHub!
