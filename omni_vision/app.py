"""The app: follows both streams, joins them, logs every shot, and serves the
live screen at http://127.0.0.1:8780/."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web

from . import metrics as M
from . import estimate as EST
from . import clips as CL
from .impact import ImpactClient, clip_dir, sqocam_ball_speed
from .joiner import Joiner, Match
from .pureplay import PureplayClient
from .store import Store, public

log = logging.getLogger("omni_vision")
STATIC = Path(__file__).resolve().parent / "static"


def shot_fields(rec: dict) -> dict:
    """DB fields for a Pureplay shot record (see PureplayClient)."""
    la, co = rec.get("launched"), rec.get("completed")
    f = M.extract(la, co)
    co = co or {}
    f.update({
        "player": rec.get("player"), "hole": rec.get("hole"), "stroke": rec.get("stroke"),
        "club": rec.get("club"), "club_name": rec.get("clubName"), "mode": rec.get("mode"),
        "outcome": co.get("outcome"), "lie": co.get("lie"),
        "is_putt": (1.0 if co.get("isPutt") else 0.0) if "isPutt" in co else None,
        "penalty_strokes": co.get("penaltyStrokes"),
        "start_dist_to_hole": co.get("startDistToHoleM"), "end_dist_to_hole": co.get("endDistToHoleM"),
        "replaces_shot_id": rec.get("replaces"), "cancelled": rec.get("cancelled"),
        "launched_at": rec.get("launchedAt"), "game_time": rec.get("gameTime"),
        "raw_launched": json.dumps(la) if la else None,
        "raw_completed": json.dumps(rec.get("completed")) if rec.get("completed") else None,
    })
    return f


class Recorder:
    """Every raw message from both sources, one JSON per line, per run. The
    replay mode plays these files back."""

    def __init__(self, data_dir: str):
        d = os.path.join(data_dir, "sessions")
        os.makedirs(d, exist_ok=True)
        self.path = os.path.join(d, time.strftime("%Y%m%d_%H%M%S") + ".jsonl")
        self.fh = open(self.path, "a", encoding="utf-8")

    def write(self, obj: dict):
        self.fh.write(json.dumps(obj) + "\n")
        self.fh.flush()

    def close(self):
        self.fh.close()


class App:
    def __init__(self, cfg: dict, record: bool = True):
        self.cfg = cfg
        self._tidying, self.storage = False, None
        self.data_dir = cfg["data_dir"]
        self.store = Store(self.data_dir, cfg["units"])
        self.joiner = Joiner.from_config(cfg["join"])
        self.estimate_club = cfg.get("estimate_club", True)
        self.scale_memory = EST.ScaleMemory(os.path.join(self.data_dir, "video_scale.json"))
        self.club_memory = EST.ClubMemory(os.path.join(self.data_dir, "club_usual.json"))
        if self.estimate_club and not self.club_memory.clubs:   # first run with it: learn from the shots logged so far
            for row in self.store.all_rows():
                if EST.plausible_club_data(row.get("club_speed"), row.get("smash_factor")):
                    self.club_memory.add(row.get("club"), row["smash_factor"], row.get("attack_angle"))
        self.sockets: set[web.WebSocketResponse] = set()
        self.status: dict[str, dict] = {}
        self.recorder = Recorder(self.data_dir) if record else None
        self._csv_dirty = asyncio.Event()
        self.tasks: list[asyncio.Task] = []
        self.proc = None
        si = cfg["square_impact"]
        shots_dir = si.get("shots_dir")
        if not shots_dir and si.get("launch_cmd"):   # square_impact keeps shots/ next to itself
            prog = next((p for p in si["launch_cmd"] if p.lower().endswith((".exe", ".py"))), None)
            if prog:
                shots_dir = os.path.join(os.path.dirname(os.path.abspath(prog)), "shots")
        self.pureplay = PureplayClient(
            cfg["pureplay"]["host"], cfg["pureplay"]["port"],
            os.path.join(self.data_dir, "pureplay_token.json"), cfg["pureplay"]["client_name"],
            on_shot=self.on_pureplay_shot, on_status=self.on_status, on_raw=self.on_raw,
        ) if cfg["pureplay"]["enabled"] else None
        source = cfg.get("video_source", "square_impact")
        if source == "home_edition":
            from .he.capture import HomeEditionCapture
            self.impact = HomeEditionCapture(cfg["home_edition"], self.data_dir, on_clip=self.on_clip,
                                             on_status=self.on_status, on_raw=self.on_raw)
        elif source == "square_impact" and si["enabled"]:
            self.impact = ImpactClient(si["url"], self.data_dir, shots_dir, on_clip=self.on_clip,
                                       on_status=self.on_status, on_raw=self.on_raw)
        else:
            self.impact = None

    # ---- source callbacks

    def on_raw(self, obj):
        if self.recorder:
            self.recorder.write(obj)

    def on_status(self, st: dict):
        self.status[st["link"]] = st
        self.broadcast({"type": "status", "status": self.status})

    async def on_pureplay_shot(self, event: str, shot_id: str, rec: dict):
        rid = self.store.upsert_shot(shot_id, shot_fields(rec))
        if self.estimate_club and event == "shot.completed":
            self.learn_club(rid)
        if event == "shot.launched":
            if hasattr(self.impact, "on_pureplay_shot"):
                self.impact.on_pureplay_shot(rec["launchedAt"])
            f = M.extract(rec.get("launched"), None)
            for m in self.joiner.add_shot(shot_id, rec["launchedAt"], f.get("ball_speed")):
                await self.apply_match(m)
        self.push_row(rid)

    async def on_clip(self, clip: dict):
        self.broadcast({"type": "clip", "clip": clip_summary(clip)})
        if self.estimate_club:
            await self.run_estimate(clip)
        matches = self.joiner.add_clip(clip["clip_id"], clip["received_at"],
                                       sqocam_ball_speed(clip.get("info")), clip.get("pureplay_shot_id"))
        for m in matches:
            await self.apply_match(m)
        asyncio.ensure_future(self.tidy_clips())

    async def tidy_clips(self, migrate: bool = False):
        """Compress old clips and keep the clips folder under max_clip_storage_gb."""
        if self._tidying:
            return
        self._tidying = True
        try:
            self.storage = await asyncio.get_running_loop().run_in_executor(
                None, CL.tidy, self.data_dir, self.cfg.get("max_clip_storage_gb"), migrate)
        except Exception as e:  # noqa: BLE001 - housekeeping must never stop the shot log
            log.warning("clip storage tidy failed: %s", e)
        finally:
            self._tidying = False

    async def run_estimate(self, clip: dict):
        """Club speed, attack angle and smash from the clip, kept with the clip
        (clip.json) and copied to its shot's row once they are joined."""
        try:
            frames = CL.read_frames(clip_dir(self.data_dir, clip["clip_id"]))
            if frames is None:
                return
            ball = sqocam_ball_speed(clip.get("info"))
            r = await asyncio.get_running_loop().run_in_executor(
                None, EST.estimate, frames, clip["header"], ball, self.scale_memory.typical())
        except Exception as e:  # noqa: BLE001 - an estimate must never stop the shot log
            log.warning("club estimate failed for %s: %s", clip["clip_id"], e)
            return
        if r.get("scale_factor") and not r.get("scale_from") and r["scale_factor"] != 1.0:
            self.scale_memory.add(r["scale_factor"])
        clip["estimate"] = r
        with open(os.path.join(clip_dir(self.data_dir, clip["clip_id"]), "clip.json"), "w", encoding="utf-8") as fh:
            json.dump(clip, fh, indent=1)
        log.info("club estimate for %s: %s", clip["clip_id"],
                 f"{r['club_speed']} m/s, AoA {r['attack_angle']}, smash {r['smash_factor']} "
                 f"(confidence {r['confidence']})" if r["ok"] else r["note"])
        # already joined (or logged on its own)? fill the row in now
        with self.store.lock:
            row = self.store.db.execute("SELECT id, ball_speed, club FROM shots WHERE clip_id = ?",
                                        (clip["clip_id"],)).fetchone()
        if row:
            self._write_estimate(row["id"], r, dict(row))

    def learn_club(self, rid: int):
        """A shot with the Omni's own club data teaches the player's usual smash
        and angle of attack for that club (used by the estimates on shots without)."""
        with self.store.lock:
            row = self.store.db.execute("SELECT club, club_speed, smash_factor, attack_angle FROM shots "
                                        "WHERE id = ?", (rid,)).fetchone()
        if row and EST.plausible_club_data(row["club_speed"], row["smash_factor"]):
            self.club_memory.add(row["club"], row["smash_factor"], row["attack_angle"])

    def est_fields(self, r: dict | None, row: dict | None = None) -> dict:
        """The video estimate (kept with the clip) blended with the shot's ball
        speed and club into the est_* columns."""
        if not r:
            return {}
        row = row or {}
        return EST.combine(r, row.get("club"), row.get("ball_speed"), self.club_memory)

    def _write_estimate(self, rid: int, r: dict, row: dict | None = None):
        f = self.est_fields(r, row)
        if f:
            with self.store.lock:
                sets = ", ".join(f"{k} = ?" for k in f)
                self.store.db.execute(f"UPDATE shots SET {sets} WHERE id = ?", (*f.values(), rid))
                self.store.db.commit()
            self.push_row(rid)

    async def apply_match(self, m: Match):
        clip = load_clip_json(self.data_dir, m.clip_id) or {}
        orphan = None
        with self.store.lock:
            r = self.store.db.execute("SELECT id FROM shots WHERE clip_id = ? AND shot_id IS NULL",
                                      (m.clip_id,)).fetchone()
            orphan = r["id"] if r else None
        row = self.store.by_shot_id(m.shot_id) or {}
        rid = self.store.attach_clip(m.shot_id, m.clip_id, {
            "clip_at": clip.get("received_at"), "match_method": m.method, "match_lag_s": m.lag_s,
            "sqocam_info": clip.get("info"), **self.est_fields(clip.get("estimate"), row)})
        log.info("joined shot %s with clip %s (%s, lag %.2f s)", m.shot_id, m.clip_id, m.method, m.lag_s)
        if orphan and orphan != rid:
            self.broadcast({"type": "removed", "id": orphan})
        self.push_row(rid)

    async def housekeeping(self):
        while True:
            await asyncio.sleep(1)
            now = time.time()
            for clip_id in self.joiner.overdue_clips(now):
                clip = load_clip_json(self.data_dir, clip_id) or {}
                rid = self.store.add_clip_only(clip_id, {"clip_at": clip.get("received_at"),
                                                         "sqocam_info": clip.get("info"),
                                                         **self.est_fields(clip.get("estimate"))})
                log.info("clip %s has no Pureplay shot (yet); logged on its own", clip_id)
                self.push_row(rid)
            self.joiner.prune(now)

    # ---- browser

    def push_row(self, rid: int):
        row = self.store.get(rid)
        if row:
            self.broadcast({"type": "shot", "shot": public(row)})
            self._csv_dirty.set()

    def broadcast(self, msg: dict):
        data = json.dumps(msg)
        for ws in list(self.sockets):
            if not ws.closed:
                asyncio.ensure_future(ws.send_str(data))

    async def csv_writer(self):
        while True:
            await self._csv_dirty.wait()
            await asyncio.sleep(1)   # debounce: launch, clip and result come within seconds
            self._csv_dirty.clear()
            await asyncio.get_running_loop().run_in_executor(None, self.store.write_csv)

    # ---- HTTP

    def web_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self.h_index)
        app.router.add_get("/ws", self.h_ws)
        app.router.add_get("/api/shots", self.h_shots)
        app.router.add_get("/api/shots/{id}", self.h_shot)
        app.router.add_delete("/api/shots/{id}", self.h_delete)
        app.router.add_get("/api/status", self.h_status)
        app.router.add_get("/export.csv", self.h_csv)
        app.router.add_get("/clips/{clip}/{file}", self.h_clip_file)
        app.router.add_static("/static", STATIC)
        app.on_response_prepare.append(self._no_cache_static)
        app.on_startup.append(self._start)
        app.on_cleanup.append(self._stop)
        return app

    async def h_index(self, request):
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    @staticmethod
    async def _no_cache_static(request, response):
        # Always revalidate the UI's JS/CSS so an update shows up on a plain refresh.
        if request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"

    async def h_status(self, request):
        return web.json_response({**self.status, "clip_storage": self.storage})

    async def h_shots(self, request):
        limit = min(int(request.query.get("limit", 200)), 5000)
        return web.json_response({"shots": self.store.recent(limit)})

    async def h_shot(self, request):
        row = self.store.get(int(request.match_info["id"]))
        return web.json_response(public(row)) if row else web.json_response({"error": "not found"}, status=404)

    async def h_delete(self, request):
        if request.headers.get("Origin") not in (None, f"http://{request.host}"):
            return web.json_response({"error": "forbidden"}, status=403)
        rid = int(request.match_info["id"])
        self.store.delete(rid)
        self.broadcast({"type": "removed", "id": rid})
        self._csv_dirty.set()
        return web.json_response({"ok": True})

    async def h_csv(self, request):
        units = request.query.get("units")
        units = units if units in ("imperial", "metric") else None
        return web.Response(text=self.store.csv_text(units), content_type="text/csv",
                            headers={"Content-Disposition": "attachment; filename=omni_shots.csv"})

    async def h_clip_file(self, request):
        clip, file = request.match_info["clip"], request.match_info["file"]
        if file not in ("clip.bin", "clip.json", "impact.png", "meta.json") or "/" in clip or ".." in clip:
            raise web.HTTPNotFound()
        if file == "clip.bin":   # stored gzip-compressed; the browser unpacks it
            data = await asyncio.get_running_loop().run_in_executor(
                None, CL.read_frames_gz, clip_dir(self.data_dir, clip))
            if data is None:
                raise web.HTTPNotFound(text="replay removed to stay under the clip storage cap")
            return web.Response(body=data, content_type="application/octet-stream",
                                headers={"Content-Encoding": "gzip", "Cache-Control": "max-age=3600"})
        path = os.path.join(clip_dir(self.data_dir, clip), file)
        if not os.path.exists(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "max-age=3600"})

    async def h_ws(self, request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.sockets.add(ws)
        await ws.send_str(json.dumps({
            "type": "hello", "metrics": M.metrics_for_ui(), "units": self.cfg["units"],
            "status": self.status, "shots": self.store.recent(100)}))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.sockets.discard(ws)
        return ws

    # ---- lifecycle

    async def _start(self, app):
        launch = self.cfg["square_impact"].get("launch_cmd")
        if launch:
            log.info("starting square_impact: %s", " ".join(launch))
            try:
                self.proc = await asyncio.create_subprocess_exec(*launch)
            except OSError as e:
                log.error("couldn't start square_impact (%s). Fix square_impact.launch_cmd in "
                          "omni_vision.local.json, or start it yourself.", e)
                self.on_status({"link": "square_impact", "state": "error", "connected": False,
                                "text": f"couldn't start {launch[0]}: {e}"})
        if self.pureplay:
            self.tasks.append(asyncio.create_task(self.pureplay.run()))
        if self.impact:
            self.tasks.append(asyncio.create_task(self.impact.run()))
        self.tasks.append(asyncio.create_task(self.housekeeping()))
        self.tasks.append(asyncio.create_task(self.tidy_clips(migrate=True)))
        self.tasks.append(asyncio.create_task(self.csv_writer()))

    async def _stop(self, app):
        for c in (self.pureplay, self.impact):
            if c:
                c.stop()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for ws in list(self.sockets):
            await ws.close()
        self.store.write_csv()
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
        if self.recorder:
            self.recorder.close()


def clip_summary(clip: dict) -> dict:
    return {k: clip.get(k) for k in ("clip_id", "received_at", "header", "info", "complete", "pureplay_shot_id")}


def load_clip_json(data_dir: str, clip_id: str) -> dict | None:
    try:
        with open(os.path.join(clip_dir(data_dir, clip_id), "clip.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


async def serve(cfg: dict, record: bool = True, extra=None, stop: asyncio.Event | None = None) -> App:
    """Run the app until `stop` is set (or forever). `extra`: coroutines to run
    alongside it, such as the mock servers' simulator."""
    app = App(cfg, record=record)
    url = f"http://{cfg['http_host']}:{cfg['http_port']}/"
    runner = web.AppRunner(app.web_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, cfg["http_host"], cfg["http_port"]).start()
    print(f"\n  omni-vision: {url}\n  shot log:    {app.store.csv_path}\n  Ctrl+C to stop\n", flush=True)
    if cfg.get("open_browser"):
        asyncio.get_running_loop().call_later(0.8, webbrowser.open, url)
    tasks = [asyncio.create_task(c) for c in (extra or [])]
    try:
        await (stop or asyncio.Event()).wait()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runner.cleanup()
    return app
