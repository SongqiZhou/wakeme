---
name: wakeme
description: Autonomous web intelligence & surveillance agent ("全网盯梢情报官"). Use when the user wants to monitor websites, pricing pages, GitHub releases, Hacker News, Reddit, X (Twitter) accounts, RSS feeds, or local/mcpfs files with a zero-token L1 diff gate and L2 LLM intelligence judge.
---

# WakeMe Skill

WakeMe prowls target web sources and only emits alerts when changes actually match the user's plain-language intent.

## Quick Commands (CLI)

```bash
# First run: 30-second setup wizard (or non-interactive defaults with --yes)
wakeme init --yes

# Check available API presets and zero-API-key local AI CLIs
wakeme providers

# One-command starter watches (github-releases, hn-ai, price-drop, job-radar, rss-digest)
wakeme templates --json
wakeme add --template github-releases --url github://astral-sh/uv
wakeme add --template price-drop --url https://linear.app/pricing

# Create a watch in English or Chinese
wakeme add "Watch github://openai/codex for major releases every 30m"
wakeme add "盯紧 https://example.com/pricing 只要降价就发飞书，每30分钟一次"
wakeme add "Watch x://@OpenAI for new models"   # needs WAKEME_X_RSS_BASE or X_BEARER_TOKEN

# Run one sweep (reuse a logged-in CLI with zero API key, or any API preset)
wakeme run
wakeme --provider claude-cli run
wakeme --provider qwen-cli run
wakeme --provider deepseek run

# Inspect intel briefings, KPIs, or launch the bilingual Radar Web UI
wakeme alerts --limit 10
wakeme status
wakeme ui
```

## MCP Server (Tools + Resources)

Start the zero-dependency stdio MCP server:

```bash
wakeme mcp
```

### Exposed MCP Tools
- `add_watch` — Plan and persist a new watch from natural language (`prompt`, optional `urls`, `interval`, `channels`, `run_baseline`).
- `list_watches` — List configured watches and alert counts (secrets & custom headers redacted).
- `run_check` — Run the L1 diff gate + L2 judge now (`watch_id`, `dry_run`, `offline`, `force`).
- `list_alerts` — Fetch recent structured intel briefings (`limit`, `min_urgency`, `watch_id`).
- `get_status` — Inspect funnel KPIs, L1 noise-filtered skips, and estimated tokens saved.

### Exposed MCP Resources (ideal for `openai/mcpfs` mounts)
- `wakeme://alerts/latest.md` — Markdown digest of the 20 latest intel briefings.
- `wakeme://alerts/latest.json` — Structured JSON feed of recent alerts.
- `wakeme://watches.json` — Active watch fleet (sanitized).
- `wakeme://status.json` — Funnel telemetry and active judge status.

## Using with `openai/mcpfs` (Zero-Context-Bloat Sandbox)

When WakeMe is mounted via `openai/mcpfs` into an isolated agent sandbox:
1. All API keys and webhook secrets stay safely on the host — the sandboxed agent never sees credentials.
2. Any shell-capable agent can inspect live intel with standard Unix commands (`cat`, `grep`) and trigger sweeps via mounted tool scripts without loading MCP SDKs or bloating prompt context.
3. Conversely, WakeMe's built-in `LocalFetcher` can monitor files exposed by *other* `mcpfs` mounts (e.g., `wakeme add "Watch /mnt/mcp/linear/issues.json for P0 regressions"`).
