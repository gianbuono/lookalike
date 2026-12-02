"""Measure the Twin Score on labelled real data (#27).

Labels come from evidence the per-wallet score doesn't use, so the measurement isn't circular:

  positive  an address the attack graph saw baiting >= 3 different wallets (its own behaviour across the
            network), which reached this wallet
  negative  a counterparty that exchanged real value with this wallet (not dust, not bait) and that the attack
            graph has never seen as a twin or a funder

Each labelled address is scored from the wallet's own history with the network signal switched OFF (no graph),
so the graph that produced the labels can't leak into the score. Everything else is unlabelled and skipped.

    docker compose run --rm dev python tools/eval_twinscore.py --graph data/prod_graph.db [--wallets 60]

Spends one CoinGecko call per wallet (cached in the database). Writes data/eval_twinscore.json.
"""
import argparse
import json
import random
import sqlite3
from datetime import datetime, timezone

from lookalike.coingecko import CoinGecko
from lookalike.db import get as get_db
from lookalike.detect import build_contacts, transfers_from_coingecko
from lookalike.twinscore import score_address, _shared

THRESHOLDS = {"twin": 80, "suspicious": 40}


def rates(tp, fp, tn, fn):
    div = lambda a, b: round(a / b, 4) if b else None
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "precision": div(tp, tp + fp), "recall": div(tp, tp + fn),
            "false_positive_rate": div(fp, fp + tn), "false_negative_rate": div(fn, fn + tp)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--graph", default="data/prod_graph.db")
    ap.add_argument("--wallets", type=int, default=60)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    g = sqlite3.connect(a.graph)
    baiting = {t: n for t, n in g.execute("SELECT twin, COUNT(*) FROM twin_targets GROUP BY twin")}
    known = set(baiting) | {r[0] for r in g.execute("SELECT address FROM funders")}
    twins3 = {t for t, n in baiting.items() if n >= 3}
    pool = [r[0] for r in g.execute(
        "SELECT DISTINCT target FROM twin_targets WHERE target IN (SELECT address FROM targets_done)")]
    random.Random(a.seed).shuffle(pool)
    wallets = pool[:a.wallets]

    cg = CoinGecko(cache=get_db())
    rows_out, per_wallet = [], []
    for w in wallets:
        try:
            rows = cg.get(f"/onchain/networks/solana/wallets/{w}/transfers", ttl=7 * 86400) or {}
        except Exception as e:      # a network blip: skip this wallet, say so
            per_wallet.append({"wallet": w, "skipped": f"{type(e).__name__}"})
            continue
        rows = [r["attributes"] for r in rows.get("data") or []]
        tr = transfers_from_coingecko(w, rows)
        contacts = build_contacts(tr)
        real = [c.address for c in contacts.values() if c.moved_value and not c.only_dust_in]
        n_pos = n_neg = 0
        for c in contacts.values():
            if c.address in twins3 and c.n_in:
                label = 1
            elif c.address not in known and (c.n_in > c.n_in_dust or any(float(x[2]) > 0.0001 for x in c.sent_to_it)):
                label = 0
            else:
                continue
            s = score_address(tr, c.address, graph=None)
            near = any(r != c.address and min(_shared(c.address, r)) >= 3 for r in real)
            rows_out.append({"wallet": w, "address": c.address, "label": label, "score": s["score"],
                             "level": s["level"], "near_match": near, "signals": sorted(s["signals"])})
            n_pos += label == 1
            n_neg += label == 0
        per_wallet.append({"wallet": w, "transfers": len(rows), "positives": n_pos, "negatives": n_neg})

    res = {"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "engine": "twinscore-1",
           "wallets": len(wallets), "transfers_read": sum(p.get("transfers", 0) for p in per_wallet), "skipped": sum("skipped" in p for p in per_wallet),
           "positives": sum(r["label"] == 1 for r in rows_out), "negatives": sum(r["label"] == 0 for r in rows_out),
           "near_match_negatives": sum(r["label"] == 0 and r["near_match"] for r in rows_out),
           "network_signal": "off", "label_rule": "positive = baited >= 3 wallets in the attack graph; "
           "negative = exchanged real value, unknown to the graph", "at": {}}
    for name, t in THRESHOLDS.items():
        tp = sum(r["label"] == 1 and r["score"] >= t for r in rows_out)
        fp = sum(r["label"] == 0 and r["score"] >= t for r in rows_out)
        tn = sum(r["label"] == 0 and r["score"] < t for r in rows_out)
        fn = sum(r["label"] == 1 and r["score"] < t for r in rows_out)
        res["at"][f"{name} (score >= {t})"] = rates(tp, fp, tn, fn)
    res["false_positives"] = [r for r in rows_out if r["label"] == 0 and r["score"] >= THRESHOLDS["suspicious"]][:20]
    res["false_negatives"] = [r for r in rows_out if r["label"] == 1 and r["score"] < THRESHOLDS["twin"]][:20]
    json.dump({"summary": res, "rows": rows_out, "per_wallet": per_wallet},
              open("data/eval_twinscore.json", "w"), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k not in ("false_positives", "false_negatives")}, indent=1))
    print("false positives (>=40):", [(r["address"][:6], r["score"], r["signals"]) for r in res["false_positives"]][:8])
    print("false negatives (<80):", [(r["address"][:6], r["score"], r["signals"]) for r in res["false_negatives"]][:8])


if __name__ == "__main__":
    main()
