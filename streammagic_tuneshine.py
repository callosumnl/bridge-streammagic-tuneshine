#!/usr/bin/env python3
"""Show the cover art of whatever a Cambridge Audio StreamMagic device is playing on a Tuneshine.

Works with any network player that uses StreamMagic, e.g. Evo, CXN, MXN10, AXN10, EXN100, 851N and Edge NQ.

Usage:
    python streammagic_tuneshine.py --streammagic 192.168.1.50 --tuneshine 192.168.1.60

Testing aids:
    --discover           find StreamMagic devices and Tuneshines on the network
    --dump               log everything the StreamMagic device reports (useful to check whether a CD has artwork)
    --test-image PATH    send a single image to the Tuneshine and exit
    --dry-run            do not talk to the Tuneshine; write the artwork to last_cover.webp instead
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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import httpx
from PIL import Image, ImageOps

log = logging.getLogger("streammagic-tuneshine")

SIZE = (64, 64)
# Fields of the API's TrackMetadata schema (accepted by every endpoint that takes metadata)
TRACK_FIELDS = {"trackName", "artistName", "albumName", "serviceName", "subServiceName", "itemId",
                "serviceIconUrl", "zoneName", "accountName", "accountId", "idle", "overridable"}
IMAGE_TTL = 1800        # the Tuneshine clears our image by itself after this many seconds...
REFRESH_EVERY = 600     # ...unless we extend it; a safety net in case the bridge stops
REDISCOVER_AFTER = 60   # unreachable for this long: search the network for the device's ID
RESCAN_EVERY = 300      # at most one network search per device per this many seconds
PLAYING_STATES = {"play", "buffering", "connecting"}
PAUSED_STATES = {"pause", "paused"}


# --------------------------------------------------------------------------- #
# What should be on the display
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Wanted:
    """Desired state of the Tuneshine. art_url None means: clear/release the display."""

    art_url: Optional[str] = None
    title: str = ""
    artist: str = ""
    album: str = ""
    source: str = ""           # source ID, e.g. SPOTIFY, CD, IR
    source_name: str = ""      # name as shown on the device, e.g. "Spotify", "CD", "Internet radio"
    zone: str = ""             # name of the StreamMagic device
    sub_service: str = ""      # e.g. the device that is casting: "My iPhone" (AirPlay)
    content_type: str = "track"
    playing: bool = False
    standby: bool = False

    def metadata(self) -> dict:
        """Track metadata in the form the Tuneshine API expects (TrackMetadata)."""
        if not (self.title or self.artist or self.album or self.playing):
            return {}
        meta = {
            "trackName": self.title,
            "artistName": self.artist,
            "albumName": self.album,
            "serviceName": self.source_name or self.source or "Cambridge Audio",
            "subServiceName": self.sub_service,
            "zoneName": self.zone or "Cambridge Audio",
            "contentType": self.content_type,
            "itemId": hashlib.sha1("|".join(
                (self.source, self.title, self.artist, self.album)).encode()).hexdigest()[:16],
        }
        return {k: v for k, v in meta.items() if v}


def _strip_artist(album: str, artist: str) -> str:
    """CD metadata from MusicBrainz gives the album as "Artist / Album"; keep just the album."""
    if artist and album.startswith(f"{artist} / "):
        return album[len(artist) + 3:]
    return album


def wanted_from_client(client, sm_host: str) -> Wanted:
    """Read the current state of the StreamMagic device (aiostreammagic client)."""
    try:
        state = client.state
        play = client.play_state
    except Exception:  # no data received yet
        return Wanted()

    if not state.power:
        return Wanted(standby=True)

    md = play.metadata
    source = md.source or state.source or ""
    # Prefer the name from the device's source list: it includes names you set yourself.
    source_name = next((s.name for s in getattr(client, "sources", []) if s.id == source), "") \
        or md.name or source
    try:
        zone = client.info.name
    except Exception:
        zone = ""
    status = (play.state or "").lower()
    if status not in PLAYING_STATES and status not in PAUSED_STATES:
        return Wanted(source=source, source_name=source_name, zone=zone)

    cls = (md.class_name or "").lower()
    if "podcast" in cls:
        content_type = "podcast"
    elif "radio" in cls or source == "IR":
        content_type = "radio"
    else:
        content_type = "track"

    art = md.art_url
    if art and not art.startswith(("http://", "https://")):
        art = urljoin(f"http://{sm_host}/", art)  # relative URL served by the device itself

    return Wanted(
        art_url=art or None,
        title=md.title or "",  # md.name is the source name (e.g. "Spotify"), not a title
        artist=md.artist or (md.station if md.station != md.title else "") or "",
        album=_strip_artist(md.album or "", md.artist or ""),
        source=source,
        source_name=source_name,
        zone=zone,
        content_type=content_type,
        playing=status in PLAYING_STATES,
    )


# --------------------------------------------------------------------------- #
# Image
# --------------------------------------------------------------------------- #
def to_tuneshine_webp(raw: bytes) -> bytes:
    """Turn arbitrary image bytes into a 64x64 lossless WebP."""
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

    async def show(self, webp: bytes, meta: dict, image_url: Optional[str] = None) -> None:
        """Upload a 64x64 WebP with metadata (POST /image, multipart)."""
        meta = {**meta, "showDuringSleep": False, "expiresIn": IMAGE_TTL}
        if image_url and image_url.startswith(("http://", "https://")):
            meta["imageUrl"] = image_url  # lets the Tuneshine app show the full-size artwork
        if self.dry_run:
            Path("last_cover.webp").write_bytes(webp)
            log.info("[dry-run] artwork written to last_cover.webp  %s", meta)
            return
        def files(m):
            return {"image": ("cover.webp", webp, "image/webp"),
                    "metadata": (None, json.dumps(m), "application/json")}
        r = await self.http.post(f"{self.base}/image", files=files(meta))
        if r.status_code == 400:  # older firmware may refuse extra fields: retry with the basics
            basic = {k: v for k, v in meta.items()
                     if k in TRACK_FIELDS or k in ("showDuringSleep", "expiresIn")}
            log.debug("Tuneshine refused metadata (%s); retrying with basic fields", r.text)
            r = await self.http.post(f"{self.base}/image", files=files(basic))
        r.raise_for_status()

    async def update_metadata(self, meta: dict) -> None:
        """Change only the metadata (and extend the expiry) of the current image."""
        meta = {**meta, "expiresIn": IMAGE_TTL}
        if self.dry_run:
            log.info("[dry-run] metadata update  %s", meta)
            return
        r = await self.http.post(f"{self.base}/image", json=meta)
        r.raise_for_status()

    async def clear(self, meta: Optional[dict] = None) -> None:
        """Remove our image. With metadata, the Tuneshine app still shows what is playing."""
        if self.dry_run:
            log.info("[dry-run] releasing display  %s", meta or "")
            return
        meta = {k: v for k, v in (meta or {}).items() if k in TRACK_FIELDS}
        if meta:
            r = await self.http.request("DELETE", f"{self.base}/image", json=meta)
        else:
            r = await self.http.delete(f"{self.base}/image")
        if r.status_code not in (200, 202, 204, 404):
            r.raise_for_status()


# --------------------------------------------------------------------------- #
# Bridge
# --------------------------------------------------------------------------- #
class Bridge:
    def __init__(self, tuneshine: Tuneshine, http: httpx.AsyncClient, clear_after: float,
                 fallback_dir: Optional[Path] = None, sm_host: Optional[str] = None,
                 tuneshine_id: Optional[str] = None):
        self.ts = tuneshine
        self.tuneshine_id = tuneshine_id
        self.ts_failing_since: Optional[float] = None
        self.ts_last_scan = float("-inf")
        self.sm_host = sm_host
        self.http = http
        self.clear_after = clear_after
        self.fallback_dir = fallback_dir
        self.wanted = Wanted()
        self.changed = asyncio.Event()
        self.shown_hash: Optional[str] = None  # what is on the display right now
        self.shown_meta: dict = {}             # metadata last sent to the Tuneshine
        self.sent_at = 0.0                     # when we last told the Tuneshine anything
        self.cache: dict[str, bytes] = {}
        self.dump = False                      # log every change of the device's display
        self._last_display: Optional[dict] = None

    def update(self, w: Wanted) -> None:
        """Quick and cheap: called on every StreamMagic update (including once a second for the position)."""
        if w != self.wanted:
            self.wanted = w
            self.changed.set()

    async def _fetch(self, url: str) -> bytes:
        # URLs on the StreamMagic device itself may serve different content under the same URL: never cache those.
        local = bool(self.sm_host) and f"//{self.sm_host}" in url
        if local or url not in self.cache:
            r = None
            m = re.match(r"^(https?://coverartarchive\.org/.+/\d+)\.(jpg|png|gif)$", url)
            if m:  # Cover Art Archive (CDs): the small version is much faster than the original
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

    async def _display(self) -> dict:
        """What the device's display and the app show: /smoip/zone/now_playing -> display.
        For CD and AirPlay the artwork (art_url) and, for AirPlay, the track info
        (line1/2/3) only appear here, not in play_state."""
        if not self.sm_host:
            return {}
        try:
            r = await self.http.get(f"http://{self.sm_host}/smoip/zone/now_playing")
            r.raise_for_status()
            display = r.json().get("data", {}).get("display", {}) or {}
        except Exception as e:
            log.debug("Reading now_playing failed: %s", e)
            return {}
        # Ignore the playback position so --dump only logs real changes.
        compare = {k: v for k, v in display.items() if k != "progress"}
        if self.dump and compare != self._last_display:
            log.info("DISPLAY: %s", display)
        self._last_display = compare
        art = display.get("art_url")
        if art and not art.startswith(("http://", "https://")):
            display["art_url"] = urljoin(f"http://{self.sm_host}/", art)
        return display

    def _fallback(self, source: str) -> Optional[bytes]:
        """Custom image per source, e.g. fallback/AIRPLAY.png or fallback/default.png."""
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
        if (not art_url or not w.title or self.dump) and (w.playing or w.title):
            d = await self._display()
            if not art_url and d.get("art_url"):
                art_url = d["art_url"]
                log.debug("Artwork via display/now_playing: %s", art_url)
            if not w.title and d.get("line1"):  # e.g. AirPlay: track info only on the display
                w = replace(w, title=d.get("line1", ""), artist=w.artist or d.get("line2", ""),
                            album=w.album or d.get("line3", ""))
            src = d.get("playback_source", "")
            if src and src not in (w.source_name, w.source):  # e.g. "My iPhone"
                w = replace(w, sub_service=src)
        if art_url:
            try:
                webp = await self._fetch(art_url)
            except Exception as e:
                log.warning("Fetching artwork failed (%s): %s", art_url, e)
        if webp is None and w.source:
            webp = self._fallback(w.source)

        now = asyncio.get_running_loop().time()
        meta = w.metadata()

        if webp is None:
            # No artwork: release the display, but still tell the app what is playing (if anything).
            if self.shown_hash is not None or meta != self.shown_meta:
                if meta:
                    log.info("No artwork available (%s) - releasing display, keeping track info",
                             w.source_name or w.source or "-")
                elif self.shown_hash is not None:
                    log.info("Releasing display")
                await self.ts.clear(meta or None)
                self.shown_hash = None
                self.shown_meta = meta
                self.sent_at = now
            return

        h = hashlib.sha1(webp).hexdigest()
        if h == self.shown_hash:
            # Same artwork (e.g. next track of the same album): only update the metadata,
            # and regularly extend the expiry so the image does not time out while in use.
            if meta != self.shown_meta or now - self.sent_at >= REFRESH_EVERY:
                try:
                    await self.ts.update_metadata(meta)
                except Exception as e:
                    log.debug("Metadata update failed (%s) - sending the image again", e)
                    self.shown_hash = None
                    return await self._apply(w)
                if meta != self.shown_meta:
                    log.info("Track info: %s - %s [%s]", w.artist or "?", w.title or "?", w.source_name)
                self.shown_meta = meta
                self.sent_at = now
            return

        await self.ts.show(webp, meta, image_url=art_url)
        self.shown_hash = h
        self.shown_meta = meta
        self.sent_at = now
        log.info("%s: %s - %s [%s]", "Artwork ready (dry-run)" if self.ts.dry_run else "On Tuneshine",
                 w.artist or "?", w.album or w.title or "?", w.source_name or w.source)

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

            if w.standby:  # device switched off: release straight away
                idle_since = None
                try:
                    await self._apply(Wanted())
                except Exception as e:
                    log.warning("Releasing the Tuneshine failed: %s", e)
                continue

            # When paused/stopped, keep the artwork for a while, then release the display.
            if w.playing:
                idle_since = None
            elif idle_since is None:
                idle_since = loop.time()
            if not w.playing and loop.time() - idle_since >= self.clear_after:
                w = Wanted()
            elif not w.playing and w.art_url is None and self.shown_hash is not None:
                continue  # keep the old artwork until the timeout

            try:
                await self._apply(w)
                self.ts_failing_since = None
            except Exception as e:
                log.warning("Updating the Tuneshine failed: %s - retrying in 10 s",
                            (str(e).splitlines() or [repr(e)])[0])
                # 400/409/413 are the Tuneshine's own answers about our request; anything else
                # (unreachable, or another device answering) may mean its IP address changed.
                if not (isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (400, 409, 413)):
                    await self._maybe_find_tuneshine()
                await asyncio.sleep(10)
                self.changed.set()

    async def _maybe_find_tuneshine(self) -> None:
        """The Tuneshine has been unreachable for a while: look for it at another IP address."""
        now = asyncio.get_running_loop().time()
        if self.ts_failing_since is None:
            self.ts_failing_since = now
        if (not self.tuneshine_id or now - self.ts_failing_since < REDISCOVER_AFTER
                or now - self.ts_last_scan < RESCAN_EVERY):
            return
        self.ts_last_scan = now
        try:  # still the same Tuneshine at the current address? Then the problem is elsewhere.
            if (await self.http.get(f"{self.ts.base}/state", timeout=5)).json().get("hardwareId") \
                    == self.tuneshine_id:
                return
        except Exception:
            pass
        ip = await find_by_id("tuneshine", self.tuneshine_id)
        if ip and f"//{ip}" not in self.ts.base:
            log.warning("Tuneshine found at a new address: %s (was %s)", ip, self.ts.base)
            self.ts.base = f"http://{ip}"
            self.shown_hash, self.shown_meta = None, {}  # send everything again
        elif not ip:
            log.info("Tuneshine not found on the network")


# --------------------------------------------------------------------------- #
# Finding devices on the network
# --------------------------------------------------------------------------- #
def _local_ipv4s() -> list[str]:
    """IPv4 addresses of this computer (excluding loopback)."""
    import socket
    import subprocess

    ips: set[str] = set()
    try:  # sends nothing; only determines which interface traffic would use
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


async def _probe_streammagic(http: httpx.AsyncClient, ip: str) -> Optional[dict]:
    try:
        r = await http.get(f"http://{ip}/smoip/system/info")
        d = r.json().get("data", {})
        if r.status_code == 200 and "udn" in d and ("model" in d or "name" in d):
            return {"ip": ip, "name": d.get("name", ""), "model": d.get("model", ""), "udn": d.get("udn", "")}
    except Exception:
        pass
    return None


async def _probe_tuneshine(http: httpx.AsyncClient, ip: str) -> Optional[dict]:
    try:
        r = await http.get(f"http://{ip}/state")
        d = r.json()
        if r.status_code == 200 and isinstance(d, dict) and "imageSource" in d and \
                ("hardwareId" in d or "firmwareVersion" in d or "localMetadata" in d):
            name = d.get("name") or d.get("deviceName") or "Tuneshine"
            return {"ip": ip, "name": name, "id": d.get("hardwareId", "")}
    except Exception:
        pass
    return None


def _extra_hosts() -> list[str]:
    return [h.strip() for h in os.getenv("DISCOVER_EXTRA", "").split(",") if h.strip()]


async def find_by_id(kind: str, device_id: str) -> Optional[str]:
    """Search the network for a device by its fixed ID (StreamMagic: udn, Tuneshine: hardwareId)."""
    field = "udn" if kind == "streammagic" else "id"
    log.info("Searching the network for the %s (%s) ...", "StreamMagic device" if kind == "streammagic" else "Tuneshine", device_id)
    found = await discover(extra_hosts=_extra_hosts())
    return next((d["ip"] for d in found[kind] if d.get(field) == device_id), None)


async def discover(timeout: float = 1.5, extra_hosts: Optional[list[str]] = None) -> dict:
    """Find Cambridge Audio StreamMagic devices and Tuneshines on the local /24 network."""
    import ipaddress
    import socket

    candidates: dict[str, None] = {}
    # mDNS names first (works when this computer can resolve .local names)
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
                return await _probe_streammagic(http, ip), await _probe_tuneshine(http, ip)
        results = await asyncio.gather(*(check(ip) for ip in candidates))

    key = lambda d: tuple(int(x) for x in d["ip"].split("."))
    players = sorted((e for e, _ in results if e), key=key)
    shines = sorted((t for _, t in results if t), key=key)
    return {"streammagic": players, "tuneshine": shines}


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
async def main_async(args) -> None:
    if args.discover is not None:
        found = await discover(extra_hosts=_extra_hosts())
        if args.discover == "json":
            print(json.dumps(found))
        else:
            print(f"Searched: {', '.join(n + '.0/24' for n in sorted({i.rsplit('.', 1)[0] for i in _local_ipv4s()})) or '-'}")
            print("Cambridge Audio StreamMagic:")
            for e in found["streammagic"] or [{"ip": "nothing found", "name": "", "model": ""}]:
                print(f"  {e['ip']:<16} {e['name']} {('(' + e['model'] + ')') if e['model'] else ''}")
            print("Tuneshine:")
            for t in found["tuneshine"] or [{"ip": "nothing found", "name": ""}]:
                print(f"  {t['ip']:<16} {t['name']}")
        return

    from aiostreammagic import StreamMagicClient

    async with httpx.AsyncClient(timeout=15) as http:
        ts = Tuneshine(args.tuneshine, http, dry_run=args.dry_run)

        if args.test_image:
            await ts.show(to_tuneshine_webp(Path(args.test_image).read_bytes()),
                          {"trackName": "Test", "artistName": "streammagic-tuneshine"})
            log.info("Test image sent.")
            return

        tuneshine_id = args.tuneshine_id
        if not tuneshine_id and not args.dry_run:  # learn the Tuneshine's fixed ID
            try:
                tuneshine_id = (await http.get(f"{ts.base}/state")).json().get("hardwareId")
            except Exception:
                pass

        sm = {"host": args.streammagic, "udn": args.streammagic_udn or None, "last_scan": float("-inf")}
        bridge = Bridge(ts, http, args.clear_after,
                        Path(args.fallback_dir) if args.fallback_dir else None,
                        sm_host=sm["host"], tuneshine_id=tuneshine_id)
        bridge.dump = args.dump

        lost = {"since": None}
        stop = asyncio.Event()

        async def on_update(c, cb_type=None):
            if stop.is_set() or c is not current["client"]:
                return  # shutting down, or a callback from a client we have replaced
            if cb_type == "connection" and not c.is_connected():
                # Connection to the device lost; aiostreammagic reconnects by itself. Treat it as
                # "stopped": the artwork stays for CLEAR_AFTER seconds, then the display is released.
                if lost["since"] is None:
                    lost["since"] = asyncio.get_running_loop().time()
                    log.warning("Connection to the StreamMagic device lost - reconnecting")
                bridge.update(Wanted())
                return
            if lost["since"] is not None:
                log.info("Connection to the StreamMagic device restored")
                lost["since"] = None
            w = wanted_from_client(c, sm["host"])
            if args.dump and w != bridge.wanted:
                try:
                    md = c.play_state.metadata
                    log.info("STREAMMAGIC: power=%s source=%s state=%s md=%s", c.state.power,
                             c.state.source, c.play_state.state, md.to_dict())
                except Exception:
                    pass
            bridge.update(w)

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                asyncio.get_running_loop().add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass

        async def find_streammagic_elsewhere() -> bool:
            """Look for the StreamMagic device by its udn; switch to its new address if it has moved."""
            now = asyncio.get_running_loop().time()
            if not sm["udn"] or now - sm["last_scan"] < RESCAN_EVERY:
                return False
            sm["last_scan"] = now
            ip = await find_by_id("streammagic", sm["udn"])
            if not ip:
                log.info("StreamMagic device not found on the network")
                return False
            if ip == sm["host"]:
                return False
            log.warning("StreamMagic device found at a new address: %s (was %s)", ip, sm["host"])
            sm["host"] = bridge.sm_host = ip
            return True

        current = {"client": None}

        async def connect():
            """Keep trying until the device is reachable (e.g. the Pi boots before the player).
            Returns None when stopped. Once connected, aiostreammagic restores a dropped
            connection by itself."""
            wait, failures = 5, 0
            while True:
                client = StreamMagicClient(sm["host"])
                current["client"] = client
                await client.register_state_update_callbacks(on_update)
                log.info("Connecting to StreamMagic device at %s ...", sm["host"])
                try:
                    await client.connect()
                    return client
                except Exception as e:
                    failures += 1
                    log.warning("StreamMagic device not reachable (%s) - retrying in %d s", e, wait)
                    current["client"] = None  # ignore the callback from this failed attempt
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
                if failures >= 2 and await find_streammagic_elsewhere():
                    wait = 5
                    continue
                try:
                    await asyncio.wait_for(stop.wait(), timeout=wait)
                    log.info("Stopped.")
                    return None
                except asyncio.TimeoutError:
                    pass
                wait = min(wait * 2, 60)

        client = await connect()
        if client is None:
            return
        sm["udn"] = sm["udn"] or client.info.udn
        log.info("Connected: %s", client.info.name)

        worker = asyncio.create_task(bridge.run())
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=10)
                break
            except asyncio.TimeoutError:
                pass
            # Unreachable for a while: perhaps the device got a new IP address.
            if lost["since"] is not None and \
                    asyncio.get_running_loop().time() - lost["since"] >= REDISCOVER_AFTER:
                if await find_streammagic_elsewhere():
                    old = client
                    current["client"] = None
                    await old.disconnect()
                    client = await connect()
                    if client is None:
                        break
        worker.cancel()
        if client is not None:
            current["client"] = None
            await client.disconnect()
        if not args.keep_on_exit:
            try:
                await ts.clear()
            except Exception:
                pass


def _compact_tracebacks(record: logging.LogRecord) -> bool:
    """aiostreammagic logs a full traceback on every reconnect attempt; keep one short line instead."""
    if record.exc_info and record.exc_info[1] is not None:
        record.msg = f"{record.getMessage()}: {record.exc_info[1]}"
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.levelno, record.levelname = logging.WARNING, "WARNING"
    return True


def main() -> None:
    p = argparse.ArgumentParser(description="Cambridge Audio StreamMagic cover art -> Tuneshine")
    # --evo / EVO_HOST / EVO_UDN: names used by older versions, still accepted
    p.add_argument("--streammagic", "--evo", dest="streammagic",
                   default=os.getenv("STREAMMAGIC_HOST") or os.getenv("EVO_HOST"),
                   help="IP address/hostname of the StreamMagic device (or STREAMMAGIC_HOST)")
    p.add_argument("--tuneshine", default=os.getenv("TUNESHINE_HOST", "tuneshine.local"),
                   help="IP address/hostname of the Tuneshine (or TUNESHINE_HOST)")
    p.add_argument("--streammagic-udn", "--evo-udn", dest="streammagic_udn",
                   default=os.getenv("STREAMMAGIC_UDN") or os.getenv("EVO_UDN"),
                   help="fixed ID of the StreamMagic device, to find it again if its IP address changes (or STREAMMAGIC_UDN)")
    p.add_argument("--tuneshine-id", default=os.getenv("TUNESHINE_ID"),
                   help="hardware ID of the Tuneshine, to find it again if its IP address changes (or TUNESHINE_ID)")
    p.add_argument("--clear-after", type=float, default=float(os.getenv("CLEAR_AFTER", "300")),
                   help="seconds after pause/stop before the display is released (default 300)")
    p.add_argument("--fallback-dir", default=os.getenv("FALLBACK_DIR"),
                   help="folder with images per source (e.g. AIRPLAY.png, default.png) for when there is no artwork")
    p.add_argument("--dump", action="store_true", help="log everything the StreamMagic device reports")
    p.add_argument("--dry-run", action="store_true", help="send nothing to the Tuneshine")
    p.add_argument("--test-image", help="send this image to the Tuneshine and exit")
    p.add_argument("--discover", nargs="?", const="text", choices=["text", "json"],
                   help="find StreamMagic devices and Tuneshines on the network and exit")
    p.add_argument("--keep-on-exit", action="store_true", help="leave the artwork on the display when exiting")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not args.verbose:
        logging.getLogger("aiostreammagic").addFilter(_compact_tracebacks)
    if not args.streammagic and not args.test_image and args.discover is None:
        p.error("specify --streammagic (or set STREAMMAGIC_HOST)")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
