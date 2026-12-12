"""Impact clips straight from a Square Golf Home Edition, over USB.

Same output as square_impact: one clip per shot (grey frames + a header with
`segments`), saved and announced through ImpactClient.save_and_emit, so the
join, estimates, storage and screen work unchanged.

How the frames are found is a *device profile* (home_edition.profile in the
settings), filled in from `python -m omni_vision probe` on a real unit. The
working assumption, from the Omni's documented design (same maker): an ADB
root shell, camera frames in a RAM ring buffer read with `dd if=/dev/mem`, and
a log line when a shot is detected. Until the profile is marked verified this
backend reports "needs setup" and captures nothing.
"""
from __future__ import annotations

import asyncio
import logging
import time

import numpy as np

from ..impact import ImpactClient
from .adb import Adb, find_adb

log = logging.getLogger("omni_vision.he")

PAGE = 4096

DEFAULT_PROFILE = {
    "verified": False,          # set true once the values below are checked on a unit
    "hostname": None,           # `hostname` of the device, to pick it among adb devices
    "log_cmd": "tail -n 0 -F /var/log/messages",
    "shot_regex": None,         # a log line that means "shot captured"
    "event_index_regex": None,  # optional: group 1 = the ring slot of the shot's event frame
    "trigger": "log",           # "log", or "pureplay" (Pureplay's shot.launched event)
    "frame_w": None, "frame_h": None, "fps": None,
    "cameras": [],              # [{"name": "cam0", "base": "0x68080000", "slot": 262144, "ring": 256}]
    "use_camera": 0,            # which camera's frames make the clip
    "frames_before": 30, "frames_after": 36,
    "settle_s": 0.0,            # wait after the trigger before reading
}


def profile_problems(p: dict) -> list[str]:
    missing = [k for k in ("frame_w", "frame_h") if not p.get(k)]
    if not p.get("cameras"):
        missing.append("cameras")
    if p.get("trigger") == "log" and not p.get("shot_regex"):
        missing.append("shot_regex")
    if not p.get("verified"):
        missing.append("verified")
    return missing


def slot_runs(first: int, count: int, ring: int) -> list[tuple[int, int]]:
    """Ring slots first..first+count-1 (mod ring) as contiguous (start, n) runs."""
    first %= ring
    count = min(count, ring)
    if first + count <= ring:
        return [(first, count)]
    return [(first, ring - first), (0, count - (ring - first))]


def order_ring(frames: np.ndarray) -> np.ndarray:
    """Put a whole ring in time order when the write position is unknown.

    The frames with the ball resting on its spot form one run around the ring
    (before the strike); the run's first frame is the oldest one in the ring.
    Without a resting ball in most frames, fall back to the biggest jump
    between neighbouring slots as the seam."""
    from .. import estimate as EST
    n = len(frames)
    if n < 3:
        return frames
    med = np.median(frames, axis=0).astype(np.float32)
    ball = EST.find_ball(med)
    if ball:
        y0, y1, x0, x1 = ball["y0"], ball["y1"] + 1, ball["x0"], ball["x1"] + 1
        ref = med[y0:y1, x0:x1]
        err = np.abs(frames[:, y0:y1, x0:x1].astype(np.float32) - ref).mean(axis=(1, 2))
        present = err < max(8.0, 0.25 * float(ref.mean()))
        starts = [i for i in range(n) if present[i] and not present[i - 1]]
        if len(starts) == 1:
            return np.roll(frames, -starts[0], axis=0)
    f = frames.reshape(n, -1).astype(np.int16)
    diff = np.abs(f - np.roll(f, -1, axis=0)).mean(axis=1)   # slot i -> i+1
    return np.roll(frames, -(int(np.argmax(diff)) + 1), axis=0)


