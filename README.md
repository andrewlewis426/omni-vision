# Omni Vision

Review a golf shot with the impact replay and up to 21 metrics side by side.
Step through contact frame by frame, compare earlier shots and export the log to CSV.

Omni Vision is an independent community project for the **Square Omni**.
It pairs clips from [square_impact](https://github.com/moexx399/square_impact)
with shot events from the [Pureplay Accessory API](https://github.com/PureplayGolf/Pureplay-Accessory).
The demo simulates both sources. Live use targets the Windows PC hosting the round.

![Omni Vision demo paused at impact with ball, club and flight metrics and a four-shot log](docs/media/demo.png)

## Download the Windows beta

1. Download the Windows x64 ZIP from [GitHub Releases](https://github.com/andrewlewis426/omni-vision/releases).
   Choose the named Windows asset. The source archives require Python.
2. Extract the entire folder somewhere writable, such as Documents. Keep
   `_internal` beside `OmniVision.exe`. The beta is unsigned.
3. Close Pureplay and square_impact, then double-click `OmniVision.exe` to
   try the browser demo. Press **Ctrl+C** in its console to stop.
4. For a live session, follow the [simulator guide](docs/SIM_PC_SETUP.md).
   Use `Start Live.bat` in the extracted folder. No Python installation is needed.

For CLI commands, replace `python -m omni_vision` with `.\OmniVision.exe` in
PowerShell. Before upgrading, close the app and privately back up `data` and
`omni_vision.local.json`. Extract the new release separately and copy those
items into it to retain history and settings.

## Quick start without hardware

You need **Python 3.10 or newer**, Git and a browser. Use Python 3.12 if you're
starting from scratch. Close Pureplay, square_impact and any running copy of
Omni Vision first. The simulated services use the same local ports as the live ones.

### 1. Get the source

```sh
git clone https://github.com/andrewlewis426/omni-vision.git
cd omni-vision
```

Alternatively, download the source ZIP from GitHub, extract it and open a terminal
in the folder containing `requirements.txt`. You can skip Git with this option.

### 2. Install and start the demo

**Windows PowerShell**

```powershell
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m omni_vision demo
```

**macOS or Linux**

```sh
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m omni_vision demo
```

These commands work without activating the virtual environment. For the remaining
examples, use the same virtual environment executable in place of `python`.

### 3. Check the first shot

This simulated 3-wood shot plays at 1/50× speed and pauses at impact.
The replay shows 36 milliseconds on either side of contact.

![Slow-motion demo replay of a 3-wood striking the ball, with the impact frame highlighted](docs/media/impact.gif)

Open [127.0.0.1:8780](http://127.0.0.1:8780/) if the browser doesn't open.
Within about 15 seconds you should see ball metrics, a slow-motion clip and the
flight result. Another shot arrives roughly every 12 seconds.

- Press **Space** to pause, **←** or **→** to step and **I** to jump to impact.
- Use **↑** or **↓** to change shots. Select **Newest shot** to follow incoming shots.
- Try **Export CSV** or open `data/demo/shots.csv` to check the saved numbers.
- Stop the server with **Ctrl+C** in the terminal before switching modes.
  Closing the browser tab leaves the server running.

For a desktop window, repeat the launch command with `demo --window`. Closing
that window stops the server it started. Browser mode works without a desktop webview.

| Problem | What to try |
|---|---|
| Python or pip can't find a module | Run the install and launch commands from the same folder with the same virtual environment executable. |
| Address already in use | Free ports 9770 and 8765 for the mock services. If only the web page port is busy, run `demo --port 8781` and open `http://127.0.0.1:8781/`. |
| Browser fails to open | Add `--no-browser` and open the URL printed in the terminal. |
| Need a fresh demo log | Run `demo --data-dir data/demo-fresh`. An explicit directory is used directly, so keep it separate from live data. |

### 4. Connect a real Omni

Follow the [Windows simulator setup](docs/SIM_PC_SETUP.md) for USB, pairing,
desktop shortcuts and troubleshooting. Review the [privacy policy](#privacy-policy)
before connecting. For metrics alone, set `"video_source": "none"` in
`omni_vision.local.json`. [Home Edition](#home-edition) is experimental
and has no verified capture profile.

## Commands

Run `python -m omni_vision --help` for all options. Each example below follows
`python -m omni_vision`.

| Example | Purpose |
|---|---|
| `run` | Connect to live services and record a session. |
| `check` | Test TCP connectivity to both services. Run this while they're running. |
| `demo --every 10 --no-club 0.6` | Simulate a shot every ten seconds with missing club readings on roughly 60% of shots. |
| `demo --time-only --drop-clips 0.2` | Exercise time matching with occasional missing clips. |
| `mock` | Start only the simulated services for development. |
| `replay data/sessions/SESSION.jsonl --speed 2` | Replace `SESSION.jsonl` with a recorded filename. Keep its sibling `clips/` directory under the same data root. |
| `export my-shots.csv` | Export live data. Add `--data-dir data/demo` to export demo shots. |
| `reestimate` | Recalculate and overwrite estimates for saved clips. Back up the data first. |

Use `--window` with `run`, `demo` or `replay`. Add `-v` for verbose logs.
Copy [the example settings](omni_vision.example.json) to `omni_vision.local.json`
for live use, or supply `--config FILE`. Only use trusted configuration files
because `square_impact.launch_cmd` can start a program. See the
[defaults](omni_vision/config.py) for all options.

## Privacy policy

Omni Vision stores data on the computer running it. It uses player names, shot
and round identifiers, club selections, measurements, flight results and camera
clips to display shots, match video and replay sessions. It saves a pairing
token to reconnect. It has no built-in telemetry or cloud upload. Keep the web
interface on `127.0.0.1` because anyone who can reach it can access the log.

Only record players who agree. Keep configuration, exports, recordings and
device reports private. Older session files can contain pairing tokens. If
you shared one, revoke the pairing in Pureplay and pair again.

To erase local history, stop the app and remove the relevant data directory
after saving any records you want to keep. Deleting a row leaves clips and
session files on disk. Remove separate exports, backups and square_impact
captures independently. Revoke the pairing in Pureplay to withdraw access.

### Storage

Live data defaults to `data/`, demo to `data/demo/` and replay to `data/replay/`.
An explicit `--data-dir` overrides those paths.

| Path | What |
|---|---|
| `omni_vision.db` | SQLite, table `shots`: SI units, raw Pureplay JSON included |
| `shots.csv` | the same, rewritten after every change, in your units (`ball_speed_mph`, `carry_yd`, ...) |
| `clips/<name>/` | `clip.bin.gz` (frames as square_impact shows them, gzip-compressed), `clip.json`, and `impact.png` + `meta.json` when the shots folder is known |
| `sessions/<start>.jsonl` | Pureplay events and clip references, for `replay` |
| `pureplay_token.json` | the pairing token, so Pureplay asks only once |
| `video_scale.json` | recent scale corrections for the video estimates |

### Clip storage

A clip is about 4.5 MB of frames, stored losslessly compressed at about 2 MB (a
round of ~80 shots is ~170 MB). The clips folder is kept under
`max_clip_storage_gb` (default **20 GB**, about 9,000 shots; `0` keeps
everything): past it, the oldest clips lose their replay frames. Their shot
numbers, `clip.json`, video estimates and `impact.png` stay, and the screen shows
the impact frame with "Replay removed to save space". The newest 20 replays are
never removed. Clips saved before compression are compressed when the app starts.
square_impact manages its own captures separately.

## Shot metrics

A reported impact of `0, 0` can indicate a centered strike or a missing measurement.

| Group | Metrics | From |
|---|---|---|
| Ball (7) | ball speed, launch angle, launch direction, total spin, spin axis, back spin, side spin | `measured` (the Omni's reading, before any lie penalty) |
| Club (7) | club speed, smash factor, angle of attack, club path, face angle, face to path, dynamic loft | `club` (face to path = face − path) |
| Impact (2) | horizontal (toe +), vertical (high +), mm from the sweet spot | `club.impactPoint*Mm` |
| Flight (5) | carry, total, apex, offline, descent angle | `shot.completed` (projected values until the ball lands) |

The log also keeps the as-flown ball numbers (after the lie penalty), the
projected flat/no-wind flight, power/spin %, spin loft, the player, club, hole,
outcome and lie, and the raw Pureplay payloads (in the DB).

## Club estimates

When club measurements are missing, amber **≈** values are estimates.
Club speed combines video motion with measured ball speed divided by a
typical smash factor. Smash factor is then ball speed divided by the estimated
club speed. **Attack angle is a historical or typical value for that club.**
It does not measure this swing. Path, face, loft and impact location stay blank
when missing. The estimates are experimental, especially for mishits.

After three qualifying measured shots for a club, the estimator uses recent
medians from up to 40 readings in `club_usual.json`. Players sharing a data
folder share the same club history. Use separate directories for different
players. Scale corrections from the video are stored in `video_scale.json`.
Set `"estimate_club": false` to disable automatic estimates for new shots.

## How the join works

Both streams are stamped with this PC's clock on arrival, so nothing depends on
clock sync between programs.

1. **Exact.** If square_impact runs with `--pureplay`, it matches the shot itself
   and writes Pureplay's `shotId` into the shot's `meta.json`. When omni-vision
   knows where square_impact's `shots/` folder is, it reads that and joins on the id.
2. **By time.** Otherwise a clip joins the unmatched shot whose launch was
   `expected_lag_s` (3.5 s) before it, within −2 s … +15 s; the Omni's own ball
   speed from square_impact's log line breaks near-ties.

A clip with no shot after `wait_s` is logged as "clip only" (and still joins if
its shot turns up late). A shot with no clip is logged without one (Launch cable
out, or square_impact missed it).

## Home Edition

Home Edition capture has only been tested with simulated hardware. The
[experimental capture source](omni_vision/he/capture.py) needs a verified
device profile before it can produce clips. Use `"video_source": "none"`
for shot logging while this is under development.

The optional developer command `python -m omni_vision probe` uses Android
platform-tools (adb) to read device settings, process details and logs.
Only connect a monitor you have permission to inspect. If several devices are
connected, select the monitor with `--serial SERIAL`. Add `--watch 120` to
record two minutes of device logs. Keep `data/he_probe/` private because
reports can contain serial numbers, configuration values and other sensitive data.

## Contributing

Run the offline suite from the project root with the virtual environment Python.
The tests start temporary localhost servers and use synthetic clips.

```sh
python -m unittest discover -s tests -v
```

Include the operating system, Python version, reproduction steps and expected
result in bug reports. Use synthetic data to reproduce issues. Include a test
for behavior changes. See [CONTRIBUTORS](CONTRIBUTORS) for credits.

## Integration limits

- square_impact is an unofficial integration. Firmware changes may affect capture.
- Pureplay provides shot events on the PC hosting the round. Review the
  [Accessory API terms](https://github.com/PureplayGolf/Pureplay-Accessory/blob/main/TERMS.md)
  before use or distribution. They separately restrict commercial use, data
  sharing and model development. This project has no affiliation with either vendor.


## License

Omni Vision is available under the [MIT License](LICENSE). Third-party
software and the Pureplay API retain their own terms.
