#!/usr/bin/env python3
"""Toon de hoes van wat de Cambridge Audio Evo (StreamMagic) speelt op een Tuneshine.

Gebruik:
    python evo_tuneshine.py --evo 192.168.1.50 --tuneshine 192.168.1.60

Testhulpjes:
    --dump               toon live wat de Evo meldt (handig om te zien of een cd een hoes-URL geeft)
    --test-image PAD     stuur één afbeelding naar de Tuneshine en stop
    --dry-run            praat niet met de Tuneshine, schrijf de hoes naar laatste_hoes.webp
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import logging
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import httpx
from PIL import Image, ImageOps

log = logging.getLogger("evo-tuneshine")

SIZE = (64, 64)
PLAYING_STATES = {"play", "buffering", "connecting"}
PAUSED_STATES = {"pause", "paused"}


# --------------------------------------------------------------------------- #
# Wat er op het scherm moet staan
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Wanted:
    """Gewenste toestand van de Tuneshine. art_url None = scherm leeg/vrijgeven."""

    art_url: Optional[str] = None
    title: str = ""
    artist: str = ""
    album: str = ""
    source: str = ""
    playing: bool = False
    standby: bool = False

    @property
    def key(self) -> Optional[str]:
        return self.art_url


def wanted_from_client(client, evo_host: str) -> Wanted:
    """Lees de huidige toestand van de Evo uit (aiostreammagic-client)."""
    try:
        state = client.state
        play = client.play_state
    except Exception:  # nog geen data binnen
        return Wanted()

    if not state.power:
        return Wanted(standby=True)

    md = play.metadata
    status = (play.state or "").lower()
    if status not in PLAYING_STATES and status not in PAUSED_STATES:
        return Wanted(source=state.source or "")

    art = md.art_url
    if art and not art.startswith(("http://", "https://")):
        art = urljoin(f"http://{evo_host}/", art)  # relatieve URL van de Evo zelf

    return Wanted(
        art_url=art or None,
        title=md.title or md.name or "",
        artist=md.artist or (md.station if md.station != (md.title or md.name) else "") or "",
        album=md.album or "",
        source=md.source or state.source or "",
        playing=status in PLAYING_STATES,
    )


# --------------------------------------------------------------------------- #
# Afbeelding
# --------------------------------------------------------------------------- #
def to_tuneshine_webp(raw: bytes) -> bytes:
    """Maak een 64x64 lossless WebP van willekeurige afbeeldingsbytes."""
    with Image.open(io.BytesIO(raw)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img = ImageOps.fit(img, SIZE, method=Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="WEBP", lossless=True)
        return out.getvalue()


# --------------------------------------------------------------------------- #
# Tuneshine
# --------------------------------------------------------------------------- #
class Tuneshine:
    def __init__(self, host: str, http: httpx.AsyncClient, dry_run: bool = False):
        self.base = host if host.startswith("http") else f"http://{host}"
        self.http = http
        self.dry_run = dry_run

    async def show(self, webp: bytes, meta: dict) -> None:
        if self.dry_run:
            Path("laatste_hoes.webp").write_bytes(webp)
            log.info("[dry-run] hoes geschreven naar laatste_hoes.webp  %s", meta)
            return
        files = {
            "image": ("cover.webp", webp, "image/webp"),
            "metadata": (None, json.dumps(meta), "application/json"),
        }
        r = await self.http.post(f"{self.base}/image", files=files)
        r.raise_for_status()

    async def clear(self) -> None:
        if self.dry_run:
            log.info("[dry-run] scherm vrijgeven")
            return
        r = await self.http.delete(f"{self.base}/image")
        if r.status_code not in (200, 202, 204, 404):
            r.raise_for_status()


# --------------------------------------------------------------------------- #
# Koppeling
# --------------------------------------------------------------------------- #
class Bridge:
    def __init__(self, tuneshine: Tuneshine, http: httpx.AsyncClient, clear_after: float,
                 fallback_dir: Optional[Path] = None, evo_host: Optional[str] = None):
        self.ts = tuneshine
        self.evo_host = evo_host
        self.http = http
        self.clear_after = clear_after
        self.fallback_dir = fallback_dir
        self.wanted = Wanted()
        self.changed = asyncio.Event()
        self.shown_hash: Optional[str] = None  # wat staat er nu op het scherm
        self.cache: dict[str, bytes] = {}

    def update(self, w: Wanted) -> None:
        """Snel en goedkoop: wordt bij elke Evo-melding aangeroepen (ook elke seconde voor de positie)."""
        if w != self.wanted:
            self.wanted = w
            self.changed.set()

    async def _fetch(self, url: str) -> bytes:
        local = bool(self.evo_host) and f"//{self.evo_host}" in url
        if local or url not in self.cache:
            r = None
            m = re.match(r"^(https?://coverartarchive\.org/.+/\d+)\.(jpg|png|gif)$", url)
            if m:  # Cover Art Archive (cd's): kleine versie is veel sneller dan het origineel
                try:
                    r = await self.http.get(f"{m.group(1)}-250.jpg", follow_redirects=True)
                    r.raise_for_status()
                except Exception:
                    r = None
            if r is None:
                r = await self.http.get(url, follow_redirects=True)
                r.raise_for_status()
            webp = to_tuneshine_webp(r.content)
            if local:
                return webp
            self.cache[url] = webp
            if len(self.cache) > 50:
                self.cache.pop(next(iter(self.cache)))
        return self.cache[url]

    async def _display_art_url(self) -> Optional[str]:
        """Hoes zoals het display/de app hem toont: /smoip/zone/now_playing -> display.art_url.
        Hier staat o.a. de cd-hoes, ook als play_state geen art_url heeft."""
        if not self.evo_host:
            return None
        try:
            r = await self.http.get(f"http://{self.evo_host}/smoip/zone/now_playing")
            r.raise_for_status()
            art = (r.json().get("data", {}).get("display", {}) or {}).get("art_url")
        except Exception as e:
            log.debug("now_playing uitlezen mislukt: %s", e)
            return None
        if art and not art.startswith(("http://", "https://")):
            art = urljoin(f"http://{self.evo_host}/", art)
        return art or None

    def _fallback(self, source: str) -> Optional[bytes]:
        """Eigen plaatje per bron, bv. fallback/AIRPLAY.png of fallback/default.png."""
        if not self.fallback_dir or not source:
            return None
        for name in (source, source.lower(), "default"):
            for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                p = self.fallback_dir / f"{name}{ext}"
                if p.is_file():
                    return to_tuneshine_webp(p.read_bytes())
        return None

    async def _apply(self, w: Wanted) -> None:
        webp: Optional[bytes] = None
        art_url = w.art_url
        if not art_url and (w.playing or w.title):
            art_url = await self._display_art_url()
            if art_url:
                log.debug("Hoes via display/now_playing: %s", art_url)
        if art_url:
            try:
                webp = await self._fetch(art_url)
            except Exception as e:
                log.warning("Hoes ophalen mislukt (%s): %s", art_url, e)
        if webp is None and w.source:
            webp = self._fallback(w.source)

        if webp is None:
            if self.shown_hash is not None:
                log.info("Geen hoes beschikbaar (bron %s) - scherm vrijgeven", w.source or "-")
                await self.ts.clear()
                self.shown_hash = None
            return

        h = hashlib.sha1(webp).hexdigest()
        if h == self.shown_hash:
            return
        meta = {"trackName": w.title, "artistName": w.artist, "albumName": w.album,
                "serviceName": f"Cambridge Audio Evo ({w.source})" if w.source else "Cambridge Audio Evo"}
        await self.ts.show(webp, meta)
        self.shown_hash = h
        log.info("%s: %s - %s [%s]", "Hoes klaar (dry-run)" if self.ts.dry_run else "Op Tuneshine",
                 w.artist or "?", w.album or w.title or "?", w.source)

    async def run(self) -> None:
        idle_since: Optional[float] = None
        loop = asyncio.get_running_loop()
        while True:
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            self.changed.clear()
            w = self.wanted

            if w.standby:  # Evo uit: meteen vrijgeven
                idle_since = None
                try:
                    await self._apply(Wanted())
                except Exception as e:
                    log.warning("Tuneshine vrijgeven mislukt: %s", e)
                continue

            # Bij pauze/stop de hoes nog even laten staan, daarna vrijgeven.
            if w.playing:
                idle_since = None
            elif idle_since is None:
                idle_since = loop.time()
            if not w.playing and loop.time() - idle_since >= self.clear_after:
                w = Wanted()
            elif not w.playing and w.art_url is None and self.shown_hash is not None:
                continue  # oude hoes laten staan tot de timeout

            try:
                await self._apply(w)
            except Exception as e:
                log.warning("Tuneshine bijwerken mislukt: %s - opnieuw over 10 s", e)
                await asyncio.sleep(10)
                self.changed.set()


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# Apparaten zoeken in het netwerk
# --------------------------------------------------------------------------- #
def _local_ipv4s() -> list[str]:
    """IPv4-adressen van deze computer (geen loopback)."""
    import socket
    import subprocess

    ips: set[str] = set()
    try:  # verstuurt niets; bepaalt alleen via welke interface verkeer zou gaan
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            ips.add(sk.getsockname()[0])
    except OSError:
        pass
    try:  # Linux / Raspberry Pi
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
        ips.update(x for x in out.split() if x.count(".") == 3)
    except Exception:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))


async def _probe_evo(http: httpx.AsyncClient, ip: str) -> Optional[dict]:
    try:
        r = await http.get(f"http://{ip}/smoip/system/info")
        d = r.json().get("data", {})
        if r.status_code == 200 and "udn" in d and ("model" in d or "name" in d):
            return {"ip": ip, "name": d.get("name", ""), "model": d.get("model", "")}
    except Exception:
        pass
    return None


async def _probe_tuneshine(http: httpx.AsyncClient, ip: str) -> Optional[dict]:
    try:
        r = await http.get(f"http://{ip}/state")
        d = r.json()
        if r.status_code == 200 and isinstance(d, dict) and "imageSource" in d:
            name = d.get("name") or d.get("deviceName") or "Tuneshine"
            return {"ip": ip, "name": name}
    except Exception:
        pass
    return None


async def discover(timeout: float = 1.5, extra_hosts: Optional[list[str]] = None) -> dict:
    """Zoek Cambridge Audio StreamMagic-apparaten en Tuneshines in het lokale /24-netwerk."""
    import ipaddress
    import socket

    candidates: dict[str, None] = {}
    # mDNS-namen eerst (werkt als de computer .local kan opzoeken)
    for name in ["tuneshine.local", *(extra_hosts or [])]:
        try:
            for info in socket.getaddrinfo(name, 80, socket.AF_INET):
                candidates[info[4][0]] = None
        except OSError:
            pass
    for ip in _local_ipv4s():
        net = ipaddress.ip_network(f"{ip}/24", strict=False)
        for h in net.hosts():
            if str(h) != ip:
                candidates[str(h)] = None

    limits = httpx.Limits(max_connections=128)
    sem = asyncio.Semaphore(128)
    async with httpx.AsyncClient(timeout=timeout, limits=limits) as http:
        async def check(ip):
            async with sem:
                return await _probe_evo(http, ip), await _probe_tuneshine(http, ip)
        results = await asyncio.gather(*(check(ip) for ip in candidates))

    key = lambda d: tuple(int(x) for x in d["ip"].split("."))
    evos = sorted((e for e, _ in results if e), key=key)
    shines = sorted((t for _, t in results if t), key=key)
    return {"evo": evos, "tuneshine": shines}


async def main_async(args) -> None:
    if args.discover is not None:
        extra = [h.strip() for h in os.getenv("DISCOVER_EXTRA", "").split(",") if h.strip()]
        found = await discover(extra_hosts=extra)
        if args.discover == "json":
            print(json.dumps(found))
        else:
            print(f"Gezocht in: {', '.join(n + '.0/24' for n in sorted({i.rsplit('.', 1)[0] for i in _local_ipv4s()})) or '-'}")
            print("Cambridge Audio StreamMagic:")
            for e in found["evo"] or [{"ip": "niets gevonden", "name": "", "model": ""}]:
                print(f"  {e['ip']:<16} {e['name']} {('(' + e['model'] + ')') if e['model'] else ''}")
            print("Tuneshine:")
            for t in found["tuneshine"] or [{"ip": "niets gevonden", "name": ""}]:
                print(f"  {t['ip']:<16} {t['name']}")
        return

    from aiostreammagic import StreamMagicClient

    async with httpx.AsyncClient(timeout=15) as http:
        ts = Tuneshine(args.tuneshine, http, dry_run=args.dry_run)

        if args.test_image:
            await ts.show(to_tuneshine_webp(Path(args.test_image).read_bytes()),
                          {"trackName": "Test", "artistName": "evo-tuneshine"})
            log.info("Testafbeelding verstuurd.")
            return

        bridge = Bridge(ts, http, args.clear_after,
                        Path(args.fallback_dir) if args.fallback_dir else None, evo_host=args.evo)

        async def _dump_display():
            try:
                r = await http.get(f"http://{args.evo}/smoip/zone/now_playing")
                log.info("DISPLAY: %s", r.json().get("data", {}).get("display"))
            except Exception as e:
                log.info("DISPLAY: niet uit te lezen (%s)", e)

        async def on_update(c, _cb_type=None):
            w = wanted_from_client(c, args.evo)
            if args.dump and w != bridge.wanted:
                try:
                    md = c.play_state.metadata
                    log.info("EVO: power=%s bron=%s status=%s md=%s", c.state.power,
                             c.state.source, c.play_state.state, md.to_dict())
                    asyncio.create_task(_dump_display())
                except Exception:
                    pass
            bridge.update(w)

        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                asyncio.get_running_loop().add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass

        # Blijf proberen tot de Evo bereikbaar is (bv. Pi start eerder op dan de Evo).
        # Na de eerste verbinding herstelt aiostreammagic zelf een weggevallen verbinding.
        wait = 5
        while True:
            client = StreamMagicClient(args.evo)
            await client.register_state_update_callbacks(on_update)
            log.info("Verbinden met Evo op %s ...", args.evo)
            try:
                await client.connect()
                break
            except Exception as e:
                log.warning("Evo niet bereikbaar (%s) - opnieuw over %d s", e, wait)
                try:
                    await client.disconnect()
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=wait)
                    log.info("Gestopt.")
                    return
                except asyncio.TimeoutError:
                    pass
                wait = min(wait * 2, 60)
        log.info("Verbonden: %s", client.info.name)

        worker = asyncio.create_task(bridge.run())
        await stop.wait()
        worker.cancel()
        await client.disconnect()
        if not args.keep_on_exit:
            try:
                await ts.clear()
            except Exception:
                pass


def main() -> None:
    p = argparse.ArgumentParser(description="Evo (StreamMagic) hoes -> Tuneshine")
    p.add_argument("--evo", default=os.getenv("EVO_HOST"), help="IP/hostnaam van de Evo (of EVO_HOST)")
    p.add_argument("--tuneshine", default=os.getenv("TUNESHINE_HOST", "tuneshine.local"),
                   help="IP/hostnaam van de Tuneshine (of TUNESHINE_HOST)")
    p.add_argument("--clear-after", type=float, default=float(os.getenv("CLEAR_AFTER", "300")),
                   help="seconden na pauze/stop voordat het scherm wordt vrijgegeven (standaard 300)")
    p.add_argument("--fallback-dir", default=os.getenv("FALLBACK_DIR"),
                   help="map met plaatjes per bron (bv. AIRPLAY.png, default.png) voor als er geen hoes is")
    p.add_argument("--dump", action="store_true", help="log alles wat de Evo meldt")
    p.add_argument("--dry-run", action="store_true", help="niets naar de Tuneshine sturen")
    p.add_argument("--test-image", help="stuur deze afbeelding naar de Tuneshine en stop")
    p.add_argument("--discover", nargs="?", const="text", choices=["text", "json"],
                   help="zoek Evo/StreamMagic-apparaten en Tuneshines in het netwerk en stop")
    p.add_argument("--keep-on-exit", action="store_true", help="hoes laten staan bij afsluiten")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not args.evo and not args.test_image and args.discover is None:
        p.error("geef --evo op (of zet EVO_HOST)")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
