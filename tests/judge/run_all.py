"""Run the whole judge-style suite against a deployed service.

    python -m tests.judge.run_all https://night-watch-3mc4.onrender.com

  protocol       HTTP contract, every 400/409 code, gaps, out-of-order, duplicates, isolation (no LLM)
  pipeline       money pipeline with hand-computed answers (6 short rule texts)
  security_keys  cold compiles (API-key speed), worst-case timing, injection, big inputs, many nights
  differential   40 rule texts vs a reference engine, field by field (each, then combined)
  torture        the project's burst test (tests/torture.py)
"""
import subprocess, sys

BASE = next((a for a in sys.argv[1:] if a.startswith("http")), "https://night-watch-3mc4.onrender.com")
STEPS = [
    ["-m", "tests.judge.protocol", BASE],
    ["-m", "tests.judge.pipeline", BASE],
    ["-m", "tests.judge.security_keys", BASE],
    ["-m", "tests.judge.differential", BASE, "each"],
    ["-m", "tests.judge.differential", BASE, "combined"],
    ["-m", "tests.torture", BASE, "--nights", "2"],
]
failed = []
for step in STEPS:
    print("\n########", " ".join(step[1:]), flush=True)
    if subprocess.run([sys.executable, *step]).returncode != 0:
        failed.append(step[1])
print("\nJUDGE SUITE:", "ALL PASSED" if not failed else f"FAILED in {failed}")
sys.exit(1 if failed else 0)
