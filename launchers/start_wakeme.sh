#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  🔔 WakeMe — double-click launcher for Linux  /  Linux 双击启动器
#
#  1. finds Python 3.10+                      查找 Python 3.10+
#  2. installs WakeMe on the first run only    仅首次运行时安装 WakeMe
#  3. opens http://127.0.0.1:8765 in your browser and starts `wakeme ui`
#                                              打开浏览器并启动控制台
#
#  Nothing here needs sudo. The install goes into a private `.venv` folder next to
#  the source code (or, if venv is unavailable, into your user site-packages).
#  Optional: WAKEME_PORT=9000 ./start_wakeme.sh
#
#  File manager opens this as text? Right-click → Properties → "Allow executing
#  file as program", then "Run in Terminal". / 右键 → 属性 → 允许作为程序执行。
#
#  launchers/start_wakeme.command (macOS) runs this same script.
# ─────────────────────────────────────────────────────────────────────────────
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
PORT="${WAKEME_PORT:-8765}"
VENV="$ROOT/.venv"

# A double-clicked window gets a minimal PATH on some systems; add the usual places where
# Python and the AI CLIs (claude, codex, kimi, …) live so WakeMe can find them.
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/.npm-global/bin:$HOME/.bun/bin"

fail() {
  printf '\n❌ %s\n' "$1" >&2
  # Keep the window open so the message can be read.
  if [ -t 0 ]; then printf '\nPress Enter to close / 按回车键关闭… '; read -r _; fi
  exit 1
}

is_python_ok() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; }
# Runs from / so that a stray folder named "wakeme" cannot be mistaken for the package.
has_wakeme() { (cd / && "$1" -c 'import wakeme.web.app, uvicorn') >/dev/null 2>&1; }

find_python() {
  local name
  for name in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python; do
    if command -v "$name" >/dev/null 2>&1 && is_python_ok "$name"; then
      command -v "$name"
      return 0
    fi
  done
  return 1
}

echo "🔔 WakeMe"

if [ -x "$VENV/bin/python" ] && has_wakeme "$VENV/bin/python"; then
  PY="$VENV/bin/python"
else
  PY="$(find_python)" || fail "Python 3.10+ was not found. Install it from https://www.python.org/downloads/ and double-click again.
   未找到 Python 3.10+，请先从上面的网址安装，然后再次双击。"
  if ! has_wakeme "$PY"; then
    [ -f "$ROOT/pyproject.toml" ] || fail "pyproject.toml not found. Keep this file inside the WakeMe 'launchers' folder.
   请把本文件保留在 WakeMe 的 launchers 文件夹内。"
    echo "📦 First run: installing WakeMe (about a minute)… / 首次运行，正在安装（约 1 分钟）…"
    if "$PY" -m venv "$VENV" >/dev/null 2>&1 && "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
      PY="$VENV/bin/python"
      "$PY" -m pip install --quiet --disable-pip-version-check -e "$ROOT" \
        || fail "Installation failed — see the message above. / 安装失败，请查看上方信息。"
    else
      "$PY" -m pip install --quiet --disable-pip-version-check --user -e "$ROOT" \
        || fail "Installation failed. On Debian/Ubuntu run: sudo apt install python3-venv — then double-click again.
   安装失败。Debian/Ubuntu 请先运行上面的命令，然后再次双击。"
    fi
  fi
fi

echo "🌐 http://127.0.0.1:$PORT"
echo "   Keep this window open while you use WakeMe; close it to stop."
echo "   使用期间请保持本窗口打开，关闭窗口即停止 WakeMe。"
# Start in ~/.wakeme so daily Markdown briefings land there, next to the config and database.
mkdir -p "$HOME/.wakeme" && cd "$HOME/.wakeme" || cd "$HOME" || true
"$PY" -m wakeme ui --open --port "$PORT"
code=$?
# 130 / 143: stopped with Ctrl+C or by closing the window — not an error.
case "$code" in
  0 | 130 | 143) exit 0 ;;
  *) fail "WakeMe stopped unexpectedly (code $code). Is port $PORT used by another program? / WakeMe 意外退出，端口 $PORT 可能被占用。" ;;
esac
