#!/usr/bin/env bash
# Installeert evo-tuneshine op een Raspberry Pi (of ander Linux-systeem met systemd)
# als systemd-gebruikersdienst voor de huidige gebruiker, zonder root.
#
#   ./install.sh                 installeren of bijwerken (instellingen blijven bewaard)
#   ./install.sh --reconfigure   apparaten opnieuw zoeken en IP-adressen opnieuw instellen
#   ./install.sh --uninstall     verwijderen
set -euo pipefail

APP=evo-tuneshine
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARG="${1:-}"

DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$APP"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
ENVFILE="$CONF_DIR/$APP.env"
UNIT="$CONF_DIR/systemd/user/$APP.service"

if [[ $EUID -eq 0 ]]; then
  echo "Start dit script zonder sudo, als de gebruiker die het moet draaien:  ./install.sh" >&2
  exit 1
fi

say() { printf '==> %s\n' "$*"; }

if [[ "$(uname -s)" != "Linux" ]] || ! command -v systemctl >/dev/null 2>&1; then
  echo "Dit installatiescript is bedoeld voor een Raspberry Pi (Linux met systemd)." >&2
  echo "Op een andere computer kun je het script handmatig draaien; zie README.md." >&2
  exit 1
fi

stop_service() {
  systemctl --user disable --now "$APP" 2>/dev/null || true
}

# ---------------------------------------------------------------- verwijderen
if [[ "$ARG" == "--uninstall" ]]; then
  stop_service
  rm -f "$UNIT"
  systemctl --user daemon-reload 2>/dev/null || true
  rm -rf "$DIR"
  echo "Verwijderd. Instellingen staan nog in $ENVFILE (verwijder die zelf als je wilt)."
  exit 0
fi

# ---------------------------------------------------------------- Python zoeken (>= 3.11)
say "Python zoeken"
PY=""
for c in ${PYTHON:-} python3 python3.15 python3.14 python3.13 python3.12 python3.11; do
  if command -v "$c" >/dev/null 2>&1 && \
     "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
if [[ -z "$PY" ]]; then
  echo "Geen Python 3.11 of nieuwer gevonden." >&2
  echo "Gebruik Raspberry Pi OS Bookworm of nieuwer." >&2
  exit 1
fi
echo "   $("$PY" -V) ($PY)"
if ! "$PY" -c 'import venv, ensurepip' 2>/dev/null; then
  echo "Python mist de module 'venv'. Laat deze eenmalig installeren door een beheerder:" >&2
  echo "   sudo apt-get install -y python3-venv" >&2
  exit 1
fi

# ---------------------------------------------------------------- oude root-installatie?
if [[ -f /etc/systemd/system/$APP.service ]]; then
  echo "Let op: er staat nog een oudere installatie als systeemdienst (met root)." >&2
  echo "Verwijder die eerst, anders draaien er twee tegelijk:" >&2
  echo "   sudo systemctl disable --now $APP && sudo rm /etc/systemd/system/$APP.service && sudo rm -rf /opt/$APP" >&2
  exit 1
fi

# ---------------------------------------------------------------- bestanden en Python-omgeving
say "Bestanden naar $DIR"
mkdir -p "$DIR/fallback" "$CONF_DIR"
cp "$SRC/evo_tuneshine.py" "$SRC/requirements.txt" "$DIR/"
[[ -f "$SRC/test_hoes.png" ]] && cp "$SRC/test_hoes.png" "$DIR/"

say "Python-omgeving (kan op een Pi Zero een paar minuten duren)"
[[ -x "$DIR/venv/bin/python" ]] || "$PY" -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --upgrade pip
"$DIR/venv/bin/pip" install -q -r "$DIR/requirements.txt"

# Startscript: leest de instellingen en start het programma (gebruikt door de dienst)
cat > "$DIR/run.sh" <<EOF
#!/bin/sh
set -a
[ -f "$ENVFILE" ] && . "$ENVFILE"
set +a
exec "$DIR/venv/bin/python" "$DIR/evo_tuneshine.py" "\$@"
EOF
chmod 755 "$DIR/run.sh"

# ---------------------------------------------------------------- apparaten zoeken en kiezen
# ask_ip <omschrijving> <standaard>; vraagt door tot er een adres is
ask_ip() {
  local label="$1" fallback="$2" choice=""
  while :; do
    if [[ -n "$fallback" ]]; then
      read -r -p "   IP-adres van de $label [$fallback]: " choice || true
      choice=${choice:-$fallback}
    else
      read -r -p "   IP-adres van de $label: " choice || true
    fi
    if [[ -n "$choice" ]]; then echo "$choice"; return; fi
    if [[ ! -t 0 ]]; then echo "Geen IP-adres voor de $label opgegeven." >&2; exit 1; fi
  done
}

