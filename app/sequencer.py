"""app/sequencer.py -- per-session ordering, duplicates, isolation (Checklist section 3).

Owner: RAFI.

The grader streams the events of many nights at once.  Within a night they
arrive out of order, more than once, late, or not at all.  This module puts
each night's events back in `seq` order, keeps every HTTP request open until
its event's turn, answers duplicates with their first answer, gives up on
events that never arrive, and keeps every night's state fully isolated.

The actual decision for an event is produced by the money engine
(app/engine.py); this file only decides *when* an event is processed and how
duplicates / gaps / stale events are answered.

Design
------
* One `NightState` (engine) per `session_id`; nothing is shared between
  sessions, so different nights run concurrently with no interference.
* One `asyncio.Lock` per session.  All ordering state and all processing for
  a session happen under it, so a night is processed strictly in order.
* A single detached **pump task** per session does the processing.  Requests
  only register their event and await a Future.  Because the pump is its own
  task (not a child of any request), a request being cancelled -- e.g. by the
  7.5 s timeout in main.py -- abandons only that reply, never the state
  mutation.  The pump finishes and stores the answer; a later duplicate still
  gets it.  (Fixes the "timeout corrupts the night" bug.)
* The pump holds the lock across the engine's `await` (the LLM compile on
  SESSION_START / RULES_UPDATE).  A duplicate that arrives mid-compile blocks
  on the lock, then finds the stored answer -- "duplicate during compilation
  waits for the same result".

Integration contract (app/main.py, for A)
-----------------------------------------
    from app.engine import NightState
    from app.sequencer import SessionManager

    def make_night():
        return NightState(features.compute_facts, evaluator.evaluate,
                          compiler.compile_ruleset)
    manager = SessionManager(make_night, validate=validator.validate)

    @app.post("/decide")
    async def decide(request: Request):
        raw = await request.body()
        try:
            event = json.loads(raw)
        except Exception:
            return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
        if not isinstance(event, dict):
            return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
        status, body = await manager.handle(event)
        return JSONResponse(body, status_code=status)

main.py must still SHIELD or not cancel in a way that tears down shared
state; this module is built so that even if the request is cancelled, the
pump keeps the night consistent.

`validate(event, night)` is the optional structural validator (section 2,
owner A); it returns a 400 error-code string, or None if the event is well
formed.  `night` may be None for the first event of a not-yet-created
session.  The two session-aware checks a stateless validator cannot do
(UNKNOWN_SESSION, UNKNOWN_ACCOUNT) are done here.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

import logging

from app.engine import MONEY_EVENTS, MONEY_OUT

logger = logging.getLogger("night_watch.sequencer")

# Busy-night grace for the gap timeout. Under a large burst, a small instance
# takes in requests slower than they are sent, so an event that was sent on time
# can reach us after its gap timeout. If this night received a request within
# GAP_QUIET_S when the timeout fires, its events are still coming in: wait until
# it has been quiet that long, by at most GAP_GRACE_S beyond the gap timeout.
# The spec sends a late copy of a dropped event at least 4 s after its slot was
# given up, so this grace can never let a real late copy in.
GAP_QUIET_S = 0.3
GAP_GRACE_S = 1.5


def _balance(night: Any, event: dict) -> Optional[int]:
    acct = getattr(night, "accounts", {}).get(event.get("account_id"))
    return getattr(acct, "available", None)


def _safe_answer(night: Any, event: dict, balance_before: Optional[int] = None) -> dict:
    """Fallback answer when the engine raises on an event (a bug on our side).

    Non-money events get the plain ACK. Money out gets DECLINE, which moves no
    money. Money in is always credited (Problem Statement 10.1), so it is
    credited here unless the engine already did it before failing. Either way
    the ledger stays consistent and the night carries on.
    """
    ack = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
    etype = event.get("type")
    if etype not in MONEY_EVENTS:
        return ack
    acct = getattr(night, "accounts", {}).get(event.get("account_id"))
    if etype in MONEY_OUT:
        decision, note = "DECLINE", "no money moved"
    else:
        decision, note = "APPROVE", "the amount was credited"
        amount = event.get("amount")
        if acct is not None and isinstance(amount, int) and acct.available == balance_before:
            acct.available += amount
    return {
        "decision": decision, "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
        "balance_after": getattr(acct, "available", None), "facts": {},
        "explanation": f"Internal error while processing this event; {note}.",
    }


def _strip(event: dict) -> dict:
    """An event compared ignoring `received_at` -- the only field that may
    differ between a delivery and its duplicate."""
    return {k: v for k, v in event.items() if k != "received_at"}


class Session:
    """Ordering + idempotency state for one night."""

    def __init__(self, session_id: str, night: Any) -> None:
        self.session_id = session_id
        self.night = night                      # engine NightState
        self.lock = asyncio.Lock()
        self.next_seq = 1                        # the seq we are ready to process next
        self.processed: dict[int, tuple] = {}   # seq -> (stripped_payload, status, body)
        self.given_up: set[int] = set()         # seqs abandoned after a gap timeout
        self.waiting: dict[int, tuple] = {}      # seq -> (event, Future[(status, body)])
        self.pump_task: Optional[asyncio.Task] = None
        self.gap_timer: Optional[asyncio.TimerHandle] = None
        self.gap_timer_for: Optional[int] = None  # the frontier the live timer watches
        self.gap_started = 0.0                   # loop time the live gap timer was armed
        self.last_arrival = 0.0                  # loop time of this night's latest request

    async def handle(self, event: dict) -> tuple[int, dict]:
        seq = event["seq"]
        self.last_arrival = asyncio.get_running_loop().time()
        async with self.lock:
            # Duplicate of an already-processed seq.
            if seq in self.processed:
                payload, status, body = self.processed[seq]
                if payload == _strip(event):
                    return status, body              # exact first answer, even a 422
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # A seq we gave up on, or anything behind the frontier.
            if seq in self.given_up or seq < self.next_seq:
                return 409, {"error": "STALE_SEQ"}

            if seq in self.waiting:
                # Duplicate of a seq still queued: the same payload waits for
                # the same result; a different payload is a mismatch.
                queued_event, fut = self.waiting[seq]
                if _strip(queued_event) != _strip(event):
                    return 409, {"error": "PAYLOAD_MISMATCH"}
            else:
                # New seq (its turn now, or a gap ahead): queue it and let the
                # pump process it when it becomes contiguous.
                fut = asyncio.get_running_loop().create_future()
                self.waiting[seq] = (event, fut)
                prefetch = getattr(self.night, "prefetch", None)
                if prefetch is not None:
                    prefetch(event)                  # compile now, even if a gap holds it back
                self._ensure_gap_timer()
                self._ensure_pump()

        # Outside the lock: wait for our turn. `shield` means that if this
        # request is cancelled (e.g. the main.py timeout fires), the pump and
        # the Future survive, so the night's state stays consistent.
        return await asyncio.shield(fut)

    # -- the pump: the one place events are processed ----------------------
    def _ensure_pump(self) -> None:
        if self.pump_task is None or self.pump_task.done():
            self.pump_task = asyncio.get_running_loop().create_task(self._pump())

    async def _pump(self) -> None:
        """Process contiguous events starting at `next_seq`, resolving each
        one's Future, until the next seq is missing.  Runs as its own task so
        a cancelled request never interrupts processing."""
        while True:
            async with self.lock:
                entry = self.waiting.get(self.next_seq)
                if entry is None:
                    self.pump_task = None
                    return
                event, fut = self.waiting.pop(self.next_seq)
                # Lock held across process(): serialises the night and makes a
                # duplicate arriving mid-compile wait for this answer.
                balance_before = _balance(self.night, event)
                try:
                    status, body = await self.night.process(event)
                except Exception:  # noqa: BLE001 - never let one bad event hang the night
                    logger.exception("engine error on session %s seq %s", self.session_id, event["seq"])
                    status, body = 200, _safe_answer(self.night, event, balance_before)
                self.processed[event["seq"]] = (_strip(event), status, body)
                self.next_seq = event["seq"] + 1
                if not fut.done():                   # may be cancelled if the request went away
                    fut.set_result((status, body))
                self._ensure_gap_timer()             # re-arm for the next frontier, if any

    # -- gap timeout --------------------------------------------------------
    def _has_gap(self) -> bool:
        """A gap exists iff something is queued but the next seq is missing."""
        return bool(self.waiting) and self.next_seq not in self.waiting

    def _ensure_gap_timer(self) -> None:
        """Keep exactly one gap timer, watching the current frontier.

        When the frontier moves (a gap partly fills), the old timer is
        cancelled and a fresh full-length one is armed, so a newly missing seq
        gets the whole gap_timeout_ms -- not whatever was left of the old
        timer.
        """
        if self._has_gap():
            if self.gap_timer is not None and self.gap_timer_for == self.next_seq:
                return                               # already watching this frontier
            if self.gap_timer is not None:
                self.gap_timer.cancel()
            delay = getattr(self.night, "gap_timeout_ms", 1500) / 1000.0
            loop = asyncio.get_running_loop()
            self.gap_timer = loop.call_later(delay, self._fire_gap, self.next_seq)
            self.gap_timer_for = self.next_seq
            self.gap_started = loop.time()
        else:
            if self.gap_timer is not None:
                self.gap_timer.cancel()
                self.gap_timer = None
                self.gap_timer_for = None

    def _fire_gap(self, frontier: int) -> None:
        asyncio.get_running_loop().create_task(self._on_gap_timeout(frontier))

    async def _on_gap_timeout(self, frontier: int) -> None:
        async with self.lock:
            # Ignore a stale fire: the frontier moved, or a newer timer owns it.
            if self.gap_timer_for != frontier or self.next_seq != frontier:
                return
            loop = asyncio.get_running_loop()
            now = loop.time()
            quiet_for = now - self.last_arrival
            give_up_by = self.gap_started + getattr(self.night, "gap_timeout_ms", 1500) / 1000.0 + GAP_GRACE_S
            if quiet_for < GAP_QUIET_S and now < give_up_by:
                # This night's events are still arriving (a burst being taken in):
                # check again once it has been quiet for GAP_QUIET_S.
                delay = min(GAP_QUIET_S - quiet_for, give_up_by - now)
                self.gap_timer = loop.call_later(delay, self._fire_gap, frontier)
                return
            self.gap_timer = None
            self.gap_timer_for = None
            if not self._has_gap():
                return
            # Give up every missing seq up to the smallest queued one; a late
            # copy of any of them will later get STALE_SEQ.
            smallest = min(self.waiting)
            for s in range(self.next_seq, smallest):
                self.given_up.add(s)
            self.next_seq = smallest
            self._ensure_pump()                      # drain the now-contiguous queue


class SessionManager:
    """Routes an event to its session, creating one on SESSION_START.

    make_night : () -> NightState     fresh engine state for a new session
    validate   : (event, night) -> Optional[str]
                 optional structural validator returning a 400 error code
                 (section 2, owner A); None means well formed. `night` is None
                 for a not-yet-created session.
    """

    def __init__(
        self,
        make_night: Callable[[], Any],
        validate: Optional[Callable[[dict, Any], Optional[str]]] = None,
    ) -> None:
        self.sessions: dict[str, Session] = {}
        self.make_night = make_night
        self.validate = validate

    async def handle(self, event: dict) -> tuple[int, dict]:
        # Envelope presence first, so a missing field never crashes the
        # router (it is a 400 MISSING_FIELD, not a 500).
        if not isinstance(event, dict):
            return 400, {"error": "MALFORMED_JSON"}
        session_id = event.get("session_id")
        etype = event.get("type")
        if session_id is None or etype is None or event.get("seq") is None:
            return 400, {"error": "MISSING_FIELD"}

        session = self.sessions.get(session_id)
        if session is None and etype != "SESSION_START":
            return 400, {"error": "UNKNOWN_SESSION"}

        # Structural validation runs before we create any session state, so a
        # rejected event changes nothing.
        if self.validate is not None:
            code = self.validate(event, session.night if session is not None else None)
            if code is not None:
                return 400, {"error": code}

        if session is None:
            # No await between get() and set(), so two concurrent new
            # SESSION_STARTs cannot both create -- the second finds it.
            session = Session(session_id, self.make_night())
            self.sessions[session_id] = session

        # Session-aware checks a stateless validator cannot do.
        code = self._session_validation(event, session.night)
        if code is not None:
            return 400, {"error": code}

        return await session.handle(event)

    @staticmethod
    def _session_validation(event: dict, night: Any) -> Optional[str]:
        etype = event["type"]
        if night.config is None:
            return None
        if etype in MONEY_EVENTS and event.get("account_id") not in night.accounts:
            return "UNKNOWN_ACCOUNT"
        if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
            cp = (event.get("counterparty") or {}).get("account_id")
            if cp not in night.accounts:
                return "UNKNOWN_ACCOUNT"
        return None
