"""Run the video club estimate on a real Omni clip: square_impact's README
demo (a pitch the Omni measured at 17.7 m/s ball speed, 38.7 deg launch).

    pip install pillow
    python tools/check_real_clip.py [path/to/demo.gif]

Without a path it downloads https://github.com/moexx399/square_impact/raw/main/docs/demo.gif
(MIT, Brandon Moe). The GIF is exactly the overlay's frames: 640x192, 37 frames,
impact at the frame with the long delay.
"""
import io
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from omni_vision import estimate as E  # noqa: E402

URL = "https://github.com/moexx399/square_impact/raw/main/docs/demo.gif"


def main():
    try:
        from PIL import Image, ImageSequence
    except ImportError:
        sys.exit("needs Pillow:  pip install pillow")
    src = sys.argv[1] if len(sys.argv) > 1 else None
    data = open(src, "rb").read() if src else urllib.request.urlopen(URL, timeout=30).read()
    gif = Image.open(io.BytesIO(data))
    frames, delays = [], []
    for f in ImageSequence.Iterator(gif):
        frames.append(f.convert("L").tobytes())
        delays.append(f.info.get("duration", 0))
    impact = max(range(len(delays) - 1), key=lambda i: delays[i])
    w, h = gif.size
    hdr = {"segments": [{"board": "r1", "w": w, "h": h, "n": len(frames), "impact": impact}]}
    r = E.estimate(b"".join(frames), hdr, 17.7)
    for k, v in r.items():
        print(f"  {k:20s} {v}")
    print("\n  The Omni measured the ball at 17.7 m/s and 38.7 deg; it has no club numbers for this shot.")


if __name__ == "__main__":
    main()
