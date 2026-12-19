#!/usr/bin/env bash
# Installs streammagic-tuneshine on a Raspberry Pi (or another Linux system with systemd)
# as a systemd user service for the current user, without root.
#
#   ./install.sh                 install or update (settings are kept)
#   ./install.sh --reconfigure   search for devices again and set the IP addresses again
#   ./install.sh --uninstall     remove
set -euo pipefail

APP=streammagic-tuneshine
OLD_APP=evo-tuneshine   # name used by older versions
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARG="${1:-}"

DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$APP"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
ENVFILE="$CONF_DIR/$APP.env"
UNIT="$CONF_DIR/systemd/user/$APP.service"
OLD_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$OLD_APP"
OLD_ENVFILE="$CONF_DIR/$OLD_APP.env"
OLD_UNIT="$CONF_DIR/systemd/user/$OLD_APP.service"

if [[ $EUID -eq 0 ]]; then
  echo "Run this script without sudo, as the user who should run the service:  ./install.sh" >&2
  exit 1
fi

say() { printf '==> %s\n' "$*"; }

if [[ "$(uname -s)" != "Linux" ]] || ! command -v systemctl >/dev/null 2>&1; then
  echo "This installer is meant for a Raspberry Pi (Linux with systemd)." >&2
  echo "On another computer you can run the script by hand; see README.md." >&2
  exit 1
fi

stop_service() {
  systemctl --user disable --now "$APP" 2>/dev/null || true
}

# ---------------------------------------------------------------- uninstall
if [[ "$ARG" == "--uninstall" ]]; then
  stop_service
  rm -f "$UNIT"
  systemctl --user daemon-reload 2>/dev/null || true
  rm -rf "$DIR"
  echo "Removed. Your settings are still in $ENVFILE (delete it yourself if you like)."
  exit 0
fi

# ---------------------------------------------------------------- find Python (>= 3.11)
say "Looking for Python"
PY=""
for c in ${PYTHON:-} python3 python3.15 python3.14 python3.13 python3.12 python3.11; do
  if command -v "$c" >/dev/null 2>&1 && \
     "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
if [[ -z "$PY" ]]; then
  echo "No Python 3.11 or newer found." >&2
  echo "Use Raspberry Pi OS Bookworm or newer." >&2
  exit 1
fi
echo "   $("$PY" -V) ($PY)"
if ! "$PY" -c 'import venv, ensurepip' 2>/dev/null; then
  echo "Python is missing the 'venv' module. Ask an administrator to install it once:" >&2
  echo "   sudo apt-get install -y python3-venv" >&2
  exit 1
fi

# ---------------------------------------------------------------- old root installation?
for a in "$APP" "$OLD_APP"; do
  if [[ -f /etc/systemd/system/$a.service ]]; then
    echo "Note: an older installation as a system service (with root) is still present." >&2
    echo "Remove it first, otherwise two copies will run at the same time:" >&2
    echo "   sudo systemctl disable --now $a && sudo rm /etc/systemd/system/$a.service && sudo rm -rf /opt/$a" >&2
    exit 1
  fi
done

# ---------------------------------------------------------------- move an older evo-tuneshine installation
if [[ -f "$OLD_UNIT" || -d "$OLD_DIR" || -f "$OLD_ENVFILE" ]]; then
  say "Moving the older evo-tuneshine installation to $APP"
  systemctl --user disable --now "$OLD_APP" 2>/dev/null || true
  rm -f "$OLD_UNIT"
  systemctl --user daemon-reload 2>/dev/null || true
  if [[ -f "$OLD_ENVFILE" && ! -f "$ENVFILE" ]]; then
    mkdir -p "$CONF_DIR"
    sed -e 's/^EVO_HOST=/STREAMMAGIC_HOST=/' -e 's/^EVO_UDN=/STREAMMAGIC_UDN=/' \
        -e "s|$OLD_DIR|$DIR|g" -e "s/evo-tuneshine/$APP/g" "$OLD_ENVFILE" > "$ENVFILE"
    echo "   Settings moved to $ENVFILE"
  fi
  rm -f "$OLD_ENVFILE"
  if [[ -d "$OLD_DIR/fallback" ]] && ls -A "$OLD_DIR/fallback" | grep -q .; then
    mkdir -p "$DIR/fallback"
    cp -n "$OLD_DIR/fallback/"* "$DIR/fallback/" 2>/dev/null || true
    echo "   Custom images moved to $DIR/fallback"
  fi
  rm -rf "$OLD_DIR"
fi

