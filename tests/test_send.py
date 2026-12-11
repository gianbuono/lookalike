from lookalike.send import prepare, solana_pay_url
from tests.test_detect import FAKE, REAL, dust, t

SENDER = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
OK_SIM = lambda tx, watch: {"ok": True, "error": None}
FAIL_SIM = lambda tx, watch: {"ok": False, "error": "Not enough SOL to cover this amount plus the network fee."}
MINT_INFO = lambda m: (6, "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
HISTORY = [t("out", REAL, minutes=0), dust(FAKE, 2)]


def levels(r):
    return {c["name"]: c["level"] for c in r["checks"]}


def test_known_contact_sol_ok_and_signable():
    r = prepare(SENDER, REAL, "0.5", None, history=HISTORY, simulate=OK_SIM)
    assert r["status"] == "ok" and levels(r) == {"recipient": "ok", "token": "ok", "simulation": "ok"}
    assert r["transaction"] and r["solana_pay"].startswith(f"solana:{REAL}?amount=0.5")


def test_fake_recipient_is_blocked_and_not_signable():
    r = prepare(SENDER, FAKE, "0.5", None, history=HISTORY, simulate=OK_SIM)
    assert r["status"] == "blocked" and levels(r)["recipient"] == "block"
    assert r["transaction"] is None and r["solana_pay"] is None
    assert REAL[:4] in r["checks"][0]["detail"]


def test_fake_recipient_can_be_overridden_on_purpose():
    r = prepare(SENDER, FAKE, "0.5", None, history=HISTORY, simulate=OK_SIM, acknowledge=True)
    assert r["status"] == "blocked" and r["transaction"]


def test_failing_simulation_is_never_signable():
    r = prepare(SENDER, REAL, "99999", None, history=HISTORY, simulate=FAIL_SIM, acknowledge=True)
    assert levels(r)["simulation"] == "block" and r["transaction"] is None


def test_unknown_recipient_warns():
    other = "D1XkpG4C34xGrtwiEDL6evUBVRwy8U2PwmjV73Dp2vyt"  # valid, unrelated to HISTORY
    r = prepare(SENDER, other, "0.5", None, history=HISTORY, simulate=OK_SIM)
    assert r["status"] == "warn" and levels(r)["recipient"] == "warn" and r["transaction"]


def test_token_send_mentions_new_account_cost():
    r = prepare(SENDER, REAL, "10", USDC, history=HISTORY, symbol="USDC", mint_info=MINT_INFO,
                token_verdict={"verdict": "REAL", "reason": "listed on CoinGecko as usd-coin"},
                simulate=OK_SIM, recipient_account_exists=lambda a: False)
    sim = next(c for c in r["checks"] if c["name"] == "simulation")
    assert r["status"] == "ok" and "0.00203928" in sim["detail"] and r["raw"] == 10_000_000
    assert f"spl-token={USDC}" in r["solana_pay"]


def test_impersonator_token_warns():
    r = prepare(SENDER, REAL, "10", USDC, history=HISTORY, symbol="CLAUDIA", mint_info=MINT_INFO,
                token_verdict={"verdict": "IMPERSONATOR", "reason": "uses the symbol of Claudia"},
                simulate=OK_SIM)
    assert levels(r)["token"] == "warn" and r["status"] == "warn"


def test_solana_pay_amount_never_in_scientific_notation():
    assert "amount=1000&" in solana_pay_url(REAL, "1000", None)
    assert "amount=0.000001&" in solana_pay_url(REAL, "0.0000010", None)


def test_solana_pay_url_encoding():
    u = solana_pay_url(REAL, "1.50", None, message="Checked by Lookalike")
    assert u == f"solana:{REAL}?amount=1.5&label=Lookalike&message=Checked%20by%20Lookalike"


def test_an_unverified_token_warns_instead_of_failing():
    from lookalike.send import token_check
    c = token_check("SomeMint111111111111111111111111111111111111", "token", {"verdict": "UNVERIFIED"})
    assert c["level"] == "warn" and "Couldn't verify" in c["title"]



def test_a_token_account_or_program_is_never_a_payment_destination():
    # QA round: sending to a token account's address passed every check, and the tokens were lost for good
    from lookalike.send import destination_check
    assert destination_check({"owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"})["level"] == "block"
    assert destination_check({"owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"})["level"] == "block"
    assert destination_check({"owner": "BPFLoaderUpgradeab1e11111111111111111111111", "executable": True})["level"] == "block"
    assert destination_check({"owner": "SMPLecH534NA9acpos4G6x7uf3LWbCAwZQE9e8ZekMu"})["level"] == "warn"   # a vault
    assert destination_check({"owner": "11111111111111111111111111111111"}) is None                      # a wallet
    assert destination_check(None) is None                                                              # a new address


def test_known_twin_blocks_the_send():
    from lookalike.send import recipient_check
    twin = "Zzzz1111111111111111111111111111111111111zzz"
    c = recipient_check([], twin, [], known_twin=lambda a: {"imitates": "Zzzz2222222222222222222222222222222222222zzz", "targets": 3})
    assert c["level"] == "block" and c["title"] == "This is a known twin" and "3 wallets" in c["detail"]