def find_contact(frames: np.ndarray) -> int | None:
    """Index of the last frame before the resting ball starts to move (the clip's
    impact frame), or None if no ball is seen leaving."""
    from .. import estimate as EST
    n = len(frames)
    if n < 6:
        return None
    still = frames[: max(3, n // 5)].min(axis=0).astype(np.float32)
    ball = EST.find_ball(still)
    if not ball:
        return None
    y0, y1 = max(0, ball["y0"] - 1), ball["y1"] + 2
    x0, x1 = max(0, ball["x0"] - 1), ball["x1"] + 2
    ref = still[y0:y1, x0:x1]
    level = float(ref.mean())
    for t in range(n):
        patch = frames[t, y0:y1, x0:x1].astype(np.float32)
        if patch.mean() < level * 0.6:          # the ball has left its spot
            return max(0, t - 1)
    return None


class HomeEditionCapture(ImpactClient):
    """An ImpactClient whose clips come from the launch monitor over USB."""

    def __init__(self, cfg: dict, data_dir: str, on_clip, on_status=None, on_raw=None, adb=None):
        super().__init__("usb://home-edition", data_dir, None, on_clip, on_status, on_raw)
        self.cfg = cfg
        self.profile = {**DEFAULT_PROFILE, **(cfg.get("profile") or {})}
        self.adb_path = cfg.get("adb_path")
        self.adb: Adb | None = adb
        self._pp_shots: asyncio.Queue = asyncio.Queue()
        self._busy = False

    def _set(self, state, text, connected=False):
        super()._set(state, text, connected)
        self.status["device"] = "home_edition"

    # Pureplay as the trigger (when the device's log has no usable shot line)
    def on_pureplay_shot(self, t: float):
        if self.profile.get("trigger") == "pureplay":
            self._pp_shots.put_nowait(t)

    async def run(self):
        delay = 2
        while not self._stop.is_set():
            try:
                await self._session()
                delay = 2
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - keep retrying, say why
                self._set("offline", f"Home Edition: {e}")
                delay = min(delay * 2, 15)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _connect(self) -> Adb:
        if self.adb:
            return self.adb
        path = find_adb(self.adb_path)
        if not path:
            raise RuntimeError("adb not found; install Android platform-tools or set home_edition.adb_path")
        devs = [d for d in await Adb(path).devices() if d["state"] == "device"]
        want = self.profile.get("hostname")
        for d in devs:
            a = Adb(path, d["serial"])
            if not want or (await a.shell("hostname", timeout=5)).strip() == want:
                return a
        raise RuntimeError("not connected over USB (use a data cable and turn it on)")

    async def _session(self):
        problems = profile_problems(self.profile)
        if problems:
            self._set("setup", "Home Edition capture needs setup (missing: " + ", ".join(problems) +
                      "). Run `python -m omni_vision probe` with the unit connected.")
            await self._stop.wait()
            return
        a = await self._connect()
        self._set("connected", "Home Edition connected over USB; waiting for shots", connected=True)
        if self.profile["trigger"] == "pureplay":
            while not self._stop.is_set():
                t = await self._pp_shots.get()
                await self._capture(a, time.time() if t is None else t, event_index=None)
            return
        import re
        shot = re.compile(self.profile["shot_regex"])
        evx = re.compile(self.profile["event_index_regex"]) if self.profile.get("event_index_regex") else None
        event_index = None
        async for line in a.follow(self.profile["log_cmd"]):
            if self._stop.is_set():
                return
            if evx and (m := evx.search(line)):
                event_index = int(m.group(1))
            if shot.search(line):
                asyncio.ensure_future(self._capture(a, time.time(), event_index))
                event_index = None
        raise RuntimeError("the device's log stream ended")

    async def _capture(self, a: Adb, t_shot: float, event_index: int | None):
        if self._busy:
            return
        self._busy = True
        try:
            if self.profile.get("settle_s"):
                await asyncio.sleep(self.profile["settle_s"])
            frames = await self.read_frames(a, event_index)
            await self.emit_frames(frames, t_shot)
        except Exception as e:  # noqa: BLE001 - one bad read must not stop capture
            log.warning("Home Edition: couldn't read the shot's frames: %s", e)
        finally:
            self._busy = False

    async def read_frames(self, a: Adb, event_index: int | None) -> np.ndarray:
        p = self.profile
        cam = p["cameras"][p.get("use_camera", 0)]
        base, slot, ring = int(str(cam["base"]), 0), int(cam["slot"]), int(cam["ring"])
        w, h = int(p["frame_w"]), int(p["frame_h"])
        if event_index is None:          # read the whole ring and sort it out here
            first, count = 0, ring
        else:
            first, count = event_index - p["frames_before"], p["frames_before"] + p["frames_after"] + 1
        parts = await asyncio.gather(*(self._dd(a, base + s * slot, n * slot)
                                       for s, n in slot_runs(first, count, ring)))
        raw = np.frombuffer(b"".join(parts), dtype=np.uint8).reshape(-1, slot)[:, : w * h]
        frames = raw.reshape(-1, h, w)
        if event_index is None:
            frames = order_ring(frames)
        return frames

    async def _dd(self, a: Adb, addr: int, size: int) -> bytes:
        if addr % PAGE or size % PAGE:
            raise ValueError("ring slots must be page-aligned")
        _, data = await a.shell_binary(f"echo {size}; dd if=/dev/mem bs={PAGE} skip={addr // PAGE} "
                                       f"count={size // PAGE} 2>/dev/null", timeout=60)
        if len(data) != size:
            raise IOError(f"read {len(data)} of {size} bytes at {addr:#x}")
        return data

    async def emit_frames(self, frames: np.ndarray, t_shot: float):
        """Trim around contact and hand the clip to the usual save/join path."""
        p = self.profile
        contact = await asyncio.get_running_loop().run_in_executor(None, find_contact, frames)
        if contact is None:
            log.info("Home Edition: no ball leaving in this capture; skipped")
            return
        lo = max(0, contact - p["frames_before"] // 2)
        hi = min(len(frames), contact + p["frames_after"] // 2 + 1)
        clip = np.ascontiguousarray(frames[lo:hi])
        n, h, w = clip.shape
        name = time.strftime("%Y%m%d_%H%M%S", time.localtime(t_shot)) + "_shot_he"
        header = {"segments": [{"board": "r1", "w": w, "h": h, "n": n, "impact": contact - lo}],
                  "info": "", "name": name, "device": "home_edition", "fps": p.get("fps")}
        await self.save_and_emit(header, clip.tobytes(), time.time())
