"""Club metrics estimated from the Omni's launch-camera clip, for shots where
the Omni sends no club data (no face/shaft stickers on the club).

What one side-on camera can and can't see
-----------------------------------------
The launch camera looks across the ball, roughly along the face, so the club
and ball move mostly across the image. From that we get:

  club speed       how far the club head moves per frame before contact
  angle of attack  its vertical motion over the same frames (rough: the frames
                   are squashed about 4x vertically, so a degree is a pixel or less)
  smash factor     ball speed / estimated club speed

Path, face angle, dynamic loft and impact location need the club's motion
toward or away from the camera, or its face orientation, which one side-on
view doesn't show. Those stay empty rather than guessed.

Scale comes from the ball itself: it's 42.67 mm across, and its width and
height in the image give mm per pixel along each axis (the launch frames are
binned vertically, so the two differ by about 4x). The ball's own flight after
contact is measured the same way and compared with the Omni's ball speed, as a
check on the scale; a big disagreement lowers the confidence.

Frames are whatever square_impact shows (trimmed, enhanced, a 640x192 crop
centred on the ball); none of that changes geometry.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

BALL_MM = 42.67
FPS = {"r1": 500.0, "r2": 250.0}
MAX_SHIFT_FRAC = 0.4     # the club moves at most this fraction of the frame width per frame
BAND_UP, BAND_DOWN = 2.5, 1.0   # rows searched for the club, in ball heights above / below the ball


def _box(img: np.ndarray, ky: int, kx: int) -> np.ndarray:
    """Mean filter with a ky x kx window (same size as img)."""
    p = np.pad(img, ((ky // 2 + 1, ky // 2), (kx // 2 + 1, kx // 2)), mode="edge")
    c = p.cumsum(0).cumsum(1)
    return (c[ky:, kx:] - c[:-ky, kx:] - c[ky:, :-kx] + c[:-ky, :-kx]) / (ky * kx)


def load_segment(frames: bytes, header: dict, board: str = "r1"):
    """(frames as float32 array [n, h, w], segment dict) for the launch camera.
    With both launch cameras stacked, the lower (level) one is used."""
    off = 0
    for seg in header.get("segments") or []:
        w, h, n = seg["w"], seg["h"], seg["n"]
        size = w * h * n
        if seg.get("board") == board:
            arr = np.frombuffer(frames[off:off + size], dtype=np.uint8).reshape(n, h, w).astype(np.float32)
            if h >= 2 * 192 and h % 2 == 0:   # top camera stacked over the bottom one
                arr = arr[:, h // 2:, :]
            return arr, seg
        off += size
    return None, None


def _grow(mask: np.ndarray, y: int, x: int, limit: int = 20000):
    """Pixels of mask 4-connected to (y, x)."""
    seen = np.zeros(mask.shape, bool)
    q = deque([(y, x)])
    seen[y, x] = True
    ys, xs = [], []
    h, w = mask.shape
    while q and len(ys) < limit:
        yy, xx = q.popleft()
        ys.append(yy)
        xs.append(xx)
        for ny, nx in ((yy + 1, xx), (yy - 1, xx), (yy, xx + 1), (yy, xx - 1)):
            if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                seen[ny, nx] = True
                q.append((ny, nx))
    return np.array(ys), np.array(xs)


def blobs(img: np.ndarray, level: float | None = None, count: int = 6):
    """The brightest blobs, brightest first: dicts (cx, cy, w, h, x0, x1, y0, y1, peak).
    `level`: brightness a pixel needs to belong to a blob (default: halfway
    between the scene's median and the brightest blob's peak)."""
    sm = _box(img, 3, 9)
    bg = float(np.median(img))
    work = sm.copy()
    out = []
    for _ in range(count):
        y, x = np.unravel_index(int(np.argmax(work)), work.shape)
        peak = float(work[y, x])
        if peak - bg < 40:
            break
        lvl = level if level is not None else (peak + bg) / 2
        mask = (_box(img, 3, 3) > lvl) & (work > -1)
        if not mask[y, x]:
            work[max(0, y - 1):y + 2, max(0, x - 4):x + 5] = -1
            continue
        ys, xs = _grow(mask, y, x)
        work[ys, xs] = -1
        work[max(0, ys.min() - 1):ys.max() + 2, max(0, xs.min() - 4):xs.max() + 5][
            mask[max(0, ys.min() - 1):ys.max() + 2, max(0, xs.min() - 4):xs.max() + 5]] = -1
        if len(xs) >= 6:
            out.append({"cx": float(xs.mean()), "cy": float(ys.mean()),
                        "w": int(xs.max() - xs.min() + 1), "h": int(ys.max() - ys.min() + 1),
                        "x0": int(xs.min()), "x1": int(xs.max()), "y0": int(ys.min()), "y1": int(ys.max()),
                        "peak": peak, "n": int(len(xs))})
        if level is None:
            level = lvl   # later blobs at the same level as the brightest
    return out


def find_ball(img: np.ndarray):
    """The resting ball: the largest of the bright blobs that is wider than tall
    (the frames are squashed vertically; club markers are small or thin)."""
    cands = [b for b in blobs(img) if b["w"] >= 6 and b["h"] >= 3 and b["n"] >= 20]
    if not cands:
        return None
    return max(cands, key=lambda b: b["n"])


def _shift(prev: np.ndarray, cur: np.ndarray, max_dx: int, max_dy: int, sign: int):
    """(dx, dy, score): the displacement of prev's pattern in cur, dx in the
    direction `sign`, by normalised correlation, with sub-pixel dx."""
    h, w = prev.shape
    best = (0, 0, -2.0)
    scores = {}
    for dy in range(-max_dy, max_dy + 1):
        for dx in range(2, max_dx + 1):
            sx = sign * dx
            if sx > 0:
                a, b = prev[:, :w - sx], cur[:, sx:]
            else:
                a, b = prev[:, -sx:], cur[:, :w + sx]
            if dy > 0:
                a, b = a[:h - dy], b[dy:]
            elif dy < 0:
                a, b = a[-dy:], b[:h + dy]
            am, bm = a - a.mean(), b - b.mean()
            den = math.sqrt(float((am * am).sum()) * float((bm * bm).sum()))
            s = float((am * bm).sum()) / den if den > 0 else -1.0
            scores[(dx, dy)] = s
            if s > best[2]:
                best = (dx, dy, s)
    dx, dy, s = best
    fx, fy = float(dx), float(dy)
    l, r = scores.get((dx - 1, dy)), scores.get((dx + 1, dy))
    if l is not None and r is not None and (l - 2 * s + r) < 0:
        fx = dx + 0.5 * (l - r) / (l - 2 * s + r)
    u, d = scores.get((dx, dy - 1)), scores.get((dx, dy + 1))
    if u is not None and d is not None and (u - 2 * s + d) < 0:
        fy = dy + 0.5 * (u - d) / (u - 2 * s + d)
    return fx, fy, s


def _ball_track(a, ball, impact, sign):
    """Ball centre in the frames after contact, until it leaves the view: the
    blob nearest the last position, on the target side, about the ball's size."""
    n, h, w = a.shape
    level = (ball["peak"] + float(np.median(a[0]))) / 2
    pts, last = [], (ball["cx"], ball["cy"])
    for t in range(impact + 1, min(n, impact + 12)):
        best, bd = None, None
        for b in blobs(a[t], level=level * 0.85):
            if not (0.5 * ball["w"] <= b["w"] <= 2.0 * ball["w"] and 0.5 * ball["h"] <= b["h"] <= 2.5 * ball["h"]):
                continue
            if (b["cx"] - last[0]) * sign < -2:
                continue   # behind where it was
            d = math.hypot(b["cx"] - last[0], (b["cy"] - last[1]) * 4)
            if bd is None or d < bd:
                best, bd = b, d
        if best is None or best["x0"] <= 0 or best["x1"] >= w - 1:
            break   # gone, or cut by the frame's edge
        pts.append((t, best["cx"], best["cy"]))
        last = (best["cx"], best["cy"])
    return pts


