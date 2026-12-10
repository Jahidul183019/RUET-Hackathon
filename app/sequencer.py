"""app/sequencer.py -- per-session ordering, duplicates, isolation (Checklist section 3).

Owner: RAFI.

The grader streams the events of many nights at once.  Within a night they
arrive out of order, more than once, late, or not at all.  This module puts
each night's events back in `seq` order, keeps every HTTP request open until
its event's turn, answers duplicates with their first answer, gives up on
events that never arrive, and keeps every night's state fully isolated.

The actual decision for an event is produced by the money engine
(app/engine.py); this file only decides *when* an event is processed and
how duplicates / gaps / stale events are answered.

Design notes
------------
* One `NightState` (engine) per `session_id`; nothing is shared between
  sessions, so different nights run concurrently with no interference.
* One `asyncio.Lock` per session.  All ordering decisions and all
  processing for a session happen under it, so a night is processed
  strictly in order even while many requests are in flight.  A request that
  must WAIT for an earlier seq does so *outside* the lock (on a Future), so
  waiting never blocks the session.
* Holding the lock across the engine's `await` (the LLM compile on
  SESSION_START / RULES_UPDATE) is intentional: it serialises the night and
  makes a duplicate that arrives mid-compile wait for the first answer.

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

`validate(event, night)` is the optional structural validator (section 2,
owner A): it returns a 400 error code string, or None if the event is well
formed.  The two session-aware checks that a stateless validator cannot do
(UNKNOWN_SESSION, UNKNOWN_ACCOUNT) are done here, because they need the
night's config.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional

from app.engine import MONEY_EVENTS


def _strip(event: dict) -> dict:
    """An event compared ignoring `received_at` -- the only field that may
    differ between a delivery and its duplicate."""
    return {k: v for k, v in event.items() if k != "received_at"}


class Session:
    """Ordering + idempotency state for one night."""

    def __init__(self, session_id: str, night: Any) -> None:
        self.session_id = session_id
        self.night = night                     # engine NightState
        self.lock = asyncio.Lock()
        self.next_seq = 1                       # seq we are ready to process next
        # seq -> (stripped_payload, status, body)
        self.processed: dict[int, tuple] = {}
        self.given_up: set[int] = set()         # seqs abandoned after a gap timeout
        # seq -> (event, Future[(status, body)])
        self.waiting: dict[int, tuple] = {}
        self.gap_timer: Optional[asyncio.TimerHandle] = None

    async def handle(self, event: dict) -> tuple[int, dict]:
        seq = event["seq"]
        await_future: Optional[asyncio.Future] = None

        async with self.lock:
            # Duplicate of an already-processed seq.
            if seq in self.processed:
                payload, status, body = self.processed[seq]
                if payload == _strip(event):
                    return status, body            # exact first answer, even 422
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # A seq we gave up on, or anything below where we are now.
            if seq in self.given_up or seq < self.next_seq:
                return 409, {"error": "STALE_SEQ"}

            if seq in self.waiting:
                # Duplicate of a seq still queued: wait for the same result.
                await_future = self.waiting[seq][1]
            elif seq == self.next_seq:
                # Its turn now: process it and drain anything it unblocks.
                await self._drain_from(event, None)
                _, status, body = self.processed[seq]
                return status, body
            else:
                # seq > next_seq: a gap. Queue it and keep the request open.
                fut: asyncio.Future = asyncio.get_running_loop().create_future()
                self.waiting[seq] = (event, fut)
                self._ensure_gap_timer()
                await_future = fut

        # Outside the lock: block until our turn (or until the gap times out,
        # or an earlier seq we duplicate is answered).
        status, body = await await_future
        return status, body

    async def _drain_from(self, event: Optional[dict], fut: Optional[asyncio.Future]) -> None:
        """Process `event` (whose seq == next_seq) and then every queued event
        that is now contiguous, resolving each one's waiting Future.

        Runs under the session lock.
        """
        while event is not None:
            seq = event["seq"]
            status, body = await self.night.process(event)
            self.processed[seq] = (_strip(event), status, body)
            self.next_seq = seq + 1
            if fut is not None and not fut.done():
                fut.set_result((status, body))

            nxt = self.waiting.pop(self.next_seq, None)
            if nxt is None:
                event, fut = None, None
            else:
                event, fut = nxt

        # A further gap may remain ahead; make sure a timer is watching it.
        self._ensure_gap_timer()

    # -- gap timeout --------------------------------------------------------
    def _ensure_gap_timer(self) -> None:
        if self.gap_timer is None and self.waiting:
            delay = getattr(self.night, "gap_timeout_ms", 1500) / 1000.0
            loop = asyncio.get_running_loop()
            self.gap_timer = loop.call_later(delay, self._fire_gap)

    def _fire_gap(self) -> None:
        asyncio.get_running_loop().create_task(self._on_gap_timeout())

    async def _on_gap_timeout(self) -> None:
        async with self.lock:
            self.gap_timer = None
            if not self.waiting:
                return
            smallest = min(self.waiting)
            if smallest > self.next_seq:
                # Give up every missing seq between where we are and the
                # smallest queued one; a late copy will later get STALE_SEQ.
                for s in range(self.next_seq, smallest):
                    self.given_up.add(s)
                self.next_seq = smallest
            # smallest is now == next_seq: process it and drain the queue.
            entry = self.waiting.pop(self.next_seq, None)
            if entry is not None:
                await self._drain_from(entry[0], entry[1])


class SessionManager:
    """Routes an event to its session, creating one on SESSION_START.

    make_night : () -> NightState     fresh engine state for a new session
    validate   : (event, night) -> Optional[str]
                 optional structural validator returning a 400 error code
                 (section 2, owner A); None means well formed.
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
        session_id = event["session_id"]
        etype = event["type"]
        session = self.sessions.get(session_id)

        if session is None:
            if etype == "SESSION_START":
                # Creating the dict entry has no await, so two concurrent
                # SESSION_STARTs cannot both create -- the second finds it.
                session = Session(session_id, self.make_night())
                self.sessions[session_id] = session
            else:
                return 400, {"error": "UNKNOWN_SESSION"}

        # Optional structural validation (section 2). A 400 changes no state
        # and does not use the seq -- we return before touching the session.
        if self.validate is not None:
            code = self.validate(event, session.night)
            if code is not None:
                return 400, {"error": code}

        # Session-aware validation a stateless validator cannot do.
        code = self._session_validation(event, session.night)
        if code is not None:
            return 400, {"error": code}

        return await session.handle(event)

    @staticmethod
    def _session_validation(event: dict, night: Any) -> Optional[str]:
        etype = event["type"]
        if night.config is None:
            return None
        if etype in MONEY_EVENTS:
            if event.get("account_id") not in night.accounts:
                return "UNKNOWN_ACCOUNT"
        if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
            cp = (event.get("counterparty") or {}).get("account_id")
            if cp not in night.accounts:
                return "UNKNOWN_ACCOUNT"
        return None