# choose <evo|tuneshine> <omschrijving> <standaard>; schrijft het gekozen IP naar stdout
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
    echo "   Geen $label gevonden." >&2
    ask_ip "$label" "$fallback"
  elif (( n == 1 )); then
    echo "   Gevonden: ${list[0]}" >&2
    read -r -p "   Deze gebruiken? [J/n] of typ een ander IP-adres: " choice || true
    case "$(printf '%s' "$choice" | tr '[:upper:]' '[:lower:]')" in
      ""|j|ja|y|yes) echo "${list[0]%% *}" ;;
      n|nee|no) ask_ip "$label" "$fallback" ;;
      *) echo "$choice" ;;
    esac
  else
    echo "   Meerdere gevonden:" >&2
    i=0
    while (( i < n )); do echo "     $((i+1))) ${list[$i]}" >&2; i=$((i+1)); done
    read -r -p "   Kies een nummer [1] of typ een IP-adres: " choice || true
    choice=${choice:-1}
    if [[ "$choice" =~ ^[0-9]+$ ]] && (( choice >= 1 && choice <= n )); then
      echo "${list[$((choice-1))]%% *}"
    else
      echo "$choice"
    fi
  fi
}

if [[ ! -f "$ENVFILE" || "$ARG" == "--reconfigure" ]]; then
  OLD_EVO=""; OLD_TS=tuneshine.local
  if [[ -f "$ENVFILE" ]]; then
    OLD_EVO=$(sed -n 's/^EVO_HOST=//p' "$ENVFILE"); OLD_TS=$(sed -n 's/^TUNESHINE_HOST=//p' "$ENVFILE")
  fi
  say "Apparaten zoeken in het netwerk (duurt een paar seconden)"
  FOUND=$("$DIR/venv/bin/python" "$DIR/evo_tuneshine.py" --discover json 2>/dev/null || echo '{}')
  echo " - Cambridge Audio StreamMagic (Evo):"
  EVO=$(choose evo "Evo" "$OLD_EVO")
  echo " - Tuneshine:"
  TS=$(choose tuneshine "Tuneshine" "$OLD_TS")
  say "Instellingen opslaan in $ENVFILE"
  cat > "$ENVFILE" <<EOF
# Instellingen voor evo-tuneshine. Na wijzigen opnieuw starten (zie ./install.sh voor de commando's).
EVO_HOST=${EVO:-$OLD_EVO}
TUNESHINE_HOST=${TS:-$OLD_TS}
# Seconden na pauze/stop voordat het scherm wordt vrijgegeven
CLEAR_AFTER=300
# Map met eigen plaatjes per bron (bv. AIRPLAY.png, default.png)
FALLBACK_DIR=$DIR/fallback
EOF
else
  say "Bestaande instellingen in $ENVFILE blijven behouden (opnieuw zoeken: ./install.sh --reconfigure)"
fi

# ---------------------------------------------------------------- dienst installeren en starten
# Linux / Raspberry Pi: systemd-gebruikersdienst
if ! systemctl --user show-environment >/dev/null 2>&1; then
  echo "systemctl --user werkt niet in deze sessie." >&2
  echo "Log opnieuw in via ssh (niet via su/sudo) en start ./install.sh opnieuw." >&2
  exit 1
fi

say "Gebruikersdienst installeren"
mkdir -p "$(dirname "$UNIT")"
cat > "$UNIT" <<EOF
[Unit]
Description=Evo (StreamMagic) hoes naar Tuneshine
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

# Zonder 'linger' start een gebruikersdienst pas als je inlogt en stopt hij als je uitlogt.
LINGER=$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)
if [[ "$LINGER" != "yes" ]]; then
  loginctl enable-linger "$USER" 2>/dev/null || true
  LINGER=$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)
fi

sleep 3
echo
if systemctl --user is-active --quiet "$APP"; then
  echo "Klaar. evo-tuneshine draait."
else
  echo "Let op: de dienst draait niet. Bekijk de log hieronder." >&2
fi
if [[ "$LINGER" == "yes" ]]; then
  echo "De dienst start automatisch bij het opstarten van de Pi, ook als niemand is ingelogd."
else
  echo
  echo "LET OP: de dienst start nu alleen als je bent ingelogd en stopt als je uitlogt." >&2
  echo "Om hem bij het opstarten te laten draaien is eenmalig dit beheerderscommando nodig:" >&2
  echo "   sudo loginctl enable-linger $USER" >&2
fi
echo
journalctl --user -u "$APP" -n 10 --no-pager 2>/dev/null || systemctl --user status "$APP" --no-pager -n 10 || true
cat <<EOF

Handig:
  Live log bekijken:       journalctl --user -u $APP -f
  Status:                  systemctl --user status $APP
  Instellingen wijzigen:   nano "$ENVFILE"  &&  systemctl --user restart $APP
  Opnieuw zoeken:          ./install.sh --reconfigure
  Apparaten tonen:         "$DIR/run.sh" --discover
  Tuneshine testen:        "$DIR/run.sh" --test-image "$DIR/test_hoes.png"
  Stoppen / starten:       systemctl --user stop $APP   /   systemctl --user start $APP
  Bijwerken:               git pull && ./install.sh   (instellingen blijven bewaard)
  Verwijderen:             ./install.sh --uninstall
EOF
