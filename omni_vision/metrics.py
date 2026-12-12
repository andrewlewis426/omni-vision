"""The shot metrics we show and log, and how each one is read from Pureplay's
Accessory API (protocol 1.1, docs/protocol.md in PureplayGolf/Pureplay-Accessory).

Every value is kept in SI units, as the API sends them (m/s, metres, degrees,
rpm, mm). Display units are converted in the browser.

Sources, per shot (all keyed by shotId):
  shot.launched   top level = the ball as it flew (after the lie penalty)
                  measured  = the Omni's own reading, before any penalty
                  club      = club data (often null here; it arrives later)
                  projected = flat, no-wind carry/apex/offline/curve/descent
  shot.completed  carry/total/apex/offline/descent in the game, outcome, lie,
                  and club/measured again (club data is usually filled by now)
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    key: str          # column name in the DB and CSV
    label: str        # shown on screen
    group: str        # Ball / Club / Impact / Flight
    kind: str         # unit family: speed, angle, rpm, dist, height, mm, ratio
    decimals: int = 1


# The 21 Square Omni metrics, in the order the screen shows them.
METRICS: list[Metric] = [
    # Ball (7)
    Metric("ball_speed", "Ball speed", "Ball", "speed"),
    Metric("launch_angle", "Launch angle", "Ball", "angle"),
    Metric("launch_direction", "Launch direction", "Ball", "angle"),
    Metric("total_spin", "Total spin", "Ball", "rpm", 0),
    Metric("spin_axis", "Spin axis", "Ball", "angle"),
    Metric("back_spin", "Back spin", "Ball", "rpm", 0),
    Metric("side_spin", "Side spin", "Ball", "rpm", 0),
    # Club (7)
    Metric("club_speed", "Club speed", "Club", "speed"),
    Metric("smash_factor", "Smash factor", "Club", "ratio", 2),
    Metric("attack_angle", "Angle of attack", "Club", "angle"),
    Metric("club_path", "Club path", "Club", "angle"),
    Metric("face_angle", "Face angle", "Club", "angle"),
    Metric("face_to_path", "Face to path", "Club", "angle"),
    Metric("dynamic_loft", "Dynamic loft", "Club", "angle"),
    # Impact location (2)
    Metric("impact_x", "Impact horizontal", "Impact", "mm"),
    Metric("impact_y", "Impact vertical", "Impact", "mm"),
    # Flight / result (5)
    Metric("carry", "Carry", "Flight", "dist"),
    Metric("total", "Total", "Flight", "dist"),
    Metric("apex", "Apex", "Flight", "height"),
    Metric("offline", "Offline", "Flight", "dist"),
    Metric("descent_angle", "Descent angle", "Flight", "angle"),
]
METRIC_KEYS = [m.key for m in METRICS]

# Extra numbers kept in the log (not on the main grid).
EXTRA_KEYS = [
    "flown_ball_speed", "flown_launch_angle", "flown_direction", "flown_back_spin", "flown_side_spin",
    "power_pct", "spin_pct",
    "proj_carry", "proj_apex", "proj_offline", "proj_curve", "proj_descent",
    "spin_loft",
]

# Club metrics estimated from the impact clip (see estimate.py). Kept apart from
# the Omni's own values; the screen shows an estimate only where the Omni sent none.
EST_KEYS = ["est_club_speed", "est_attack_angle", "est_smash_factor", "est_confidence",
            "est_video_ball_speed", "est_scale"]
ESTIMATED = {"club_speed": "est_club_speed", "attack_angle": "est_attack_angle",
             "smash_factor": "est_smash_factor"}

# Context about the shot (who, where, with what, and what happened).
CONTEXT_KEYS = [
    "player", "hole", "stroke", "club", "club_name", "mode", "outcome", "lie", "is_putt",
    "penalty_strokes", "start_dist_to_hole", "end_dist_to_hole", "replaces_shot_id", "cancelled",
]


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _first(*vals):
    for v in vals:
        n = _num(v)
        if n is not None:
            return n
    return None


def extract(launched: dict | None, completed: dict | None) -> dict:
    """Metric values from a shot's shot.launched and shot.completed payloads
    (either may be None). Missing values are None, never 0-filled."""
    la = launched or {}
    co = completed or {}
    meas = co.get("measured") or la.get("measured") or {}
    # Club data often arrives only with shot.completed: take the later one first.
    club = co.get("club") or la.get("club") or {}
    proj = la.get("projected") or co.get("projected") or {}

    out = {
        "ball_speed": _first(meas.get("ballSpeedMs"), la.get("ballSpeedMs")),
        "launch_angle": _first(meas.get("launchAngleDeg"), la.get("launchAngleDeg")),
        "launch_direction": _first(meas.get("directionDeg"), la.get("directionDeg")),
        "total_spin": _num(meas.get("totalSpinRpm")),
        "spin_axis": _num(meas.get("spinAxisDeg")),
        "back_spin": _first(meas.get("backSpinRpm"), la.get("backSpinRpm")),
        "side_spin": _first(meas.get("sideSpinRpm"), la.get("sideSpinRpm")),
        "club_speed": _num(club.get("headSpeedMs")),
        "smash_factor": _num(club.get("smashFactor")),
        "attack_angle": _num(club.get("attackAngleDeg")),
        "club_path": _num(club.get("pathDeg")),
        "face_angle": _num(club.get("faceAngleDeg")),
        "dynamic_loft": _num(club.get("dynamicLoftDeg")),
        "impact_x": _num(club.get("impactPointXMm")),
        "impact_y": _num(club.get("impactPointYMm")),
        "carry": _first(co.get("carryM"), proj.get("carryM")),
        "total": _num(co.get("totalM")),
        "apex": _first(co.get("apexM"), proj.get("apexM")),
        "offline": _first(co.get("offlineM"), proj.get("offlineM")),
        "descent_angle": _first(co.get("descentAngleDeg"), proj.get("descentAngleDeg")),
    }
    # Derived: total spin from its parts when the monitor sent only those.
    if out["total_spin"] is None and out["back_spin"] is not None and out["side_spin"] is not None:
        out["total_spin"] = round((out["back_spin"] ** 2 + out["side_spin"] ** 2) ** 0.5)
    fp = None
    if out["face_angle"] is not None and out["club_path"] is not None:
        fp = round(out["face_angle"] - out["club_path"], 2)
    out["face_to_path"] = fp
    if out["smash_factor"] is None and out["ball_speed"] and out["club_speed"]:
        out["smash_factor"] = round(out["ball_speed"] / out["club_speed"], 2)

    extra = {
        "flown_ball_speed": _num(la.get("ballSpeedMs")),
        "flown_launch_angle": _num(la.get("launchAngleDeg")),
        "flown_direction": _num(la.get("directionDeg")),
        "flown_back_spin": _num(la.get("backSpinRpm")),
        "flown_side_spin": _num(la.get("sideSpinRpm")),
        "power_pct": _num(la.get("powerPct")),
        "spin_pct": _num(la.get("spinPct")),
        "proj_carry": _num(proj.get("carryM")),
        "proj_apex": _num(proj.get("apexM")),
        "proj_offline": _num(proj.get("offlineM")),
        "proj_curve": _num(proj.get("curveM")),
        "proj_descent": _num(proj.get("descentAngleDeg")),
        "spin_loft": (round(out["dynamic_loft"] - out["attack_angle"], 2)
                      if out["dynamic_loft"] is not None and out["attack_angle"] is not None else None),
    }
    out.update(extra)
    return out


# Unit family of every numeric column, for the CSV's unit conversion.
KIND = {m.key: m.kind for m in METRICS}
KIND.update({
    "flown_ball_speed": "speed", "flown_launch_angle": "angle", "flown_direction": "angle",
    "flown_back_spin": "rpm", "flown_side_spin": "rpm", "power_pct": "pct", "spin_pct": "pct",
    "proj_carry": "dist", "proj_apex": "height", "proj_offline": "dist", "proj_curve": "dist",
    "proj_descent": "angle", "spin_loft": "angle",
    "start_dist_to_hole": "dist", "end_dist_to_hole": "dist",
    "est_club_speed": "speed", "est_attack_angle": "angle", "est_video_ball_speed": "speed",
})
UNITS = {
    "imperial": {"speed": (2.236936, "mph"), "dist": (1.093613, "yd"), "height": (3.28084, "ft")},
    "metric": {"speed": (1.0, "mps"), "dist": (1.0, "m"), "height": (1.0, "m")},
}
SUFFIX = {"angle": "deg", "rpm": "rpm", "mm": "mm", "pct": "pct"}


def column_unit(key: str, units: str):
    """(factor, suffix) to turn the SI value of `key` into `units`; suffix '' for unitless."""
    kind = KIND.get(key)
    if kind in UNITS[units]:
        return UNITS[units][kind]
    return 1.0, SUFFIX.get(kind, "")


def metrics_for_ui() -> list[dict]:
    return [{"key": m.key, "label": m.label, "group": m.group, "kind": m.kind, "decimals": m.decimals}
            for m in METRICS]
