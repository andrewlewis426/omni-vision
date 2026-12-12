"""omni-vision: the Square Omni's impact replay next to every shot metric.

  python -m omni_vision run              follow square_impact + Pureplay (the sim PC)
  python -m omni_vision run --window     the same, in its own desktop window instead of a browser
  python -m omni_vision demo             everything with simulated hardware (no Omni, no Pureplay)
  python -m omni_vision replay FILE      play a recorded session (data/sessions/*.jsonl) back
  python -m omni_vision mock             only the simulated Pureplay + square_impact servers
  python -m omni_vision check            is Pureplay / square_impact reachable?
  python -m omni_vision export [FILE]    write the shot log as CSV
  python -m omni_vision reestimate       redo the video club estimates for every logged clip
  python -m omni_vision probe            read-only survey of a Square launch monitor on USB
                                         (Home Edition support; --watch 120 records its log during shots)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sys
from urllib.parse import urlparse

from . import config as C


def _args():
    ap = argparse.ArgumentParser(prog="omni_vision", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "demo", "replay", "mock", "check", "export", "reestimate", "probe"])
    ap.add_argument("file", nargs="?", help="replay: session .jsonl; export: output .csv")
    ap.add_argument("--config", help="settings file (default: omni_vision.local.json or omni_vision.json)")
    ap.add_argument("--data-dir", help="where the shot log and clips go")
    ap.add_argument("--port", type=int, help="port of this app's screen (default 8780)")
    ap.add_argument("--no-browser", action="store_true", help="don't open the screen in a browser")
    ap.add_argument("--window", action="store_true",
                    help="run/demo/replay: show the screen in its own desktop window (closing it quits)")
    ap.add_argument("--every", type=float, help="demo/mock: seconds between simulated shots")
    ap.add_argument("--shots", type=int, help="demo/mock: stop after this many shots")
    ap.add_argument("--drop-clips", type=float, help="demo/mock: fraction of shots with no clip")
    ap.add_argument("--no-club", type=float,
                    help="demo/mock: fraction of shots with no club data from the Omni (default 0.3)")
    ap.add_argument("--time-only", action="store_true",
                    help="demo/mock: no Pureplay shotId in square_impact's meta.json (join by time only)")
    ap.add_argument("--speed", type=float, default=1.0, help="replay: playback speed")
    ap.add_argument("--source-data", help="replay: data folder the session was recorded in")
    ap.add_argument("--watch", type=float, default=0,
                    help="probe: also record the device's log for this many seconds while you hit shots")
    ap.add_argument("--serial", help="probe: adb serial, when several devices are connected")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap.parse_args()


def _setup(a):
    cfg = C.load(a.config)
    if a.data_dir:
        cfg["data_dir"] = os.path.abspath(a.data_dir)
    if a.port:
        cfg["http_port"] = a.port
    if a.no_browser:
        cfg["open_browser"] = False
    return cfg


def _simulated(cfg, a, sub: str):
    """Point the app at local mock servers and keep their data apart."""
    if not a.data_dir:
        cfg["data_dir"] = os.path.join(cfg["data_dir"], sub)
    cfg["video_source"] = "square_impact"  # never probe USB during a simulation
    cfg["pureplay"].update(host="127.0.0.1", enabled=True)
    cfg["square_impact"].update(url=f"http://127.0.0.1:{cfg['mock']['square_impact_port']}", enabled=True,
                                launch_cmd=None,
                                shots_dir=os.path.join(cfg["data_dir"], "mock_square_impact", "shots"))
    return cfg


async def _run_sim(cfg, a, kind, stop=None):
    from . import app as A
    from . import mock as K
    pp, si = K.MockPureplay(), K.MockSquareImpact(cfg["square_impact"]["shots_dir"])
    si_port = cfg["mock"]["square_impact_port"]
    runners = await K.start_servers(pp, si, cfg["pureplay"]["port"], si_port)
    print(f"  simulated Pureplay on ws://127.0.0.1:{cfg['pureplay']['port']}/, "
          f"square_impact on http://127.0.0.1:{si_port}/", flush=True)
    stop = stop or asyncio.Event()
    if kind == "replay":
        src = a.source_data or os.path.dirname(os.path.dirname(os.path.abspath(a.file)))
        driver = K.Replayer(a.file, src, pp, si, a.speed).run()
    else:
        m = cfg["mock"]
        sim = K.Simulator(pp, si, every_s=a.every or m["shot_every_s"], clip_lag_s=m["clip_lag_s"],
                          drop_clip_rate=m["drop_clip_rate"] if a.drop_clips is None else a.drop_clips,
                          exact_ids=not a.time_only,
                          no_club_rate=m["no_club_rate"] if a.no_club is None else a.no_club)
        driver = sim.run(a.shots)
    try:
        if kind == "mock":
            await driver
            await stop.wait()
        else:
            await A.serve(cfg, record=(kind != "replay"), extra=[driver], stop=stop)
    finally:
        for r in runners:
            await r.cleanup()


def _check(cfg):
    ok = True
    pp = cfg["pureplay"]
    si = urlparse(cfg["square_impact"]["url"])
    for name, host, port, hint in (
        ("Pureplay Accessory API", pp["host"], pp["port"],
         "In Pureplay: Settings > Accessories > Allow apps from: This PC, then Apply."),
        ("square_impact overlay server", si.hostname, si.port or 80,
         "Start it with:  square_impact.exe obs --pureplay"),
    ):
        try:
            with socket.create_connection((host, port), timeout=2):
                print(f"  OK    {name} at {host}:{port}")
        except OSError as e:
            ok = False
            print(f"  FAIL  {name} at {host}:{port} ({e.__class__.__name__})\n        {hint}")
    return 0 if ok else 1


def _reestimate(cfg):
    """Recompute the video club estimates of every logged clip (after an update
    to the estimator, or for clips logged before it existed)."""
    import json

    from . import clips as CL
    from . import estimate as E
    from .app import App
    from .impact import clip_dir, sqocam_ball_speed
    app = App(cfg, record=False)
    n = 0
    for row in app.store.all_rows():
        cid = row.get("clip_id")
        if not cid:
            continue
        d = clip_dir(cfg["data_dir"], cid)
        try:
            with open(os.path.join(d, "clip.json"), encoding="utf-8") as fh:
                clip = json.load(fh)
            frames = CL.read_frames(d)
        except OSError:
            continue
        if frames is None:
            continue
        r = E.estimate(frames, clip["header"], sqocam_ball_speed(clip.get("info")) or row.get("ball_speed"),
                       app.scale_memory.typical())
        clip["estimate"] = r
        with open(os.path.join(d, "clip.json"), "w", encoding="utf-8") as fh:
            json.dump(clip, fh, indent=1)
        f = app.est_fields(r, row)
        with app.store.lock:
            app.store.db.execute(f"UPDATE shots SET {', '.join(k + ' = ?' for k in f)} WHERE id = ?",
                                 (*f.values(), row["id"]))
            app.store.db.commit()
        n += 1
        print(f"  {cid}: " + (f"club {r['club_speed']} m/s, AoA {r['attack_angle']}, smash {r['smash_factor']}"
                              if r["ok"] else r["note"]))
    app.store.write_csv()
    print(f"re-estimated {n} clips")


def _log_to_file(cfg):
    """The desktop shortcut runs without a console: keep a log next to the data."""
    os.makedirs(cfg["data_dir"], exist_ok=True)
    h = logging.FileHandler(os.path.join(cfg["data_dir"], "omni_vision.log"), encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s: %(message)s"))
    logging.getLogger().addHandler(h)


def main():
    a = _args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    cfg = _setup(a)
    try:
        if a.window and a.cmd in ("run", "demo", "replay"):
            from . import app as A
            from .desktop import run_windowed
            if a.cmd == "replay" and (not a.file or not os.path.exists(a.file)):
                sys.exit("replay needs a recorded session file, e.g. data/sessions/20261211_101500.jsonl")
            if a.cmd == "run":
                make, title = (lambda stop: A.serve(cfg, stop=stop)), "omni-vision"
            else:
                _simulated(cfg, a, a.cmd)
                make, title = (lambda stop: _run_sim(cfg, a, a.cmd, stop)), f"omni-vision ({a.cmd})"
            _log_to_file(cfg)
            run_windowed(cfg, make, title)
        elif a.cmd == "run":
            from . import app as A
            asyncio.run(A.serve(cfg))
        elif a.cmd in ("demo", "mock"):
            asyncio.run(_run_sim(_simulated(cfg, a, "demo"), a, a.cmd))
        elif a.cmd == "replay":
            if not a.file or not os.path.exists(a.file):
                sys.exit("replay needs a recorded session file, e.g. data/sessions/20261211_101500.jsonl")
            asyncio.run(_run_sim(_simulated(cfg, a, "replay"), a, "replay"))
        elif a.cmd == "check":
            sys.exit(_check(cfg))
        elif a.cmd == "probe":
            from .he.probe import probe
            asyncio.run(probe(cfg["data_dir"], cfg["home_edition"].get("adb_path"), a.serial, a.watch))
        elif a.cmd == "reestimate":
            _reestimate(cfg)
        elif a.cmd == "export":
            from .store import Store
            st = Store(cfg["data_dir"], cfg["units"])
            out = a.file or os.path.join(cfg["data_dir"], "shots.csv")
            with open(out, "w", encoding="utf-8", newline="") as fh:
                fh.write(st.csv_text())
            print(f"wrote {out}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
