"""Rule compiler: spoken English rule text -> compiled rule (Rule Language §1).

Public API
----------
    compiled = await compile_ruleset(ruleset, deadline=None)
        -> {"version", "default", "rules": [...], "failed": [rule ids]}
        rules: enabled rules only, sorted by (priority, id), each
               {"id", "priority", "when", "then": {"decision","reason","freeze"}, "stop"}
        Raises CompilationFailed only if no enabled rule could be compiled
        (the caller then answers 422 COMPILATION_FAILED).

    facts_read(rules) -> list of non-event keywords the rules read (for `facts`).

How one rule text is compiled (stops at the first valid answer):
    startup      warm_up() opens connections and primes the prompt cache
    t=0          primary OpenAI model (OPENAI_MODEL, OPENAI_REASONING_EFFORT)
    t=HEDGE      + OpenAI fallback model in parallel (or at once if primary failed)
    t=FAILOVER   + Gemini and Groq in parallel (or at once if both OpenAI calls failed)
    deadline     give up on this rule
Every answer is checked in code; decision, reason, freeze and stop are read from
the fixed outcome words with regexes and override the model when unambiguous.
Results are cached by exact text, and concurrent compiles of one text are shared.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.compiler_prompt import SYSTEM_PROMPT
from app.keywords import (
    BUILTIN_NAMES, DECISIONS, ENUMS, EVENT_FIELD_NAMES, FEATURE_NAMES, KNOWN_FACTS,
    LIST_OPS, NUMERIC_OPS, OPERATORS, REASONS, UNDEFINED,
)

logger = logging.getLogger("night_watch.compiler")

# ---------------------------------------------------------------- settings
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.6-sol")
OPENAI_REASONING_EFFORT = os.getenv("OPENAI_REASONING_EFFORT", "low")
OPENAI_FALLBACK_MODEL = os.getenv("OPENAI_FALLBACK_MODEL", "gpt-4.1")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3-flash-preview")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

COMPILE_BUDGET_S = float(os.getenv("COMPILE_BUDGET_S", "6.5"))  # whole ruleset
HEDGE_DELAY_S = float(os.getenv("COMPILE_HEDGE_DELAY_S", "2.5"))
FAILOVER_DELAY_S = float(os.getenv("COMPILE_FAILOVER_DELAY_S", "4.5"))
CALL_TIMEOUT_S = 15.0  # per HTTP call; the deadline logic cancels earlier

REASONING_PREFIXES = ("gpt-5", "o1", "o3", "o4")


class CompilationFailed(Exception):
    """No enabled rule of the ruleset could be compiled."""


class InvalidCompile(ValueError):
    """A model answer failed the checks."""


# ---------------------------------------------------------------- clients (reused connections)
_openai: AsyncOpenAI | None = None
_groq: AsyncOpenAI | None = None
_http: httpx.AsyncClient | None = None


def _openai_client() -> AsyncOpenAI:
    global _openai
    if _openai is None:
        _openai = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=CALL_TIMEOUT_S, max_retries=0)
    return _openai


def _groq_client() -> AsyncOpenAI:
    global _groq
    if _groq is None:
        _groq = AsyncOpenAI(
            api_key=os.getenv("GROQ_API_KEY"), base_url="https://api.groq.com/openai/v1",
            timeout=CALL_TIMEOUT_S, max_retries=0,
        )
    return _groq


def _http_client() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=CALL_TIMEOUT_S)
    return _http


def _gemini_keys() -> list[str]:
    names = ["GEMINI_API_KEY"] + [f"GEMINI_API_KEY_{i}" for i in range(2, 6)]
    return [k for k in (os.getenv(n) for n in names) if k]


def _user_message(text: str) -> str:
    return f"Rule text:\n<<<\n{text}\n>>>"


# ---------------------------------------------------------------- providers
async def _call_openai(model: str, text: str) -> str:
    kwargs: dict[str, Any] = dict(
        model=model,
        messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": _user_message(text)}],
        response_format={"type": "json_object"},
    )
    if model.startswith(REASONING_PREFIXES):
        kwargs["reasoning_effort"] = OPENAI_REASONING_EFFORT
    else:
        kwargs["temperature"] = 0
    r = await _openai_client().chat.completions.create(**kwargs)
    return r.choices[0].message.content or ""


async def _call_groq(text: str) -> str:
    r = await _groq_client().chat.completions.create(
        model=GROQ_MODEL,
        messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": _user_message(text)}],
        response_format={"type": "json_object"},
        temperature=0,
    )
    return r.choices[0].message.content or ""


async def _call_gemini(text: str) -> str:
    """Gemini native API. Spare keys are used only if a key is rejected (401/403)."""
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": _user_message(text)}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    last: Exception = RuntimeError("no Gemini key configured")
    for key in _gemini_keys():
        r = await _http_client().post(url, headers={"x-goog-api-key": key}, json=body)
        if r.status_code in (401, 403):
            last = RuntimeError(f"Gemini key rejected ({r.status_code})")
            continue
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    raise last


# ---------------------------------------------------------------- outcome words (regex)
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
_REASON_PHRASES = {
    "ACCOUNT_TAKEOVER": r"account takeover",
    "MULE_ACTIVITY": r"mule activity",
    "SOCIAL_ENGINEERING_SCAM": r"social engineering scam",
    "CARD_TESTING": r"card testing",
    "DORMANT_REACTIVATION": r"dormant reactivation",
    "NONE": r"no fraud reason",
}


def outcome_from_text(text: str) -> dict:
    """Read decision/reason/freeze/stop from the fixed outcome words.

    Each part is returned only when exactly one choice is found; otherwise None.
    """
    t = _QUOTED.sub(" ", text).lower().replace("’", "'")
    out: dict[str, Any] = {}

    decisions = {w.upper() for w in re.findall(r"\b(approve|hold|decline)\b", t)}
    out["decision"] = decisions.pop() if len(decisions) == 1 else None

    reasons = {code for code, p in _REASON_PHRASES.items() if re.search(p, t)}
    out["reason"] = reasons.pop() if len(reasons) == 1 else None

    out["freeze"] = bool(re.search(r"\bfreeze the account\b", t))

    stop_yes = bool(re.search(r"further rules", t))
    stop_no = bool(re.search(r"keep checking", t))
    out["stop"] = stop_yes if stop_yes != stop_no else None
    return out


# ---------------------------------------------------------------- checks
def _norm_int(v: Any) -> Any:
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _norm_enum(fact: str, v: Any) -> Any:
    """Map an enum value to its published spelling (case-insensitive). Raises if unknown."""
    allowed = ENUMS[fact]
    if isinstance(v, str):
        for a in allowed:
            if v == a or v.upper().replace(" ", "_") == a:
                return a
        raise InvalidCompile(f"{fact}: {v!r} is not one of {allowed}")
    return v  # other types are kept: the desk may name a different type on purpose


def _check_condition(c: Any, depth: int = 1) -> dict:
    if depth > 6 or not isinstance(c, dict):
        raise InvalidCompile(f"bad condition: {c!r}")
    if set(c) == {"all"} or set(c) == {"any"}:
        (k, children), = c.items()
        if not isinstance(children, list):
            raise InvalidCompile(f"{k} must be a list")
        return {k: [_check_condition(x, depth + 1) for x in children]}
    if set(c) == {"not"}:
        return {"not": _check_condition(c["not"], depth + 1)}

    if not {"fact", "op"} <= set(c) or not set(c) <= {"fact", "op", "value"}:
        raise InvalidCompile(f"bad leaf keys: {sorted(c)}")
    fact, op, value = c["fact"], c["op"], c.get("value")
    if not isinstance(fact, str) or op not in OPERATORS:
        raise InvalidCompile(f"bad leaf: {c!r}")
    fact = fact.strip()
    if fact not in KNOWN_FACTS:
        fact = UNDEFINED  # anything the table does not define reads as missing

    if op == "is_missing":
        value = None
    elif op in NUMERIC_OPS:
        value = _norm_int(value)
        if type(value) is not int:
            raise InvalidCompile(f"{op} needs an integer, got {value!r}")
    elif op in LIST_OPS:
        if not isinstance(value, list):
            raise InvalidCompile(f"{op} needs a list, got {value!r}")
        value = [_norm_int(v) for v in value]
        if op == "contains_any" and not all(isinstance(v, str) for v in value):
            raise InvalidCompile("contains_any needs strings")
        if fact in ENUMS and op != "contains_any":
            value = [_norm_enum(fact, v) for v in value]
    else:  # eq / neq
        value = _norm_int(value)
        if isinstance(value, (list, dict)):
            raise InvalidCompile(f"{op} needs a single value")
        if fact in ENUMS:
            value = _norm_enum(fact, value)
    return {"fact": fact, "op": op, "value": value}


def _has_empty_list(c: dict) -> bool:
    """True if the condition has an empty all/any group or an empty value list."""
    if "all" in c or "any" in c:
        children = c.get("all", c.get("any"))
        return not children or any(_has_empty_list(x) for x in children)
    if "not" in c:
        return _has_empty_list(c["not"])
    return isinstance(c.get("value"), list) and not c["value"]


_EMPTY_LIST_WORDS = re.compile(r"\bempty\s+(list|group|set)\b", re.IGNORECASE)


def check_compiled(raw: str, text: str) -> dict:
    """Parse and check one model answer. Returns {"when", "then", "stop"}."""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as e:
        raise InvalidCompile(f"not JSON: {e}") from e
    if not isinstance(data, dict) or "when" not in data:
        raise InvalidCompile("missing 'when'")

    when = _check_condition(data["when"])
    # An empty group or list changes the meaning completely (an empty all is
    # always true). The desk always says one explicitly ("an empty list ...",
    # Rule Language §1.7), so without those words it is a model mistake: reject
    # it and let the next model answer.
    if _has_empty_list(when) and not _EMPTY_LIST_WORDS.search(text):
        raise InvalidCompile("empty group or list, but the text names none")
    then = data.get("then") or {}
    outcome = outcome_from_text(text)

    decision = outcome["decision"] or str(then.get("decision", "")).upper()
    reason = outcome["reason"] or str(then.get("reason", "")).upper()
    stop = outcome["stop"] if outcome["stop"] is not None else data.get("stop")
    freeze = outcome["freeze"] and decision == "DECLINE"

    if decision not in DECISIONS:
        raise InvalidCompile(f"bad decision {decision!r}")
    if reason not in REASONS:
        raise InvalidCompile(f"bad reason {reason!r}")
    if type(stop) is not bool:
        raise InvalidCompile(f"bad stop {stop!r}")
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


# ---------------------------------------------------------------- one rule text
_cache: dict[str, dict] = {}
_inflight: dict[str, asyncio.Task] = {}
_failed_at: dict[str, float] = {}  # text -> when its last compile failed
FAILED_TTL_S = 20.0  # a text that just failed is not retried within this window


async def _attempt(name: str, factory, text: str) -> tuple[str, dict]:
    t0 = time.monotonic()
    raw = await factory()
    result = check_compiled(raw, text)
    logger.info("compiled by %s in %.2fs", name, time.monotonic() - t0)
    return name, result


def _launchers(text: str):
    """(start-after seconds, [(name, coroutine factory)]) in escalation order."""
    return [
        (0.0, [(OPENAI_MODEL, lambda: _call_openai(OPENAI_MODEL, text))]),
        (HEDGE_DELAY_S, [(OPENAI_FALLBACK_MODEL, lambda: _call_openai(OPENAI_FALLBACK_MODEL, text))]),
        (FAILOVER_DELAY_S, [("gemini", lambda: _call_gemini(text)), ("groq", lambda: _call_groq(text))]),
    ]


async def _compile_text_uncached(text: str, deadline: float) -> dict:
    tiers = _launchers(text)
    start = time.monotonic()
    pending: set[asyncio.Task] = set()
    next_tier = 0
    errors: list[str] = []

    def launch_next():
        nonlocal next_tier
        _, calls = tiers[next_tier]
        for name, factory in calls:
            pending.add(asyncio.create_task(_attempt(name, factory, text)))
        next_tier += 1

    launch_next()
    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError("compile deadline reached")
            if next_tier < len(tiers) and (not pending or now - start >= tiers[next_tier][0]):
                launch_next()
                continue
            if not pending:
                raise InvalidCompile("all providers failed: " + "; ".join(errors))
            wait_until = deadline
            if next_tier < len(tiers):
                wait_until = min(wait_until, start + tiers[next_tier][0])
            done, _ = await asyncio.wait(
                pending, timeout=max(0.0, wait_until - time.monotonic()), return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                pending.discard(task)
                try:
                    _, result = task.result()
                    return result
                except Exception as e:  # noqa: BLE001 - any provider/check failure escalates
                    errors.append(f"{type(e).__name__}: {str(e)[:120]}")
                    logger.warning("compile attempt failed: %s", errors[-1])
    finally:
        for task in pending:
            task.cancel()


def _compile_done(text: str, task: asyncio.Task) -> None:
    _inflight.pop(text, None)
    if task.cancelled() or task.exception() is not None:
        _failed_at[text] = time.monotonic()
    else:
        _failed_at.pop(text, None)


async def compile_text(text: str, deadline: float | None = None) -> dict:
    """Compile one rule text (cached). Raises on failure."""
    if text in _cache:
        return _cache[text]
    if deadline is None:
        deadline = time.monotonic() + COMPILE_BUDGET_S
    task = _inflight.get(text)
    if task is None:
        failed = _failed_at.get(text)
        if failed is not None and time.monotonic() - failed < FAILED_TTL_S:
            # Its compile (e.g. the early one started when the request arrived)
            # just used its whole budget and failed: don't spend another one.
            raise InvalidCompile("failed moments ago")
        task = asyncio.create_task(_compile_text_uncached(text, deadline))
        _inflight[text] = task
        task.add_done_callback(lambda t, k=text: _compile_done(k, t))
    result = await asyncio.wait_for(asyncio.shield(task), timeout=max(0.0, deadline - time.monotonic()) + 0.05)
    _cache[text] = result
    return result


# ---------------------------------------------------------------- ruleset
async def compile_ruleset(ruleset: dict, deadline: float | None = None) -> dict:
    """Compile every enabled rule in parallel. See module docstring."""
    if deadline is None:
        deadline = time.monotonic() + COMPILE_BUDGET_S
    enabled = [r for r in ruleset.get("rules", []) if r.get("enabled") is True]

    results = await asyncio.gather(
        *(compile_text(r["text"], deadline) for r in enabled), return_exceptions=True,
    )

    rules, failed = [], []
    for rule, res in zip(enabled, results):
        if isinstance(res, BaseException):
            failed.append(rule["id"])
            logger.error("rule %s failed to compile: %s", rule["id"], res)
            continue
        rules.append({"id": rule["id"], "priority": rule["priority"], **res})

    if enabled and not rules:
        raise CompilationFailed(f"no rule compiled ({len(failed)} failed)")
    rules.sort(key=lambda r: (r["priority"], r["id"]))
    return {
        "version": ruleset.get("version"),
        "default": ruleset.get("default"),
        "rules": rules,
        "failed": failed,
    }


WARMUP_TEXT = "If the amount is 1 Taka or more, approve it with no fraud reason and keep checking the rest."


async def warm_up() -> None:
    """Open provider connections and prime the prompt cache before the first night.

    Compiles one tiny rule through both OpenAI models. Not cached, so a real rule
    with the same text is unaffected. Failures are only logged.
    """
    t0 = time.monotonic()
    results = await asyncio.gather(
        _call_openai(OPENAI_MODEL, WARMUP_TEXT), _call_openai(OPENAI_FALLBACK_MODEL, WARMUP_TEXT),
        return_exceptions=True,
    )
    ok = [not isinstance(r, BaseException) for r in results]
    logger.info("compiler warm-up done in %.2fs (primary ok=%s, fallback ok=%s)", time.monotonic() - t0, *ok)


def facts_read(rules: list[dict]) -> list[str]:
    """Built-in facts and features read by these rules, in first-seen order."""
    seen: dict[str, None] = {}

    def walk(c: dict):
        if "fact" in c:
            if c["fact"] in BUILTIN_NAMES or c["fact"] in FEATURE_NAMES:
                seen.setdefault(c["fact"], None)
        else:
            for child in c.get("all", c.get("any", [])) if "not" not in c else [c["not"]]:
                walk(child)

    for r in rules:
        walk(r["when"])
    return list(seen)


__all__ = [
    "CompilationFailed", "compile_ruleset", "compile_text", "facts_read", "warm_up",
    "check_compiled", "outcome_from_text", "EVENT_FIELD_NAMES",
]
