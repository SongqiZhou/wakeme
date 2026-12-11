#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  🔔 WakeMe — double-click launcher for macOS
#
#  Double-click in Finder: it checks Python, installs WakeMe on the first run, opens
#  http://127.0.0.1:8765 and starts `wakeme ui`. All the steps live in start_wakeme.sh.
#
#  "Apple could not verify start_wakeme.command"?
#  Click Done → System Settings → Privacy & Security → Open Anyway (only once),
#  or run `bash launchers/start_wakeme.sh` in Terminal with no Gatekeeper popup.
# ─────────────────────────────────────────────────────────────────────────────
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/start_wakeme.sh"
