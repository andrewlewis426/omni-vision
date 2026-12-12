"""Pairs square_impact clips with Pureplay shots.

Both streams are stamped with this PC's clock when they arrive, so the two
programs never need synchronised clocks. A clip normally arrives 3 to 4 s
after Pureplay's shot.launched (the Omni logs the shot, square_impact then
reads the frames over USB).

1. Exact: square_impact ran with --pureplay and wrote Pureplay's shotId into
   the shot's meta.json. Use it.
2. By time: the unmatched shot whose (clip arrival - launch) is closest to the
   expected lag, within [-max_early_s, max_lag_s]. The Omni's own ball speed
   (from square_impact's log line) breaks near-ties.

Pure logic with an injectable clock, so it is easy to test.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Match:
    shot_id: str
    clip_id: str
    method: str          # "shot_id" or "time"
    lag_s: float


@dataclass
class _Shot:
    shot_id: str
    launched_at: float
    speed: float | None
    clip_id: str | None = None


@dataclass
class _Clip:
    clip_id: str
    received_at: float
    speed: float | None
    pp_shot_id: str | None
    shot_id: str | None = None
    reported: bool = False   # already logged as clip-only


@dataclass
class Joiner:
    expected_lag_s: float = 3.5
    max_lag_s: float = 15.0
    max_early_s: float = 2.0
    wait_s: float = 6.0
    shots: dict = field(default_factory=dict)
    clips: dict = field(default_factory=dict)

    @classmethod
    def from_config(cls, j: dict) -> "Joiner":
        return cls(expected_lag_s=j["expected_lag_s"], max_lag_s=j["max_lag_s"],
                   max_early_s=j["max_early_s"], wait_s=j["wait_s"])

    def _score(self, shot: _Shot, clip: _Clip):
        lag = clip.received_at - shot.launched_at
        if lag < -self.max_early_s or lag > self.max_lag_s:
            return None
        s = abs(lag - self.expected_lag_s)
        if shot.speed is not None and clip.speed is not None:
            s += abs(shot.speed - clip.speed) / 5   # tie-breaker only
        return s

    def _link(self, shot: _Shot, clip: _Clip, method: str) -> Match:
        shot.clip_id, clip.shot_id = clip.clip_id, shot.shot_id
        return Match(shot.shot_id, clip.clip_id, method, round(clip.received_at - shot.launched_at, 3))

    def add_shot(self, shot_id: str, launched_at: float, speed: float | None = None) -> list[Match]:
        if shot_id in self.shots:
            return []
        shot = self.shots[shot_id] = _Shot(shot_id, launched_at, speed)
        # A clip that already named this shot (square_impact matched it itself).
        for c in self.clips.values():
            if c.shot_id is None and c.pp_shot_id == shot_id:
                return [self._link(shot, c, "shot_id")]
        best, score = None, None
        for c in self.clips.values():
            if c.shot_id is not None or (c.pp_shot_id and c.pp_shot_id != shot_id):
                continue
            s = self._score(shot, c)
            if s is not None and (score is None or s < score):
                best, score = c, s
        return [self._link(shot, best, "time")] if best else []

    def add_clip(self, clip_id: str, received_at: float, speed: float | None = None,
                 pp_shot_id: str | None = None) -> list[Match]:
        if clip_id in self.clips:
            return []
        clip = self.clips[clip_id] = _Clip(clip_id, received_at, speed, pp_shot_id)
        if pp_shot_id:
            shot = self.shots.get(pp_shot_id)
            if shot and shot.clip_id is None:
                return [self._link(shot, clip, "shot_id")]
            if shot is None:
                return []   # its shot will turn up (we may have connected late); wait for it
        best, score = None, None
        for s in self.shots.values():
            if s.clip_id is not None:
                continue
            sc = self._score(s, clip)
            if sc is not None and (score is None or sc < score):
                best, score = s, sc
        return [self._link(best, clip, "time")] if best else []

    def overdue_clips(self, now: float) -> list[str]:
        """Clips that have waited wait_s with no shot: log them as clip-only.
        They stay matchable until max_lag_s has passed, in case the shot is late."""
        out = []
        for c in self.clips.values():
            if c.shot_id is None and not c.reported and now - c.received_at >= self.wait_s:
                c.reported = True
                out.append(c.clip_id)
        return out

    def prune(self, now: float, keep_s: float = 120.0):
        for d, t in ((self.shots, "launched_at"), (self.clips, "received_at")):
            for k in [k for k, v in d.items() if now - getattr(v, t) > keep_s]:
                del d[k]
