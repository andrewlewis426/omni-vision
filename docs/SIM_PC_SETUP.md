# Setting up the Windows sim PC

Start with the [hardware-free demo](../README.md#quick-start-without-hardware).
Close the demo before starting Pureplay. Review the [privacy policy](../README.md#privacy-policy)
with each player before pairing.

## Windows ZIP users

Extract the entire release to a writable folder. Copy `omni_vision.example.json`
to `omni_vision.local.json` there. Skip steps 1 and 2. Complete steps 3–5, then
run `Start Live.bat` for step 6. Use `.\OmniVision.exe check` in PowerShell
for connectivity checks. For a desktop window, use `.\OmniVision.exe run --window`.
The shortcut, setup script and Git update instructions apply to source users.

## What you need

- The PC that runs Pureplay and **hosts** the round (shot events aren't sent on a PC
  that joined someone else's round).
- A **data-capable** USB-C cable from the Omni's **Launch** port to the PC. The
  **Spin** port is optional (it adds a strobe-lit close-up of the ball leaving the face).
- Windows 10 or 11. Source installs also need Git and Python 3.10 or newer.

## 1. Install the tools

Open PowerShell:

```powershell
winget install Git.Git
winget install Python.Python.3.12
```

Close and reopen PowerShell so both are on the PATH.

## 2. Set up Omni Vision

If you already have the source, open PowerShell in that folder and run just the last command.

```powershell
cd $HOME
git clone https://github.com/andrewlewis426/omni-vision.git
cd omni-vision
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

`setup.ps1` makes `.venv`, installs the dependencies (aiohttp, numpy, pywebview),
copies `omni_vision.example.json` to `omni_vision.local.json`, puts **Omni Vision**
and **Omni Vision (demo)** shortcuts on the desktop and in the Start menu, and runs
the offline tests.

Try it before touching the hardware: open **Omni Vision (demo)**. Its window shows a
simulated shot every 12 s. Close the window when you've seen it; that stops it.

If the window comes up blank, check for the Edge WebView2 runtime (rare on
Windows 10/11): `winget install Microsoft.EdgeWebView2Runtime`. Or use
`scripts\demo.bat`, which opens the same screen in the browser.

## 3. Install square_impact

1. Download `square_impact-windows.zip` from
   [square_impact releases](https://github.com/moexx399/square_impact/releases) and unzip it to
   `C:\tools\square_impact\` (any folder works; adb is built in).
2. Plug the Omni's **Launch** port into the PC. Device Manager shows **Tina ADB**.
3. Check it sees the camera board:
   ```powershell
   C:\tools\square_impact\square_impact.exe status
   ```
4. In square_impact's settings (http://localhost:8765/settings while it runs, or
   `square_impact.json` next to the exe), raise **keep_captures** if you also want
   its own copies kept. omni-vision keeps its own copy of every clip either way.

## 4. Turn on Pureplay's Accessory API

In Pureplay: **Settings > Accessories**

- **Allow apps from:** This PC
- **Ask about new apps:** on
- **Let Apps Change Aim and Club:** can stay off. Neither app sends commands.

Press **Apply**.

## 5. Point omni-vision at square_impact

In `omni_vision.local.json`, replace the value of `square_impact` with the object below.
Adjust the executable path to match your installation.

```json
{
  "url": "http://127.0.0.1:8765",
  "launch_cmd": ["C:/tools/square_impact/square_impact.exe", "obs", "--pureplay"],
  "shots_dir": null
}
```

With `launch_cmd` set, omni-vision starts square_impact for you and reads its
`shots\` folder next to the exe (for `impact.png` and the exact shot id). If you'd
rather start square_impact yourself, set `launch_cmd` to `null` and `shots_dir`
to `"C:/tools/square_impact/shots"`.

`--pureplay` is recommended: square_impact then tags each clip with Pureplay's
shot id, which makes the join exact instead of by time.

## 6. First run

1. Start Pureplay and load the driving range or a round.
2. Open **Omni Vision** from the desktop shortcut (or `scripts\start.bat` for the
   browser version with a console that shows the log).
3. Pureplay shows **two approval prompts**: one for **omni-vision shot log** and one
   for **square_impact**. Approve both. They're remembered, so this happens once.
4. Check the three dots at the top of the screen are green: **Pureplay**,
   **Impact camera**, **Omni armed**. Or run `scripts\check.bat`.
5. Hit a ball. The numbers fill in at once, the replay appears 3 to 4 s after
   impact, and club data and the result follow a few seconds later.

## Every session after that

Start Pureplay, then the **Omni Vision** shortcut. The shot log is in `data\shots.csv`
(also the **Export CSV** button) and `data\omni_vision.db`.

## Updating

Close Omni Vision and back up your local settings and data privately. For a Git checkout, run the following from the project folder.

```powershell
git pull --ff-only
.\.venv\Scripts\pip install -r requirements.txt
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| Pureplay dot red, "not reachable" | Settings > Accessories > Allow apps from: This PC, Apply. Use `127.0.0.1`, not `localhost` (Pureplay is IPv4 only). |
| Pureplay dot amber, "approve this app" | Approve the prompt in Pureplay. If you denied it, Pureplay won't ask again for 2 minutes; restart omni-vision after that. |
| "refused" | You pressed deny or turned off "Ask about new apps". Turn it back on, then restart. |
| Impact camera dot red | square_impact isn't running or is on another port. Run it with `obs`, or fix `square_impact.url`. Only one capture can run at a time: close any other `square_impact live/obs`. |
| Numbers but no replay | `square_impact.exe status` should list board r1. Try another cable (charge-only cables don't carry data) or another USB port. |
| Replays show up on the wrong shot | Run square_impact with `--pureplay` and make sure omni-vision knows its `shots` folder, so the join uses shot ids. Otherwise tune `join.expected_lag_s` to the lag the screen shows under "Joined by". |
| Club numbers missing | The Omni needs the face and shaft stickers on each club for club data. Without them you get estimates (≈, amber) for club speed, smash and angle of attack only. |
| Shortcut opens nothing | Read `data\omni_vision.log`, or run `scripts\start.bat` to see the error in a console. |
| Disk filling up / "Replay removed to save space" | Clips are capped at `max_clip_storage_gb` (20 GB) in `omni_vision.local.json`. Raise it to keep more replays, or set `0` to keep all. Shot numbers are never removed. |
| `shots.csv` not updating | Excel locks an open CSV on Windows. Close it, or use Export CSV for a copy. |

## Replay a session locally

Close Pureplay, square_impact and Omni Vision to free the local ports.
From the project folder, replay the newest live recording at double speed.

```powershell
$session = Get-ChildItem .\data\sessions\*.jsonl | Sort-Object LastWriteTime -Descending | Select-Object -First 1
.\.venv\Scripts\python.exe -m omni_vision replay $session.FullName --source-data data --speed 2
```

Keep the original `data\clips` folder in place. Removed frames cannot be recovered
from the event log. Replay output goes to `data\replay` by default. Keep recordings
private, especially older files that may contain pairing tokens.