def estimate(frames: bytes, header: dict, ball_speed_ms: float | None = None,
             fallback_scale: float | None = None) -> dict:
    """Estimates for one clip. Always returns a dict; `ok` says whether there
    is anything usable, `note` says why not or how sure we are.

    ball_speed_ms: the Omni's own ball speed for this shot, to check and
    correct the scale against the ball's flight in the clip.
    fallback_scale: the correction learned from earlier shots, used when the
    ball leaves the view too fast to measure (full swings)."""
    out = {"ok": False, "club_speed": None, "attack_angle": None, "smash_factor": None,
           "video_ball_speed": None, "video_launch_angle": None, "video_smash": None,
           "scale_factor": None, "confidence": 0.0, "note": ""}
    a, seg = load_segment(frames, header)
    if a is None:
        out["note"] = "no launch-camera frames in this clip"
        return out
    n, h, w = a.shape
    impact = int(seg.get("impact") or 0)
    fps = FPS.get(seg.get("board"), 500.0)
    ball = find_ball(a[0])
    if not ball or impact < 3:
        out["note"] = "couldn't find the resting ball" if not ball else "too few frames before contact"
        return out
    mmx, mmy = BALL_MM / ball["w"], BALL_MM / ball["h"]

    # Which way is the target? The way the ball leaves.
    sign = 1
    for s in (1, -1):
        trk = _ball_track(a, ball, impact, s)
        if len(trk) >= 2 and (trk[-1][1] - ball["cx"]) * s > ball["w"] / 2:
            sign = s
            break
    track = _ball_track(a, ball, impact, sign)

    # Club: the moving pattern around the ball's height, on the side it comes from.
    bg = np.median(a, axis=0)
    y0 = max(0, int(ball["y0"] - BAND_UP * ball["h"]))
    y1 = min(h, int(ball["y1"] + BAND_DOWN * ball["h"]))
    if sign > 0:
        x0, x1 = 0, max(1, ball["x0"] - 2)
    else:
        x0, x1 = min(w - 1, ball["x1"] + 3), w
    region = [np.abs(_box(a[t] - bg, 3, 3))[y0:y1, x0:x1] for t in range(n)]
    max_dx = max(4, int(w * MAX_SHIFT_FRAC))
    steps = []
    for t in range(max(1, impact - 10), impact + 1):
        prev, cur = region[t - 1], region[t]
        if prev.max() < 15 or cur.max() < 15 or prev.shape[1] <= 8:
            continue   # nothing moving here yet
        dx, dy, sc = _shift(prev, cur, min(max_dx, prev.shape[1] - 4), 10, sign)
        if sc > 0.45:
            steps.append((t, dx, dy, sc))
    # The club swings on an arc: earlier frames include motion toward the camera
    # that a side view can't see, so only the last steps before contact count,
    # where the club moves along the target line.
    use = [st for st in steps if st[0] >= impact - 3][-3:]
    if len(use) < 2 or (use[-1][1] - use[0][1]) < -0.3 * use[-1][1]:
        out["note"] = "the club wasn't tracked cleanly through contact"
        return out
    ts = np.array([t - 0.5 for t, _, _, _ in use])              # a step spans frames t-1..t
    vxs = np.array([d * mmx * fps / 1000.0 for _, d, _, _ in use])
    vys = np.array([-d * mmy * fps / 1000.0 for _, _, d, _ in use])   # up is positive
    if len(use) >= 3:   # still speeding up and flattening out: extrapolate to contact
        vx = float(np.polyval(np.polyfit(ts, vxs, 1), impact))
        if not (0.85 * vxs[-1] <= vx <= 1.25 * vxs[-1]):   # a wild fit: trust the last step
            vx = float(vxs[-1])
    else:
        vx = float(vxs[-1])
    # Vertical motion is a pixel or two per frame: too coarse to extrapolate.
    # The last step (frames impact-1..impact) is the best we can do (+-3 degrees or so).
    vy = float(vys[-1])
    raw_club = math.hypot(vx, vy)
    out["attack_angle"] = round(math.degrees(math.atan2(vy, vx)), 1)

    # The ball after contact, measured the same way: its ratio to the Omni's
    # ball speed corrects the scale and frame rate (both shared with the club).
    conf = 0.4 + 0.1 * len(use)
    k = 1.0
    if len(track) >= 3:
        t = np.array([p[0] for p in track], float)
        xs = np.array([p[1] for p in track], float)
        ys = np.array([p[2] for p in track], float)
        bvx = abs(np.polyfit(t, xs, 1)[0]) * mmx * fps / 1000
        bvy = -np.polyfit(t, ys, 1)[0] * mmy * fps / 1000
        vb = math.hypot(bvx, bvy)
        out["video_ball_speed"] = round(vb, 2)
        out["video_launch_angle"] = round(math.degrees(math.atan2(bvy, bvx)), 1)
        out["video_smash"] = round(vb / raw_club, 2) if raw_club > 1 else None
        if ball_speed_ms and 0.6 < ball_speed_ms / vb < 1.6:
            k = ball_speed_ms / vb
            conf += 0.2
    if k == 1.0 and fallback_scale:
        k = fallback_scale   # the ball left too fast to measure: use what earlier shots showed
        out["scale_from"] = "earlier shots"
    elif k == 1.0:
        conf -= 0.1          # no scale check at all
    club = raw_club * k
    out["club_speed"] = round(club, 2)
    out["scale_factor"] = round(k, 3)
    if ball_speed_ms and club > 1:
        out["smash_factor"] = round(ball_speed_ms / club, 2)
        if not (0.95 <= out["smash_factor"] <= 1.58):
            conf -= 0.4   # physically unlikely: the club track is probably wrong
    out["confidence"] = round(max(0.0, min(1.0, conf)), 2)
    out["ok"] = club > 1 and out["confidence"] >= 0.4
    out["note"] = (f"club tracked over the last {len(use)} frames before contact; ball "
                   f"{ball['w']}x{ball['h']} px"
                   + (f"; scale x{k:.2f} learned from earlier shots" if out.get("scale_from") else
                      f"; scale corrected x{k:.2f} from this ball's flight" if k != 1.0 else
                      "; no scale check against the ball's flight"))
    return out


