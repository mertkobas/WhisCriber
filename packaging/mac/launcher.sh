#!/bin/bash
# WhisCriber launcher (macOS): Contents/MacOS/WhisCriber inside the app.
#
# 1. First start, or after an update: copy the app's code to
#    ~/Library/Application Support/WhisCriber and create its private Python there with uv
#    (light parts only, 1-2 minutes, internet needed).
# 2. Start the app.
#
# The heavy transcription engine is installed later from the app's Setup page.
# Nothing is written inside the app itself, so it can stay where the user put it.
set -u
# The Finder may start an app whose program is a script under Rosetta (as Intel) on an Apple-chip
# Mac. uv would then install Intel Python, for which there is no transcription engine: start again
# natively. (sysctl.proc_translated is 1 only under Rosetta.)
if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ] && [ -z "${WHISCRIBER_NATIVE:-}" ]; then
  export WHISCRIBER_NATIVE=1
  exec /usr/bin/arch -arm64 /bin/bash "${BASH_SOURCE[0]}" "$@"
fi
CONTENTS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RES="$CONTENTS/Resources"
HOME_DIR="${WHISCRIBER_HOME:-$HOME/Library/Application Support/WhisCriber}"
APP="$HOME_DIR/app"
VENV="$HOME_DIR/venv"
STAMP="$HOME_DIR/installed-version.txt"
LOG="$HOME_DIR/setup.log"
VERSION="$(cat "$RES/app/VERSION")"
mkdir -p "$HOME_DIR"

export WHISCRIBER_HOME="$HOME_DIR" WHISCRIBER_APPDIR="$APP" WHISCRIBER_UV="$RES/uv" WHISCRIBER_ICON="$RES/whiscriber.icns"
export UV_PROJECT_ENVIRONMENT="$VENV" UV_PYTHON_INSTALL_DIR="$HOME_DIR/python" UV_PYTHON_PREFERENCE=only-managed
export UV_CACHE_DIR="${UV_CACHE_DIR:-$HOME_DIR/cache}" UV_NO_PROGRESS=1 PYTHONIOENCODING=utf-8
# Apps started from the Finder do not see programs installed with Homebrew (ffmpeg, ollama).
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

say() {  # a message window; $2 = button. "exec": with & the message is its own process, closed by kill
  exec /usr/bin/osascript -e 'on run argv' -e 'display dialog (item 1 of argv) with title "WhisCriber" buttons {item 2 of argv} default button 1 giving up after 900' -e 'end run' "$1" "$2" >/dev/null 2>&1
}

# A private Python made under Rosetta (WhisCriber 0.10.0 and older) is Intel: make it again.
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ] && [ -x "$VENV/bin/python" ] &&
   ! /usr/bin/file -L "$VENV/bin/python" | grep -q arm64; then
  echo "=== $(date '+%Y-%m-%d %H:%M:%S') Intel Python on an Apple-chip Mac: setting up again" >>"$LOG"
  rm -rf "$VENV" "$HOME_DIR/python"
fi

if [ ! -x "$VENV/bin/python" ] || [ "$(cat "$STAMP" 2>/dev/null)" != "$VERSION" ]; then
  say "Setting up WhisCriber $VERSION. This takes 1-2 minutes and needs the internet. WhisCriber opens by itself when it is ready." "Hide this message" &
  MSG=$!
  {
    echo "=== $(date '+%Y-%m-%d %H:%M:%S') version $VERSION"
    rm -rf "$APP.new" && cp -R "$RES/app" "$APP.new" && rm -rf "$APP" && mv "$APP.new" "$APP" &&
    "$RES/uv" sync --frozen --no-dev --inexact --project "$APP"
  } >>"$LOG" 2>&1
  CODE=$?
  kill "$MSG" 2>/dev/null  # close the "Setting up" message
  if [ $CODE -ne 0 ]; then
    (say "WhisCriber could not finish setting up. Check the internet connection and open WhisCriber again. Details are in: $LOG" "OK")
    exit 1
  fi
  printf '%s' "$VERSION" >"$STAMP"
fi

cd "$HOME_DIR" || exit 1
mkdir -p logs
exec "$VENV/bin/python" -m whiscriber app "$@" >>"$HOME_DIR/logs/app.log" 2>&1
