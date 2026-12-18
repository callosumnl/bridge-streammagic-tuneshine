# bridge-streammagic-tuneshine

**Evo → Tuneshine**

Toont automatisch de hoes van wat je Cambridge Audio Evo speelt op je Tuneshine, ongeacht de bron:
Spotify Connect, TIDAL/Qobuz, AirPlay, Chromecast, internetradio, USB/UPnP en de Evo CD.

## Wat het doet

- Het script houdt een websocket open naar de Evo (StreamMagic) en krijgt elke wijziging direct door.
- Bij een nieuwe hoes haalt het de afbeelding op, maakt er 64×64 van en stuurt hem naar de Tuneshine.
- Bij **pauze of stop** blijft de hoes staan. Na 5 minuten (`CLEAR_AFTER`) wordt het scherm vrijgegeven.
- Als de **Evo uitgaat** (standby), wordt het scherm meteen vrijgegeven.
- Heeft een bron geen hoes (bijvoorbeeld een analoge ingang), dan wordt het scherm vrijgegeven. Je kunt per bron ook een eigen plaatje laten tonen (zie hieronder).
- Valt de verbinding met de Evo weg, dan maakt het script zelf opnieuw verbinding.

## Installatie op een Raspberry Pi

Elke Raspberry Pi met wifi of netwerkkabel volstaat, ook een **Pi Zero 2 W**. Het script gebruikt nauwelijks rekenkracht.

### 1. Pi klaarmaken (eenmalig)

1. Installeer **Raspberry Pi Imager** op je Mac en zet **Raspberry Pi OS Lite (64-bit)** op een microSD-kaart.
   Bookworm of nieuwer, want het script heeft Python 3.11 of hoger nodig.
2. Vul in de Imager bij *Instellingen bewerken* het volgende in:
   - hostnaam: `evopi`
   - gebruikersnaam en wachtwoord
   - je wifi-netwerk, als je geen kabel gebruikt
   - bij *Services*: **SSH aanzetten**
3. Stop de kaart in de Pi en zet hem aan. Na een paar minuten is hij bereikbaar als `evopi.local`.

Tip: geef de Evo, de Tuneshine en de Pi een vast IP-adres in je router (DHCP-reservering).

### 2. Installeren

Log vanaf je Mac in op de Pi. Vervang `pi` door de gebruikersnaam die je in de Imager hebt gekozen:

```bash
ssh pi@evopi.local
```

Op de Pi (git staat er meestal al op; anders eenmalig `sudo apt-get install -y git`):

```bash
git clone https://github.com/callosumnl/bridge-streammagic-tuneshine.git
cd bridge-streammagic-tuneshine && ./install.sh
```