# ---------------------------------------------------------------- blending
#
# Checked against the Omni's own club data (face/shaft stickers) on real shots
# (Dec 2026): the video club speed alone was off by about 14% (RMS), and the
# video angle of attack read 10 to 17 degrees too steep with no fixed offset
# (the shaft's diagonal motion fools the tracker). Ball speed over the club's
# usual smash factor was within about 4% on solid strikes. So:
#   club speed   the video value and ball speed / usual smash, weighted by how
#                far each is usually off; the video one alone without ball speed
#   attack angle the usual value for that club (the player's own, once the Omni
#                has measured it a few times with stickers), not the video's
#   smash        ball speed / that club speed
# "Usual" starts from typical amateur numbers and becomes the player's own as
# shots with real club data come in (ClubMemory).

VIDEO_SPEED_ERR = 0.14     # relative error of the video club speed (RMS, measured)
PRIOR_SPEED_ERR = 0.06     # ball speed / usual smash, before the player's own spread is known

# club type -> (smash, attack angle deg): typical amateur values
_PRIOR = {"Driver": (1.45, -1.0), "Wood": (1.42, -2.0), "Hybrid": (1.38, -2.5),
          "Iron1": (1.35, -2.5), "Iron2": (1.35, -2.5), "Iron3": (1.34, -2.5), "Iron4": (1.33, -3.0),
          "Iron5": (1.32, -3.0), "Iron6": (1.31, -3.5), "Iron7": (1.30, -3.5), "Iron8": (1.27, -4.0),
          "Iron9": (1.25, -4.0), "PitchingWedge": (1.20, -4.5), "GapWedge": (1.17, -4.5),
          "SandWedge": (1.13, -5.0), "LobWedge": (1.10, -5.0)}


