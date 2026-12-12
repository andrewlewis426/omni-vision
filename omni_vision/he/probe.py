"""Read-only survey of a Square Golf launch monitor over USB (adb), to learn how
to get its camera frames out. Run it once on the Home Edition with:

    python -m omni_vision probe            (add --watch 120 and hit a few shots)

It only runs commands that read: system info, process list, config and log
files, the memory map. Nothing is written, pushed, started or stopped on the
device. The report goes to data/he_probe/<time>/; keep the raw report private.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

from .adb import Adb, find_adb

# (file name, command). Every command only reads.
SURVEY = [
    ("identity", "id; hostname; uname -a; cat /proc/version"),
    ("os_release", "cat /etc/os-release /etc/openwrt_release /etc/issue 2>/dev/null"),
    ("getprop", "getprop 2>/dev/null"),
    ("cpuinfo", "cat /proc/cpuinfo"),
    ("meminfo", "cat /proc/meminfo"),
    ("cmdline", "cat /proc/cmdline"),
    ("iomem", "cat /proc/iomem"),
    ("interrupts", "cat /proc/interrupts"),
    ("mounts", "mount; df -h 2>/dev/null || df"),
    ("processes", "ps w 2>/dev/null || ps -ef 2>/dev/null || ps"),
    ("process_cmdlines",
     "for d in /proc/[0-9]*; do printf '%s ' \"${d#/proc/}\"; tr '\\0' ' ' < $d/cmdline 2>/dev/null; echo; done"),
    ("listing_root", "ls -la / /tmp /mnt /data /usr/bin /etc/init.d /var/log 2>/dev/null"),
    ("devices", "ls -la /dev 2>/dev/null; ls -la /dev/v4l /dev/media* 2>/dev/null"),
    ("video4linux", "for d in /sys/class/video4linux/*; do echo \"$d: $(cat $d/name 2>/dev/null)\"; done"),
    ("ion_cma", "ls -la /sys/kernel/debug/ion /sys/kernel/debug/cma 2>/dev/null; "
                "cat /proc/ion/* 2>/dev/null | head -200"),
    ("config_files",
     "for f in /tmp/*.cfg /tmp/*.ini /tmp/*.json /etc/*.cfg /data/*.cfg /data/*.json; do "
     "[ -f \"$f\" ] && { echo \"===== $f\"; head -c 20000 \"$f\"; echo; }; done 2>/dev/null"),
    ("dmesg", "dmesg 2>/dev/null | tail -400"),
    ("log_messages", "tail -n 400 /var/log/messages 2>/dev/null"),
    ("logread", "logread 2>/dev/null | tail -n 400"),
    ("logcat", "logcat -d -t 400 2>/dev/null"),
    ("usb_gadget", "ls -la /sys/kernel/config/usb_gadget/*/ 2>/dev/null; "
                   "cat /sys/class/android_usb/android0/functions 2>/dev/null"),
]

# Log followers to try for --watch, in order.
FOLLOWERS = ["tail -n 0 -F /var/log/messages", "logread -f", "logcat -T 1", "dmesg -w"]

INTERESTING = re.compile(r"shot|fire|ball|speed|spin|launch|club|impact|trigger|frame|cam|sensor|ov\d{4}",
                         re.I)


def summarize(out: dict[str, str]) -> list[str]:
    s = []
    ident = out.get("identity", "")
    s.append("root shell: " + ("yes" if "uid=0" in ident else "NO (frames from /dev/mem need root)"))
    host = ident.splitlines()[1] if len(ident.splitlines()) > 1 else "?"
    s.append(f"hostname: {host}")
    cpu = re.findall(r"(?:Hardware|model name|Processor)\s*:\s*(.+)", out.get("cpuinfo", ""))
    s.append("cpu: " + (cpu[0] if cpu else "?"))
    procs = out.get("process_cmdlines", "")
    cams = sorted({m for m in re.findall(r"/\S*(?:sqocam|sq\w*cam|camera\w*|cam\w*d)\b", procs)})
    s.append("camera processes: " + (", ".join(cams) or "none recognised (see process_cmdlines.txt)"))
    s.append("/dev/mem: " + ("present" if re.search(r"\smem\s*$|\bmem$", out.get("devices", ""), re.M)
                             else "not seen"))
    v4l = [l for l in out.get("video4linux", "").splitlines() if ": " in l and not l.endswith(": ")]
    s.append("video4linux devices: " + (", ".join(v4l) or "none"))
    sensors = sorted(set(re.findall(r"\b(ov\d{4}|imx\d{3}|gc\d{4}|sc\d{4})\b",
                                    (out.get("dmesg", "") + out.get("config_files", "")).lower())))
    s.append("image sensors mentioned: " + (", ".join(sensors) or "none"))
    cfgs = re.findall(r"===== (\S+)", out.get("config_files", ""))
    s.append("config files: " + (", ".join(cfgs) or "none"))
    for name in ("log_messages", "logread", "logcat"):
        n = len(out.get(name, "").strip().splitlines())
        if n:
            s.append(f"log source with lines: {name} ({n})")
    return s


async def probe(data_dir: str, adb_path: str | None = None, serial: str | None = None,
                watch_s: float = 0) -> str:
    path = find_adb(adb_path)
    if not path:
        raise SystemExit("adb not found. Install it (Windows: winget install Google.PlatformTools; "
                         "macOS: brew install android-platform-tools) or set home_edition.adb_path.")
    adb = Adb(path)
    devices = await adb.devices()
    devs = [d for d in devices if d["state"] == "device"]
    others = [d for d in devices if d["state"] != "device"]
    if not devs:
        hint = (f" adb sees {', '.join(d['serial'] + ' (' + d['state'] + ')' for d in others)}."
                if others else "")
        raise SystemExit("No device found over USB." + hint + " Use a data cable (not charge-only), "
                         "turn the launch monitor on, and check it shows up in Device Manager.")
    if serial is not None:
        devs = [d for d in devs if d["serial"] == serial]
        if not devs:
            raise SystemExit("Requested adb device unavailable. Check the serial with adb devices.")
    if len(devs) != 1:
        raise SystemExit("Multiple adb devices connected. Select the monitor with --serial SERIAL.")
    out_dir = os.path.join(data_dir, "he_probe", time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(out_dir, exist_ok=True)
    report = {"adb": path, "devices": devs, "taken_at": time.time()}
    for dev in devs:
        a = Adb(path, dev["serial"])
        ddir = os.path.join(out_dir, re.sub(r"[^\w.-]", "_", dev["serial"]))
        os.makedirs(ddir, exist_ok=True)
        out = {}
        for name, cmd in SURVEY:
            try:
                out[name] = await a.shell(cmd, timeout=30)
            except Exception as e:  # noqa: BLE001 - keep going, note it
                out[name] = f"(failed: {type(e).__name__}: {e})"
            with open(os.path.join(ddir, name + ".txt"), "w", encoding="utf-8") as fh:
                fh.write(out[name])
        summary = summarize(out)
        report[dev["serial"]] = {"summary": summary}
        print(f"\n{dev['serial']} ({dev.get('model', dev.get('product', '?'))})")
        for line in summary:
            print("  " + line)
        if watch_s > 0:
            report[dev["serial"]]["watch"] = await watch(a, ddir, watch_s, pick_follower(out))
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1, default=str)
    print(f"\nReport saved to {out_dir}\nKeep the raw report private. It may include device identifiers, settings and logs.")
    return out_dir


def pick_follower(out: dict[str, str]) -> str:
    """The log follower for the log source that had lines in the survey."""
    for name, cmd in (("log_messages", FOLLOWERS[0]), ("logread", FOLLOWERS[1]),
                      ("logcat", FOLLOWERS[2]), ("dmesg", FOLLOWERS[3])):
        if out.get(name, "").strip() and not out[name].startswith("(failed"):
            return cmd
    return FOLLOWERS[0]


async def watch(a: Adb, ddir: str, seconds: float, follower: str) -> dict:
    """Record the device's log while shots are hit, with this PC's clock, so the
    lines that mark a shot (and their timing) can be found afterwards."""
    for cmd in [follower]:
        lines: list[str] = []
        print(f"\nWatching the device log for {seconds:.0f} s ({cmd}). Hit 2 or 3 shots now, "
              "a few seconds apart.")
        t0 = time.time()

        async def collect():
            async for line in a.follow(cmd):
                lines.append(f"{time.time() - t0:9.3f} {line}")
                if INTERESTING.search(line):
                    print(f"  {time.time() - t0:6.1f}s  {line[:150]}")

        try:
            await asyncio.wait_for(collect(), seconds)
        except asyncio.TimeoutError:
            pass
        if lines:
            name = "watch_" + re.sub(r"\W+", "_", cmd.split()[0]) + ".txt"
            with open(os.path.join(ddir, name), "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines))
            return {"follower": cmd, "lines": len(lines),
                    "interesting": sum(1 for l in lines if INTERESTING.search(l))}
        print("  nothing came through that log during the watch")
    return {"follower": follower, "lines": 0}
