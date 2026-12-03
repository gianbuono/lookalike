import json
import pathlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from lookalike.detect import Transfer, find_lookalikes, transfers_from_coingecko

FIX = pathlib.Path(__file__).parent / "fixtures"
SOL = "11111111111111111111111111111111"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

REAL = "9b6fc49Jrwu3nRNBHw4vo4UuJy2QWKpqxKFtnEadqn7J"
FAKE = "9b6fWUGrDdcN1dCmVfxY1sr69oy985eMgogeD7NHqn7J"


def t(direction, cp, token=USDC, amount="100", minutes=0, symbol="USDC"):
    return Transfer(direction, cp, token, symbol, Decimal(amount), T0 + timedelta(minutes=minutes), "tx")


def dust(cp, minutes):
    return t("in", cp, token=SOL, amount="0.00001", minutes=minutes, symbol="SOL")


# --- the real case recorded on 2 Dec 2026 --------------------------------------------------------------------

def load_real():
    d = json.loads((FIX / "poisoned_wallet.json").read_text())
    return transfers_from_coingecko(d["wallet"], d["transfers"])


def test_real_case_finds_all_18_fakes():
    findings = [f for f in find_lookalikes(load_real()) if f.confidence == "high"]
    assert len(findings) == 18
    assert all(f.verdict == "fake" for f in findings)
    assert all(len(f.fakes) == 1 for f in findings)
    assert not any(f.victim for f in findings)  # this wallet only receives


def test_real_case_fakes_only_sent_dust_and_originals_moved_value():
    for f in find_lookalikes(load_real()):
        if f.confidence != "high":
            continue
        assert f.original.moved_value and not f.original.only_dust_in
        assert all(x.only_dust_in for x in f.fakes)


def test_real_case_bot_timing():
    delays = sorted(d for f in find_lookalikes(load_real()) if f.confidence == "high" for d in f.delays_s.values())
    fast = [d for d in delays if d < 300]
    assert len(fast) == 8
    assert min(fast) >= 133 and max(fast) <= 138
    assert all(d > 0 for d in delays)  # every fake appeared after its original


def test_real_case_known_pair():
    f = next(f for f in find_lookalikes(load_real()) if f.original and f.original.address == REAL)
    assert [x.address for x in f.fakes] == [FAKE]
    assert f.delays_s[FAKE] == 133


# --- rules on small synthetic histories --------------------------------------------------------------------

def test_victim_when_wallet_paid_the_fake():
    hist = [t("out", REAL, minutes=0), dust(FAKE, 2), t("out", FAKE, amount="1200", minutes=60 * 24 * 30)]
    (f,) = find_lookalikes(hist)
    assert f.verdict == "fake" and f.original.address == REAL and f.victim


def test_saved_contact_decides_even_without_dust_pattern():
    # The fake sent a believable token amount instead of dust; the saved contact settles it.
    hist = [t("out", REAL, minutes=0), t("in", FAKE, amount="5", minutes=2)]
    (f,) = find_lookalikes(hist, saved_contacts={REAL})
    assert f.verdict == "fake" and [x.address for x in f.fakes] == [FAKE]


def test_ask_when_two_lookalikes_both_moved_value():
    hist = [t("out", REAL, minutes=0), t("out", FAKE, minutes=5)]
    (f,) = find_lookalikes(hist)
    assert f.verdict == "ask" and f.original is None and len(f.members) == 2


def test_fake_seen_before_original_in_window_still_flagged():
    # The original's earlier history fell outside what we read; the fake's dust shows up first.
    hist = [dust(FAKE, 0), t("in", REAL, minutes=30)]
    (f,) = find_lookalikes(hist)
    assert f.verdict == "fake" and f.original.address == REAL
    assert f.delays_s[FAKE] < 0


def test_bait_tokens_count_as_dust():
    bait = "BaitMint1111111111111111111111111111111111"
    hist = [t("out", REAL, minutes=0), t("in", FAKE, token=bait, amount="1000000", minutes=2, symbol="FOO")]
    assert find_lookalikes(hist)[0].verdict == "ask"              # an unknown token: the person decides
    (f,) = find_lookalikes(hist, bait_tokens={bait})
    assert f.verdict == "fake" and [x.address for x in f.fakes] == [FAKE]
    # a copied symbol on another mint ("USDC" that isn't USDC) is bait on its own (QA round)
    spoof = [t("out", REAL, minutes=0), t("in", FAKE, token=bait, amount="1000000", minutes=2, symbol="USDC")]
    assert find_lookalikes(spoof)[0].verdict == "fake"


def test_three_plus_three_is_low_confidence():
    a = "9b6Xc49Jrwu3nRNBHw4vo4UuJy2QWKpqxKFtnEadqXn7J"
    b = "9b6YWUGrDdcN1dCmVfxY1sr69oy985eMgogeD7NHqYn7J"
    (f,) = find_lookalikes([t("out", a, minutes=0), dust(b, 2)])
    assert f.confidence == "low" and f.verdict == "fake"


def test_unrelated_addresses_produce_nothing():
    hist = [t("out", REAL, minutes=0), dust("Zzzz1111111111111111111111111111111111111zzz", 1)]
    assert find_lookalikes(hist) == []