def club_prior(club: str | None):
    if not club:
        return None
    if club in _PRIOR:
        return _PRIOR[club]
    for k in ("Wood", "Hybrid"):
        if club.startswith(k):
            return _PRIOR[k]
    return None


def plausible_club_data(club_speed, smash) -> bool:
    """The Omni's own club numbers look like a real strike (it reports smash
    0.9 and club speed 0 on some mishits); only those teach ClubMemory."""
    return bool(club_speed and club_speed > 8 and smash and 1.0 <= smash <= 1.6)


def combine(video: dict | None, club: str | None, ball_speed: float | None,
            memory: "ClubMemory | None" = None) -> dict:
    """Final club estimates for a shot from the video estimate, the club and the
    Omni's ball speed. Returns est_* fields (empty if there is nothing to say)."""
    video = video or {}
    usual = memory.usual(club) if memory else None
    prior = club_prior(club)
    smash0, aoa0, spread, source = None, None, PRIOR_SPEED_ERR, "typical"
    if usual:
        smash0, aoa0, spread, source = usual["smash"], usual["aoa"], max(0.02, usual["spread"]), "your usual"
        if aoa0 is None and prior:
            aoa0 = prior[1]
    elif prior:
        smash0, aoa0 = prior
    vcs = video.get("club_speed") if video.get("ok") else None
    if vcs and ball_speed and not (0.85 <= ball_speed / vcs <= 1.7):
        vcs = None   # implausible against the ball's speed: the track went wrong
    parts, notes = [], []
    if vcs:
        parts.append((math.log(vcs), 1 / VIDEO_SPEED_ERR ** 2))
        notes.append(f"video {vcs:.1f} m/s")
    if ball_speed and smash0:
        parts.append((math.log(ball_speed / smash0), 1 / spread ** 2))
        notes.append(f"ball speed / {source} smash {smash0:.2f}")
    if not parts:
        return {"est_note": video.get("note") or "no video estimate and no club to go on",
                "est_confidence": video.get("confidence")}
    cs = math.exp(sum(v * w for v, w in parts) / sum(w for _, w in parts))
    err = 1 / math.sqrt(sum(w for _, w in parts))
    out = {"est_club_speed": round(cs, 2),
           "est_smash_factor": round(ball_speed / cs, 2) if ball_speed else None,
           "est_attack_angle": aoa0 if aoa0 is not None else None,
           "est_confidence": round(max(0.1, min(0.9, 1 - 4 * err)), 2),
           "est_video_ball_speed": video.get("video_ball_speed"),
           "est_scale": video.get("scale_factor"),
           "est_note": "club speed from " + " and ".join(notes)
                       + ("; angle of attack is " + ("your usual" if usual else "a typical")
                          + " value for this club, not measured" if aoa0 is not None else "")}
    return out


