"""Judge suite 3: differential test of the rule compiler on the live service.

Every one of 40 rule texts (26 project fixtures + 14 held-out texts) is sent in random
nights; each live answer is compared field by field (except explanation) with a local
reference engine that uses the hand-written expected compiled rule. Also times every
ruleset compile, which shows how fast the API keys answer.

    python -m tests.judge.differential BASE_URL each       # one rule per night, 3 nights each
    python -m tests.judge.differential BASE_URL combined   # all 40 rules in one ruleset
"""
import asyncio, json, random, sys, time, uuid
BASE, MODE = (sys.argv + ["https://night-watch-3mc4.onrender.com", "each"])[1:3]
import os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import httpx
from app import features, evaluator, engine
from app.sequencer import SessionManager
from tests.compiler_cases import CASES
from tests.judge.heldout_cases import NEW
ALL = [(n, t, e) for n, t, e in CASES] + NEW
EXPECTED = {t: e for _, t, e in ALL}
async def ref_compile(rs, deadline=None):
    rules = [{"id": r["id"], "priority": r["priority"], **EXPECTED[r["text"]]} for r in rs["rules"] if r["enabled"]]
    rules.sort(key=lambda r: (r["priority"], r["id"]))
    return {"default": rs["default"], "rules": rules, "failed": []}
def mk(): return engine.NightState(features.compute_facts, evaluator.evaluate, ref_compile)

def ts(t0, m):
    h, mm = divmod(t0 + m, 60); d = 10 + h // 24; h %= 24
    return f"2026-12-{d:02d}T{h:02d}:{mm:02d}:00+06:00"
def gen_night(sid, rules, seed):
    rnd = random.Random(seed)
    custs = [
      {"id":"C-1","segment":rnd.choice(["ELDERLY","STUDENT","SALARIED"]),"age_band":rnd.choice(["60+","18-25"]),"account_age_days":900,"last_active_days":rnd.choice([1,400]),"avg_monthly_out":rnd.choice([0,5000,30000]),"home_geo":"Rajshahi"},
      {"id":"C-2","segment":rnd.choice(["EXPAT_FAMILY","GENERAL","BUSINESS"]),"age_band":"36-45","account_age_days":50,"last_active_days":rnd.choice([3,200]),"avg_monthly_out":10000,"home_geo":"Dhaka"},
      {"id":"C-3","segment":"STUDENT","age_band":"18-25","account_age_days":30,"last_active_days":1,"avg_monthly_out":2000,"home_geo":"Khulna"},
      {"id":"C-4","segment":"ELDERLY","age_band":"60+","account_age_days":3000,"last_active_days":2,"avg_monthly_out":8000,"home_geo":"Sylhet"},
      {"id":"C-5","segment":"GENERAL","age_band":"46-59","account_age_days":700,"last_active_days":5,"avg_monthly_out":15000,"home_geo":"Dhaka"}]
    accts = [{"account_id":f"A-{i}","customer_id":f"C-{i}","balance":rnd.choice([30000,400000,1500000,1500000])} for i in (1,2,3,4,5)]
    t0 = rnd.choice([22*60, 23*60+40]); m = 0
    evs = [{"type":"SESSION_START","config":{"night_start":ts(t0,0),"night_end":ts(t0,360),"hold_capacity_per_hour":3,"gap_timeout_ms":1500,"accounts":accts,"rules":rules}}]
    memos = [None,"gift for you","Prize Money","পুরস্কার পেয়েছেন","invest bonus","বিনিয়োগ","rent",""]
    transfers = []
    for _ in range(70):
        m += rnd.choice([0,1,1,1,2,4]); i = rnd.choice([1,1,2,3,4,5]); c = custs[i-1]; a = f"A-{i}"
        dev = rnd.choice(["D-1","D-2",f"D-{i}9"])
        typ = rnd.choice(["LOGIN","LOGIN","LOGIN","SIM_SWAP","SIM_SWAP","PASSWORD_RESET","BENEFICIARY_ADD","DEVICE_CHANGE","TRANSFER","TRANSFER","TRANSFER","MFS_CASHOUT","MFS_CASHOUT","CARD_TXN","CARD_TXN","CARD_TXN","BILL_PAY","SALARY_CREDIT","ANALYST_VERDICT"])
        amt = rnd.choice([50,90,100,700,7000,12000,26000,45000,60000,120000,250000])
        e = {"type":typ,"customer":c}
        if typ=="LOGIN": e.update(device_id=dev, geo=rnd.choice(["Dhaka","Rajshahi"]), success=rnd.random()<0.3)
        elif typ=="SIM_SWAP": pass
        elif typ=="PASSWORD_RESET": e.update(device_id=dev, method=rnd.choice(["SMS_OTP","CALL_CENTER"]))
        elif typ=="DEVICE_CHANGE": e.update(old_device_id="D-1", new_device_id=dev)
        elif typ=="BENEFICIARY_ADD": e.update(beneficiary={"account_id":rnd.choice(["X-1","X-2","A-2"]),"bank":"B","name":"N"})
        elif typ=="TRANSFER":
            cp = rnd.choice(["X-1","X-1","X-1","X-2","A-2","A-3"]); rail = "INTERNAL" if cp.startswith("A-") else rnd.choice(["NPSB","BEFTN","RTGS","RTGS"])
            e.update(account_id=a, amount=amt, rail=rail, device_id=dev, geo=rnd.choice(["Dhaka","Rajshahi","Khulna"]),
                     counterparty={"account_id":cp,"bank":"B","name":"P","first_seen":rnd.choice([None,"2026-12-01","2025-01-15"])})
            mm = rnd.choice(memos)
            if mm is not None or rnd.random()<0.5: e["memo"] = mm
        elif typ=="MFS_CASHOUT": e.update(account_id=a, amount=amt, agent_id=rnd.choice(["G-1","G-2","G-3","G-4"]), geo=rnd.choice(["Dhaka","Rajshahi"]), memo=rnd.choice(memos))
        elif typ=="CARD_TXN": e.update(account_id=a, amount=rnd.choice([40,80,100,100,60,35000,1200]), card_id=rnd.choice([f"K-{i}","K-9"]), entry_mode=rnd.choice(["ONLINE","POS"]),
                                       merchant={"id":"M","category":rnd.choice(["GROCERY","PHARMACY","JEWELRY","ELECTRONICS"]),"country":rnd.choice(["BD","BD","US"])})
        elif typ=="BILL_PAY": e.update(account_id=a, amount=amt, biller_category="ELECTRICITY")
        elif typ=="SALARY_CREDIT": e.update(account_id=a, amount=50000, source="ACME")
        elif typ=="ANALYST_VERDICT":
            if len(evs) < 3: continue
            e = {"type":typ,"ref_seq":rnd.randint(2,len(evs)),"verdict":rnd.choice(["FRAUD","LEGIT","FRAUD"])}
        e["_m"] = m
        evs.append(e)
    evs.append({"type":"SESSION_END","_m":m+1})
    out = []
    for k, e in enumerate(evs, 1):
        mm = 0 if k == 1 else None
        out.append(dict(e, session_id=sid, seq=k, ts=ts(t0, 0) if k==1 else None, received_at=None))
    # assign increasing ts
    last = -1
    for k, e in enumerate(out):
        mm = max(e.pop("_m", 0), last + 1) if k else 0
        last = mm
        e["ts"] = e["received_at"] = ts(t0, mm)
    return out

