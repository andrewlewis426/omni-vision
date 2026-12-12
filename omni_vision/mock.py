"""Stand-ins for the hardware, so the app can be built and tested anywhere.

MockPureplay      a WebSocket server on :9770 speaking the Accessory API 1.1
                  (hello, pairing with an auto-approved prompt, subscribe,
                  state.get, binary frames, seq numbers)
MockSquareImpact  an HTTP server on :8765 shaped like `square_impact obs`
                  (/events server-sent events, /shot/<id>.bin, /impact.png),
                  with a shots/ folder holding meta.json and impact.png
Simulator         hits a shot every few seconds: Pureplay's shot events, then
                  the clip a few seconds later, like the real pair would
Replayer          plays back a session recorded by the app (data/sessions/*.jsonl)
                  with its original timing, clips included

Only what this app uses is implemented. It is not a Pureplay emulator.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
import struct
import time
import uuid
import zlib
from datetime import datetime, timezone

from aiohttp import WSMsgType, web

from . import clips as CL

log = logging.getLogger("omni_vision.mock")

W, H, N, IMPACT = 640, 192, 37, 18


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------- Pureplay

class MockPureplay:
    def __init__(self, approve_after_s: float = 1.0):
        self.revoked: set[str] = set()   # tokens the "player" removed in Settings > Accessories
        self.clients: dict[web.WebSocketResponse, dict] = {}
        self.server_id = "s-mock-" + uuid.uuid4().hex[:8]
        self.approve_after_s = approve_after_s
        self.state = self._menu_state()

    @staticmethod
    def _menu_state():
        return {
            "session": {"apiVersion": 1, "apiMinorVersion": 1, "matchId": "match-mock", "phase": "AwaitShot",
                        "mode": "DrivingRange", "drill": None, "isTeamGame": False, "scoringModel": None,
                        "matchActive": True, "paused": False},
            "launchMonitor": {"name": "Square Omni", "connection": "Connected", "connected": True,
                              "readyState": "BallDetected", "ballDetection": True, "ballDetected": True,
                              "armed": True},
            "course": None, "hole": None, "turn": {"activeShooterId": 1, "remainingPlayerIds": [1]},
            "players": [{"playerId": 1, "name": "Player", "handedness": "RH", "isLocal": True,
                         "club": "Iron7", "clubId": BAG["Iron7"]["id"],
                         "bag": [{"clubId": v["id"], "type": k, "name": v["name"]} for k, v in BAG.items()]}],
            "shot": None, "readiness": None, "lie": None, "ruling": None, "scorecard": [], "wagers": None,
            "settings": None,
        }

    def app(self) -> web.Application:
        a = web.Application()
        a.router.add_get("/", self.h_ws)
        return a

    async def _send(self, ws, msg):
        await ws.send_bytes(json.dumps(msg).encode("utf-8"))

    async def h_ws(self, request):
        ws = web.WebSocketResponse(protocols=("binary",))
        await ws.prepare(request)
        c = self.clients[ws] = {"paired": False, "subscribed": False, "seq": 0, "filters": []}
        await self._send(ws, {"type": "hello", "data": {
            "protocol": "ppaccessory", "version": 1, "minorVersion": 1, "game": "Pureplay (mock)",
            "gameVersion": "mock", "paired": False, "connectionId": "c-" + uuid.uuid4().hex[:12],
            "serverInstanceId": self.server_id, "capabilities": {"events": [], "commands": []}}})
        try:
            async for msg in ws:
                if msg.type not in (WSMsgType.BINARY, WSMsgType.TEXT):
                    continue
                data = msg.data.decode() if isinstance(msg.data, bytes) else msg.data
                m = json.loads(data)
                t, mid = m.get("type"), m.get("id")
                if t == "pair":
                    token = (m.get("data") or {}).get("token")
                    if token in self.revoked:
                        await self._send(ws, {"type": "response", "id": mid, "ok": False,
                                              "error": {"code": "unauthorised", "message": "Token rejected."}})
                        await ws.close(code=4401)
                        break
                    if not (token and str(token).startswith("PPA-MOCK")):
                        await self._send(ws, {"type": "pairing.pending", "data": {"expiresInSec": 60}})
                        await asyncio.sleep(self.approve_after_s)   # the player presses Approve
                        token = "PPA-MOCK" + uuid.uuid4().hex[:24].upper()
                    c["paired"] = True
                    await self._send(ws, {"type": "paired", "data": {
                        "token": token, "clientId": str(uuid.uuid4()), "scopes": ["read"]}})
                elif not c["paired"]:
                    await self._send(ws, {"type": "response", "id": mid, "ok": False,
                                          "error": {"code": "unauthorised", "message": "Pair first."}})
                elif t == "subscribe":
                    c["filters"] = [f.lower() for f in (m.get("data") or {}).get("events") or []]
                    await self._send(ws, {"type": "response", "id": mid, "ok": True, "data": {}})
                    c["subscribed"] = True
                    if (m.get("data") or {}).get("snapshot"):
                        await self._event(ws, c, "state.snapshot", self.state, force=True)
                elif t == "state.get":
                    await self._event(ws, c, "state.snapshot", self.state, force=True, request_id=mid)
                else:
                    await self._send(ws, {"type": "response", "id": mid, "ok": False,
                                          "error": {"code": "forbidden_scope", "message": "Read only."}})
        finally:
            self.clients.pop(ws, None)
        return ws

    @staticmethod
    def _wants(filters, name):
        if not filters:
            return True
        return any(f == name or (f.endswith(".*") and name.startswith(f[:-1])) for f in filters)

    async def _event(self, ws, c, name, data, force=False, request_id=None):
        if not force and not (c["subscribed"] and self._wants(c["filters"], name)):
            return
        c["seq"] += 1
        msg = {"type": "event", "event": name, "seq": c["seq"], "time": iso_now(), "data": data}
        if request_id:
            msg["requestId"] = request_id
        try:
            await self._send(ws, msg)
        except ConnectionError:
            pass

    async def emit(self, name, data):
        for ws, c in list(self.clients.items()):
            if not ws.closed:
                await self._event(ws, c, name, data)


# ---------------------------------------------------------------- square_impact

class MockSquareImpact:
    def __init__(self, shots_dir: str | None = None):
        self.cond = asyncio.Condition()
        self.seq = 0
        self.shots: dict[int, tuple[dict, bytes]] = {}
        self.shots_dir = shots_dir
        self.last_dir = None

    def app(self) -> web.Application:
        a = web.Application()
        a.router.add_get("/events", self.h_events)
        a.router.add_get(r"/shot/{id:\d+}.bin", self.h_bin)
        a.router.add_get("/impact.png", self.h_png)
        a.router.add_get("/", self.h_root)
        return a

    async def publish(self, header: dict, frames: bytes, meta: dict | None = None, png: bytes | None = None):
        if self.shots_dir and header.get("name"):
            d = os.path.join(self.shots_dir, header["name"])
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "meta.json"), "w") as fh:
                json.dump(meta or {"shot": True}, fh)
            self.last_dir = d
        async with self.cond:
            self.seq += 1
            self.shots[self.seq] = ({**header, "id": self.seq}, frames)
            for k in [k for k in self.shots if k < self.seq - 3]:
                del self.shots[k]
            self.cond.notify_all()
        if png and self.shots_dir and header.get("name"):   # written just after, as square_impact does
            await asyncio.sleep(0.4)
            with open(os.path.join(self.shots_dir, header["name"], "impact.png"), "wb") as fh:
                fh.write(png)

    async def h_events(self, request):
        r = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
        await r.prepare(request)
        await r.write(b"retry: 2000\n\n")
        seen = self.seq
        try:
            while True:
                async with self.cond:
                    try:
                        await asyncio.wait_for(self.cond.wait_for(lambda: self.seq != seen), timeout=5)
                    except asyncio.TimeoutError:
                        pass
                    fresh = self.seq != seen
                    seen = self.seq
                    header = self.shots[seen][0] if fresh else None
                await r.write((f"data: {json.dumps(header)}\n\n" if fresh else "event: ping\ndata: \n\n").encode())
        except (ConnectionError, asyncio.CancelledError):
            pass
        return r

    async def h_root(self, request):
        return web.Response(text="mock square_impact\n")

    async def h_bin(self, request):
        s = self.shots.get(int(request.match_info["id"]))
        if not s:
            return web.Response(status=404, text="gone\n")
        return web.Response(body=s[1], content_type="application/octet-stream")

    async def h_png(self, request):
        p = self.last_dir and os.path.join(self.last_dir, "impact.png")
        if not p or not os.path.exists(p):
            return web.Response(status=404, text="no snapshot yet\n")
        return web.FileResponse(p)


# ---------------------------------------------------------------- synthetic shots

BAG = {
    "Driver": {"id": "club-0001", "name": "Driver"},
    "Wood3": {"id": "club-0002", "name": "3 Wood"},
    "Iron7": {"id": "club-0007", "name": "7 Iron"},
    "PitchingWedge": {"id": "club-0010", "name": "Pitching Wedge"},
}
# club speed m/s, smash, launch deg, back spin rpm, attack deg, dynamic loft deg, carry m, apex m, descent deg
PROFILE = {
    "Driver": (44.7, 1.46, 12.5, 2700, -1.0, 14.5, 215, 30, 38),
    "Wood3": (42.0, 1.44, 11.0, 3600, -2.0, 15.5, 195, 26, 42),
    "Iron7": (35.8, 1.33, 17.5, 6800, -4.0, 22.0, 145, 28, 48),
    "PitchingWedge": (33.0, 1.24, 25.0, 8800, -5.0, 30.0, 110, 25, 51),
}


def synth_shot(club: str, rng: random.Random) -> dict:
    cs, smash, la, bs, aoa, dl, carry, apex, desc = PROFILE[club]
    g = rng.gauss
    club_speed = cs * (1 + g(0, 0.03))
    q = max(0.0, min(1.0, 1 - abs(g(0, 0.35))))          # strike quality
    smash_f = smash - (1 - q) * 0.12
    ball_speed = club_speed * smash_f
    path, face = g(1.0, 2.5), g(0, 2.2)
    ftp = face - path
    axis = ftp * 2.6 + g(0, 1.5)
    back = bs * (1 + g(0, 0.08))
    total_spin = back / max(0.2, math.cos(math.radians(axis)))
    side = total_spin * math.sin(math.radians(axis))
    direction = face * 0.8 + path * 0.2
    launch = la + g(0, 1.5)
    scale = (ball_speed / (cs * smash)) ** 1.6
    carry_m = carry * scale * (1 - abs(axis) / 200)
    offline = carry_m * math.sin(math.radians(direction)) + axis * 0.8
    measured = {"ballSpeedMs": round(ball_speed, 2), "launchAngleDeg": round(launch, 1),
                "directionDeg": round(direction, 1), "totalSpinRpm": round(total_spin),
                "spinAxisDeg": round(axis, 1), "backSpinRpm": round(back), "sideSpinRpm": round(side)}
    clubd = {"headSpeedMs": round(club_speed, 2), "smashFactor": round(smash_f, 2),
             "attackAngleDeg": round(aoa + g(0, 1.0), 1), "pathDeg": round(path, 1),
             "faceAngleDeg": round(face, 1), "dynamicLoftDeg": round(dl + g(0, 1.5), 1),
             "impactPointXMm": round(g(0, 9) * (1.2 - q), 1), "impactPointYMm": round(g(-2, 6), 1)}
    projected = {"carryM": round(carry_m, 1), "apexM": round(apex * scale, 1), "offlineM": round(offline, 1),
                 "curveM": round(axis * 0.6, 1), "descentAngleDeg": round(desc + g(0, 2), 1)}
    roll = carry_m * (0.12 if club in ("Driver", "Wood3") else 0.05) * (1 + g(0, 0.3))
    return {"measured": measured, "club": clubd, "projected": projected,
            "completed": {"carryM": projected["carryM"], "totalM": round(carry_m + max(0, roll), 1),
                          "apexM": projected["apexM"], "offlineM": projected["offlineM"],
                          "descentAngleDeg": projected["descentAngleDeg"]}}


# The real launch camera, as square_impact shows it: a 640x192 crop around the
# ball, binned ~4x vertically, so a 42.67 mm ball is about 67 x 16 px.
MM_X, MM_Y, FPS_R1 = 42.67 / 67, 42.67 / 16, 500.0


def synth_frames(measured: dict, club: dict | None, rng: random.Random) -> bytes:
    """A 37-frame 640x192 grey clip with the real camera's geometry: a ball at
    rest, the club head arriving on a descending arc at the given club speed and
    angle of attack, contact at frame 18, the ball leaving at its speed and
    launch angle. Good enough to test the video estimates against known values."""
    import numpy as np
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    floor = 12 + 10 * yy / H
    floor[150:, :] += 8                       # the mat
    bx, by = 320.0, 144.0
    rx, ry = 33.5, 8.0
    cs = (club or {}).get("headSpeedMs") or measured["ballSpeedMs"] / 1.35
    aoa = math.radians((club or {}).get("attackAngleDeg") or -3.0)
    # club velocity at contact, px per frame
    vcx = cs * math.cos(aoa) * 1000 / FPS_R1 / MM_X
    vcy = -cs * math.sin(aoa) * 1000 / FPS_R1 / MM_Y          # +y is down
    bs, la = measured["ballSpeedMs"], math.radians(measured.get("launchAngleDeg", 15))
    vbx = bs * math.cos(la) * 1000 / FPS_R1 / MM_X
    vby = -bs * math.sin(la) * 1000 / FPS_R1 / MM_Y
    out = bytearray()
    nrng = np.random.default_rng(rng.randrange(1 << 30))
    for f in range(N):
        t = f - IMPACT
        img = floor.copy()
        # club head position (its leading edge touches the ball's back at t = 0):
        # earlier on the arc it moves slower across the image and descends faster
        if t <= 0:
            cx = bx - rx - sum(vcx * (1 + 0.05 * k) for k in range(t, 0))
            cy = by + 2 - sum(vcy + 0.9 * (-k) for k in range(t, 0))
        else:
            cx = bx - rx + 0.8 * vcx * t
            cy = by + 2 - 0.8 * vcy * t
        head = (xx > cx - 70) & (xx < cx) & (np.abs(yy - cy) < 7 + (cx - xx) * 0.03)
        img[head] = 45
        img[(xx > cx - 4) & (xx < cx) & (np.abs(yy - cy) < 8)] = 170       # lit leading edge
        img[(np.abs(xx - (cx - 50)) < 18) & (np.abs(yy - (cy + 6)) < 1.2)] = 150   # sole highlight
        # shaft and hosel marker, up and back from the heel
        sx = cx - 8 + (cy - 10 - yy) * 0.35
        shaft = (yy < cy - 8) & (np.abs(xx - sx) < 2)
        img[shaft] = 110
        img[(yy > cy - 40) & (yy < cy - 34) & (np.abs(xx - sx) < 5)] = 230
        # ball
        px, py = (bx, by) if t <= 0 else (bx + vbx * t, by + vby * t)
        img[((xx - px) / rx) ** 2 + ((yy - py) / ry) ** 2 <= 1] = 215
        img += nrng.normal(0, 4, img.shape)
        out += np.clip(img, 0, 255).astype(np.uint8).tobytes()
    return bytes(out)


def png_gray(w: int, h: int, pixels: bytes) -> bytes:
    raw = b"".join(b"\x00" + pixels[y * w:(y + 1) * w] for y in range(h))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


class Simulator:
    """A practice session: one shot every `every_s` seconds."""

    def __init__(self, pp: MockPureplay, si: MockSquareImpact, every_s=12.0, clip_lag_s=3.5,
                 drop_clip_rate=0.0, exact_ids=True, seed=None, pace=1.0, no_club_rate=0.0):
        self.pp, self.si = pp, si
        self.every_s, self.clip_lag_s, self.drop = every_s, clip_lag_s, drop_clip_rate
        self.exact_ids = exact_ids
        self.no_club = no_club_rate   # fraction of shots hit with a club that has no stickers
        self.pace = pace          # < 1 runs the in-shot pauses faster (tests)
        self.rng = random.Random(seed)
        self.truth: dict[str, dict] = {}
        self.last_no_club = False
        self.stroke = 0

    async def run(self, count: int | None = None):
        await asyncio.sleep(3 * self.pace)   # let the app connect and pair
        n = 0
        while count is None or n < count:
            await self.one_shot()
            n += 1
            await asyncio.sleep(max(1.0 * self.pace, self.every_s - 7 * self.pace))

    async def one_shot(self):
        rng = self.rng
        club = rng.choice(list(BAG))
        self.stroke += 1
        sid = str(uuid.uuid4())
        p = self.pp.state["players"][0]
        p["club"], p["clubId"] = club, BAG[club]["id"]
        init = {"shotId": sid, "matchId": "match-mock", "playerId": 1, "holeNumber": None,
                "strokeNumber": self.stroke, "ballLocation": None, "club": club, "clubId": BAG[club]["id"],
                "distanceToHoleM": None, "replacesShotId": None}
        self.pp.state["shot"] = {"shotId": sid, "playerId": 1, "holeNumber": None,
                                 "strokeNumber": self.stroke, "state": "AwaitingLaunch"}
        await self.pp.emit("shot.initialized", init)
        await asyncio.sleep(2.0 * self.pace)
        s = synth_shot(club, rng)
        self.last_no_club = rng.random() < self.no_club
        self.truth[sid] = s["club"]   # what the club really did, for tests of the video estimate
        m = s["measured"]
        launched = {"shotId": sid, "playerId": 1, "ballSpeedMs": m["ballSpeedMs"],
                    "launchAngleDeg": m["launchAngleDeg"], "directionDeg": m["directionDeg"],
                    "backSpinRpm": m["backSpinRpm"], "sideSpinRpm": m["sideSpinRpm"],
                    "powerPct": 100, "spinPct": 100,
                    "measured": m, "club": None, "projected": s["projected"]}
        t_launch = time.time()
        await self.pp.emit("shot.launched", launched)
        if rng.random() >= self.drop:
            asyncio.ensure_future(self._clip(sid, club, m, s["club"], t_launch))
        await asyncio.sleep(5.0 * self.pace)   # ball in the air, then at rest
        comp = {"shotId": sid, "matchId": "match-mock", "playerId": 1, "holeNumber": None,
                "strokeNumber": self.stroke, "outcome": "InPlay", "penaltyStrokes": 0, "isPutt": False,
                **s["completed"], "startDistToHoleM": None, "endDistToHoleM": None, "start": None,
                "end": None, "lie": "Fairway", "holeStrokes": None, "measured": m,
                "club": None if self.last_no_club else s["club"],
                "concededStrokes": 0}
        self.pp.state["shot"] = None
        await self.pp.emit("shot.completed", comp)

    async def _clip(self, sid, club, m, clubd, t_launch):
        frames = await asyncio.get_running_loop().run_in_executor(
            None, synth_frames, m, clubd, random.Random())
        await asyncio.sleep(max(0, t_launch + self.clip_lag_s - time.time()))
        name = time.strftime("%Y%m%d_%H%M%S") + f"_shot_r1_S{self.stroke}_Player"
        info = (f"sqocam: ball speed {m['ballSpeedMs'] * (1 + self.rng.gauss(0, 0.01)):.2f} m/s, "
                f"launch {m['launchAngleDeg']} deg, direction {m['directionDeg']} deg, "
                f"spin {m['totalSpinRpm']} rpm")
        header = {"segments": [{"board": "r1", "w": W, "h": H, "n": N, "impact": IMPACT}], "info": info,
                  "name": name, "pureplay": {"title": f"Player · Shot {self.stroke} · {BAG[club]['name']}",
                                             "result": None}}
        meta = {"shot": True, "boards": ["r1"], "sqocam": info}
        if self.exact_ids:
            meta["pureplay"] = {"shotId": sid, "player": "Player", "club": club}
        png = png_gray(W, H, frames[IMPACT * W * H:(IMPACT + 1) * W * H])
        await self.si.publish(header, frames, meta, png)


# ---------------------------------------------------------------- replay

class Replayer:
    """Plays a recorded session back through the mock servers, same timing."""

    def __init__(self, path: str, src_data_dir: str, pp: MockPureplay, si: MockSquareImpact, speed=1.0):
        self.path, self.src = path, src_data_dir
        self.pp, self.si, self.speed = pp, si, speed

    async def run(self):
        with open(self.path, encoding="utf-8") as fh:
            items = [json.loads(line) for line in fh if line.strip()]
        items = [i for i in items if i.get("src") in ("pureplay", "square_impact")]
        if not items:
            log.warning("nothing to replay in %s", self.path)
            return
        await asyncio.sleep(3)   # let the app connect and pair
        t0, start = items[0]["t"], time.time()
        for it in items:
            await asyncio.sleep(max(0, start + (it["t"] - t0) / self.speed - time.time()))
            if it["src"] == "pureplay":
                m = it.get("msg") or {}
                if m.get("type") != "event":
                    continue
                if m.get("event") == "state.snapshot":
                    self.pp.state = m.get("data") or self.pp.state
                    continue
                await self.pp.emit(m.get("event"), m.get("data") or {})
            else:
                cid = it.get("clip_id")
                frames = CL.read_frames(os.path.join(self.src, "clips", cid)) if cid else None
                if frames is None:
                    log.warning("replay: clip %s not found in %s", cid, self.src)
                    continue
                header = {k: v for k, v in it["header"].items() if k != "id"}
                meta = {"shot": True, "sqocam": header.get("info", "")}
                if it.get("pureplay_shot_id"):
                    meta["pureplay"] = {"shotId": it["pureplay_shot_id"]}
                await self.si.publish(header, frames, meta)
        log.info("replay finished")


async def start_servers(pp: MockPureplay, si: MockSquareImpact, pp_port=9770, si_port=8765, host="127.0.0.1"):
    runners = []
    for app, port in ((pp.app(), pp_port), (si.app(), si_port)):
        r = web.AppRunner(app, access_log=None)
        await r.setup()
        await web.TCPSite(r, host, port).start()
        runners.append(r)
    return runners