class ClubMemory:
    """Per club type, the Omni's own smash and angle of attack on recent shots
    that had real club data, kept across runs: the player's usual numbers."""

    def __init__(self, path: str, keep: int = 40):
        import json
        import os
        self.path, self.keep = path, keep
        self.clubs: dict[str, list] = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    self.clubs = {k: [list(map(float, x)) for x in v][-keep:]
                                  for k, v in json.load(fh).get("clubs", {}).items()}
            except (OSError, ValueError, TypeError):
                pass

    def add(self, club: str | None, smash: float, aoa: float | None):
        import json
        if not club:
            return
        rows = self.clubs.setdefault(club, [])
        rows.append([smash, aoa if aoa is not None else float("nan")])
        del rows[:-self.keep]
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump({"clubs": self.clubs}, fh)
        except OSError:
            pass

    def usual(self, club: str | None):
        rows = self.clubs.get(club or "") or []
        if len(rows) < 3:
            return None
        sm = np.array([r[0] for r in rows])
        aoa = np.array([r[1] for r in rows])
        aoa = aoa[~np.isnan(aoa)]
        med = float(np.median(sm))
        return {"smash": round(med, 3),
                "aoa": round(float(np.median(aoa)), 1) if len(aoa) else None,
                "spread": float(np.median(np.abs(sm / med - 1))) * 1.48,   # robust relative sd
                "n": len(rows)}


class ScaleMemory:
    """The scale corrections measured on shots where the ball stayed in view
    long enough, kept across runs, so full swings (ball gone in a frame or two)
    get the typical correction instead of none."""

    def __init__(self, path: str, keep: int = 30):
        import json
        import os
        self.path, self.keep = path, keep
        self.values: list[float] = []
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    self.values = [float(v) for v in json.load(fh).get("scale", [])][-keep:]
            except (OSError, ValueError):
                pass

    def typical(self):
        return float(np.median(self.values)) if len(self.values) >= 3 else None

    def add(self, k: float):
        import json
        self.values = (self.values + [k])[-self.keep:]
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump({"scale": self.values}, fh)
        except OSError:
            pass