def norm(body):
    return {k: v for k, v in body.items() if k != "explanation"} if isinstance(body, dict) else body

async def run_night(client, name, rules, seed, stats):
    sid = f"DIFF-{name}-{uuid.uuid4().hex[:5]}"
    evs = gen_night(sid, rules, seed)
    ref = SessionManager(mk); diffs = []; slow = 0.0
    for e in evs:
        t = time.monotonic()
        r = await client.post("/decide", json=e); dt = time.monotonic() - t
        if e["type"] in ("SESSION_START","RULES_UPDATE"): stats["compile"].append(dt)
        slow = max(slow, dt)
        rs, rb = await ref.handle(json.loads(json.dumps(e)))
        live = (r.status_code, norm(r.json()))
        if live != (rs, norm(rb)):
            diffs.append((e["seq"], e["type"], live, (rs, norm(rb))))
    return name, diffs, slow, len(evs)

async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=12) as client:
        if MODE == "each":
            jobs = [(n, {"version":"v","default":{"decision":"APPROVE","reason":"NONE"},"rules":[{"id":"R-1","priority":1,"enabled":True,"text":t}]}) for n, t, _ in ALL]
            seeds = [11, 12, 13]
        else:
            rules = [{"id":f"R-{k:02d}","priority":(k*7)%10,"enabled":k%9!=0,"text":t} for k,(n,t,_) in enumerate(ALL)]
            jobs = [("combined", {"version":"c","default":{"decision":"HOLD","reason":"NONE"},"rules":rules})]
            seeds = [21, 22, 23, 24]
        stats = {"compile": []}; sem = asyncio.Semaphore(6)
        async def one(n, rs, sd):
            async with sem: return await run_night(client, f"{n}-s{sd}", rs, sd, stats)
        res = await asyncio.gather(*(one(n, rs, sd) for n, rs in jobs for sd in seeds))
        total = bad = 0
        for name, diffs, slow, cnt in res:
            total += cnt; bad += len(diffs)
            if diffs:
                print(f"DIFF {name}: {len(diffs)}/{cnt} events differ, slowest {slow:.2f}s")
                for seq, typ, live, ref in diffs[:2]:
                    print(f"   seq {seq} {typ}\n      live {json.dumps(live, ensure_ascii=False)[:400]}\n      ref  {json.dumps(ref, ensure_ascii=False)[:400]}")
        c = sorted(stats["compile"])
        print(f"SUMMARY {MODE}: nights {len(res)}, events {total}, differing {bad}; ruleset compile time max {c[-1]:.2f}s median {c[len(c)//2]:.2f}s; slowest request {max(r[2] for r in res):.2f}s")
if __name__ == "__main__": asyncio.run(main())
