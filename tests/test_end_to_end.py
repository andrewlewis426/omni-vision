"""End to end against the simulated Pureplay and square_impact servers:
pairing, the token reused on reconnect, clips joined by shot id and by time
alone, a shot with no clip, and a recorded session replayed.
Run: python -m unittest discover -s tests -v   (takes about 30 s)"""
import asyncio
import copy
import json
import os
import socket
import tempfile
import unittest

from aiohttp import ClientSession

from omni_vision import config as C
from omni_vision import mock as K
from omni_vision.app import App


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Rig:
    """Mock servers + the app on free ports, in one event loop."""

    def __init__(self, data_dir, exact_ids=True, drop=0.0, record=True, wait_paired=True):
        self.cfg = copy.deepcopy(C.DEFAULTS)
        self.pp_port, self.si_port, self.http_port = free_port(), free_port(), free_port()
        self.cfg.update(data_dir=data_dir, http_port=self.http_port, open_browser=False)
        self.cfg["pureplay"]["port"] = self.pp_port
        self.cfg["square_impact"].update(url=f"http://127.0.0.1:{self.si_port}",
                                         shots_dir=os.path.join(data_dir, "si_shots"))
        self.cfg["join"]["wait_s"] = 2.0
        self.pp = K.MockPureplay(approve_after_s=0.2)
        self.si = K.MockSquareImpact(self.cfg["square_impact"]["shots_dir"])
        self.sim = K.Simulator(self.pp, self.si, every_s=1.6, clip_lag_s=0.8, drop_clip_rate=drop,
                               exact_ids=exact_ids, seed=7, pace=0.15)
        self.record = record
        self.wait_paired = wait_paired

    async def __aenter__(self):
        from aiohttp import web
        self.runners = await K.start_servers(self.pp, self.si, self.pp_port, self.si_port)
        self.app = App(self.cfg, record=self.record)
        self.web = web.AppRunner(self.app.web_app())
        await self.web.setup()
        await web.TCPSite(self.web, "127.0.0.1", self.http_port).start()
        # Shoot only once paired: on a slow PC the first shot.launched otherwise
        # goes out before the app is listening.
        if self.wait_paired:
            await self.wait_for(lambda: self.app.pureplay.status.get("connected"), 10)
        return self

    async def __aexit__(self, *exc):
        await self.web.cleanup()
        for r in self.runners:
            await r.cleanup()
        self.app.store.db.close()

    async def wait_for(self, pred, timeout=20):
        for _ in range(int(timeout * 10)):
            if pred():
                return True
            await asyncio.sleep(0.1)
        return False


