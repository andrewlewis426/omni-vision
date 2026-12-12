"""Follows square_impact (https://github.com/moexx399/square_impact) for the
Omni's impact clips, without touching USB ourselves.

square_impact's `obs` mode runs a small web server (default port 8765):
  GET /events         server-sent events; a plain `data:` message announces a
                      new shot: {"id", "segments": [{board, w, h, n, impact}],
                      "info", "name", "pureplay"}
  GET /shot/<id>.bin  that shot's frames as shown: 8-bit grey, segment after
                      segment, frame after frame (w*h bytes each)

We keep our own copy of every clip (square_impact keeps only its newest 5
shot folders), plus impact.png and meta.json from its shots/ folder when we
know where that is. meta.json carries Pureplay's shotId when square_impact
ran with --pureplay and matched the shot itself, which gives an exact join.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from typing import Awaitable, Callable

import aiohttp

from . import clips as CL

log = logging.getLogger("omni_vision.impact")

ClipCallback = Callable[[dict], Awaitable[None]]


def clip_dir(data_dir: str, clip_id: str) -> str:
    return os.path.join(data_dir, "clips", clip_id)


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.+-]", "_", s)[:80]


def sqocam_ball_speed(info: str | None):
    m = re.search(r"ball speed (-?[\d.]+) m/s", info or "")
    return float(m[1]) if m else None


class ImpactClient:
    def __init__(self, url: str, data_dir: str, shots_dir: str | None, on_clip: ClipCallback,
                 on_status: Callable[[dict], None] | None = None,
                 on_raw: Callable[[dict], None] | None = None):
        self.url = url.rstrip("/")
        self.data_dir = data_dir
        self.shots_dir = shots_dir
        self.on_clip = on_clip
        self.on_status = on_status or (lambda s: None)
        self.on_raw = on_raw or (lambda m: None)
        self.status = {"link": "square_impact", "state": "starting", "text": "starting", "connected": False}
        self._stop = asyncio.Event()

    def _set(self, state, text, connected=False):
        self.status = {"link": "square_impact", "state": state, "text": text, "connected": connected,
                       "url": self.url}
        if text != getattr(self, "_last_text", None):   # don't repeat a retry loop's message
            log.info("square_impact: %s", text)
        self._last_text = text
        self.on_status(self.status)

    def stop(self):
        self._stop.set()

    async def run(self):
        delay = 1
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=20)  # pings every 5 s
        async with aiohttp.ClientSession(timeout=timeout) as http:
            while not self._stop.is_set():
                try:
                    await self._follow(http)
                    delay = 1
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                    self._set("offline", f"not reachable at {self.url} ({type(e).__name__}). "
                              "Is `square_impact obs` running?")
                    delay = min(delay * 2, 10)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass

    async def _follow(self, http):
        self._set("connecting", f"connecting to {self.url}/events")
        async with http.get(self.url + "/events", headers={"Accept": "text/event-stream"}) as r:
            if r.status != 200:
                raise aiohttp.ClientResponseError(r.request_info, r.history, status=r.status)
            self._set("connected", "connected; waiting for shots", connected=True)
            event, data = None, []
            async for raw in r.content:
                if self._stop.is_set():
                    return
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line == "":
                    if data:
                        await self._dispatch(http, event, "\n".join(data))
                    event, data = None, []
                elif line.startswith(":"):
                    continue
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
        self._set("offline", "square_impact closed the event stream; reconnecting")

    async def _dispatch(self, http, event, data):
        if event not in (None, "message"):
            return   # ping, config, pureplay card updates: nothing to do
        try:
            header = json.loads(data)
        except ValueError:
            return
        if not isinstance(header, dict) or "id" not in header:
            return
        received = time.time()
        async with http.get(f"{self.url}/shot/{header['id']}.bin") as r:
            if r.status != 200:
                log.warning("square_impact: shot %s is gone before we could fetch it", header["id"])
                return
            frames = await r.read()
        await self.save_and_emit(header, frames, received)

    async def save_and_emit(self, header: dict, frames: bytes, received: float):
        name = header.get("name") or f"shot{header.get('id')}"
        clip_id = safe_name(name)
        if not re.match(r"\d{8}_\d{6}", clip_id):   # square_impact's names start with the time
            clip_id = time.strftime("%Y%m%d_%H%M%S", time.localtime(received)) + "_" + clip_id
        base, k = clip_id, 1
        while os.path.exists(clip_dir(self.data_dir, clip_id)):
            k += 1
            clip_id = f"{base}_{k}"
        out = clip_dir(self.data_dir, clip_id)
        os.makedirs(out, exist_ok=True)
        stored = await asyncio.get_running_loop().run_in_executor(None, CL.write_frames, out, frames)
        expected = sum(s["w"] * s["h"] * s["n"] for s in header.get("segments") or [])
        meta = self._copy_from_shots_dir(name, out)
        pp = (meta or {}).get("pureplay") or {}
        clip = {"clip_id": clip_id, "received_at": received, "header": header,
                "bytes": len(frames), "stored_bytes": stored, "complete": expected == len(frames),
                "info": header.get("info") or (meta or {}).get("sqocam") or "",
                "pureplay_shot_id": pp.get("shotId"), "has_impact_png": False}
        with open(os.path.join(out, "clip.json"), "w", encoding="utf-8") as fh:
            json.dump(clip, fh, indent=1)
        self._set("connected", f"last clip {clip_id}", connected=True)
        self.on_raw({"src": "square_impact", "t": received, "clip_id": clip_id, "header": header,
                     "pureplay_shot_id": clip["pureplay_shot_id"]})
        await self.on_clip(clip)
        if self.shots_dir:   # impact.png is written a moment after the clip is announced
            asyncio.ensure_future(self._fetch_impact_png(name, out, clip))

    def _copy_from_shots_dir(self, name, out):
        if not self.shots_dir:
            return None
        src = os.path.join(self.shots_dir, name)
        try:
            shutil.copyfile(os.path.join(src, "meta.json"), os.path.join(out, "meta.json"))
            with open(os.path.join(out, "meta.json"), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    async def _fetch_impact_png(self, name, out, clip):
        src = os.path.join(self.shots_dir, name, "impact.png")
        for _ in range(30):
            if os.path.exists(src):
                await asyncio.sleep(0.3)   # let square_impact finish writing it
                try:
                    shutil.copyfile(src, os.path.join(out, "impact.png"))
                    clip["has_impact_png"] = True
                    with open(os.path.join(out, "clip.json"), "w", encoding="utf-8") as fh:
                        json.dump(clip, fh, indent=1)
                except OSError:
                    pass
                return
            await asyncio.sleep(0.5)
