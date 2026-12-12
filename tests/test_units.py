"""Offline tests: the time join, metric extraction and the shot log.
Run: python -m unittest discover -s tests -v"""
import csv
import io
import tempfile
import unittest

import random

from omni_vision import clips as CL
from omni_vision import estimate as EST
from omni_vision import mock as K
from omni_vision.joiner import Joiner
from omni_vision.metrics import METRIC_KEYS, extract
from omni_vision.store import Store


class JoinerTest(unittest.TestCase):
    def j(self):
        return Joiner(expected_lag_s=3.5, max_lag_s=15, max_early_s=2, wait_s=6)

    def test_clip_after_shot_joins_by_time(self):
        j = self.j()
        self.assertEqual(j.add_shot("a", 100.0, 60.0), [])
        m = j.add_clip("c1", 103.6, 60.2)
        self.assertEqual((m[0].shot_id, m[0].clip_id, m[0].method), ("a", "c1", "time"))
        self.assertAlmostEqual(m[0].lag_s, 3.6)

    def test_exact_shot_id_wins_over_time(self):
        j = self.j()
        j.add_shot("a", 100.0)
        j.add_shot("b", 101.0)   # closer in time to the clip below
        m = j.add_clip("c1", 104.5, pp_shot_id="a")
        self.assertEqual((m[0].shot_id, m[0].method), ("a", "shot_id"))

    def test_clip_naming_an_unseen_shot_waits_for_it(self):
        j = self.j()
        self.assertEqual(j.add_clip("c1", 104.0, pp_shot_id="late"), [])
        m = j.add_shot("late", 100.0)
        self.assertEqual((m[0].clip_id, m[0].method), ("c1", "shot_id"))

    def test_back_to_back_shots_pair_in_order(self):
        j = self.j()
        out = []
        out += j.add_shot("a", 100.0)
        out += j.add_clip("c1", 103.4)
        out += j.add_shot("b", 105.0)
        out += j.add_clip("c2", 108.6)
        self.assertEqual([(m.shot_id, m.clip_id) for m in out], [("a", "c1"), ("b", "c2")])

    def test_ball_speed_breaks_a_near_tie(self):
        j = self.j()
        j.add_shot("slow", 100.0, 30.0)
        j.add_shot("fast", 100.2, 70.0)
        m = j.add_clip("c", 103.6, 69.5)
        self.assertEqual(m[0].shot_id, "fast")

    def test_out_of_window_is_not_joined_and_clip_goes_overdue(self):
        j = self.j()
        j.add_shot("a", 100.0)
        self.assertEqual(j.add_clip("c1", 130.0), [])
        self.assertEqual(j.overdue_clips(133.0), [])
        self.assertEqual(j.overdue_clips(136.1), ["c1"])
        self.assertEqual(j.overdue_clips(140.0), [])     # reported once

    def test_shot_arriving_after_clip_still_joins(self):
        j = self.j()
        self.assertEqual(j.add_clip("c1", 101.0), [])
        m = j.add_shot("a", 100.5)
        self.assertEqual(m[0].clip_id, "c1")


LAUNCHED = {"shotId": "s1", "ballSpeedMs": 60.0, "launchAngleDeg": 16.0, "directionDeg": -1.0,
            "backSpinRpm": 5000, "sideSpinRpm": -200, "powerPct": 95,
            "measured": {"ballSpeedMs": 63.0, "launchAngleDeg": 17.0, "directionDeg": -1.5, "totalSpinRpm": 6100,
                         "spinAxisDeg": -2.6, "backSpinRpm": 6094, "sideSpinRpm": -277},
            "club": None,
            "projected": {"carryM": 151.3, "apexM": 27.0, "offlineM": -3.8, "curveM": 0.2, "descentAngleDeg": 46.1}}
