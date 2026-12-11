<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/banner.svg" />
  <img alt="WakeMe — Autonomous Web Intelligence Agent" src="assets/banner.png" width="100%" />
</picture>

<br />

**English** · [简体中文](README_CN.md) · [📖 User Guide](docs/USER_GUIDE.md) · [📖 中文用户手册](docs/USER_GUIDE_CN.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg?style=flat-square)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-06B6D4.svg?style=flat-square)](pyproject.toml)
[![MCP Ready](https://img.shields.io/badge/MCP-Native%20Server-8B5CF6.svg?style=flat-square)](#-mcp-integration--openaimcpfs-sandbox-support)
[![Local First](https://img.shields.io/badge/Privacy-Local--First%20%26%20BYOK-F59E0B.svg?style=flat-square)](#-security--privacy)

<h3>Tell it what to watch in plain English.<br />It prowls the web 24/7 — and only wakes you up when something actually matters.</h3>

</div>

---

## Why WakeMe?

Traditional RSS feeds, page-diff SaaS tools, and brittle web scrapers drown you in **98% noise** — rotated ad banners, timestamp ticks, CSS tweaks, and irrelevant posts — until you mute every alert within three days.

**WakeMe** replaces fragile selectors and noisy feeds with a **two-stage web intelligence funnel**:

<p align="center">
  <img alt="Traditional Scrapers vs WakeMe Agent" src="assets/comparison.svg" width="100%" />
</p>

- **Zero wasted LLM tokens on idle checks**: An L1 structural diff gate strips boilerplate, timestamps, CSRF tokens, and whitespace before computing a fingerprint. Unchanged pages stop dead at **0 tokens**.
- **Intent-aware intelligence**: Only genuine changes reach the L2 LLM Judge, which evaluates the diff against your plain-English goal and produces a crisp briefing: **Urgency · Summary · Why it matters · Recommended action · Evidence quotes**.
- **Works out of the box (even with zero API keys)**: Built-in deterministic heuristic planner & judge let you run demos, tests, and rule-based price/release/CVE tracking completely offline.
- **Built for the Agent era**: Ships with a **Radar Web Command Center** (`wakeme ui`) and a **zero-dependency stdio MCP Server** (`wakeme mcp`) so Claude Code, Cursor, or OpenClaw can deploy watches and read briefings natively.

---

## Architecture — Two-Stage Intelligence Funnel

<p align="center">
  <img alt="WakeMe Two-Stage Web Intelligence Funnel Architecture" src="assets/architecture.svg" width="100%" />
</p>

| Stage | What it does | Token Cost |
| :--- | :--- | :---: |
| **Multi-Source Fetchers** | Web HTML (boilerplate stripped), GitHub Releases/Tags, Hacker News, Reddit JSON, X (Twitter) accounts, RSS/Atom, Local Files | `0` |
| **L1 Structural Diff Gate** | Normalizes dynamic timestamps, relative times, CSRF hashes & whitespace; extracts price/version/count signals | `0` (~95% filtered) |
| **L2 Intelligence Judge** | OpenAI / Claude / DeepSeek / Ollama (BYOK) or Offline Heuristic evaluates diff vs. your intent → structured JSON | Only on real deltas |
| **Delivery & Control Plane** | Desktop pop-ups, ntfy, Bark, WeChat (ServerChan), Feishu (Lark), DingTalk, Slack, Discord, Telegram, Generic Webhook, Rich Terminal, Markdown Digests, Web UI, MCP | `0` |

---

## 30-Second Quickstart

> 📖 **New to terminals or want a step-by-step walkthrough?** Read the **[Complete User Guide (EN)](docs/USER_GUIDE.md)** / **[保姆级中文用户手册](docs/USER_GUIDE_CN.md)**.

```bash
git clone https://github.com/SongqiZhou/wakeme.git
cd wakeme
pip install -e .
```

### No terminal? Double-click instead

Open the [`launchers/`](launchers) folder and double-click the file for your system. The first run installs WakeMe (Python 3.10+ required), then your browser opens the dashboard; **⚙ Settings** does the rest.

| System | Double-click / Launch |
| :--- | :--- |
| macOS | `launchers/start_wakeme.command` *(if downloaded as ZIP and blocked by Gatekeeper: System Settings → Privacy & Security → Open Anyway, or run `bash launchers/start_wakeme.sh`)* |
| Windows | `launchers/start_wakeme.bat` *(if SmartScreen appears: More info → Run anyway)* |
| Linux | `launchers/start_wakeme.sh` *(allow executing as program, or run `bash launchers/start_wakeme.sh`)* |

### 1. Say hello, then let the wizard set you up

```bash
wakeme          # welcome card: active brain, watch & alert counts, 4 copy-paste next steps
wakeme init     # 3 questions · press Enter for a sensible default at every step
```

`wakeme init` walks you through:

1. **🧠 Brain** — auto-detects the **zero-API-key local AI CLIs** you're already logged in to (Claude Code, Codex, Gemini, Qwen Code, Kimi, iFlow, CodeBuddy, OpenCode, Grok) and any API key already in your environment. Or pick any API preset — OpenAI / Anthropic / Grok / Gemini / DeepSeek / Qwen / … (paste a key — input hidden), local Ollama, or the offline heuristic judge.
2. **📣 Wake-up channel** — terminal + daily Markdown digest, or add Feishu / DingTalk / Telegram / Slack / Discord.
3. **🌱 Starter watch** (optional) — seed `hn-ai` or `github-releases`.

It writes a commented `~/.wakeme/config.yaml` with file mode **`600`** (it may hold secrets) and keeps a `.bak` of any config it replaces. Automating? `wakeme init --yes` writes clean defaults without a single prompt.

### 2. Watch the 3-second live demo (no API key required!)

```bash
wakeme demo
```

WakeMe spins up an isolated sandbox and walks through:
1. **Baseline capture** of a competitor's pricing & changelog page
2. **7 injected noise mutations** (timestamps, live viewer counts, CSRF token, copyright year, whitespace) → **Blocked by L1 Gate (0 tokens spent)**
3. **Real 50% price slash ($99 → $49) + v2.0.0 release** → **Passes L1 → Emits a `HIGH` structured Intel Briefing Card**

### 3. Deploy a watch — from a template, or in plain English

No prompt-writing needed: start from a curated template.

```bash
wakeme templates                                            # browse them (add --lang zh for Chinese)
wakeme add --template hn-ai                                 # AI / agent launches on HN with 100+ points
wakeme add --template github-releases --url astral-sh/uv    # major releases of any repo
wakeme add --template price-drop --url https://linear.app/pricing
```

| Template | Watches for | Default target | Every |
| :--- | :--- | :--- | :---: |
| `github-releases` | Major releases, breaking changes, security fixes | `github://openai/codex` | 30m |
| `hn-ai` | High-signal AI / agent launches on Hacker News | `hn://search?q=ai+agent&points=100` | 2h |
| `price-drop` | Discounts, price changes, new or removed tiers | your pricing page (`--url`) | 6h |
| `job-radar` | New engineering roles on a careers page | your careers page (`--url`) | 1d |
| `rss-digest` | Substantial posts on a tech blog, minor updates filtered out | `https://github.blog/feed/` | 6h |

Any template takes `--url`, `--interval 30m`, `--channel feishu`, or your own prompt as the first argument. Prefer your own words? Just describe it:

```bash
wakeme add "Watch github://openai/codex and alert me on new major releases every 30m"
wakeme add "Watch hn://search?q=ai+agents&points=100 for major open-source launches every 1h"
wakeme add "盯紧 https://example.com/pricing 只要降价或推出新套餐就发飞书，每30分钟一次"
```

**Watch an X (Twitter) account** with `x://@OpenAI`, `https://x.com/OpenAI` or `https://twitter.com/OpenAI`:

```bash
wakeme add "Watch x://@OpenAI and tell me when they announce a new model, every 1h"
```

X has no open feed, so choose one source first, in **⚙ Settings → Wake-Up Channels & Sources** or with an environment variable. WakeMe does not scrape x.com. If both are set, the official API is used.

| Source | Setting | Notes |
| :--- | :--- | :--- |
| RSS bridge | `WAKEME_X_RSS_BASE=https://rsshub.example.com` | Your own [RSSHub](https://docs.rsshub.app/), or a Nitter instance you trust. Any other URL pattern: `https://host/{username}/rss` |
| Official X API v2 | `X_BEARER_TOKEN=...` | Needs an X developer account; X bills API reads by its own price list |

Like and repost counts are left out of the comparison, so they never trigger an alert.

Forget a URL and WakeMe tells you exactly what to add instead of failing with a stack trace.

### 4. Sweep once, run 24/7, or open the Radar Web UI

```bash
wakeme run                 # Run one sweep across all due watches
wakeme daemon              # Run 24/7 autonomous surveillance loop
wakeme alerts              # Inspect structured intelligence briefings
wakeme status              # View KPIs & tokens saved by L1 gate
wakeme ui                  # Launch the Radar Command Center at http://127.0.0.1:8765
```

Or import ready-made blueprints from [`examples/watches.example.yaml`](examples/watches.example.yaml):

```bash
wakeme import examples/watches.example.yaml
```

### Radar Web UI — one click to see it work

`wakeme ui` serves a single-file, zero-CDN dashboard on localhost:

- **▶ Try Live Demo** runs the offline 3-step demo *inside your dashboard*. KPIs, the Watch Fleet and the Live Intel Briefing feed light up immediately: baseline → noise blocked at L1 for 0 tokens → `$99 → $49` + `v2.0.0` flagged **HIGH**. Re-running replaces the previous demo; the demo watch is paused afterwards.
- **Quick-start presets** under *Deploy new watch* fill in the prompt, URL and interval with one click. Press **★ Save** on any watch to keep it as a preset, **+ Add preset** to write your own, or **×** to remove one, built-in or not. **Reset defaults** brings the built-in ones back and keeps yours.
- **💬 Ask** opens a chat about all your watches and recent alerts; **Ask follow-up** on an alert opens one about that alert, with its full diff and the latest stored page. Your active brain answers. Without one, you get the matching lines from local storage. Conversations are stored locally, one per alert, until you press **Clear**.
- **🧠 Brain pill** shows the active brain (`Heuristic`, `Claude CLI`, `DeepSeek`, …). Click it to see every detected local CLI and API preset with a copyable switch command. It reports availability only, never secrets.
- **⚙ Settings** configures everything without a terminal; changes are saved to `~/.wakeme/config.yaml` (mode `600`, previous version kept as `.bak`) and apply to the dashboard immediately, no restart (a separately running `wakeme daemon` reads them when it starts):
  - **💻 Local AI CLIs** — see which of the 10 CLIs are installed and logged in. Missing one? **Install** sets it up with live progress, no terminal needed (npm-based CLIs need [Node.js](https://nodejs.org/)). Claude Code, Codex and Kimi log in right from the page (official sign-in link + device code); Gemini, Qwen Code, iFlow, CodeBuddy, OpenCode and Grok show step-by-step instructions.
  - **🌐 LLM API Keys** — paste a key for any of the 14 presets, pick a model, **Test Brain**, **Save & Activate**.
  - **🔔 Wake-Up Channels & Sources** — the easiest first: desktop pop-ups, ntfy, Bark, WeChat, then Feishu, DingTalk, Telegram, Slack, Discord, webhook and Markdown. Each has an **on/off switch**, short setup steps and **Send Test**. Switching a channel off keeps its saved address and keys. New watches use every channel you set up; existing watches keep theirs. X (Twitter) access is set up here too.
- **EN | 中文** and **light / dark theme** toggles (light by default, remembered per browser). All API data is rendered as text, never HTML.

---

## Bring Your Own Model (BYOK) & Channels

**14 API presets + 10 local AI CLIs.** WakeMe works with the **AI coding CLIs you already pay for — zero API keys** — and with **one env var per provider** (base URL and default model are filled in for you): OpenAI, Anthropic, xAI Grok, Google Gemini, OpenRouter, Groq, local Ollama, and first-class Chinese presets: **DeepSeek, Qwen 通义千问, Kimi 月之暗面, GLM 智谱, MiniMax, Doubao 豆包, SiliconFlow 硅基流动**. No vendor SDKs required. `wakeme init` picks one for you interactively.

```bash
wakeme providers                           # see the active brain, every preset, and which CLIs are on your PATH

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
export XAI_API_KEY="xai-..."               # xAI Grok      → grok-4.3         (GROK_API_KEY also works)
export GEMINI_API_KEY="..."                # Google Gemini → gemini-3.5-flash-lite (GOOGLE_API_KEY also works)
export OPENROUTER_API_KEY="sk-or-..."      # OpenRouter    → anthropic/claude-sonnet-4.5
export GROQ_API_KEY="gsk_..."              # Groq          → openai/gpt-oss-120b
export WAKEME_LLM_MODEL="..."              # optional: override the model for whichever provider is active

# Zero API key: reuse a logged-in local AI CLI (run as a subprocess with a timeout, never via a shell)
wakeme --provider claude-cli run           # Claude Code   · also: codex-cli, gemini-cli, qwen-cli,
wakeme --provider ollama run               # local Ollama  ·       kimi-cli, iflow-cli, codebuddy-cli,
                                           #                 opencode-cli, grok-cli, custom-cli

# Any other OpenAI-compatible endpoint (vLLM, LM Studio, …)
export OPENAI_API_KEY="sk-..." OPENAI_BASE_URL="https://llm.example.com/v1" OPENAI_MODEL="..."
```

Local CLIs only run when you pick one explicitly (`--provider`, `WAKEME_LLM_PROVIDER`, or `llm.provider`). `provider: auto` never starts one unless you opt in with `WAKEME_CLI_AUTO=1`. If a CLI fails or times out, the offline heuristic judge takes over. See [`examples/config.example.yaml`](examples/config.example.yaml) for every option.

```bash
# The simplest channels (use any combination)
export WAKEME_DESKTOP=1                                   # pop-ups on this computer, nothing else to set up
export NTFY_TOPIC="wakeme-mysecret99"                     # ntfy app for iPhone / Android, no account
export BARK_URL="https://api.day.app/your-key"            # Bark app for iPhone
export SERVERCHAN_SENDKEY="SCT..."                        # WeChat via ServerChan

# Team chat
export FEISHU_WEBHOOK_URL="https://open.feishu.cn/open-apis/bot/v2/hook/..."
export DINGTALK_WEBHOOK_URL="https://oapi.dingtalk.com/robot/send?access_token=..."
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
export TELEGRAM_BOT_TOKEN="123456:ABC..."
export TELEGRAM_CHAT_ID="987654321"
```

Choose an ntfy topic name nobody could guess: anyone who knows it can read your alerts. With your own ntfy server or a protected topic, also set `NTFY_SERVER` and `NTFY_TOKEN`.

Desktop pop-ups use `osascript` on macOS, `notify-send` on Linux and PowerShell on Windows, and appear on the computer WakeMe runs on.

To pause a channel without losing its settings, use its switch in ⚙ Settings or list it in the config file: `channels.disabled_channels: [slack]`.

Every alert can also be archived locally to clean daily Markdown digests in `briefings/YYYY-MM-DD.md`.

---

## MCP Integration & `openai/mcpfs` Sandbox Support

WakeMe ships with a **zero-dependency stdio MCP server** exposing **5 native tools** (`add_watch`, `list_watches`, `run_check`, `list_alerts`, `get_status`), **4 read-only MCP resources** (`wakeme://alerts/latest.md`, `alerts/latest.json`, `watches.json`, `status.json`), and a standard [`SKILL.md`](SKILL.md) file:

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

Agents that prefer the shell can read [`SKILL.md`](SKILL.md) and call `wakeme templates --json` / `wakeme add --template …` directly. Now you can simply ask **Claude Code, Codex, Antigravity, Cursor, or OpenClaw**:
> *"Deploy a WakeMe surveillance job on `github://anthropics/claude-code` and show me any high-urgency alerts from today."*

**Works natively with [`openai/mcpfs`](https://github.com/openai/mcpfs):**
- Mount `wakeme mcp` as a read-only filesystem inside an isolated agent sandbox: shell agents read `alerts/latest.md` via `cat` and invoke `tools/run_check` without bloating context or touching host API/webhook secrets.
- In reverse, WakeMe's `LocalFetcher` can watch files exposed by *other* `mcpfs` mounts — bringing zero-token L1 diff gating + L2 LLM alerting to any MCP server.

---

## Why Not Just Use `cron` or RSS?

| Capability | Traditional RSS / Scrapers | Generic LLM Cron Script | **WakeMe** |
| :--- | :---: | :---: | :---: |
| Plain-English surveillance intent | No | Manual prompts | **Built-in NL Planner** |
| Zero-token noise suppression | No (breaks on CSS/timestamps) | Burns tokens every tick | **L1 Diff Gate (~95% saved)** |
| Structured `why_it_matters` + action | No | DIY | **Typed JSON Intel Cards** |
| Offline / zero-API-key fallback | N/A | Breaks without key | **Deterministic Heuristic Judge** |
| Local Radar Web UI (EN / 中文) + SQLite | No | No | **Built-in (`wakeme ui`)** |
| Zero-API-Key AI CLI backends (Claude/Codex/Qwen/Kimi/OpenCode/Grok) | No | No | **10 CLIs + 14 API presets** |
| Native MCP server for AI agents | No | No | **Built-in (`wakeme mcp`)** |
| Guided onboarding | No | No | **Wizard + 5 templates + one-click demo** |
| Follow-up questions about an alert | No | DIY | **Built-in chat** |
| Desktop / ntfy / Bark / WeChat / Feishu / DingTalk / Slack / Discord / Telegram | Extra glue | DIY | **Out of the box** |

---

## Security & Privacy

- **Local-First by default**: All watches, snapshots, and briefings stay in your local SQLite database.
- **Secret redaction**: API keys, webhook tokens, and custom request headers are masked in config output and never exposed by the Web API.
- **Private config**: `wakeme init` creates `~/.wakeme/config.yaml` with mode `600` from the very first byte.
- **Localhost CSRF protection**: Write endpoints on the Web UI reject cross-origin browser requests (`403 Forbidden`).
- **Chat context**: A question sends your AI brain the stored alert, diff and page text it is about, and nothing is sent when no brain is connected. Request headers and keys are never included. The chat answers only this computer.
- **Local-only settings**: The Settings, CLI-login and CLI-install endpoints answer only this computer and refuse public host names (DNS-rebinding protection), because they decide which program WakeMe runs. Behind your own authenticated proxy, set `WAKEME_UI_TRUST_REMOTE=1`.
- **Write-only secrets in the UI**: Saved keys, tokens and webhooks are only ever shown masked. Logins run a fixed list of official commands, and their output is token-redacted.
- **Whitelisted installs**: The Install button sends only a CLI's name. WakeMe runs that CLI's hardcoded official command (no shell, 5-minute limit) and withholds your API keys and webhook secrets from the installer.
- **Hard fetch guardrails**: Enforced request timeouts and a strict 2 MB streaming response size cap prevent runaway fetches.

---

## Development & Testing

```bash
PYTHONPATH=src pytest -v
```

All **567 unit & integration tests** run completely offline in ~30 seconds with a hard network kill-switch enabled.

---

## License

Released under the [MIT License](LICENSE). If WakeMe saves you from notification fatigue, consider dropping a ⭐ on GitHub!
