#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  🔔 WakeMe — double-click launcher for macOS  /  macOS 双击启动器
#
#  Double-click in Finder: it checks Python, installs WakeMe on the first run, opens
#  http://127.0.0.1:8765 and starts `wakeme ui`. All the steps live in start_wakeme.sh.
#
#  "Cannot be opened because it is from an unidentified developer"?
#  Right-click the file → Open → Open (only needed once).
#  提示「无法打开，因为来自身份不明的开发者」？右键点击本文件 → 打开 → 打开（仅需一次）。
# ─────────────────────────────────────────────────────────────────────────────
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/start_wakeme.sh"
