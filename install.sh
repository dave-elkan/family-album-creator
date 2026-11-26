#!/bin/zsh
# Installs the weekly Photos album sync as a launchd job.
# Re-run any time to update the script, settings (config.toml) or schedule.
set -euo pipefail

LABEL="niji.family-album"
APP_DIR="$HOME/.local/share/family-album"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/family-album.log"
SRC_DIR="${0:A:h}"

# Schedule: Sunday 07:00 local. If the Mac is asleep, launchd runs it on wake.
WEEKDAY=0
HOUR=7
MINUTE=0

if ! command -v uv >/dev/null; then
  echo "uv is required: brew install uv" >&2
  exit 1
fi

if [[ ! -f "$SRC_DIR/config.toml" ]]; then
  echo "No config.toml. Copy config.example.toml to config.toml and fill in your People names." >&2
  exit 1
fi

mkdir -p "$APP_DIR" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cp "$SRC_DIR/update_family_album.py" "$SRC_DIR/config.toml" "$APP_DIR/"

if [[ ! -x "$APP_DIR/venv/bin/python" ]]; then
  uv venv --python 3.12 "$APP_DIR/venv"
fi
VIRTUAL_ENV="$APP_DIR/venv" uv pip install --quiet --upgrade osxphotos

PY="$APP_DIR/venv/bin/python"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>$APP_DIR/update_family_album.py</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Weekday</key><integer>$WEEKDAY</integer>
    <key>Hour</key><integer>$HOUR</integer>
    <key>Minute</key><integer>$MINUTE</integer>
  </dict>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$UID" "$PLIST"

echo
echo "Installed. Checking people names and library access:"
echo
"$PY" "$APP_DIR/update_family_album.py" --doctor || true

cat <<EOF

Next:
  1. Give Full Disk Access to this binary (System Settings > Privacy & Security
     > Full Disk Access > +, then Cmd-Shift-G and paste the path):
       $(realpath "$PY")
  2. Preview:   $PY $APP_DIR/update_family_album.py --dry-run
  3. Run now:   launchctl kickstart gui/$UID/$LABEL
     Allow the "control Photos" prompt when it appears.
  4. Log:       tail -f $LOG
EOF
