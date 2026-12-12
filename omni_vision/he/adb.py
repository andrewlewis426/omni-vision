"""A small async adb client for Square Golf launch monitors.

The Omni's camera boards (and, by every sign, the Home Edition) expose ADB over
USB with a terminal-style shell: no `exec-out`, so binary output comes through
a pty that inserts CR before every LF (and adb.exe on Windows adds more).
`shell_binary` handles that the way square_impact documents it: run
`stty -opost` first, print a marker line, then the payload; the marker line's
own line ending shows exactly what was inserted, so undoing it is lossless.
"""
from __future__ import annotations

import asyncio
import glob
import os
import shutil
import sys

MARKER = b"@@OMNIVISION@@"


def find_adb(configured: str | None = None) -> str | None:
    """adb from the settings, PATH, the usual install places, or the copy
    square_impact unpacks for itself."""
    if configured and os.path.exists(configured):
        return configured
    hit = shutil.which("adb")
    if hit:
        return hit
    if sys.platform == "win32":
        pats = [os.path.expandvars(r"%LOCALAPPDATA%\square_impact\adb\adb.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages"
                                   r"\Google.PlatformTools*\platform-tools\adb.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe")]
    elif sys.platform == "darwin":
        pats = [os.path.expanduser("~/Library/Application Support/square_impact/adb/adb"),
                os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
                "/opt/homebrew/bin/adb", "/usr/local/bin/adb"]
    else:
        pats = [os.path.expanduser("~/.local/share/square_impact/adb/adb"),
                os.path.expanduser("~/Android/Sdk/platform-tools/adb")]
    for p in pats:
        hits = glob.glob(p)
        if hits:
            return hits[0]
    return None


def undo_line_endings(raw: bytes) -> tuple[str, bytes]:
    """Split `...MARKER header EOL payload` into (header, payload), removing the
    bytes the pty/adb inserted before each LF. Raises ValueError without a marker."""
    m = raw.find(MARKER)
    nl = raw.find(b"\n", m) if m >= 0 else -1
    if nl < 0:
        raise ValueError("no marker in the device's output")
    line = raw[m + len(MARKER):nl + 1]
    body = line.rstrip(b"\r\n")
    eol = line[len(body):]                  # b"\n", b"\r\n" or b"\r\r\n"
    payload = raw[nl + 1:]
    if eol != b"\n":
        payload = payload.replace(eol, b"\n")
    return body.decode("latin-1").strip(), payload


class Adb:
    def __init__(self, path: str, serial: str | None = None):
        self.path, self.serial = path, serial

    def args(self, *a: str) -> list[str]:
        return [self.path] + (["-s", self.serial] if self.serial else []) + list(a)

    async def run(self, *a: str, timeout: float = 15) -> bytes:
        p = await asyncio.create_subprocess_exec(*self.args(*a), stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT,
                                                 stdin=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            raise
        return out

    async def devices(self) -> list[dict]:
        out = (await Adb(self.path).run("devices", "-l", timeout=10)).decode("latin-1")
        devs = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                d = {"serial": parts[0], "state": parts[1]}
                d.update(p.split(":", 1) for p in parts[2:] if ":" in p)
                devs.append(d)
        return devs

    async def shell(self, cmd: str, timeout: float = 20) -> str:
        return (await self.run("shell", cmd, timeout=timeout)).decode("latin-1").replace("\r", "")

    async def shell_binary(self, cmd: str, timeout: float = 30) -> tuple[str, bytes]:
        """Run `cmd` (which prints a header line after the marker, then raw bytes)."""
        out = await self.run("shell", f"stty -opost 2>/dev/null; printf '{MARKER.decode()}'; {cmd}",
                             timeout=timeout)
        return undo_line_endings(out)

    async def follow(self, cmd: str):
        """Yield the lines of a long-running command (e.g. a log follower)."""
        p = await asyncio.create_subprocess_exec(*self.args("shell", cmd), stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.DEVNULL,
                                                 stdin=asyncio.subprocess.DEVNULL)
        try:
            while True:
                line = await p.stdout.readline()
                if not line:
                    return
                yield line.decode("latin-1").rstrip("\r\n")
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()
