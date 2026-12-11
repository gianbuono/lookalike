from lookalike.check import check_address
from tests.test_detect import FAKE, REAL, SOL, dust, load_real, t


def test_known_contact():
    assert check_address([t("out", REAL)], REAL)["verdict"] == "known"


def test_planted_fake_from_history():
    r = check_address([t("out", REAL), dust(FAKE, 2)], FAKE)
    assert r["verdict"] == "fake" and r["imitates"] == REAL and r["delay_s"] == 120


def test_fake_never_seen_before_still_caught_by_shape():
    # Someone emails you this address; it's not in your history but copies a real contact's ends.
    r = check_address([t("out", REAL)], FAKE)
    assert r["verdict"] == "fake" and r["imitates"] == REAL and r["confidence"] == "high"


def test_saved_contact_without_history():
    assert check_address([], FAKE, saved_contacts={REAL})["verdict"] == "fake"


def test_unknown():
    assert check_address([t("out", REAL)], "Zzzz1111111111111111111111111111111111111zzz")["verdict"] == "unknown"


def test_real_case_pair():
    r = check_address(load_real(), FAKE)
    assert r["verdict"] == "fake" and r["imitates"] == REAL and r["delay_s"] == 133



def test_forged_outbound_entries_never_make_a_twin_a_known_contact():
    # QA round: 'payments' in a look-alike-letter token (SՕԼ) are forged entries, not dealings
    hist = [t("out", REAL), dust(FAKE, 2), t("out", FAKE, token="FakeSoL1111111111111111111111111111111111111",
                                              amount="10", minutes=3, symbol="SՕԼ")]
    r = check_address(hist, FAKE)
    assert r["verdict"] == "fake" and r["imitates"] == REAL


def test_a_fake_mint_usdc_airdrop_is_bait_not_value():
    hist = [t("out", REAL), t("in", FAKE, token="FakeUSDC111111111111111111111111111111111111", amount="5",
                              minutes=2, symbol="USDC")]
    r = check_address(hist, FAKE)
    assert r["verdict"] == "fake" and r["imitates"] == REAL


def test_a_contact_you_saved_stays_known():
    assert check_address([t("out", REAL)], REAL, saved_contacts={REAL})["verdict"] == "known"



def test_a_twin_saved_through_a_signature_is_still_the_twin():
    # QA round: a poisoner can sign a payment request or a proof for the twin; saving it must not invert detection
    from lookalike.detect import find_lookalikes
    hist = [t("out", REAL), dust(FAKE, 2)]
    r = check_address(hist, FAKE, saved_contacts={FAKE})
    assert r["verdict"] == "fake" and r["imitates"] == REAL
    assert check_address(hist, REAL, saved_contacts={FAKE})["verdict"] == "known"
    assert find_lookalikes(hist, saved_contacts={FAKE})[0].verdict == "ask"



def test_a_dust_only_sender_whose_contact_is_older_than_the_history_is_flagged():
    # QA round: the real contact's payment is outside the transfers read; the twin used to read as "never dealt with"
    from lookalike.send import recipient_check
    r = recipient_check([dust(FAKE, 2)], FAKE, ())
    assert r["level"] == "warn" and r["title"] == "It only ever sent you dust"



def test_a_twin_that_sends_a_little_more_than_dust_is_never_a_known_contact():
    # Claims review (medium): 0.0002 SOL is above the dust line, so both looked like contacts and the twin was "known"
    from lookalike.send import recipient_check
    hist = [t("out", REAL), t("in", FAKE, token=SOL, amount="0.0002", minutes=2, symbol="SOL")]
    r = check_address(hist, FAKE)
    assert r["verdict"] == "unknown" and r["lookalike_of"] == [REAL]
    assert recipient_check(hist, FAKE, ())["level"] == "warn"


# The tracker's memory: a twin it caught stays a fake after it has left this wallet's recent history.
OLD = "Zzzz1111111111111111111111111111111111111zzz"
KNOWN = {OLD: {"imitates": "Zzzz2222222222222222222222222222222222222zzz", "targets": 12}}


def test_known_twin_out_of_history_is_fake():
    r = check_address([t("out", REAL)], OLD, known_twin=KNOWN.get)
    assert r["verdict"] == "fake" and r["known_twin"] and r["imitates"] == KNOWN[OLD]["imitates"]
    assert "12 wallets" in r["reason"]


def test_known_twin_even_if_saved_or_paid():
    assert check_address([t("out", OLD)], OLD, saved_contacts={OLD}, known_twin=KNOWN.get)["verdict"] == "fake"


def test_not_a_known_twin_stays_unknown():
    assert check_address([t("out", REAL)], OLD, known_twin=lambda a: None)["verdict"] == "unknown"


def test_history_fake_keeps_its_own_reason():
    r = check_address([t("out", REAL), dust(FAKE, 2)], FAKE, known_twin=lambda a: {"imitates": "x", "targets": 1})
    assert r["imitates"] == REAL and not r.get("known_twin")
