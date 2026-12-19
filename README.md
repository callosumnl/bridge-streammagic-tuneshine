# bridge-streammagic-tuneshine

**Cambridge Audio StreamMagic → Tuneshine**

Automatically shows the cover art of whatever your Cambridge Audio streamer is playing on your Tuneshine, whatever the source:
Spotify Connect, TIDAL/Qobuz, AirPlay, Chromecast, internet radio, USB/UPnP and CD.

It works with any network player that uses **StreamMagic**, Cambridge Audio's streaming platform and app,
for example the Evo, CXN, MXN10, AXN10, EXN100, 851N and Edge NQ. It was developed and tested on an Evo 150 with an Evo CD;
other models use the same API, but have not been tested.

## What it does

- The script keeps a websocket open to the StreamMagic device and is told about every change straight away.
- When the artwork changes, it fetches the image, scales it to 64×64 and sends it to the Tuneshine.
- On **pause or stop** the artwork stays. After 5 minutes (`CLEAR_AFTER`) the display is released.
- When the **StreamMagic device is switched off** (standby), the display is released straight away.
- If a source has no artwork (an analogue input, for example), the display is released. You can also show a custom image per source (see below).
- If the connection to the StreamMagic device drops, the script reconnects by itself. Meanwhile it treats the device as stopped:
  the artwork stays for `CLEAR_AFTER` seconds, then the display is released until the connection is back.
- If the StreamMagic device or the Tuneshine gets a **new IP address**, the script finds it again by its fixed ID
  (the StreamMagic device's `udn`, the Tuneshine's `hardwareId`) after about a minute of not reaching it.
  The installer stores these IDs; a fixed IP address in your router is still the most reliable.

### In the Tuneshine app

The bridge also sends track information, which the Tuneshine app shows:

| Field | Value |
|---|---|
| Track, artist, album | from the StreamMagic device (for internet radio: the station as artist) |
| Service | the device's source name, including names you set yourself (e.g. *Spotify*, *CD*, *Internet radio*, *Turntable*) |
| Sub-service | the device that is streaming, when the device reports it (e.g. *iPhone* for AirPlay, *Casting Spotify* for Chromecast) |
| Zone | the name of your StreamMagic device (as set in the StreamMagic app) |
| Content type | `radio` for internet radio, otherwise `track` |

- When the next track has the same artwork (same album), only the track information is updated.
- For a source without artwork (e.g. an analogue input), the display is released but the app still shows the source.
- Every image is sent with an expiry of 30 minutes, which the bridge keeps extending while it is in use.
  If the Pi or the bridge stops, the artwork therefore disappears by itself instead of staying on forever.
- During the sleep period set in the Tuneshine app, the bridge does not switch the display on.

## Installing on a Raspberry Pi

Any Raspberry Pi with Wi-Fi or an Ethernet cable will do, including a **Pi Zero 2 W**. The script uses hardly any processing power.

### 1. Preparing the Pi (once)

1. Install **Raspberry Pi Imager** on your computer and write **Raspberry Pi OS Lite (64-bit)** to a microSD card.
   Use Bookworm or newer, as the script needs Python 3.11 or later. Trixie (Python 3.13) is recommended:
   newer versions of the aiostreammagic library need Python 3.12, so on Bookworm you stay on an older version.
2. In the Imager, under *Edit settings*, fill in:
   - hostname: `tuneshinepi`
   - a username and password
   - your Wi-Fi network, if you are not using a cable
   - under *Services*: **enable SSH**
3. Put the card in the Pi and switch it on. After a few minutes it can be reached as `tuneshinepi.local`.

Tip: give the StreamMagic device, the Tuneshine and the Pi a fixed IP address in your router (DHCP reservation).

### 2. Installing

Log in to the Pi from your computer. Replace `pi` with the username you chose in the Imager:

```bash
ssh pi@tuneshinepi.local
```

On the Pi (git is usually already installed; if not, run `sudo apt-get install -y git` once):

```bash
git clone https://github.com/callosumnl/bridge-streammagic-tuneshine.git
cd bridge-streammagic-tuneshine && ./install.sh
```

**The installer does not need root.** Run it without `sudo`. Everything goes into your own home directory:

| What | Where |
|---|---|
| Program and Python environment | `~/.local/share/streammagic-tuneshine/` |
| Settings | `~/.config/streammagic-tuneshine.env` |
| Service | `~/.config/systemd/user/streammagic-tuneshine.service` (systemd user service) |

The installer **finds your StreamMagic device and your Tuneshine** on the network by itself.
It checks every address through the device's own API, so other devices are never picked by mistake.
- One device found: press Enter to use it, or type `n` to enter an address yourself.
- Several found: choose a number.
- Nothing found: type the IP address yourself.

If the StreamMagic device is switched off or unreachable, the script quietly keeps retrying.

#### Starting automatically when the Pi boots

A user service normally only starts when you log in. The installer therefore enables *linger*,
so the service also runs after a reboot without anyone being logged in. On most systems a user
may do this themselves. If it fails, the installer tells you. In that case, ask someone with administrator rights to run this once:

```bash
sudo loginctl enable-linger pi
```

That is the only step that may ever need administrator rights. The same applies to
`sudo apt-get install -y python3-venv`, if Python lacks `venv` (the installer will tell you).

### 3. Checking

```bash
journalctl --user-unit streammagic-tuneshine -f
```

Play something. You will see `On Tuneshine: …`. Stop following the log with Ctrl+C; the service keeps running.
`systemctl --user status streammagic-tuneshine` shows whether the service is running.

Does `journalctl` say *No journal files were found* or show nothing? Raspberry Pi OS keeps the log in memory only,
and then only members of the `adm` or `systemd-journal` group can read it. Run this once and log in again:

