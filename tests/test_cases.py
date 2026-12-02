"""The Case history page claims Lookalike would have stopped each real loss. Prove it: run the detector on each
victim's on-chain history exactly as it stood before the first payment to the fake."""
import json
import pathlib
from datetime import datetime
from decimal import Decimal

import pytest

from lookalike.check import check_address
from lookalike.detect import Transfer

CASES = json.loads((pathlib.Path(__file__).parent.parent / "web" / "cases.json").read_text())["cases"]
SOL = "11111111111111111111111111111111"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"


def history(case):
    """The victim's transfers with the real and the fake address, strictly before `stop_at`."""
    out = []
    for e in case["timeline"]:
        if e["at"] >= case["stop_at"]:
            break
        token = e.get("token") or (SOL if e["symbol"] == "SOL" else USDT)
        direction, cp = {"real": ("out", case["real"]), "dust": ("in", case["fake"]),
                         "forged": ("out", case["fake"]), "test": ("out", case["fake"])}[e["kind"]]
        out.append(Transfer(direction, cp, token, e["symbol"], Decimal(e["amount"]),
                            datetime.fromisoformat(e["at"]), e["sig"]))
    return out


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_lookalike_would_have_stopped_it(case):
    v = check_address(history(case), case["fake"])
    assert v["verdict"] == "fake" and v["imitates"] == case["real"]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_real_address_stays_known(case):
    assert check_address(history(case), case["real"])["verdict"] == "known"


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_page_facts_match_the_timeline(case):
    loss = [e for e in case["timeline"] if e["kind"] == "loss"]
    assert len(loss) == 1 and loss[0]["amount"] == case["loss"]["amount"]
    assert case["real"][:4] == case["fake"][:4] and case["real"][-5:] == case["fake"][-5:]
    assert case["real"][4] != case["fake"][4] and case["real"][-6] != case["fake"][-6]
    assert [e["at"] for e in case["timeline"]] == sorted(e["at"] for e in case["timeline"])