# ---------------------------------------------------------------- files and Python environment
say "Copying files to $DIR"
mkdir -p "$DIR/fallback" "$CONF_DIR"
cp "$SRC/streammagic_tuneshine.py" "$SRC/requirements.txt" "$DIR/"
[[ -f "$SRC/test_cover.png" ]] && cp "$SRC/test_cover.png" "$DIR/"
rm -f "$DIR/test_hoes.png" "$DIR/evo_tuneshine.py"   # names used by older versions

say "Setting up the Python environment (can take a few minutes on a Pi Zero)"
[[ -x "$DIR/venv/bin/python" ]] || "$PY" -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --upgrade pip
"$DIR/venv/bin/pip" install -q -r "$DIR/requirements.txt"

# Start script: loads the settings and starts the program (used by the service)
cat > "$DIR/run.sh" <<EOF
#!/bin/sh
set -a
[ -f "$ENVFILE" ] && . "$ENVFILE"
set +a
exec "$DIR/venv/bin/python" "$DIR/streammagic_tuneshine.py" "\$@"
EOF
chmod 755 "$DIR/run.sh"

# ---------------------------------------------------------------- find and choose devices
# ask_ip <label> <default>; keeps asking until an address is given
ask_ip() {
  local label="$1" fallback="$2" choice=""
  while :; do
    if [[ -n "$fallback" ]]; then
      read -r -p "   IP address of the $label [$fallback]: " choice || true
      choice=${choice:-$fallback}
    else
      read -r -p "   IP address of the $label: " choice || true
    fi
    if [[ -n "$choice" ]]; then echo "$choice"; return; fi
    if [[ ! -t 0 ]]; then echo "No IP address given for the $label." >&2; exit 1; fi
  done
}

# choose <streammagic|tuneshine> <label> <default>; writes the chosen IP address to stdout
choose() {
  local kind="$1" label="$2" fallback="$3" choice n=0 i line
  local list
  while IFS= read -r line; do
    if [[ -n "$line" ]]; then list[$n]="$line"; n=$((n+1)); fi
  done < <(printf '%s' "$FOUND" | "$PY" -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    d = {}
for x in d.get(sys.argv[1], []):
    extra = " ".join(v for v in (x.get("name", ""), "(" + x["model"] + ")" if x.get("model") else "") if v)
    print(x["ip"] + "  " + extra)
' "$kind")
  if (( n == 0 )); then
    echo "   No $label found." >&2
    ask_ip "$label" "$fallback"
  elif (( n == 1 )); then
    echo "   Found: ${list[0]}" >&2
    read -r -p "   Use this one? [Y/n] or type another IP address: " choice || true
    case "$(printf '%s' "$choice" | tr '[:upper:]' '[:lower:]')" in
      ""|y|yes) echo "${list[0]%% *}" ;;
      n|no) ask_ip "$label" "$fallback" ;;
      *) echo "$choice" ;;
    esac
  else
    echo "   Several found:" >&2
    i=0
    while (( i < n )); do echo "     $((i+1))) ${list[$i]}" >&2; i=$((i+1)); done
    read -r -p "   Choose a number [1] or type an IP address: " choice || true
    choice=${choice:-1}
    if [[ "$choice" =~ ^[0-9]+$ ]] && (( choice >= 1 && choice <= n )); then
      echo "${list[$((choice-1))]%% *}"
    else
      echo "$choice"
    fi
  fi
}

# device_id <streammagic|tuneshine> <ip>; prints the fixed ID (udn / hardwareId) of a device found at that IP
device_id() {
  printf '%s' "$FOUND" | "$PY" -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    d = {}
kind, ip = sys.argv[1], sys.argv[2]
field = "udn" if kind == "streammagic" else "id"
print(next((x.get(field, "") for x in d.get(kind, []) if x["ip"] == ip), ""))
' "$1" "$2"
}

if [[ ! -f "$ENVFILE" || "$ARG" == "--reconfigure" ]]; then
  OLD_SM=""; OLD_TS=tuneshine.local
  if [[ -f "$ENVFILE" ]]; then
    OLD_SM=$(sed -n 's/^STREAMMAGIC_HOST=//p' "$ENVFILE"); OLD_TS=$(sed -n 's/^TUNESHINE_HOST=//p' "$ENVFILE")
  fi
  say "Searching the network for devices (takes a few seconds)"
  FOUND=$("$DIR/venv/bin/python" "$DIR/streammagic_tuneshine.py" --discover json 2>/dev/null || echo '{}')
  echo " - Cambridge Audio StreamMagic device:"
  SM=$(choose streammagic "StreamMagic device" "$OLD_SM")
  echo " - Tuneshine:"
  TS=$(choose tuneshine "Tuneshine" "$OLD_TS")
  SM_ID=$(device_id streammagic "${SM:-$OLD_SM}")
  TS_ID=$(device_id tuneshine "${TS:-$OLD_TS}")
  say "Saving settings to $ENVFILE"
  cat > "$ENVFILE" <<EOF