```bash
sudo usermod -aG systemd-journal $USER
```

### Management

| What | Command |
|---|---|
| Follow the log | `journalctl --user-unit streammagic-tuneshine -f` |
| Status | `systemctl --user status streammagic-tuneshine` |
| Find devices | `~/.local/share/streammagic-tuneshine/run.sh --discover` |
| Search again and reconfigure | `./install.sh --reconfigure` |
| Change settings | `nano ~/.config/streammagic-tuneshine.env`, then `systemctl --user restart streammagic-tuneshine` |
| Stop or start | `systemctl --user stop streammagic-tuneshine` / `systemctl --user start streammagic-tuneshine` |
| Test the Tuneshine | `~/.local/share/streammagic-tuneshine/run.sh --test-image ~/.local/share/streammagic-tuneshine/test_cover.png` |
| Update | `cd ~/bridge-streammagic-tuneshine && git pull && ./install.sh` (settings are kept) |
| Uninstall | `./install.sh --uninstall` |

Did you install an older version called `evo-tuneshine`? The installer moves it over by itself: it stops and removes
the old service and takes your settings and custom images with it (`EVO_HOST` becomes `STREAMMAGIC_HOST`).
If that version was installed with `sudo` (in `/opt/evo-tuneshine`), the installer gives you the command to remove it first.

## Running by hand (without installing)

For testing you can also start the script directly, on the Pi or on any other computer with Python 3.11 or newer:

```bash
python3 -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/python streammagic_tuneshine.py --discover
venv/bin/python streammagic_tuneshine.py --test-image test_cover.png
venv/bin/python streammagic_tuneshine.py --streammagic <streammagic-ip> --tuneshine <tuneshine-ip>
```

## Or with Docker (NAS)

```bash
docker build -t streammagic-tuneshine .
docker run -d --restart unless-stopped \
  -e STREAMMAGIC_HOST=192.168.1.50 -e TUNESHINE_HOST=192.168.1.60 \
  --name streammagic-tuneshine streammagic-tuneshine
```

## Settings

| Option | Environment variable | Default | Meaning |
|---|---|---|---|
| `--streammagic` | `STREAMMAGIC_HOST` | – | IP address or hostname of the StreamMagic device |
| `--tuneshine` | `TUNESHINE_HOST` | `tuneshine.local` | IP address or hostname of the Tuneshine |
| `--streammagic-udn` | `STREAMMAGIC_UDN` | filled in by the installer | Fixed ID of the StreamMagic device, to find it again if its IP address changes. Learnt automatically on first connection if empty |
| `--tuneshine-id` | `TUNESHINE_ID` | filled in by the installer | Hardware ID (MAC address) of the Tuneshine, for the same purpose. Read from the Tuneshine at start-up if empty |
| `--clear-after` | `CLEAR_AFTER` | `300` | Seconds after pause or stop before the display is released |
| `--fallback-dir` | `FALLBACK_DIR` | – (after installing: `~/.local/share/streammagic-tuneshine/fallback`) | Folder with custom images per source |
| `--keep-on-exit` | | off | Leave the artwork on the display when the script stops |
| `--discover` | `DISCOVER_EXTRA` | – | Find StreamMagic devices and Tuneshines on the network and exit. `DISCOVER_EXTRA` = extra addresses to check, separated by commas (e.g. on another subnet) |
| `--dump` | | off | Log everything the StreamMagic device reports |
| `--dry-run` | | off | Send nothing to the Tuneshine |

The older names `--evo`, `--evo-udn`, `EVO_HOST` and `EVO_UDN` still work.

### Custom image per source

Create a folder, for example `fallback/`, and put images in it named after the device's source ID.
You can see the source IDs with `--dump` (for example `AIRPLAY`, `SPDIF_COAX`, `ANALOG`).
`default.png` is used for any source without an image of its own.
The image only appears when no artwork is available.

## AirPlay

With AirPlay the StreamMagic device only puts the artwork (and sometimes the track info) on its display, not in `play_state`.
The script reads it from `/smoip/zone/now_playing` → `display`, the same way as for CDs, and picks up
changes within 5 seconds. Whether there is artwork depends on the app on your phone: Apple Music and Spotify
send it, many other apps and screen mirroring send sound only.

## Chromecast

With Chromecast (Google Cast) the StreamMagic device puts the title, artist, album and artwork straight into `play_state`,
so the artwork appears right away. The display also reports which app is casting (e.g. "Casting Spotify"),
which the script passes on to the Tuneshine app as the sub-service.

## CDs

For a CD (e.g. an Evo CD connected to an Evo), the StreamMagic device does not include artwork in `play_state`, and it gives the album as "Artist / Album"
(the script keeps just the album). The script then looks in
`/smoip/zone/now_playing` → `display.art_url`, which is where the app gets the artwork from too.
The device looks up CD artwork in **MusicBrainz**. If your pressing is not listed there, there is no artwork.
With `--dump` you will see a `DISPLAY:` line on every change, showing what the device's display receives.

## Notes

- The Tuneshine publishes its API specification at `http://<tuneshine>/openapi.json`. The bridge was built against version 1.0.11 and uses `GET /state`, `POST /image` (multipart 64×64 WebP, and JSON for metadata-only updates) and `DELETE /image`. If a firmware update refuses some of the extra fields, the bridge retries with the basic fields. If it stops working after an update, test with `--test-image` first.
- The Tuneshine's own *preserve artwork* setting also applies: when enabled, the last artwork stays on dimmed after the bridge releases the display.
- The Tuneshine also has its own integrations, such as Spotify and Roon. What it shows after the script has released the display depends on your Tuneshine settings.
