# 🔔 WakeMe Complete User Guide

**English User Guide** · [简体中文用户手册](USER_GUIDE_CN.md) · [Back to README](../README.md)

> **Zero-terminal friendly**: Follow this step-by-step guide and you will have your own autonomous 24/7 Web Intelligence Agent running in your browser in **under 5 minutes** — no coding or CLI memorization required.

---

## Table of Contents

1. [Prerequisites: Python 3.10+](#1-prerequisites-python-310)
2. [Download WakeMe](#2-download-wakeme)
3. [Launch WakeMe & Open the Web Dashboard (macOS / Windows / Linux)](#3-launch-wakeme--open-the-web-dashboard)
4. [4-Step Visual Walkthrough in Your Browser](#4-4-step-visual-walkthrough-in-your-browser)
5. [Run 24/7 Autonomous Surveillance (`wakeme daemon`)](#5-run-247-autonomous-surveillance-wakeme-daemon)
6. [Power Users: CLI Cheat Sheet, MCP & `openai/mcpfs`](#6-power-users-cli-cheat-sheet-mcp--openaimcpfs)
7. [Troubleshooting & FAQ](#7-troubleshooting--faq)

---

## 1. Prerequisites: Python 3.10+

WakeMe only requires **Python 3.10 or newer** (no Docker, no Node.js build step).

- If Python is not installed yet, download it from https://www.python.org/downloads/
  > **Windows users**: Make sure to check **☑ Add python.exe to PATH** at the bottom of the installer!
- Optional check: run `python3 --version` (or `python --version` on Windows) and verify it prints `3.10` or higher.

---

## 2. Download WakeMe

### Option A: No Git Needed (Download ZIP)
1. Visit https://github.com/SongqiZhou/wakeme
2. Click the green **`<> Code`** button → **`Download ZIP`**
3. Unzip the archive into a folder you like (e.g. `Documents/wakeme`).

### Option B: With Git (Recommended — avoids macOS ZIP quarantine warnings)
```bash
git clone https://github.com/SongqiZhou/wakeme.git
cd wakeme
```

---

## 3. Launch WakeMe & Open the Web Dashboard

WakeMe includes **one-click desktop launchers** inside `launchers/`. On the first run, the launcher creates a private `.venv` inside the folder, installs dependencies (~1 minute), starts the local server, and opens your browser directly to **`http://127.0.0.1:8765`**. Subsequent launches take ~1 second.

> **Note**: Keep the launcher window open while using the web dashboard; closing it stops WakeMe.

### 🍎 macOS

Open `wakeme/launchers/` in Finder and find `start_wakeme.command`:

- **If downloaded via `git clone`**: simply double-click `start_wakeme.command`.
- **If downloaded as a ZIP in a browser**: macOS Gatekeeper may show *"Apple could not verify start_wakeme.command is free of malware"* (standard for unsigned open-source scripts). Pick either option once:
  - **Mouse only (macOS 15 Sequoia+)**:
    1. Click **Done** (do NOT move to Trash);
    2. Open **System Settings → Privacy & Security**, scroll down to **Security**;
    3. Click **Open Anyway** next to `start_wakeme.command` and confirm with Touch ID / password.
  - **Or launch cleanly via Terminal (zero Gatekeeper popup)**:
    ```bash
    bash launchers/start_wakeme.sh
    ```

### 🪟 Windows

1. Open `wakeme\launchers\` and double-click **`start_wakeme.bat`**.
2. If Windows SmartScreen appears (*"Windows protected your PC"*), click **More info → Run anyway**.
3. Wait for the first-run install to finish — your browser will open `http://127.0.0.1:8765` automatically.

### 🐧 Linux

Run from the repository folder:
```bash
./launchers/start_wakeme.sh
```
*(In a file manager: Right-click → Properties → "Allow executing file as program". On Debian/Ubuntu, if `venv` is missing, run `sudo apt install python3-venv` first.)*

### 💻 Terminal Install (Any OS)
```bash
cd wakeme
pip install -e .
wakeme ui --open
```

---

## 4. 4-Step Visual Walkthrough in Your Browser

Once **`http://127.0.0.1:8765`** opens (switch **EN | 中文** anytime at top-right):

### Step 1: Click `▶ Try Live Demo` (Zero Setup Required)
Watch WakeMe run a complete 3-step simulation right in front of you:
1. Captures a baseline snapshot of a SaaS pricing page;
2. Injects 7 types of real-world noise (timestamps, live viewer counts, CSRF tokens, copyright year, whitespace) → **Blocked by the L1 Gate at 0 tokens**;
3. Simulates a 50% price cut (`$99 → $49`) + `v2.0.0` release → **Emits a `HIGH` structured Intel Briefing Card** with Summary, Why It Matters, Recommended Action, and Evidence quotes.

### Step 2: Pick an AI Brain (`⚙ Settings`)
Click **`⚙ Settings`** at the top-right to open the Visual Settings Center:

- **Option A — Zero-API-Key Local AI CLIs** (tab **`💻 Local AI CLIs`**):
  Reuse your existing subscription for **Claude Code, Codex CLI, Gemini CLI, Qwen Code, Kimi CLI, iFlow CLI, CodeBuddy CLI, OpenCode, Grok CLI**, or any **Custom CLI** (10 in total):
  - **Not installed yet?** Click **`Install`** on its card. WakeMe runs the official install command for you and shows live progress (**`Cancel`** stops it); when it finishes, the card flips to **`Installed ✔`**. Most CLIs need [Node.js](https://nodejs.org/) first — the card tells you if it is missing.
  - For **Claude Code / Codex / Kimi CLI**: click **`Log In`** → WakeMe displays the official OAuth URL and one-time device code right in the modal (plus an optional callback code paste box) → finish login in your browser → status flips to **`Logged in ✔`** → click **`Use This Brain`** and **`Test`**!
  - For **Gemini / Qwen Code / iFlow / CodeBuddy / OpenCode / Grok**: follow the built-in copyable login steps on the card, then click **`Use This Brain`**.
- **Option B — LLM API Keys** (tab **`🌐 LLM API Keys`**):
  Pick any of the **14 presets** (`OpenAI`, `Anthropic`, `xAI Grok`, `Google Gemini`, `OpenRouter`, `Groq`, `DeepSeek`, `Qwen / DashScope`, `Kimi / Moonshot`, `GLM / Zhipu`, `MiniMax`, `Doubao / Ark`, `SiliconFlow`, `Ollama`) → paste your key → click **`Save & Activate`** (hot-reloads immediately with `0600` file permissions) → click **`Test Brain`**.
- **Option C — Keep Offline Heuristic Mode**:
  No key or CLI needed! WakeMe still blocks noise at L1 and detects price cuts, major releases, CVEs, and keyword hits deterministically at 0 tokens.

### Step 3: Choose How to Be Woken Up (`🔔 Wake-Up Channels & Sources`)
Pick one or more. The first four take seconds:

| Channel | What to do |
| :--- | :--- |
| **💻 Desktop notification** | Flip the switch. The pop-up appears on the computer WakeMe runs on. |
| **📱 ntfy** (iPhone / Android, no account) | Install the [ntfy app](https://ntfy.sh/), click **`Suggest a private name`**, and subscribe to that name in the app. Anyone who knows the name can read your alerts, so keep it hard to guess. |
| **📱 Bark** (iPhone) | Install [Bark](https://github.com/Finb/Bark), copy the test URL it shows, and paste it. |
| **💬 WeChat via ServerChan** | Scan the QR code at [sct.ftqq.com](https://sct.ftqq.com/), copy your SendKey, and paste it. |
| **Feishu, DingTalk, Telegram, Slack, Discord, webhook, Markdown** | Open **`How to get it`** on the card and follow its 1–3 steps. |

Then click **`Send Test`** and check that the message arrives.

**On/off switch**: every channel has one. Switching a channel off stops its messages for all watches and keeps the saved address and keys, so you can switch it back on at any time.

New watches use every channel you set up; existing watches keep the channels they were created with. If `wakeme daemon` is running, restart it after changing channels.

### Step 4: Deploy Your First Real Watch
Close Settings and use the **Deploy New Watch** bar at the top:
- Click any **Quick start** preset (GitHub Releases, HN AI Launches, Price Drop, Job Radar, RSS) to fill in the prompt, URL and interval; OR
- Type your goal in plain English (or Chinese), e.g.:
  - `Watch github://openai/codex for major releases every 30m`
  - `Watch https://linear.app/pricing for price drops or new tiers every 6h`
  - `Watch hn://search?q=ai+agent&points=100 for major open-source launches every 2h`
  - `Watch x://@OpenAI for new model announcements every 1h` (needs [X access](#watch-x-twitter-accounts) first)
- Click **Deploy**, then click **Sweep Now** on the watch card to capture its initial baseline.

**Make Quick start your own:**
- **`★ Save`** on a watch card keeps that watch as a preset.
- **`+ Add preset`** lets you write one: name, prompt, optional URL and interval.
- **`×`** removes a preset, built-in or not. Removed presets stay removed until you click **`Reset defaults`**, which brings back the built-in ones and keeps yours.

### Ask Follow-Up Questions (`💬 Ask`)
- **`Ask follow-up`** on an alert opens a chat about that alert. WakeMe already has its report, full diff and the latest stored copy of the page. Start with a suggestion such as *"What exactly changed in the raw page?"* or type your own question and press Enter.
- **`💬 Ask`** in the header covers all watches and recent alerts, e.g. *"What mattered most today?"*

Your active brain answers, and the stored text it needs is sent to that AI service. Without a brain, WakeMe quotes the matching lines from its local storage and sends nothing. Each conversation is kept on your computer until you click **`Clear`**.

### Watch X (Twitter) Accounts
Use `x://@OpenAI`, `https://x.com/OpenAI` or `https://twitter.com/OpenAI` as the URL. X has no open feed, so set up one of these once under **`⚙ Settings → 🔔 Wake-Up Channels & Sources → X (Twitter)`**:
- **RSS bridge**: the address of your own [RSSHub](https://docs.rsshub.app/) (its X route needs an X login on the RSSHub side), or of a Nitter instance you trust.
- **Official API**: a bearer token from the [X developer portal](https://developer.x.com/). X bills API reads by its own price list.

If both are set, the official API is used. Likes and reposts never trigger an alert.

---

## 5. Run 24/7 Autonomous Surveillance (`wakeme daemon`)

Think of WakeMe as two cooperating commands sharing the same local SQLite database (`~/.wakeme/wakeme.db`):
- **`wakeme ui`** (and the desktop launchers): the **Web Control Center** for configuring brains/channels, creating watches, inspecting briefings, and running manual sweeps.
- **`wakeme daemon`**: the **24/7 background scheduler** that wakes up on each watch's interval and pushes alerts whenever meaningful changes occur.

Start the 24/7 loop in a terminal (or inside `tmux` / `screen` / `systemd` on a server):
```bash
# If installed via the desktop launcher:
./.venv/bin/wakeme daemon

# If installed via `pip install -e .`:
wakeme daemon
```

---

## 6. Power Users: CLI Cheat Sheet, MCP & `openai/mcpfs`

### Essential CLI Commands
```bash
wakeme                         # Friendly welcome card & live status
wakeme init                    # 30-second interactive terminal setup wizard
wakeme demo                    # 3-second offline terminal funnel demo
wakeme ui --open               # Start Web Dashboard & auto-open browser
wakeme providers               # Inspect all 14 API presets & 10 local CLIs
wakeme templates               # Browse 5 curated starter templates
wakeme add --template hn-ai    # Create a watch from a template
wakeme list                    # List all watches
wakeme run                     # Sweep all due watches once
wakeme alerts                  # Read recent structured intel briefings
wakeme status                  # View KPIs & tokens saved by the L1 gate
wakeme --provider codex-cli run  # Override the brain for a single run
```

### Connect to Claude Code / Codex / Antigravity / Cursor (MCP)
Add to your client's MCP configuration:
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
Then simply ask your AI assistant:
> *"Deploy a WakeMe watch on `github://anthropics/claude-code` and show me any high-urgency alerts from today."*

### Native `openai/mcpfs` Compatibility
WakeMe ships with a standard [`SKILL.md`](../SKILL.md) and exposes read-only MCP resources (`wakeme://alerts/latest.md`, `alerts/latest.json`, `watches.json`, `status.json`). Mounted via `openai/mcpfs`, sandboxed shell agents can `cat` briefings and run `tools/run_check` without bloating context or accessing host API/webhook secrets.

---

## 7. Troubleshooting & FAQ

<details>
<summary><b>Q1: macOS says "Apple could not verify start_wakeme.command"?</b></summary>

Browsers attach a `com.apple.quarantine` flag to ZIP downloads of unsigned open-source scripts.
- **No-terminal fix**: click **Done** → open **System Settings → Privacy & Security** → scroll down → click **Open Anyway**.
- **One-line fix**: run `bash launchers/start_wakeme.sh` (bypasses Gatekeeper completely), or clear the flag via `xattr -dr com.apple.quarantine launchers/start_wakeme.command`.
</details>

<details>
<summary><b>Q2: Python 3.10+ not found or pip installation fails?</b></summary>

1. Install Python 3.10+ from https://www.python.org/downloads/ (on Windows, check **Add python.exe to PATH**).
2. On Debian/Ubuntu, install venv support first: `sudo apt update && sudo apt install -y python3-venv`.
</details>

<details>
<summary><b>Q3: Port 8765 is already in use?</b></summary>

Pick any other port:
- macOS / Linux: `WAKEME_PORT=9000 bash launchers/start_wakeme.sh`
- Windows: `set WAKEME_PORT=9000 && launchers\start_wakeme.bat`
- CLI: `wakeme ui --port 9000 --open`
</details>

<details>
<summary><b>Q4: A page changed, why didn't WakeMe wake me up?</b></summary>

WakeMe intentionally filters noise at two stages:
1. **L1 Gate (0 tokens)**: strips timestamps, relative times, viewer counts, CSRF tokens, footers, ads, and whitespace changes.
2. **L2 Judge**: suppresses genuine edits that do not match your surveillance intent or fall below the watch's `min_urgency`.
Check the **Recent Sweep Telemetry** table at the bottom of the dashboard to see whether each sweep was `no_change` (L1 blocked) or `suppressed` (L2 filtered).
</details>

<details>
<summary><b>Q5: Where are my config, secrets, and database stored?</b></summary>

Everything stays 100% local in **`~/.wakeme/`** (override with `WAKEME_HOME`):
- `~/.wakeme/config.yaml` — Brain & channel configuration (mode `0600`)
- `~/.wakeme/wakeme.db` — Watches, snapshots, alerts, and telemetry
- `~/.wakeme/briefings/` — Daily Markdown intel digests

Delete `~/.wakeme/` at any time for a clean slate.
</details>

<details>
<summary><b>Q6: One-click Install failed — what now?</b></summary>

- **"Node.js is needed first"**: install the LTS version from https://nodejs.org/, restart WakeMe, click **Install** again. (Kimi CLI uses [`uv`](https://docs.astral.sh/uv/getting-started/installation/) instead.)
- **"npm may not write to its global folder"** (common when Node.js came from a Linux package manager): run `npm config set prefix ~/.npm-global` once, then click **Install** again. No `sudo` needed — WakeMe finds CLIs in that folder by itself.
- **Anything else**: the log on the card shows npm's own message, e.g. a network error or a Node.js version that is too old.
</details>

<details>
<summary><b>Q7: No desktop notification appears?</b></summary>

- It shows up on the computer **WakeMe runs on**. For a server or container, use ntfy or Bark instead.
- **Linux**: install `notify-send` (`sudo apt install libnotify-bin`) and run WakeMe inside your desktop session.
- **macOS / Windows**: allow notifications in the system settings (on macOS under *Script Editor*; on Windows under *Windows PowerShell*), and check that Focus / Do Not Disturb is off.
</details>

<details>
<summary><b>Q8: An X watch reports "Watching X (Twitter) needs one of…"?</b></summary>

Add an RSS bridge or an X API token first: see [Watch X (Twitter) Accounts](#watch-x-twitter-accounts). If you use environment variables, set `WAKEME_X_RSS_BASE` or `X_BEARER_TOKEN` and restart WakeMe.
</details>

<details>
<summary><b>Q9: "Test Brain" says the model does not exist?</b></summary>

Providers retire models regularly. Type a current model name from the provider's website into **Model (optional)** and click **Save & Activate** (or set `WAKEME_LLM_MODEL`).
</details>
