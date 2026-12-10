"""Check the rule compiler against tests/compiler_cases.py.

    python -m tests.test_compiler            # full chain (hedge + fallback), like production
    python -m tests.test_compiler gpt-4.1    # one OpenAI model only
    python -m tests.test_compiler gemini     # Gemini only
    python -m tests.test_compiler groq       # Groq only

Reads API keys from .env.local. Prints each case, time, and a summary.
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path


def load_env():
    path = Path(__file__).resolve().parent.parent / ".env.local"
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
    # Accept the team's original .env.local names too.
    aliases = {"OPENAI_API_KEY": "RUET_OPENAI", "GEMINI_API_KEY": "RUET_GEMINI_1", "GROQ_API_KEY": "RUET_GROQ_1"}
    aliases.update({f"GEMINI_API_KEY_{i}": f"RUET_GEMINI_{i}" for i in range(2, 6)})
    for name, alias in aliases.items():
        if not os.environ.get(name) and os.environ.get(alias):
            os.environ[name] = os.environ[alias]


load_env()

from app import compiler  # noqa: E402  (env must be loaded first)
from tests.compiler_cases import CASES  # noqa: E402


def canon(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


async def run_one(mode, text):
    if mode == "chain":
        return await compiler.compile_text(text)
    if mode == "gemini":
        raw = await compiler._call_gemini(text)
    elif mode == "groq":
        raw = await compiler._call_groq(text)
    else:
        raw = await compiler._call_openai(mode, text)
    return compiler.check_compiled(raw, text)


async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "chain"
    only = sys.argv[2:]  # optional case names

    async def timed(name, text, expected):
        t0 = time.monotonic()
        try:
            got = await run_one(mode, text)
            ok = canon(got) == canon(expected)
            return name, ok, time.monotonic() - t0, None if ok else got
        except Exception as e:  # noqa: BLE001
            return name, False, time.monotonic() - t0, f"{type(e).__name__}: {e}"

    cases = [c for c in CASES if not only or c[0] in only]
    results = await asyncio.gather(*(timed(*c) for c in cases))

    passed = 0
    for name, ok, dt, detail in results:
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {dt:5.2f}s  {name}")
        if not ok:
            print(f"        got: {detail if isinstance(detail, str) else canon(detail)}")
            exp = next(c[2] for c in cases if c[0] == name)
            print(f"   expected: {canon(exp)}")
    times = [r[2] for r in results]
    print(f"\n{mode}: {passed}/{len(results)} correct, max {max(times):.2f}s, avg {sum(times)/len(times):.2f}s")


if __name__ == "__main__":
    asyncio.run(main())
