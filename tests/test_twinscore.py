import json
import pathlib

import pytest

from lookalike.detect import find_lookalikes, transfers_from_coingecko
from lookalike.twinscore import Graph, score_address, spoofs_symbol
from tests.test_cases import CASES, history

FIX = json.loads((pathlib.Path(__file__).parent / "fixtures" / "poisoned_wallet.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_real_losses_score_as_twins_before_the_money_left(case):
    s = score_address(history(case), case["fake"])
    assert s["level"] == "twin" and s["score"] >= 95 and s["imitates"] == case["real"]
    assert {"shape", "timing", "behaviour"} <= set(s["signals"])
    assert s["signals"]["timing"]["delay_s"] <= 15                 # planted seconds after the real payment
    assert score_address(history(case), case["real"])["level"] == "clear"


def test_forged_payment_is_its_own_signal():
    case = next(c for c in CASES if c["id"].startswith("cryptocom"))
    s = score_address(history(case), case["fake"])
    assert "forgery" in s["signals"] and any("SՕԼ" in r and "SOL" in r for r in s["reasons"])


def test_every_fake_in_the_example_wallet_scores_high_and_the_originals_low():
    tr = transfers_from_coingecko(FIX["wallet"], FIX["transfers"])
    findings = [f for f in find_lookalikes(tr) if f.verdict == "fake"]
    fakes = [x.address for f in findings for x in f.fakes]
    assert len(fakes) == 24
    assert all(score_address(tr, a)["score"] >= 80 for a in fakes)
    assert all(score_address(tr, f.original.address)["level"] == "clear" for f in findings)


def test_network_alone_raises_a_flag_with_its_reason():
    funder = "7TgUg5Uv3nbJtMazuiZR8mmWbbnx7J4p9oaxvRQ8VLoY"
    s = score_address([], funder, graph=Graph(funders={funder}))
    assert s["level"] == "suspicious" and "attacker" in s["reasons"][0]
    twin = "2NW78CbDRFdNGBvqzFMfcogEwgqn95kWHcQv2wVdP8rn"
    assert score_address([], twin, graph=Graph(twins={twin: 12}))["signals"]["network"]["baited"] == 12


def test_a_new_address_is_unknown_never_clear_and_a_saved_contact_is_clear():
    s = score_address([], "9xTV94SRKfq3o5VHJYRyhTK5SWrUQLDja1eoKtHX3hLD")
    assert s["level"] == "unknown" and "nothing to judge" in s["reasons"][0]
    case = CASES[0]
    assert score_address(history(case), case["fake"], saved_contacts={case["fake"]})["level"] == "clear"


def test_spoofed_symbols():
    assert spoofs_symbol("SՕԼ") == "SOL" and spoofs_symbol("USDС") == "USDC"     # Armenian, Cyrillic
    assert spoofs_symbol("SOL") is None and spoofs_symbol("ПРИВЕТ") is None and spoofs_symbol(None) is None


def test_results_carry_evidence_links_and_the_engine_version():
    case = CASES[0]
    s = score_address(history(case), case["fake"])
    assert s["engine"] == "twinscore-2"
    txs = {e["tx"] for e in s["evidence"]}
    # the twin first appeared on 16 Oct: the real payment at 11:44:39 and its dust 9 s later
    first = {e["sig"] for e in case["timeline"] if e["at"] in ("2025-10-16T11:44:39+00:00", "2025-10-16T11:44:48+00:00")}
    assert txs == first


def test_correlated_signals_are_capped():
    case = CASES[0]
    s = score_address(history(case), case["fake"])
    assert sum(s["signals"][k]["points"] for k in ("shape", "timing", "behaviour")) > 7.0
    assert s["score"] <= 99                          # capped: they describe one planting event


def test_an_unavailable_graph_is_reported_not_silently_skipped():
    case = CASES[0]
    assert score_address(history(case), case["fake"])["not_checked"] == []
    s = score_address(history(case), case["fake"], graph=Graph(available=False))
    assert s["not_checked"] and "attack graph" in s["not_checked"][0]