COMPLETED = {"shotId": "s1", "carryM": 148.0, "totalM": 155.0, "apexM": 26.0, "offlineM": -4.0,
             "descentAngleDeg": 45.0, "outcome": "Green", "lie": "Green",
             "club": {"headSpeedMs": 45.0, "smashFactor": 1.4, "attackAngleDeg": -3.1, "pathDeg": 1.2,
                      "faceAngleDeg": -0.4, "dynamicLoftDeg": 21.5, "impactPointXMm": 6.5, "impactPointYMm": -3.0}}


class MetricsTest(unittest.TestCase):
    def test_all_21_from_launch_and_completed(self):
        f = extract(LAUNCHED, COMPLETED)
        self.assertEqual(len(METRIC_KEYS), 21)
        missing = [k for k in METRIC_KEYS if f[k] is None]
        self.assertEqual(missing, [])
        self.assertEqual(f["ball_speed"], 63.0)          # the Omni's reading, not the flown one
        self.assertEqual(f["flown_ball_speed"], 60.0)
        self.assertEqual(f["carry"], 148.0)              # the game's carry, not the projected one
        self.assertEqual(f["proj_carry"], 151.3)
        self.assertAlmostEqual(f["face_to_path"], -1.6)
        self.assertAlmostEqual(f["spin_loft"], 24.6)

    def test_launch_only_has_no_club_data_yet(self):
        f = extract(LAUNCHED, None)
        self.assertIsNone(f["club_speed"])
        self.assertIsNone(f["total"])
        self.assertEqual(f["carry"], 151.3)              # projected until the ball lands

    def test_api_1_0_payload_falls_back_to_flown_values(self):
        f = extract({"ballSpeedMs": 50, "launchAngleDeg": 20, "directionDeg": 1, "backSpinRpm": 3000,
                     "sideSpinRpm": 400}, None)
        self.assertEqual(f["ball_speed"], 50.0)
        self.assertEqual(f["total_spin"], 3027)


class StoreTest(unittest.TestCase):
    def test_clip_only_row_folds_into_shot_and_csv_converts(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(d, "imperial")
            st.add_clip_only("clipA", {"clip_at": 10.0})
            st.upsert_shot("s1", {**extract(LAUNCHED, COMPLETED), "launched_at": 7.0, "club": "Iron7"})
            st.attach_clip("s1", "clipA", {"clip_at": 10.0, "match_method": "time", "match_lag_s": 3.0})
            rows = st.all_rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["shot_id"], rows[0]["clip_id"]), ("s1", "clipA"))
            r = next(csv.DictReader(io.StringIO(st.csv_text())))
            self.assertAlmostEqual(float(r["ball_speed_mph"]), 63.0 * 2.236936, places=2)
            self.assertAlmostEqual(float(r["carry_yd"]), 148.0 * 1.093613, places=2)
            self.assertEqual(r["launch_angle_deg"], "17")
            m = next(csv.DictReader(io.StringIO(st.csv_text("metric"))))
            self.assertEqual(m["carry_m"], "148")
            st.write_csv()
            st.db.close()


HDR = {"segments": [{"board": "r1", "w": K.W, "h": K.H, "n": K.N, "impact": K.IMPACT}]}


class EstimateTest(unittest.TestCase):
    """The video estimate against synthetic clips drawn with the real camera's
    geometry (67x16 px ball, 500 fps) and known club numbers."""

    def test_club_speed_attack_angle_and_smash(self):
        rng = random.Random(5)
        for club in ("PitchingWedge", "Iron7", "Wood3", "Driver"):
            s = K.synth_shot(club, rng)
            m, c = s["measured"], s["club"]
            r = EST.estimate(K.synth_frames(m, c, rng), HDR, m["ballSpeedMs"])
            with self.subTest(club=club):
                self.assertTrue(r["ok"], r)
                self.assertLess(abs(r["club_speed"] / c["headSpeedMs"] - 1), 0.08, r)
                self.assertLess(abs(r["attack_angle"] - c["attackAngleDeg"]), 4.5, r)
                self.assertLess(abs(r["smash_factor"] - c["smashFactor"]), 0.12, r)

    def test_wedge_ball_flight_checks_the_scale(self):
        rng = random.Random(8)
        s = K.synth_shot("PitchingWedge", rng)
        s["measured"]["ballSpeedMs"] = 20.0        # a pitch: the ball stays in view for a few frames
        s["club"]["headSpeedMs"] = 16.5
        r = EST.estimate(K.synth_frames(s["measured"], s["club"], rng), HDR, 20.0)
        self.assertIsNotNone(r["video_ball_speed"], r)
        self.assertLess(abs(r["video_ball_speed"] / 20.0 - 1), 0.1, r)
        self.assertLess(abs(r["club_speed"] / 16.5 - 1), 0.08, r)
        self.assertGreaterEqual(r["confidence"], 0.8)

    def test_no_ball_no_estimate(self):
        dark = bytes(K.W * K.H * K.N)
        r = EST.estimate(dark, HDR, 50.0)
        self.assertFalse(r["ok"])
        self.assertIn("ball", r["note"])


