"""Settings: built-in defaults, overridden by omni_vision.json (or the file
named by --config), overridden by command-line flags."""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

# Portable Windows builds keep user files beside the executable, outside _internal.
ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent.parent)

DEFAULTS: dict = {
    # Where the shot log, clips, pairing token and session recordings live.
    "data_dir": str(ROOT / "data"),
    # This app's own screen.
    "http_host": "127.0.0.1",
    "http_port": 8780,
    "open_browser": True,
    "units": "imperial",            # imperial (mph, yd, ft) or metric (m/s, m)
    # Estimate club speed, attack angle and smash from the impact clip, shown
    # only for shots where the Omni sends no club data (no club stickers).
    "estimate_club": True,
    "max_clip_storage_gb": 20,     # oldest replays are removed past this (0: keep all); shot data stays
    "pureplay": {
        "enabled": True,
        "host": "127.0.0.1",        # IPv4: Pureplay does not listen on ::1
        "port": 9770,
        "client_name": "omni-vision shot log",
    },
    # Where impact clips come from: "square_impact" (Square Omni), "home_edition"
    # (Square Golf Home Edition over USB; experimental, see README.md#home-edition)
    # or "none" (shot log only).
    "video_source": "square_impact",
    "home_edition": {
        "adb_path": None,           # null: find adb on PATH or square_impact's copy
        "profile": {},              # how to read the frames; see omni_vision/he/capture.py
    },
    "square_impact": {
        "enabled": True,
        "url": "http://127.0.0.1:8765",   # square_impact's `obs` server
        # square_impact's shots/ folder, to copy impact.png and meta.json from.
        # Optional; null = only the clip from the overlay server is kept.
        "shots_dir": None,
        # Optional command to start square_impact with this app, e.g.
        # ["C:/tools/square_impact/square_impact.exe", "obs", "--pureplay"]
        "launch_cmd": None,
    },
    "join": {
        # A clip shows up a few seconds after Pureplay's shot.launched: the Omni
        # logs the shot, then square_impact reads ~19 MB over USB.
        "expected_lag_s": 3.5,
        "max_lag_s": 15.0,          # clip may be at most this late after the launch
        "max_early_s": 2.0,         # ...or this early (clocks, event ordering)
        "wait_s": 6.0,              # how long a clip waits for its shot (and vice versa)
    },
    "mock": {
        "shot_every_s": 12.0,
        "clip_lag_s": 3.5,
        "drop_clip_rate": 0.0,      # fraction of shots with no clip (cable out, missed capture)
        "square_impact_port": 8765,  # where demo/replay serve the simulated square_impact
        "no_club_rate": 0.3,        # fraction of shots with no club data (club without stickers)
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: str | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    candidates = [path] if path else [str(ROOT / "omni_vision.local.json"), str(ROOT / "omni_vision.json")]
    for p in candidates:
        if p and os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                cfg = _merge(cfg, json.load(fh))
            cfg["_config_path"] = p
            break
    cfg["data_dir"] = str(Path(os.path.expanduser(cfg["data_dir"])).resolve())
    return cfg