# Settings for streammagic-tuneshine. Restart the service after changing them:  systemctl --user restart $APP
STREAMMAGIC_HOST=${SM:-$OLD_SM}
TUNESHINE_HOST=${TS:-$OLD_TS}
# Fixed IDs, used to find the devices again if their IP addresses change (filled in automatically)
STREAMMAGIC_UDN=$SM_ID
TUNESHINE_ID=$TS_ID
# Seconds after pause/stop before the display is released
CLEAR_AFTER=300
# Folder with custom images per source (e.g. AIRPLAY.png, default.png)
FALLBACK_DIR=$DIR/fallback
EOF
else
  say "Keeping the existing settings in $ENVFILE (to search again: ./install.sh --reconfigure)"
  if ! grep -q '^STREAMMAGIC_UDN=' "$ENVFILE"; then  # settings from an older version: add the fixed IDs
    say "Looking up the fixed IDs of your devices (takes a few seconds)"
    FOUND=$("$DIR/venv/bin/python" "$DIR/streammagic_tuneshine.py" --discover json 2>/dev/null || echo '{}')
    cat >> "$ENVFILE" <<EOF
# Fixed IDs, used to find the devices again if their IP addresses change (filled in automatically)
STREAMMAGIC_UDN=$(device_id streammagic "$(sed -n 's/^STREAMMAGIC_HOST=//p' "$ENVFILE")")
TUNESHINE_ID=$(device_id tuneshine "$(sed -n 's/^TUNESHINE_HOST=//p' "$ENVFILE")")
EOF
  fi
fi

# ---------------------------------------------------------------- install and start the service
if ! systemctl --user show-environment >/dev/null 2>&1; then
  echo "systemctl --user does not work in this session." >&2
  echo "Log in again via ssh (not via su/sudo) and run ./install.sh again." >&2
  exit 1
fi

say "Installing the user service"
mkdir -p "$(dirname "$UNIT")"
cat > "$UNIT" <<EOF
[Unit]
Description=Cambridge Audio StreamMagic cover art to Tuneshine
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$DIR/run.sh
WorkingDirectory=$DIR
Restart=always
RestartSec=10
NoNewPrivileges=yes

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable "$APP" >/dev/null 2>&1
systemctl --user restart "$APP"

# Without 'linger' a user service only starts when you log in and stops when you log out.
LINGER=$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)
if [[ "$LINGER" != "yes" ]]; then
  loginctl enable-linger "$USER" 2>/dev/null || true
  LINGER=$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)
fi

sleep 3
echo
if systemctl --user is-active --quiet "$APP"; then
  echo "Done. $APP is running."
else
  echo "Note: the service is not running. See the log below." >&2
fi
if [[ "$LINGER" == "yes" ]]; then
  echo "The service starts automatically when the Pi boots, even when nobody is logged in."
else
  echo
  echo "NOTE: the service now only runs while you are logged in and stops when you log out." >&2
  echo "To have it run at boot, this administrator command is needed once:" >&2
  echo "   sudo loginctl enable-linger $USER" >&2
fi
echo
# Raspberry Pi OS keeps the journal in memory only; then there is no per-user journal and
# 'journalctl --user' finds nothing. --user-unit reads the system journal, which needs the
# groups adm or systemd-journal.
LOGS=$(journalctl --user-unit "$APP" -n 10 --no-pager -q 2>/dev/null || true)
if [[ -n "$LOGS" ]]; then
  echo "$LOGS"
else
  systemctl --user status "$APP" --no-pager -n 0 2>/dev/null | head -5 || true
  if ! id -nG | grep -qwE 'adm|systemd-journal'; then
    echo
    echo "NOTE: you cannot read the log yet. To be able to, run this administrator command once," >&2
    echo "then log out and in again:" >&2
    echo "   sudo usermod -aG systemd-journal $USER" >&2
  fi
fi
cat <<EOF

Useful commands:
  Follow the log:          journalctl --user-unit $APP -f
  Status:                  systemctl --user status $APP
  Change settings:         nano "$ENVFILE"  &&  systemctl --user restart $APP
  Search again:            ./install.sh --reconfigure
  Show devices:            "$DIR/run.sh" --discover
  Test the Tuneshine:      "$DIR/run.sh" --test-image "$DIR/test_cover.png"
  Stop / start:            systemctl --user stop $APP   /   systemctl --user start $APP
  Update:                  git pull && ./install.sh   (settings are kept)
  Uninstall:               ./install.sh --uninstall
EOF