class EndToEnd(unittest.IsolatedAsyncioTestCase):
    async def test_exact_ids_and_browser_feed(self):
        with tempfile.TemporaryDirectory() as d:
            async with Rig(d) as rig:
                await rig.sim.run(3)
                ok = await rig.wait_for(lambda: len([r for r in rig.app.store.all_rows()
                                                     if r["clip_id"] and r["total"] is not None]) == 3)
                self.assertTrue(ok, rig.app.store.all_rows())
                rows = rig.app.store.all_rows()
                self.assertEqual({r["match_method"] for r in rows}, {"shot_id"})
                for r in rows:
                    self.assertIsNotNone(r["club_speed"])      # club data arrived with shot.completed
                    self.assertEqual(r["player"], "Player")
                # the browser's feed and files
                async with ClientSession() as http:
                    base = f"http://127.0.0.1:{rig.http_port}"
                    async with http.ws_connect(base + "/ws") as ws:
                        hello = json.loads((await ws.receive()).data)
                        self.assertEqual(len(hello["metrics"]), 21)
                        self.assertEqual(len(hello["shots"]), 3)
                        self.assertTrue(hello["status"]["pureplay"]["connected"])
                    clip = rows[0]["clip_id"]
                    async with http.get(f"{base}/clips/{clip}/clip.bin") as r:
                        self.assertEqual(len(await r.read()), K.W * K.H * K.N)
                    self.assertTrue(os.path.exists(os.path.join(d, "clips", clip, "clip.bin.gz")))
                    self.assertFalse(os.path.exists(os.path.join(d, "clips", clip, "clip.bin")))
                    ok = await rig.wait_for(lambda: os.path.exists(os.path.join(d, "clips", clip, "impact.png")), 5)
                    self.assertTrue(ok, "impact.png copied from square_impact's shots folder")
                    async with http.get(f"{base}/export.csv") as r:
                        text = await r.text()
                    self.assertEqual(len(text.strip().splitlines()), 4)
                    async with http.get(f"{base}/clips/..%2F..%2Fetc/clip.bin") as r:
                        self.assertEqual(r.status, 404)
            # the pairing token was saved; a new run connects without a prompt
            self.assertTrue(os.path.exists(os.path.join(d, "pureplay_token.json")))

    async def test_video_estimate_only_without_club_data(self):
        with tempfile.TemporaryDirectory() as d:
            async with Rig(d) as rig:
                rig.sim.no_club = 1.0
                await rig.sim.one_shot()
                rig.sim.no_club = 0.0
                await rig.sim.one_shot()
                ok = await rig.wait_for(lambda: len([r for r in rig.app.store.all_rows()
                                                     if r["total"] and r["est_confidence"] is not None]) == 2)
                self.assertTrue(ok, rig.app.store.all_rows())
                bare, full = rig.app.store.all_rows()
                truth = rig.sim.truth[bare["shot_id"]]
                self.assertIsNone(bare["club_speed"])                    # the Omni sent none
                self.assertLess(abs(bare["est_club_speed"] / truth["headSpeedMs"] - 1), 0.1, bare)
                self.assertIsNotNone(full["club_speed"])                 # actuals kept as they are
                self.assertEqual(full["club_speed"], rig.sim.truth[full["shot_id"]]["headSpeedMs"])

    async def test_time_only_join_and_missing_clip(self):
        with tempfile.TemporaryDirectory() as d:
            async with Rig(d, exact_ids=False) as rig:
                rig.sim.drop = 0.0
                await rig.sim.one_shot()
                rig.sim.drop = 1.0                 # second shot: no clip at all
                await rig.sim.one_shot()
                # wait for the clip too: it lands ~0.8 s after the shot, later on a slow PC
                ok = await rig.wait_for(lambda: len([r for r in rig.app.store.all_rows() if r["total"]]) == 2
                                        and rig.app.store.all_rows()[0]["clip_id"])
                self.assertTrue(ok, rig.app.store.all_rows())
                rows = rig.app.store.all_rows()
                self.assertEqual(rows[0]["match_method"], "time")
                self.assertAlmostEqual(rows[0]["match_lag_s"], 0.8, delta=0.4)
                self.assertIsNone(rows[1]["clip_id"])

    async def test_replay_of_a_recorded_session(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "live")
            async with Rig(src) as rig:
                await rig.sim.run(2)
                await rig.wait_for(lambda: len([r for r in rig.app.store.all_rows() if r["clip_id"]]) == 2)
                session = rig.app.recorder.path
            rig.app.recorder.close()
            with open(session, encoding="utf-8") as recording:
                self.assertNotIn("PPA-MOCK", recording.read())
            dst = os.path.join(d, "replay")
            async with Rig(dst, record=False) as rig2:
                await asyncio.sleep(0.8)   # app connects and pairs
                rp = K.Replayer(session, src, rig2.pp, rig2.si, speed=4.0)
                rp_run = rp.run()
                await asyncio.wait_for(rp_run, 30)
                ok = await rig2.wait_for(lambda: len([r for r in rig2.app.store.all_rows() if r["clip_id"]]) == 2)
                self.assertTrue(ok, rig2.app.store.all_rows())
                a = sorted(r["ball_speed"] for r in Rig_rows(src))
                b = sorted(r["ball_speed"] for r in rig2.app.store.all_rows())
                self.assertEqual(a, b)


class Pairing(unittest.IsolatedAsyncioTestCase):
    async def test_removed_app_pairs_again(self):
        with tempfile.TemporaryDirectory() as d:
            tok = os.path.join(d, "pureplay_token.json")
            async with Rig(d) as rig:
                ok = await rig.wait_for(lambda: rig.app.pureplay.status.get("connected"), 10)
                self.assertTrue(ok)
                with open(tok) as fh:
                    first = json.load(fh)["token"]
            async with Rig(d, wait_paired=False) as rig:
                rig.pp.revoked.add(first)          # the player removed the app in Pureplay
                ok = await rig.wait_for(lambda: read_token(tok) not in (None, first)
                                        and rig.app.pureplay.status.get("connected"), 15)
                self.assertTrue(ok, rig.app.pureplay.status)


def read_token(path):
    try:
        with open(path) as fh:
            return json.load(fh)["token"]
    except (OSError, ValueError):
        return None


def Rig_rows(data_dir):
    from omni_vision.store import Store
    st = Store(data_dir)
    rows = st.all_rows()
    st.db.close()
    return rows


if __name__ == "__main__":
    unittest.main()
