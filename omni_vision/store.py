"""The per-shot log: one SQLite table, mirrored to shots.csv.

A row is one shot. It may have Pureplay data (shot_id set), a clip from
square_impact (clip_id set), or both once they are joined. Metric values are
SI (m/s, m, deg, rpm, mm), exactly as Pureplay reports them.
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import threading
import time

from .metrics import CONTEXT_KEYS, EST_KEYS, EXTRA_KEYS, METRIC_KEYS, column_unit

BASE_COLS = [
    ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
    ("shot_id", "TEXT UNIQUE"),          # Pureplay shotId
    ("clip_id", "TEXT"),                 # our clip folder name under clips/
    ("launched_at", "REAL"),             # this PC's clock when shot.launched arrived (unix s)
    ("clip_at", "REAL"),                 # this PC's clock when the clip arrived
    ("game_time", "TEXT"),               # Pureplay's own event time (ISO UTC)
    ("match_method", "TEXT"),            # shot_id | time | none
    ("match_lag_s", "REAL"),             # clip_at - launched_at
    ("sqocam_info", "TEXT"),             # the Omni's own numbers from square_impact
    ("created_at", "REAL"),
    ("updated_at", "REAL"),
]
TEXT_CONTEXT = {"player", "club", "club_name", "mode", "outcome", "lie", "replaces_shot_id", "cancelled"}
RAW_COLS = [("raw_launched", "TEXT"), ("raw_completed", "TEXT")]

ALL_COLS = (BASE_COLS
            + [(k, "REAL") for k in METRIC_KEYS]
            + [(k, "REAL") for k in EXTRA_KEYS]
            + [(k, "TEXT" if k in TEXT_CONTEXT else "REAL") for k in CONTEXT_KEYS]
            + [(k, "REAL") for k in EST_KEYS] + [("est_note", "TEXT")]
            + RAW_COLS)
COL_NAMES = [c for c, _ in ALL_COLS]
# CSV: who/what first, then the 21 metrics, then the extras, then bookkeeping.
CSV_COLS = (["player", "club", "club_name", "hole", "stroke", "mode", "outcome", "lie"]
            + METRIC_KEYS + EST_KEYS + ["est_note"] + EXTRA_KEYS
            + ["is_putt", "penalty_strokes", "start_dist_to_hole", "end_dist_to_hole",
               "replaces_shot_id", "cancelled", "sqocam_info", "match_method", "match_lag_s",
               "shot_id", "clip_id", "game_time", "launched_at", "clip_at", "id"])


class Store:
    def __init__(self, data_dir: str, units: str = "imperial"):
        self.data_dir = data_dir
        self.units = units
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "omni_vision.db")
        self.csv_path = os.path.join(data_dir, "shots.csv")
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self):
        with self.lock:
            cols = ", ".join(f"{c} {t}" for c, t in ALL_COLS)
            self.db.execute(f"CREATE TABLE IF NOT EXISTS shots ({cols})")
            have = {r[1] for r in self.db.execute("PRAGMA table_info(shots)")}
            for c, t in ALL_COLS:
                if c not in have:   # columns added in a later version
                    self.db.execute(f"ALTER TABLE shots ADD COLUMN {c} {t.replace(' UNIQUE', '')}")
            self.db.execute("CREATE INDEX IF NOT EXISTS shots_clip ON shots(clip_id)")
            self.db.commit()

    # ---- writes

    def upsert_shot(self, shot_id: str, fields: dict) -> int:
        """Insert or update the row for a Pureplay shot; returns its row id."""
        fields = {k: v for k, v in fields.items() if k in COL_NAMES and k not in ("id", "shot_id")}
        now = time.time()
        with self.lock:
            row = self.db.execute("SELECT id FROM shots WHERE shot_id = ?", (shot_id,)).fetchone()
            if row:
                if fields:
                    sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
                    self.db.execute(f"UPDATE shots SET {sets} WHERE id = ?", (*fields.values(), now, row["id"]))
                rid = row["id"]
            else:
                fields = {**fields, "shot_id": shot_id, "created_at": fields.get("created_at", now),
                          "updated_at": now}
                cur = self.db.execute(
                    f"INSERT INTO shots ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                    tuple(fields.values()))
                rid = cur.lastrowid
            self.db.commit()
            return rid

    def add_clip_only(self, clip_id: str, fields: dict) -> int:
        """A clip with no Pureplay shot (yet)."""
        fields = {k: v for k, v in fields.items() if k in COL_NAMES and k not in ("id",)}
        now = time.time()
        with self.lock:
            row = self.db.execute("SELECT id FROM shots WHERE clip_id = ?", (clip_id,)).fetchone()
            if row:
                return row["id"]
            fields = {**fields, "clip_id": clip_id, "match_method": "none", "created_at": now, "updated_at": now}
            cur = self.db.execute(
                f"INSERT INTO shots ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                tuple(fields.values()))
            self.db.commit()
            return cur.lastrowid

    def attach_clip(self, shot_id: str, clip_id: str, fields: dict) -> int:
        """Join a clip to a Pureplay shot, folding in any clip-only row for it."""
        with self.lock:
            self.db.execute("DELETE FROM shots WHERE clip_id = ? AND shot_id IS NULL", (clip_id,))
            return self.upsert_shot(shot_id, {**fields, "clip_id": clip_id})

    def delete(self, row_id: int):
        with self.lock:
            self.db.execute("DELETE FROM shots WHERE id = ?", (row_id,))
            self.db.commit()

    # ---- reads

    def get(self, row_id: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM shots WHERE id = ?", (row_id,)).fetchone()
        return dict(r) if r else None

    def by_shot_id(self, shot_id: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM shots WHERE shot_id = ?", (shot_id,)).fetchone()
        return dict(r) if r else None

    def recent(self, limit: int = 200) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM shots ORDER BY COALESCE(launched_at, clip_at, created_at) DESC, id DESC LIMIT ?",
                (limit,)).fetchall()
        return [public(dict(r)) for r in rows]

    def all_rows(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM shots ORDER BY COALESCE(launched_at, clip_at, created_at), id").fetchall()
        return [dict(r) for r in rows]

    # ---- CSV

    def csv_text(self, units: str | None = None) -> str:
        """The log as CSV, in `units` (imperial or metric); unit in each header."""
        units = units or self.units
        conv = {c: column_unit(c, units) for c in CSV_COLS}
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["time_local"] + [f"{c}_{conv[c][1]}" if conv[c][1] else c for c in CSV_COLS])
        for r in self.all_rows():
            t = r.get("launched_at") or r.get("clip_at") or r.get("created_at")
            local = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else ""
            vals = []
            for c in CSV_COLS:
                v = r.get(c)
                if isinstance(v, (int, float)) and conv[c][0] != 1.0:
                    v = v * conv[c][0]
                vals.append(_csv_val(v))
            w.writerow([local] + vals)
        return buf.getvalue()

    def write_csv(self):
        """Rewrite shots.csv from the DB (rows change as results and clips arrive)."""
        text = self.csv_text()
        tmp = self.csv_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            os.replace(tmp, self.csv_path)
        except PermissionError:
            # Excel on Windows locks an open CSV: keep going, write it next time.
            pass


def _csv_val(v):
    if isinstance(v, float):
        return f"{v:.3f}".rstrip("0").rstrip(".")
    return "" if v is None else v


def public(row: dict) -> dict:
    """A row for the browser: the raw JSON payloads parsed, not as strings."""
    out = dict(row)
    for c, _ in RAW_COLS:
        raw = out.pop(c, None)
        out[c.replace("raw_", "")] = json.loads(raw) if raw else None
    return out
