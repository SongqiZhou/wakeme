#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  🔔 WakeMe — double-click launcher for macOS  /  macOS 双击启动器
#
#  Double-click in Finder: it checks Python, installs WakeMe on the first run, opens
#  http://127.0.0.1:8765 and starts `wakeme ui`. All the steps live in start_wakeme.sh.
#
#  "Apple could not verify start_wakeme.command"?
#  Click Done → System Settings → Privacy & Security → Open Anyway (only once),
#  or run `bash launchers/start_wakeme.sh` in Terminal with no Gatekeeper popup.
#  提示「Apple 无法验证 start_wakeme.command」？点「完成」→ 系统设置 → 隐私与安全性 → 仍要打开（仅需一次），
#  或在终端运行 `bash launchers/start_wakeme.sh`（完全不弹窗）。
# ─────────────────────────────────────────────────────────────────────────────
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/start_wakeme.sh"
