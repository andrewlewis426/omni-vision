"""Clip frames on disk: gzip-compressed (lossless, about half the size) and kept
under a storage cap. Over the cap, the oldest clips lose their frames; their
clip.json, impact.png, meta.json and the shot's row in the log stay."""
from __future__ import annotations

import gzip
import logging
import os

log = logging.getLogger("omni_vision.clips")

FRAMES = "clip.bin.gz"
LEGACY = "clip.bin"          # clips saved before compression
KEEP_NEWEST = 20             # never prune the newest clips, whatever the cap


def frames_path(d: str) -> str | None:
    for name in (FRAMES, LEGACY):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return None


def write_frames(d: str, frames: bytes) -> int:
    """Save compressed; returns the bytes written."""
    tmp = os.path.join(d, FRAMES + ".tmp")
    data = gzip.compress(frames, compresslevel=6)
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, os.path.join(d, FRAMES))
    return len(data)


def read_frames(d: str) -> bytes | None:
    p = frames_path(d)
    if not p:
        return None
    with open(p, "rb") as fh:
        data = fh.read()
    return gzip.decompress(data) if p.endswith(".gz") else data


def read_frames_gz(d: str) -> bytes | None:
    """The frames gzip-compressed, ready to send with Content-Encoding: gzip."""
    p = frames_path(d)
    if not p:
        return None
    with open(p, "rb") as fh:
        data = fh.read()
    return data if p.endswith(".gz") else gzip.compress(data, compresslevel=1)


def compress_legacy(d: str) -> bool:
    p = os.path.join(d, LEGACY)
    if not os.path.exists(p):
        return False
    with open(p, "rb") as fh:
        write_frames(d, fh.read())
    os.remove(p)
    return True


def _dir_size(d: str) -> int:
    n = 0
    try:
        with os.scandir(d) as it:
            for e in it:
                if e.is_file():
                    n += e.stat().st_size
    except OSError:
        pass
    return n


def tidy(data_dir: str, max_gb: float | None, migrate: bool = False) -> dict:
    """Compress old uncompressed clips (migrate=True) and delete the frames of
    the oldest clips while the clips folder is over `max_gb` (0/None: no cap)."""
    root = os.path.join(data_dir, "clips")
    if not os.path.isdir(root):
        return {"compressed": 0, "pruned": 0, "bytes": 0}
    ids = sorted(e.name for e in os.scandir(root) if e.is_dir())  # names start with the time
    compressed = pruned = 0
    if migrate:
        for cid in ids:
            try:
                compressed += compress_legacy(os.path.join(root, cid))
            except OSError as e:
                log.warning("couldn't compress %s: %s", cid, e)
        if compressed:
            log.info("compressed %d older clips", compressed)
    sizes = {cid: _dir_size(os.path.join(root, cid)) for cid in ids}
    total = sum(sizes.values())
    if max_gb and max_gb > 0:
        cap = int(max_gb * 1024 ** 3)
        for cid in ids[:max(0, len(ids) - KEEP_NEWEST)]:
            if total <= cap:
                break
            p = frames_path(os.path.join(root, cid))
            if not p:
                continue
            try:
                n = os.path.getsize(p)
                os.remove(p)
            except OSError:
                continue
            total -= n
            pruned += 1
        if pruned:
            log.info("clip storage over %.1f GB: removed the replays of the %d oldest clips "
                     "(their shot data stays)", max_gb, pruned)
    return {"compressed": compressed, "pruned": pruned, "bytes": total}
