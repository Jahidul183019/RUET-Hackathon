"""app/engine.py -- Night Watch money pipeline (Checklist section 4).

Owner: RAFI.

This module owns the bank's money mechanics for ONE night (one session):
the ledger, the 7-step decision pipeline (Problem Statement section 10.2),
holds and hold capacity, freezes, and analyst verdicts.

It is deliberately decoupled from the rule engine, the fact/feature layer
and the LLM compiler: those are INJECTED as three callables, so this file
never imports evaluator.py / features.py / compiler.py.  That keeps RAFI's
branch independent and makes merges clean.

Injected dependencies (provided by B and C in app/main.py wiring, or by
tests):

    compute_facts(night, event) -> fact_ctx
        Build a fact resolver for `event` against the night's history.
        (Checklist sections 5 and 6, owner B.)  The engine passes it
        straight to `evaluate`; it never inspects it.

    evaluate(fact_ctx, ruleset) -> EvalResult
        Run the live compiled ruleset over the facts and return the
        combined decision, reasons, matched rule ids, a freeze flag and
        the response `facts` dict.  (Checklist section 7, owner C.)

    compile_ruleset(rules_json) -> compiled_ruleset   (opaque to us)
        Turn the English ruleset into compiled rules.  Raises
        CompilationFailed when NOTHING compiled.  (Section 8, owner C.)

Integration contract (how app/main.py wires it, for A):

    from app.engine import NightState, CompilationFailed
    def make_night():
        return NightState(features.compute_facts,
                          evaluator.evaluate,
                          compiler.compile_ruleset)
    # then hand make_night to SessionManager (app/sequencer.py)

Every public method returns ``(status_code, body_dict)`` ready for the
HTTP response.  No state is mutated for any path that returns an error.
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from typing import Any, Callable


# --- event-type groups (Problem Statement section 10.1) --------------------
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_EVENTS = MONEY_OUT | MONEY_IN


class CompilationFailed(Exception):
    """Raised by compile_ruleset when not a single rule could be compiled.

    The compiler is injected and usually lives in another module, so the
    exception it raises may be a different class object with this same name.
    `_is_compilation_failed` below matches on the name so the engine catches
    it either way, without importing the compiler.
    """


def _is_compilation_failed(exc: BaseException) -> bool:
    """True for this CompilationFailed, or any exception of the same name
    raised by the injected compiler (which lives in a different module, so is
    a different class object). Everything else is a real bug and is re-raised
    by the callers."""
    if isinstance(exc, CompilationFailed):
        return True
    return type(exc).__name__ == "CompilationFailed"


@dataclass
class EvalResult:
    """What the injected rule evaluator (section 7, owner C) returns.

    decision      "APPROVE" | "HOLD" | "DECLINE" after combining matches.
    reason_codes  fraud families in evaluation order, no duplicates, or
                  [default.reason] when nothing matched.
    matched_rules rule ids in evaluation order ([] if none).
    freeze        True iff decision == "DECLINE" AND a matched DECLINE rule
                  carried freeze: true.
    facts         response `facts`: every built-in fact and f.* feature read
                  by any ENABLED rule, null when missing; no event.* fields.
    """

    decision: str
    reason_codes: list
    matched_rules: list
    freeze: bool = False
    facts: dict = field(default_factory=dict)


@dataclass
class Account:
    account_id: str
    customer_id: str
    available: int          # available balance (opening - debits - reserves + credits)
    frozen: bool = False


@dataclass
class Hold:
    seq: int
    account_id: str
    amount: int
    event: dict
    open: bool = True


class NightState:
    """All state for one `session_id` (one simulated night)."""

    def __init__(
        self,
        compute_facts: Callable[["NightState", dict], Any],
        evaluate: Callable[[Any, Any], EvalResult],
        compile_ruleset: Callable[[dict], Any],
    ) -> None:
        self.compute_facts = compute_facts
        self.evaluate = evaluate
        self.compile_ruleset = compile_ruleset

        # set at SESSION_START
        self.config: dict | None = None
        self.gap_timeout_ms: int = 1500        # read by the sequencer
        self.capacity_per_hour: int = 0
        self.accounts: dict[str, Account] = {}
        self.ruleset: Any = None               # compiled; None => default-only
        self.default: dict = {"decision": "APPROVE", "reason": "NONE"}

        # running state
        self.history: list[dict] = []          # valid, non-dup, processed events in seq order
        self.event_by_seq: dict[int, dict] = {}
        self.holds: dict[int, Hold] = {}       # seq -> Hold (open or resolved)
        self.capacity_used: dict[tuple, int] = {}   # (Dhaka date, hour) -> count
        self.confirmed_fraud: set[str] = set()      # counterparty.account_id marked fraud

    # -- early compile --------------------------------------------------------
    def prefetch(self, event: dict) -> None:
        """Start compiling a SESSION_START / RULES_UPDATE ruleset the moment its
        request arrives, before its turn in seq order.

        If it waits behind a gap, the compile runs during the wait instead of
        after it, so gap + compile can't push it past the time limit. When
        process() reaches the event, compile_ruleset finds the same texts
        cached or in flight. Errors are left for process() to report.
        """
        etype = event.get("type")
        if etype == "SESSION_START":
            rules = (event.get("config") or {}).get("rules")
        elif etype == "RULES_UPDATE":
            rules = event.get("rules")
        else:
            return
        if not isinstance(rules, dict):
            return
        try:
            pending = self.compile_ruleset(rules)
        except Exception:  # noqa: BLE001 - process() compiles again and reports it
            return
        if inspect.isawaitable(pending):
            task = asyncio.ensure_future(pending)
            _PREFETCHES.add(task)
            task.add_done_callback(_forget_prefetch)

    # -- entry point --------------------------------------------------------
    async def process(self, event: dict) -> tuple[int, dict]:
        """Process one already-ordered, non-duplicate, valid event.

        Called by the sequencer under the session lock, strictly in seq
        order.  Returns (status, body).
        """
        etype = event["type"]
        if etype == "SESSION_START":
            result = await self._session_start(event)
        elif etype == "RULES_UPDATE":
            result = await self._rules_update(event)
        elif etype in MONEY_OUT:
            result = self._money_out(event)
        elif etype in MONEY_IN:
            result = self._money_in(event)
        elif etype == "ANALYST_VERDICT":
            result = self._analyst_verdict(event)
        else:
            # LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET,
            # BENEFICIARY_ADD, SESSION_END
            result = (200, self._ack())

        # Record AFTER producing the answer so a feature on the current event
        # never sees itself in history (current-event counting is +cur in the
        # feature layer, not here).
        self._record(event)
        return result

    # -- SESSION_START / RULES_UPDATE --------------------------------------
    async def _session_start(self, event: dict) -> tuple[int, dict]:
        config = event["config"]
        self.config = config
        self.gap_timeout_ms = config.get("gap_timeout_ms", 1500)
        self.capacity_per_hour = config["hold_capacity_per_hour"]
        self.accounts = {
            a["account_id"]: Account(a["account_id"], a["customer_id"], a["balance"])
            for a in config["accounts"]
        }
        rules_json = config["rules"]
        self.default = rules_json.get("default", self.default)
        try:
            self.ruleset = await _maybe_await(self.compile_ruleset(rules_json))
            return 200, self._ack()
        except Exception as exc:
            if not _is_compilation_failed(exc):
                raise
            # Night still exists with config + accounts, but no rules: every
            # rule-engine event gets the ruleset's default. (Problem Statement 1.8)
            self.ruleset = None
            return 422, {"error": "COMPILATION_FAILED"}

    async def _rules_update(self, event: dict) -> tuple[int, dict]:
        rules_json = event["rules"]
        try:
            compiled = await _maybe_await(self.compile_ruleset(rules_json))
        except Exception as exc:
            if not _is_compilation_failed(exc):
                raise
            # Keep the previous ruleset in force. (Problem Statement 1.8)
            return 422, {"error": "COMPILATION_FAILED"}
        self.ruleset = compiled
        self.default = rules_json.get("default", self.default)
        return 200, self._ack()

    # -- money out: the 7-step pipeline (Problem Statement 10.2) ------------
    def _money_out(self, event: dict) -> tuple[int, dict]:
        acct = self.accounts[event["account_id"]]
        amount = event["amount"]

        # Step 2 -- frozen account.
        if acct.frozen:
            return 200, self._money_body(
                "DECLINE", ["ACCOUNT_FROZEN"], [], [], acct.available, {}
            )

        # Step 3 -- funds.
        if acct.available < amount:
            return 200, self._money_body(
                "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], acct.available, {}
            )

        # Step 4 -- rule engine.
        if self.ruleset is None:
            decision = self.default["decision"]
            reason_codes = [self.default["reason"]]
            matched: list = []
            freeze = False
            facts: dict = {}
        else:
            fact_ctx = self.compute_facts(self, event)
            res = self.evaluate(fact_ctx, self.ruleset)
            decision, reason_codes, matched = res.decision, list(res.reason_codes), list(res.matched_rules)
            freeze, facts = res.freeze, res.facts

        actions: list = []

        # Step 5 -- hold capacity.
        if decision == "HOLD":
            key = _hour_key(event["ts"])
            if self.capacity_used.get(key, 0) < self.capacity_per_hour:
                # Final HOLD: consume one unit of this hour's capacity and
                # reserve the amount (lowers available until an analyst decides).
                self.capacity_used[key] = self.capacity_used.get(key, 0) + 1
                acct.available -= amount
                self.holds[event["seq"]] = Hold(event["seq"], acct.account_id, amount, event)
            else:
                # Capacity used up -> becomes APPROVE; does NOT use capacity.
                # Per Problem Statement 10.2 step 5 the reason codes become
                # EXACTLY ["HOLD_CAPACITY_EXCEEDED"] (matched_rules is unchanged).
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
                acct.available -= amount
                self._maybe_credit_internal(event)

        elif decision == "APPROVE":
            acct.available -= amount
            self._maybe_credit_internal(event)

        elif decision == "DECLINE":
            # Step 6 -- freeze when the final decision is DECLINE and a matched
            # DECLINE rule asked to freeze.
            if freeze:
                acct.frozen = True
                actions = [{"type": "FREEZE", "account_id": acct.account_id}]

        # Step 7 -- balance_after is the available balance after the event.
        return 200, self._money_body(
            decision, reason_codes, matched, actions, acct.available, facts
        )

    # -- money in -----------------------------------------------------------
    def _money_in(self, event: dict) -> tuple[int, dict]:
        acct = self.accounts[event["account_id"]]
        acct.available += event["amount"]          # credited even if frozen
        return 200, self._money_body(
            "APPROVE", ["NONE"], [], [], acct.available, {}
        )

    # -- analyst verdict ----------------------------------------------------
    def _analyst_verdict(self, event: dict) -> tuple[int, dict]:
        ref = event["ref_seq"]
        verdict = event["verdict"]
        ref_event = self.event_by_seq.get(ref)

        # A FRAUD verdict on a TRANSFER marks its payee as a confirmed
        # fraudster for the rest of the night, whatever we decided about the
        # transfer -- independent of any hold. (Problem Statement 10.4)
        if ref_event is not None and ref_event["type"] == "TRANSFER" and verdict == "FRAUD":
            cp = (ref_event.get("counterparty") or {}).get("account_id")
            if cp:
                self.confirmed_fraud.add(cp)

        # Money moves only when the referenced event is a still-open HOLD.
        hold = self.holds.get(ref)
        if hold is not None and hold.open:
            if verdict == "FRAUD":
                # released: return the reserved amount to the sender.
                self.accounts[hold.account_id].available += hold.amount
                hold.open = False
            elif verdict == "LEGIT":
                # captured: the reservation becomes a final debit (available was
                # already lowered at hold time, so nothing to change here) and,
                # for an INTERNAL transfer, the receiver is credited now.
                hold.open = False
                self._maybe_credit_internal(hold.event)

        return 200, self._ack()

    # -- helpers ------------------------------------------------------------
    def _maybe_credit_internal(self, event: dict) -> None:
        """An approved/captured INTERNAL transfer credits the receiving
        A- account immediately."""
        if event["type"] == "TRANSFER" and event.get("rail") == "INTERNAL":
            cp = (event.get("counterparty") or {}).get("account_id")
            receiver = self.accounts.get(cp)
            if receiver is not None:
                receiver.available += event["amount"]

    def _record(self, event: dict) -> None:
        self.event_by_seq[event["seq"]] = event
        self.history.append(event)

    @staticmethod
    def _ack() -> dict:
        # The one correct response for every non-money event.
        return {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }

    def _money_body(
        self,
        decision: str,
        reason_codes: list,
        matched: list,
        actions: list,
        balance_after: int,
        facts: dict,
    ) -> dict:
        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched,
            "actions": actions,
            "balance_after": balance_after,
            "facts": facts,
            "explanation": (
                f"{decision} on a money event; "
                f"reasons={reason_codes}; rules={matched}."
            ),
        }


# --- module helpers --------------------------------------------------------
def _hour_key(ts: str) -> tuple:
    """(Dhaka date, hour) of a timestamp 'YYYY-MM-DDTHH:MM:SS+06:00'.

    Timestamps are always whole-second Bangladesh time, so the date and hour
    are read straight off the string -- no timezone maths needed.
    """
    return (ts[0:10], int(ts[11:13]))


_PREFETCHES: set = set()  # strong references so running prefetches aren't garbage-collected


def _forget_prefetch(task: "asyncio.Future") -> None:
    _PREFETCHES.discard(task)
    if not task.cancelled():
        task.exception()  # retrieved, so a failure isn't logged as "never retrieved"


async def _maybe_await(value: Any) -> Any:
    """Allow the injected compiler to be either sync or async."""
    if hasattr(value, "__await__"):
        return await value
    return value
