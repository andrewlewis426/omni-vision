"""Exercise the extracted release without a window or a physical monitor."""
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

exe = Path(sys.argv[1]).resolve()
data = exe.parent / "data" / "demo"
process = subprocess.Popen([exe, "demo", "--no-browser", "--shots", "1"])
try:
    for _ in range(60):
        if process.poll() is not None:
            raise RuntimeError("The demo exited before producing a shot")
        if list(data.glob("clips/*/clip.bin.gz")) and (data / "shots.csv").exists():
            with urllib.request.urlopen("http://127.0.0.1:8780/", timeout=5) as response:
                assert b"/static/app.js" in response.read()
            with urllib.request.urlopen("http://127.0.0.1:8780/static/app.js", timeout=5) as response:
                assert b"fitScreen" in response.read()
            if "Player" in (data / "shots.csv").read_text(encoding="utf-8"):
                break
        time.sleep(1)
    else:
        raise TimeoutError("No demo clip and CSV after 60 seconds")
finally:
    process.terminate()
    process.wait(timeout=10)

subprocess.run([exe, "reestimate", "--data-dir", data], check=True, timeout=30)
