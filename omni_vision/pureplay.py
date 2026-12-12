"""Client for Pureplay's Accessory API (WebSocket, protocol 1.x).

Read-only: it pairs, subscribes and listens. It never sends a command, so it
cannot change aim or club whatever the player grants it.

Transport rules from the spec: ask for the "binary" subprotocol, and decode
every frame as UTF-8 JSON (the server sends binary frames only).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict
from typing import Awaitable, Callable

import aiohttp

log = logging.getLogger("omni_vision.pureplay")

BACKOFF = (1, 2, 4, 8, 16, 30)
KEEPALIVE_S = 20     # silence before asking for a snapshot, to prove the link is alive
DEAD_S = 60          # silence after which the socket is treated as dropped
KEEP_SHOTS = 100
SUBSCRIBE = ["state.snapshot", "context.invalidated", "session.mode_changed", "shot.*",
             "player.*", "turn.changed", "hole.*", "match.*", "launch_monitor.*"]

ShotCallback = Callable[[str, str, dict], Awaitable[None]]   # (event, shotId, shot record)


class PureplayClient:
    def __init__(self, host: str, port: int, token_path: str, client_name: str,
                 on_shot: ShotCallback, on_status: Callable[[dict], None] | None = None,
                 on_raw: Callable[[dict], None] | None = None):
        self.url = f"ws://{host}:{port}/"
        self.token_path = token_path
        self.client_name = client_name[:64]
        self.on_shot = on_shot
        self.on_status = on_status or (lambda s: None)
        self.on_raw = on_raw or (lambda m: None)
        self.state: dict = {}            # latest snapshot, kept current from events
        self.shots: OrderedDict[str, dict] = OrderedDict()
        self.server_id = None
        self.status = {"link": "pureplay", "state": "starting", "text": "starting", "connected": False}
        self._stop = asyncio.Event()
        self._last_seq = 0

    # ---- status

    def _set(self, state: str, text: str, connected: bool = False):
        self.status = {"link": "pureplay", "state": state, "text": text, "connected": connected,
                       "url": self.url}
        if text != getattr(self, "_last_text", None):   # don't repeat a retry loop's message
            log.info("Pureplay: %s", text)
        self._last_text = text
        self.on_status(self.status)

    # ---- token

    def _load_token(self):
        try:
            with open(self.token_path, encoding="utf-8") as fh:
                return json.load(fh).get("token")
        except (OSError, ValueError):
            return None

    def _save_token(self, token, client_id):
        os.makedirs(os.path.dirname(self.token_path), exist_ok=True)
        with open(self.token_path, "w", encoding="utf-8") as fh:
            json.dump({"token": token, "clientId": client_id, "savedAt": time.time()}, fh)

    def _drop_token(self):
        try:
            os.remove(self.token_path)
        except OSError:
            pass

    # ---- main loop

    def stop(self):
        self._stop.set()

    async def run(self):
        attempt = 0
        async with aiohttp.ClientSession() as http:
            while not self._stop.is_set():
                delay = BACKOFF[min(attempt, len(BACKOFF) - 1)]
                try:
                    outcome = await self._session(http)
                    attempt = 0 if outcome == "ok" else attempt + 1
                    if outcome == "stop":
                        return
                    if isinstance(outcome, (int, float)):   # server asked us to wait (ms)
                        delay = max(delay, outcome / 1000)
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                    attempt += 1
                    self._set("offline", f"not reachable at {self.url} ({type(e).__name__}). "
                              "Is Pureplay running with Settings > Accessories on?")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass

    async def _send(self, ws, type_, data=None, id_=None):
        msg = {"type": type_}
        if id_ is not None:
            msg["id"] = id_
        if data is not None:
            msg["data"] = data
        # Text frames, though the spec says binary: Pureplay 20261210 beta ignores
        # binary frames from apps (no reply to pair at all) and answers text ones.
        await ws.send_str(json.dumps(msg))

    async def _session(self, http):
        self._set("connecting", f"connecting to {self.url}")
        async with http.ws_connect(self.url, protocols=("binary",), heartbeat=None,
                                   timeout=aiohttp.ClientWSTimeout(ws_close=5)) as ws:
            hello = await self._recv(ws, timeout=10)
            if not hello or hello.get("type") != "hello":
                raise OSError("no hello from the server: is that Pureplay?")
            hd = hello.get("data") or {}
            if hd.get("version") != 1:
                self._set("error", f"Pureplay speaks Accessory API version {hd.get('version')}; "
                          "this app knows version 1")
                return "stop"
            if hd.get("serverInstanceId") != self.server_id:
                self.server_id = hd.get("serverInstanceId")
                self.shots.clear()
                self.state = {}
            await self._send(ws, "pair", {"client": self.client_name, "version": "0.1",
                                          "token": self._load_token()}, id_="pair")
            if not self._load_token():
                # Pureplay queues pair requests and answers nothing until ours is at the
                # front (square_impact usually asks first, from the same address).
                self._set("pairing", "waiting for Pureplay's approval prompt "
                          "(it shows one app at a time)")
            self._last_seq = 0
            quiet_since = time.monotonic()
            asked = 0.0
            while not self._stop.is_set():
                try:
                    msg = await self._recv(ws, timeout=2)
                except _Closed as c:
                    return self._closed(c.code, c.retry_ms)
                now = time.monotonic()
                if msg is None:
                    # Only once paired: before that, silence is Pureplay holding our place
                    # in its approval queue, and reconnecting would lose it.
                    if now - quiet_since > DEAD_S and self.status.get("connected"):
                        self._set("offline", "no word from Pureplay for a minute; reconnecting")
                        return "retry"
                    if (now - quiet_since > KEEPALIVE_S and now - asked > KEEPALIVE_S
                            and self.status.get("connected")):
                        asked = now
                        await self._send(ws, "state.get", id_="keepalive")
                    continue
                quiet_since = now
                result = await self._handle(ws, msg)
                if result is not None:
                    return result
        return "ok"

    async def _recv(self, ws, timeout):
        try:
            m = await ws.receive(timeout=timeout)
        except asyncio.TimeoutError:
            return None
        if m.type == aiohttp.WSMsgType.BINARY:
            text = m.data.decode("utf-8")
        elif m.type == aiohttp.WSMsgType.TEXT:   # the spec says binary only; accept text anyway
            text = m.data
        elif m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.ERROR):
            raise _Closed(ws.close_code or 1006, getattr(self, "_retry_ms", None))
        else:
            return None
        msg = json.loads(text)
        # Replay only consumes events. Pairing replies contain a reusable token.
        if msg.get("type") == "event":
            self.on_raw({"src": "pureplay", "t": time.time(), "msg": msg})
        return msg

    def _closed(self, code, retry_ms):
        if code == 4401:
            self._drop_token()
            self._set("pairing", "Pureplay rejected the saved token (app removed?); pairing again")
            return "retry"
        if code == 4403:
            self._set("refused", "Pureplay refused this app. Approve it when asked, and keep "
                      "Settings > Accessories > Ask about new apps on. Restart this app to try again.")
            return "stop"
        if code == 4408:
            self._set("pairing", "the approval prompt timed out; asking again")
            return "retry"
        if code == 4429:
            self._set("waiting", "Pureplay asked us to wait before trying again")
            return retry_ms or 30000
        self._set("offline", f"connection closed ({code}); reconnecting")
        return "retry"

    async def _handle(self, ws, msg):
        t = msg.get("type")
        d = msg.get("data") or {}
        if t == "pairing.pending":
            self._set("pairing", "approve this app in Pureplay (a prompt is showing in the game)")
        elif t == "paired":
            self._save_token(d.get("token"), d.get("clientId"))
            await self._send(ws, "subscribe", {"events": SUBSCRIBE, "snapshot": True}, id_="sub")
            self._set("connected", "connected; following the round", connected=True)
        elif t == "response" and not msg.get("ok", True):
            err = msg.get("error") or {}
            if err.get("retryAfterMs"):
                self._retry_ms = err["retryAfterMs"]
            log.warning("Pureplay refused %s: %s %s", msg.get("id"), err.get("code"), err.get("message"))
            if msg.get("id") == "pair" and err.get("code") == "bad_request":
                self._set("error", f"pairing refused: {err.get('message')}")
        elif t == "event":
            seq = msg.get("seq") or 0
            if self._last_seq and seq != self._last_seq + 1 and seq > self._last_seq:
                await self._send(ws, "state.get", id_="resync")
            self._last_seq = max(self._last_seq, seq)
            await self._event((msg.get("event") or "").lower(), d, msg)
        return None

    # ---- events

    def _player(self, pid):
        for p in self.state.get("players") or []:
            if p.get("playerId") == pid:
                return p
        return {}

    def _record(self, shot_id):
        rec = self.shots.get(shot_id)
        if rec is None:
            rec = self.shots[shot_id] = {"shotId": shot_id}
            while len(self.shots) > KEEP_SHOTS:
                self.shots.popitem(last=False)
        return rec

    def _fill(self, rec):
        cur = self.state.get("shot") or {}
        if cur.get("shotId") == rec["shotId"]:
            rec.setdefault("playerId", cur.get("playerId"))
            rec.setdefault("hole", cur.get("holeNumber"))
            rec.setdefault("stroke", cur.get("strokeNumber"))
        p = self._player(rec.get("playerId"))
        if p.get("name"):
            rec.setdefault("player", p["name"])
        if not rec.get("club") and p.get("club"):
            rec["club"], rec["clubId"] = p["club"], p.get("clubId")
        if rec.get("clubId") and not rec.get("clubName"):
            for c in p.get("bag") or []:
                if c.get("clubId") == rec["clubId"]:
                    rec["clubName"] = c.get("name")
        sess = self.state.get("session") or {}
        rec.setdefault("mode", sess.get("mode"))
        if rec.get("hole") is None and self.state.get("hole"):
            rec["hole"] = self.state["hole"].get("number")

    async def _event(self, name, d, envelope):
        if name == "state.snapshot":
            self.state = d
            cur = d.get("shot") or {}
            if cur.get("shotId"):
                self._fill(self._record(cur["shotId"]))
            lm = d.get("launchMonitor") or {}
            self.status["launch_monitor"] = lm
            self.on_status(self.status)
            return
        if name.startswith("launch_monitor."):
            self.state["launchMonitor"] = d
            self.status["launch_monitor"] = d
            self.on_status(self.status)
            return
        if name == "session.mode_changed":
            self.state.setdefault("session", {})["mode"] = d.get("mode")
            return
        if name in ("player.joined", "player.changed"):
            p = d.get("current") or d
            players = [x for x in self.state.get("players") or [] if x.get("playerId") != p.get("playerId")]
            self.state["players"] = players + [p]
            return
        sid = d.get("shotId")
        if not sid:
            return
        if name == "shot.initialized":
            rec = self._record(sid)
            rec.update({"playerId": d.get("playerId"), "hole": d.get("holeNumber"),
                        "stroke": d.get("strokeNumber"), "club": d.get("club"), "clubId": d.get("clubId"),
                        "matchId": d.get("matchId"), "replaces": d.get("replacesShotId")})
            self._fill(rec)
        elif name == "player.club_changed" and sid in self.shots:
            rec = self.shots[sid]
            if "launchedAt" not in rec:   # the club in hand at the swing is what counts
                rec["club"], rec["clubId"] = d.get("current"), d.get("currentClubId")
                rec.pop("clubName", None)
                self._fill(rec)
        elif name == "shot.launched":
            rec = self._record(sid)
            rec.setdefault("playerId", d.get("playerId"))
            rec["launched"] = d
            rec["launchedAt"] = time.time()
            rec["gameTime"] = envelope.get("time")
            self._fill(rec)
            await self.on_shot(name, sid, rec)
        elif name == "shot.completed":
            rec = self._record(sid)
            rec["completed"] = d
            rec.setdefault("hole", d.get("holeNumber"))
            rec.setdefault("stroke", d.get("strokeNumber"))
            self._fill(rec)
            await self.on_shot(name, sid, rec)
        elif name in ("shot.cancelled", "shot.replayed"):
            key = sid if name == "shot.cancelled" else d.get("replacesShotId")
            if key in self.shots:
                rec = self.shots[key]
                rec["cancelled"] = d.get("reason")
                if rec.get("launched"):
                    await self.on_shot(name, key, rec)


class _Closed(Exception):
    def __init__(self, code, retry_ms=None):
        super().__init__(code)
        self.code, self.retry_ms = code, retry_ms
