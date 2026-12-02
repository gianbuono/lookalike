from lookalike.check import check_address
from tests.test_detect import FAKE, REAL, dust, load_real, t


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
