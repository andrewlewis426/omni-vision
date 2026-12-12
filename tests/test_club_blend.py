"""The blended club estimate: video club speed weighed against ball speed over
the club's usual smash, and the player's own usual numbers once learned."""
import os
import tempfile
import unittest

from omni_vision import estimate as E


class Blend(unittest.TestCase):
    def test_typical_values_without_memory(self):
        e = E.combine({"ok": True, "club_speed": 30.0}, "PitchingWedge", 36.0)
        # between the video's 30 and 36 / 1.20 = 30, leaning to the ball-speed one
        self.assertAlmostEqual(e["est_club_speed"], 30.0, delta=0.3)
        self.assertEqual(e["est_attack_angle"], -4.5)
        self.assertIn("typical", e["est_note"])

    def test_bad_video_track_is_dropped(self):
        e = E.combine({"ok": True, "club_speed": 60.0}, "Iron7", 33.0)   # smash 0.55: not a club
        self.assertAlmostEqual(e["est_club_speed"], 33.0 / 1.30, delta=0.05)

    def test_video_only_without_ball_speed_or_club(self):
        e = E.combine({"ok": True, "club_speed": 31.0}, None, None)
        self.assertEqual(e["est_club_speed"], 31.0)
        self.assertIsNone(e["est_attack_angle"])

    def test_learns_the_players_own_numbers(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "club_usual.json")
            m = E.ClubMemory(path)
            for smash, aoa in ((1.12, -3.0), (1.14, -3.2), (1.13, -2.9)):
                m.add("PitchingWedge", smash, aoa)
            m2 = E.ClubMemory(path)          # kept across runs
            u = m2.usual("PitchingWedge")
            self.assertAlmostEqual(u["smash"], 1.13)
            self.assertAlmostEqual(u["aoa"], -3.0)
            e = E.combine(None, "PitchingWedge", 36.0, m2)
            self.assertAlmostEqual(e["est_club_speed"], 36.0 / 1.13, delta=0.05)
            self.assertIn("your usual", e["est_note"])

    def test_mishit_club_data_is_not_learned(self):
        self.assertFalse(E.plausible_club_data(32.2, 0.95))
        self.assertFalse(E.plausible_club_data(0.0, 0.0))
        self.assertTrue(E.plausible_club_data(31.0, 1.14))


if __name__ == "__main__":
    unittest.main()