Is de repository privé, dan vraagt `git clone` om je GitHub-gebruikersnaam en een
[personal access token](https://github.com/settings/tokens) in plaats van je wachtwoord.

**Het installatiescript heeft geen root nodig.** Start het dus zonder `sudo`. Alles komt in je eigen thuismap:

| Wat | Waar |
|---|---|
| Programma en Python-omgeving | `~/.local/share/evo-tuneshine/` |
| Instellingen | `~/.config/evo-tuneshine.env` |
| Dienst | `~/.config/systemd/user/evo-tuneshine.service` (systemd-gebruikersdienst) |

Het installatiescript **zoekt zelf je Evo (of een ander StreamMagic-apparaat) en je Tuneshine** in het netwerk.
Het controleert elk adres via de API van het apparaat, dus andere apparaten worden niet per ongeluk gekozen.
- Eén apparaat gevonden: druk op Enter om het te gebruiken, of typ `n` om zelf een adres in te voeren.
- Meerdere gevonden: kies een nummer.
- Niets gevonden: typ het IP-adres zelf in.

Staat de Evo uit of is hij onbereikbaar, dan blijft het script rustig opnieuw proberen.

#### Automatisch starten bij het opstarten van de Pi

Een gebruikersdienst start normaal pas als je inlogt. Het installatiescript zet daarom *linger* aan,
zodat de dienst ook na een herstart draait zonder dat iemand is ingelogd. Op de meeste systemen
mag een gebruiker dat zelf. Lukt het niet, dan meldt het script dat. Laat dan eenmalig iemand met beheerdersrechten dit uitvoeren:

```bash
sudo loginctl enable-linger pi
```

Dat is de enige stap waarvoor ooit beheerdersrechten nodig kunnen zijn. Hetzelfde geldt voor
`sudo apt-get install -y python3-venv`, als Python geen `venv` heeft (het script meldt dat dan).

### 3. Controleren

```bash
journalctl --user -u evo-tuneshine -f
```

Speel iets af. Je ziet dan `Op Tuneshine: …`. Stop het meekijken met Ctrl+C; de dienst blijft gewoon draaien.
Zie je geen regels, gebruik dan `systemctl --user status evo-tuneshine`.

### Beheer

| Wat | Commando |
|---|---|
| Live log | `journalctl --user -u evo-tuneshine -f` |
| Status | `systemctl --user status evo-tuneshine` |
| Apparaten zoeken | `~/.local/share/evo-tuneshine/run.sh --discover` |
| Opnieuw zoeken en instellen | `./install.sh --reconfigure` |
| Instellingen wijzigen | `nano ~/.config/evo-tuneshine.env` en daarna `systemctl --user restart evo-tuneshine` |
| Stoppen of starten | `systemctl --user stop evo-tuneshine` / `systemctl --user start evo-tuneshine` |
| Tuneshine testen | `~/.local/share/evo-tuneshine/run.sh --test-image ~/.local/share/evo-tuneshine/test_hoes.png` |
| Bijwerken | `cd ~/bridge-streammagic-tuneshine && git pull && ./install.sh` (instellingen blijven bewaard) |
| Verwijderen | `./install.sh --uninstall` |

Had je eerder een versie geïnstalleerd met `sudo` (in `/opt/evo-tuneshine`)? Dan meldt het installatiescript
dat, en geeft het het commando om de oude versie eerst te verwijderen.

## Handmatig draaien (zonder installatie)

Om iets te testen kun je het script ook direct starten, op de Pi of op een andere computer met Python 3.11 of nieuwer:

```bash
python3 -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/python evo_tuneshine.py --discover
venv/bin/python evo_tuneshine.py --test-image test_hoes.png
venv/bin/python evo_tuneshine.py --evo <ip-evo> --tuneshine <ip-tuneshine>
```

## Of met Docker (NAS)

```bash
docker build -t evo-tuneshine .
docker run -d --restart unless-stopped \
  -e EVO_HOST=192.168.1.50 -e TUNESHINE_HOST=192.168.1.60 \
  --name evo-tuneshine evo-tuneshine
```

## Instellingen

| Optie | Omgevingsvariabele | Standaard | Betekenis |
|---|---|---|---|
| `--evo` | `EVO_HOST` | – | IP of hostnaam van de Evo |
| `--tuneshine` | `TUNESHINE_HOST` | `tuneshine.local` | IP of hostnaam van de Tuneshine |
| `--clear-after` | `CLEAR_AFTER` | `300` | Seconden na pauze of stop voordat het scherm wordt vrijgegeven |
| `--fallback-dir` | `FALLBACK_DIR` | – (na installatie: `~/.local/share/evo-tuneshine/fallback`) | Map met eigen plaatjes per bron |
| `--keep-on-exit` | | uit | Hoes laten staan als het script stopt |
| `--discover` | `DISCOVER_EXTRA` | – | Evo's en Tuneshines in het netwerk zoeken en stoppen. `DISCOVER_EXTRA` = extra adressen om te controleren, gescheiden door komma's (bv. in een ander subnet) |
| `--dump` | | uit | Alle meldingen van de Evo loggen |
| `--dry-run` | | uit | Niets naar de Tuneshine sturen |

### Eigen plaatje per bron

Maak een map, bijvoorbeeld `fallback/`, en zet daar plaatjes in die heten naar de bron-ID van de Evo.
De bron-ID's zie je met `--dump` (bijvoorbeeld `AIRPLAY`, `SPDIF_COAX`, `ANALOG`).
`default.png` wordt gebruikt voor elke bron zonder eigen plaatje.
Het plaatje verschijnt alleen als er geen hoes beschikbaar is.

## Cd's (Evo CD)

Bij een cd geeft de Evo in `play_state` geen hoes door. Het script kijkt dan in
`/smoip/zone/now_playing` → `display.art_url`. Daar haalt de app de hoes ook vandaan.
De Evo zoekt cd-hoezen op in **MusicBrainz**. Staat jouw persing daar niet in, dan is er geen hoes.
Met `--dump` zie je bij elke wijziging een `DISPLAY:`-regel met wat het display van de Evo krijgt.

## Opmerkingen

- De Tuneshine-API is niet officieel gedocumenteerd. Het script gebruikt `POST /image` (multipart, 64×64 WebP) en `DELETE /image`. Werkt het na een firmware-update van de Tuneshine niet meer, test dan eerst met `--test-image`.
- De Tuneshine heeft ook eigen koppelingen, zoals Spotify en Roon. Wat hij toont nadat het script het scherm heeft vrijgegeven, hangt af van je Tuneshine-instellingen.
