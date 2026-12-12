"""Home Edition capture without the hardware: a fake device over a fake adb.
Run: python -m unittest tests.test_home_edition -v"""
import asyncio
import os
import random
import tempfile
import unittest

import numpy as np

from omni_vision import clips as CL
from omni_vision.he import adb as A
from omni_vision.he import capture as C
from omni_vision.mock import synth_frames

W, H, SLOT, RING, BASE = 640, 192, 131072, 64, 0x68080000


def timeline():
    """64 frames: the ball at rest, the 37-frame strike (contact at 20+18), an empty mat."""
    a = np.frombuffer(synth_frames({"ballSpeedMs": 50, "launchAngleDeg": 14},
                                   {"headSpeedMs": 38, "attackAngleDeg": -3}, random.Random(2)),
                      np.uint8).reshape(-1, H, W)
    rng = np.random.default_rng(0)

    def noisy(f):
        return np.clip(f.astype(int) + rng.integers(-2, 3, f.shape), 0, 255).astype(np.uint8)
    return np.stack([noisy(a[0]) for _ in range(20)] + list(a) + [noisy(a[36]) for _ in range(7)])


class FakeAdb:
    """A device whose /dev/mem holds one camera ring, oldest frame at `head`."""

    def __init__(self, frames, head, log_lines=()):
        self.mem = bytearray(RING * SLOT)
        for i, f in enumerate(frames):
            s = (head + i) % RING
            self.mem[s * SLOT:s * SLOT + W * H] = f.tobytes()
        self.log_lines = list(log_lines)
        self.reads = []

    async def shell(self, cmd, timeout=20):
        return "he-board\n" if cmd == "hostname" else ""

    async def shell_binary(self, cmd, timeout=30):
        skip = int(cmd.split("skip=")[1].split()[0])
        count = int(cmd.split("count=")[1].split()[0])
        off = skip * C.PAGE - BASE
        self.reads.append((off // SLOT, count * C.PAGE // SLOT))
        # what the real pty does to binary output: CR before every LF; undo it the real way
        raw = b"junk\r\n" + A.MARKER + f"{count * C.PAGE}".encode() + b"\r\n" + \
            bytes(self.mem[off:off + count * C.PAGE]).replace(b"\n", b"\r\n")
        return A.undo_line_endings(raw)

    async def follow(self, cmd):
        for line in self.log_lines:
            await asyncio.sleep(0.01)
            yield line
        await asyncio.sleep(3600)


PROFILE = {"verified": True, "frame_w": W, "frame_h": H, "fps": 500,
           "cameras": [{"name": "cam0", "base": hex(BASE), "slot": SLOT, "ring": RING}],
           "shot_regex": r"shot detected", "event_index_regex": r"event frame (\d+)",
           "frames_before": 30, "frames_after": 20}


class LineEndingTest(unittest.TestCase):
    def test_lossless(self):
        payload = bytes(range(256)) * 3 + b"\r\n\n\r"
        for eol in (b"\n", b"\r\n", b"\r\r\n"):
            raw = b"noise" + A.MARKER + b"hdr" + eol + payload.replace(b"\n", eol)
            self.assertEqual(A.undo_line_endings(raw), ("hdr", payload))

    def test_slot_runs(self):
        self.assertEqual(C.slot_runs(10, 5, 64), [(10, 5)])
        self.assertEqual(C.slot_runs(60, 10, 64), [(60, 4), (0, 6)])
        self.assertEqual(C.slot_runs(-3, 6, 64), [(61, 3), (0, 3)])


class ProbeSelectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_ambiguous_or_missing_device_stops_before_collection(self):
        from unittest.mock import AsyncMock, patch
        from omni_vision.he import probe

        devices = [{"serial": s, "state": "device"} for s in ("one", "two")]
        with tempfile.TemporaryDirectory() as folder, patch.object(probe, "find_adb", return_value="adb"), \
                patch.object(probe.Adb, "devices", AsyncMock(return_value=devices)):
            for serial in (None, "missing"):
                with self.subTest(serial=serial), self.assertRaises(SystemExit):
                    await probe.probe(folder, serial=serial)
            self.assertEqual(os.listdir(folder), [])


class ProbeSummaryTest(unittest.TestCase):
    def test_summary_reads_the_survey(self):
        from omni_vision.he.probe import pick_follower, summarize
        out = {"identity": "uid=0(root) gid=0(root)\nhe-board\nLinux he-board 4.9.191",
               "cpuinfo": "Hardware\t: sun50iw10\n",
               "process_cmdlines": "1 /sbin/init\n812 /tmp/sqocam -c /tmp/sqocam.cfg\n",
               "devices": "crw-------    1 root     root        1,   1 Jan  1 00:00 mem\n",
               "dmesg": "[  2.1] ov9281 2-0060: probe ok", "config_files": "===== /tmp/sqocam.cfg\nx=1",
               "log_messages": "", "logread": "Jan 1 boot\n", "logcat": "(failed: x)"}
        s = "\n".join(summarize(out))
        for want in ("root shell: yes", "sun50iw10", "/tmp/sqocam", "/dev/mem: present", "ov9281",
                     "/tmp/sqocam.cfg", "logread"):
            self.assertIn(want, s)
        self.assertEqual(pick_follower(out), "logread -f")


class RingTest(unittest.TestCase):
    def test_order_and_contact(self):
        tl = timeline()
        for r in (0, 7, 41):
            o = C.order_ring(np.roll(tl, r, axis=0))
            self.assertTrue((o == tl).all(), r)
        self.assertIn(C.find_contact(tl), (37, 38, 39))


class CaptureTest(unittest.IsolatedAsyncioTestCase):
    async def run_capture(self, profile, fake, trigger_pp=False):
        with tempfile.TemporaryDirectory() as d:
            got = []

            async def on_clip(clip):
                got.append(clip)
            cap = C.HomeEditionCapture({"profile": profile}, d, on_clip, adb=fake)
            task = asyncio.create_task(cap.run())
            if trigger_pp:
                await asyncio.sleep(0.05)
                cap.on_pureplay_shot(None)
            for _ in range(200):
                if got:
                    break
                await asyncio.sleep(0.02)
            cap.stop()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(got, cap.status)
            clip = got[0]
            seg = clip["header"]["segments"][0]
            frames = CL.read_frames(os.path.join(d, "clips", clip["clip_id"]))
            self.assertEqual(len(frames), seg["w"] * seg["h"] * seg["n"])
            a = np.frombuffer(frames, np.uint8).reshape(seg["n"], seg["h"], seg["w"])
            return clip, seg, a

    async def test_log_trigger_with_event_index(self):
        tl = timeline()
        head = 50                                        # oldest frame in slot 50
        event_slot = (head + 40) % RING                  # an event frame a little after contact
        fake = FakeAdb(tl, head, ["boot", f"event frame {event_slot}", "shot detected"])
        clip, seg, a = await self.run_capture(PROFILE, fake)
        # only the 51 frames around the event, across the ring's wrap
        self.assertEqual(fake.reads, C.slot_runs(event_slot - 30, 51, RING))
        self.assertEqual(len(fake.reads), 2)
        contact = C.find_contact(tl)
        self.assertTrue((a[seg["impact"]] == tl[contact]).all())
        self.assertTrue((a[seg["impact"] + 1] == tl[contact + 1]).all())

    async def test_pureplay_trigger_reads_whole_ring(self):
        tl = timeline()
        fake = FakeAdb(tl, 23)
        prof = {**PROFILE, "trigger": "pureplay", "shot_regex": None, "event_index_regex": None}
        clip, seg, a = await self.run_capture(prof, fake, trigger_pp=True)
        self.assertEqual(fake.reads, [(0, RING)])                   # the whole ring, then sorted here
        self.assertTrue((a[seg["impact"]] == tl[C.find_contact(tl)]).all())

    async def test_unverified_profile_needs_setup(self):
        with tempfile.TemporaryDirectory() as d:
            async def on_clip(clip):
                pass
            cap = C.HomeEditionCapture({"profile": {}}, d, on_clip, adb=FakeAdb(timeline(), 0))
            task = asyncio.create_task(cap.run())
            await asyncio.sleep(0.05)
            self.assertEqual(cap.status["state"], "setup")
            self.assertIn("probe", cap.status["text"])
            cap.stop()
            await asyncio.wait_for(task, 2)


if __name__ == "__main__":
    unittest.main()