class ClipStorageTest(unittest.TestCase):
    def make(self, root, n, size=200_000, legacy=False):
        import os
        rng = random.Random(1)
        for i in range(n):
            d = os.path.join(root, "clips", f"20261211_{100000 + i:06d}_shot")
            os.makedirs(d)
            frames = bytes(rng.getrandbits(8) for _ in range(size))
            if legacy:
                with open(os.path.join(d, "clip.bin"), "wb") as fh:
                    fh.write(frames)
            else:
                CL.write_frames(d, frames)
            with open(os.path.join(d, "clip.json"), "w") as fh:
                fh.write("{}")

    def test_roundtrip_and_migration(self):
        import os
        with tempfile.TemporaryDirectory() as root:
            self.make(root, 3, size=5000, legacy=True)
            d = os.path.join(root, "clips", "20261211_100000_shot")
            before = CL.read_frames(d)
            r = CL.tidy(root, 20, migrate=True)
            self.assertEqual(r["compressed"], 3)
            self.assertFalse(os.path.exists(os.path.join(d, "clip.bin")))
            self.assertEqual(CL.read_frames(d), before)

    def test_compresses_real_frames(self):
        from omni_vision.mock import synth_frames
        m = {"ballSpeedMs": 60, "launchAngleDeg": 12}
        frames = synth_frames(m, {"headSpeedMs": 42, "attackAngleDeg": -2}, random.Random(3))
        with tempfile.TemporaryDirectory() as d:
            n = CL.write_frames(d, frames)
            self.assertLess(n, len(frames) * 0.7)
            self.assertEqual(CL.read_frames(d), frames)

    def test_cap_removes_oldest_replays_only(self):
        import os
        with tempfile.TemporaryDirectory() as root:
            n = CL.KEEP_NEWEST + 10
            self.make(root, n)                       # random bytes: ~200 kB each compressed
            cap_gb = 200_000 * (CL.KEEP_NEWEST + 3) / 1024 ** 3
            r = CL.tidy(root, cap_gb)
            self.assertGreaterEqual(r["pruned"], 7)
            ids = sorted(os.listdir(os.path.join(root, "clips")))
            self.assertEqual(len(ids), n)            # folders (clip.json, impact.png) stay
            gone = [i for i in ids if CL.frames_path(os.path.join(root, "clips", i)) is None]
            self.assertEqual(gone, ids[:len(gone)])  # oldest first
            self.assertLessEqual(r["bytes"], int(cap_gb * 1024 ** 3))
            self.assertEqual(CL.tidy(root, 0)["pruned"], 0)

    def test_never_prunes_newest(self):
        with tempfile.TemporaryDirectory() as root:
            self.make(root, 5)
            self.assertEqual(CL.tidy(root, 0.000001)["pruned"], 0)


class FrontendTest(unittest.TestCase):
    def test_app_js_parses(self):
        import shutil, subprocess
        from pathlib import Path
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = Path(__file__).resolve().parent.parent / "omni_vision" / "static" / "app.js"
        r = subprocess.run([node, "--check", str(js)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
