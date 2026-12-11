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

### Step 3: Set Up Wake-Up Channels (`🔔 Wake-Up Channels`)
Configure any combination of **Slack, Discord, Telegram, Feishu (Lark), DingTalk, Generic JSON Webhook**, or **Local Markdown Digests**, then click **`Send Test`** to verify a real `🔔 WakeMe test wake-up!` lands on your phone or chat app.

### Step 4: Deploy Your First Real Watch
Close Settings and use the **Deploy New Watch** bar at the top:
- Click any **Quick Starter Chip** (GitHub Releases, HN AI Launches, Price Drop, Job Radar) to pre-fill a ready-to-use prompt; OR
- Type your goal in plain English (or Chinese), e.g.:
  - `Watch github://openai/codex for major releases every 30m`
  - `Watch https://linear.app/pricing for price drops or new tiers every 6h`
  - `Watch hn://search?q=ai+agent&points=100 for major open-source launches every 2h`
- Click **Deploy**, then click **Sweep Now** on the watch card to capture its initial baseline.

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
<summary><b>Q7: "Test Brain" says the model does not exist?</b></summary>

Providers retire models regularly. Type a current model name from the provider's website into **Model (optional)** and click **Save & Activate** (or set `WAKEME_LLM_MODEL`).
</details>
