from lookalike.guard import guard

ME, OTHER = "Me" + "1" * 42, "Ot" + "1" * 42
ANA, TWIN, NEW, PROG = "Ana" + "1" * 41, "Twn" + "1" * 41, "New" + "1" * 41, "Prg" + "1" * 41


def fake_check(tr, address, saved):
    if address == TWIN and tr == "hist-" + OTHER:
        return {"verdict": "fake", "imitates": ANA, "reason": "only ever sent dust", "twin_score": {"level": "twin"}}
    if address == ANA and tr == "hist-" + OTHER:
        return {"verdict": "known", "sent_to": 4, "twin_score": {"level": "clear"}}
    return {"verdict": "unknown", "twin_score": {"level": "clear"}}


def run(address, wallets=(ME, OTHER), **kw):
    return guard(address, list(wallets), {}, history=lambda w: "hist-" + w, check=fake_check,
                 names={OTHER: "Phantom"}, **kw)


def test_own_wallet_contact_and_unknown():
    assert run(ME)["kind"] == "own"
    c = run(ANA)
    assert c["kind"] == "contact" and c["level"] == "ok" and c["label"] == "Your contact · Phantom"
    assert run(NEW)["kind"] == "unknown"


def test_a_twin_names_the_contact_and_the_wallet_it_concerns():
    r = run(TWIN)
    assert r["level"] == "block" and r["wallet"] == OTHER and "a contact of your Phantom" in r["label"]


def test_a_known_twin_is_caught_with_no_wallet_at_all():
    r = run(NEW, wallets=(), known_twin=lambda a: {"imitates": ANA, "targets": 97} if a == NEW else None)
    assert r["kind"] == "known_twin" and r["level"] == "block" and "97 wallets" in r["detail"]


def test_a_program_is_not_a_person():
    r = run(PROG, contract=lambda a: {"program": True, "name": "Jupiter", "level": "clear", "reasons": []})
    assert r["kind"] == "program" and r["level"] == "info" and "Jupiter" in r["label"]
    assert run(PROG, contract=lambda a: {"program": True, "level": "suspicious", "reasons": []})["level"] == "warn"


def test_a_verified_contact_says_so():
    r = run(ANA, verified={ANA: "Ana"})
    assert r["kind"] == "verified" and r["label"] == "Verified · Ana"



def test_a_known_twin_wins_over_verified():
    from lookalike.guard import guard
    tw = "9b6fWUGrDdcN1dCmVfxY1sr69oy985eMgogeD7NHqn7J"
    r = guard(tw, wallets={}, contacts={}, history=None, check=None, verified={tw: "Bob"},
              known_twin=lambda a: {"imitates": "9b6fc49Jrwu3nRNBHw4vo4UuJy2QWKpqxKFtnEadqn7J", "targets": 9})
    assert r["kind"] == "known_twin" and r["level"] == "block"
