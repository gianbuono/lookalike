import pytest
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction

from lookalike import sweep
from lookalike.solana_tx import TOKEN_PROGRAM, SendError, ata

SRC, DEST = str(Keypair().pubkey()), str(Keypair().pubkey())


def acct(mint=None, amount="0", decimals=6, state="initialized", close_authority=None, withheld=0, own=True):
    mint = mint or str(Keypair().pubkey())
    addr = str(ata(Pubkey.from_string(SRC), Pubkey.from_string(mint))) if own else str(Keypair().pubkey())
    return {"address": addr, "mint": mint, "program": str(TOKEN_PROGRAM), "amount": amount,
            "ui_amount": str(int(amount) / 10 ** decimals), "decimals": decimals, "lamports": 2_039_280,
            "state": state, "close_authority": close_authority, "withheld": withheld}


def test_plan_picks_a_sensible_default_per_coin():
    small, big, held, unlisted, fake = (acct(amount="5000000") for _ in range(5))
    empty, frozen = acct(), acct(amount="1", state="frozen")
    holdings = {small["mint"]: {"symbol": "WIF", "value_usd": 3.2, "verdict": "REAL"},
                big["mint"]: {"symbol": "JUP", "value_usd": 250.0, "verdict": "REAL"},
                held["mint"]: {"symbol": "BONK", "value_usd": 0.4, "verdict": "REAL"},
                unlisted["mint"]: {"symbol": "ZZZ", "value_usd": None, "verdict": "UNKNOWN"},
                fake["mint"]: {"symbol": "USDC", "value_usd": None, "verdict": "IMPERSONATOR"}}
    p = sweep.plan(SRC, [small, big, held, unlisted, fake, empty, frozen], holdings, {fake["mint"]},
                   {held["mint"]}, 10_000_000)
    act = {i["symbol"]: i["action"] for i in p["items"]}
    assert act == {"WIF": "swap", "JUP": "move", "BONK": "move", "ZZZ": "leave", "USDC": "burn"}
    assert [i["symbol"] for i in p["items"]][0] == "WIF"                       # swaps first
    assert p["empties"] == {"count": 1, "lamports": 2_039_280}
    assert len(p["stuck"]) == 1 and "froze" in p["stuck"][0]["reason"]
    assert next(i for i in p["items"] if i["symbol"] == "USDC")["options"] == ["burn", "leave"]   # fakes never move


def test_accounts_step_moves_burns_and_closes_to_the_right_places():
    coin, fake, empty = acct(amount="7000000"), acct(amount="1"), acct()
    tx, done, left = sweep.build_accounts_step(SRC, DEST, [coin, fake, empty], {fake["mint"]}, move={coin["mint"]},
                                               burn={fake["mint"]}, cu_price=100_000)
    assert left == 0 and sorted(d["op"] for d in done) == ["burn", "close", "move"]
    keys = [str(k) for k in tx.message.account_keys]
    assert keys[0] == SRC                                                       # the old wallet pays and signs
    assert str(ata(Pubkey.from_string(DEST), Pubkey.from_string(coin["mint"]))) in keys   # the coin goes to main
    assert len(bytes(tx)) <= sweep.MAX_TX_BYTES
    VersionedTransaction.from_bytes(bytes(tx))


def test_accounts_step_splits_when_too_big_and_respects_leave():
    many = [acct(amount="1000") for _ in range(30)]
    tx, done, left = sweep.build_accounts_step(SRC, DEST, many, set(), move={a["mint"] for a in many}, cu_price=100_000)
    assert 0 < len(done) < 30 and left == 30 - len(done) and len(bytes(tx)) <= sweep.MAX_TX_BYTES


def test_accounts_step_moves_and_burns_only_what_was_chosen():
    chosen, other, fake, empty = acct(amount="5"), acct(amount="5"), acct(amount="5"), acct()
    tx, done, left = sweep.build_accounts_step(SRC, DEST, [chosen, other, fake, empty], {fake["mint"]},
                                               move={chosen["mint"], fake["mint"]}, burn={other["mint"]})
    # the unchosen coin stays, a fake is never moved, a real coin is never burned; empties always close
    assert sorted((d["op"], d["mint"]) for d in done) == sorted([("move", chosen["mint"]), ("close", empty["mint"])])


def test_accounts_step_skips_stuck_and_non_associated_accounts():
    tx, done, left = sweep.build_accounts_step(
        SRC, DEST, [acct(amount="5", state="frozen"), acct(amount="5", own=False)], set())
    assert tx is None and done == [] and left == 0
    # an empty account holding Token-2022 fees is harvested, then closed
    tx, done, _ = sweep.build_accounts_step(SRC, DEST, [acct(withheld=3)], set())
    assert [d["op"] for d in done] == ["close"] and [bytes(i.data)[:2] for i in tx.message.instructions] == [bytes([26, 4]), bytes([9])]


def test_sol_step_leaves_exactly_zero():
    price = 150_000
    fee = sweep.sol_fee(price)
    assert fee == 5_000 + 300                                                   # 2,000 CU x 0.15 lamports
    tx, amount, f = sweep.build_sol_step(SRC, DEST, 12_345_678, cu_price=price)
    assert f == fee and amount + fee == 12_345_678
    assert sweep.sol_fee(1) == 5_001                                            # the priority fee rounds up
    assert sweep.build_sol_step(SRC, DEST, 4_000, cu_price=price)[0] is None    # not enough for the fee


def test_never_sweeps_into_itself():
    with pytest.raises(SendError):
        sweep.build_sol_step(SRC, SRC, 10_000_000)
    with pytest.raises(SendError):
        sweep.build_accounts_step(SRC, SRC, [acct()], set())


def test_sol_step_keeps_room_when_the_wallet_may_change_the_fee():
    price = 150_000
    tx, amount, fee = sweep.build_sol_step(SRC, DEST, 12_345_678, cu_price=price, exact=False)
    kept = 12_345_678 - amount - fee
    assert kept == sweep.KEEP_LAMPORTS and kept > sweep.RENT_MIN     # valid whatever fee the wallet adds, up to ~0.0001
    assert sweep.build_sol_step(SRC, DEST, 1_000_000, cu_price=price, exact=False)[0] is None   # too little to bother


def test_unlisted_tokens_are_shown_left_by_default_and_burnable_only_without_value():
    junk, priced = acct(amount="9"), acct(amount="9")
    cheap = acct(amount="9")
    holdings = {junk["mint"]: {"symbol": "CATWIFI", "value_usd": None, "verdict": "UNKNOWN"},
                priced["mint"]: {"symbol": "NEW", "value_usd": 4.0, "verdict": "UNKNOWN"},
                cheap["mint"]: {"symbol": "TINY", "value_usd": 0.056, "verdict": "UNKNOWN"}}
    p = sweep.plan(SRC, [junk, priced, cheap], holdings, set(), set(), 0, sells=lambda m, raw: True)
    opts = {i["symbol"]: (i["action"], i["options"]) for i in p["items"]}
    assert opts["CATWIFI"] == ("leave", ["leave", "move", "burn"])                 # no value: no swap, burnable
    assert opts["NEW"] == ("leave", ["leave", "swap", "move"])                    # worth $1+: never burnable
    assert opts["TINY"] == ("leave", ["leave", "swap", "move", "burn"])
    nv = sweep.burnable_unlisted(holdings)
    tx, done, _ = sweep.build_accounts_step(SRC, DEST, [junk, priced], set(), burn={junk["mint"], priced["mint"]},
                                            no_value=nv)
    assert [(d["op"], d["mint"]) for d in done] == [("burn", junk["mint"])]      # a token worth $1+ is never burned


def test_crumbs_a_swap_leaves_are_burned_so_the_account_closes():
    rest, real = acct(amount="190", decimals=2), acct(amount="500000000", decimals=6)
    rest["ui_amount"], real["ui_amount"] = "1.9", "500"
    held = {rest["mint"]: {"verdict": "REAL", "price_usd": 1e-8}, real["mint"]: {"verdict": "REAL", "price_usd": 0.5}}
    dust = sweep.crumbs([rest, real], held)
    assert dust == {rest["mint"]}                                                 # 1.9 x $0.00000001: a crumb
    tx, done, _ = sweep.build_accounts_step(SRC, DEST, [rest, real], set(), move={rest["mint"], real["mint"]},
                                            burn={rest["mint"], real["mint"]}, no_value=dust)
    assert sorted(d["op"] for d in done) == ["burn", "move"]                      # crumbs burned, the real balance moved
    assert next(d for d in done if d["op"] == "burn")["mint"] == rest["mint"]


def test_closes_and_burns_come_before_moves():
    coin, empty = acct(amount="5"), acct()
    tx, done, _ = sweep.build_accounts_step(SRC, DEST, [coin, empty], set(), move={coin["mint"]})
    assert [d["op"] for d in done] == ["close", "move"]


def test_unlisted_token_without_a_market_is_not_offered_a_swap():
    nomarket = acct(amount="3200000000", decimals=5)
    holdings = {nomarket["mint"]: {"symbol": "-", "value_usd": 0.056, "verdict": "UNKNOWN", "liquidity_usd": 803.0}}
    it = sweep.plan(SRC, [nomarket], holdings, set(), set(), 0, sells=lambda m, raw: False)["items"][0]
    assert it["sellable"] is False and it["options"] == ["leave", "move", "burn"]      # a pool alone isn't a market


def test_crumbs_of_a_real_coin_default_to_burn():
    crumb = acct(amount="190", decimals=2)
    it = sweep.plan(SRC, [crumb], {crumb["mint"]: {"symbol": "$CWIF", "value_usd": 0.0, "verdict": "REAL"}},
                    set(), set(), 0)["items"][0]
    assert it["action"] == "burn" and it["options"][0] == "burn"



def test_a_fake_that_still_sells_defaults_to_swap_not_burn():
    f = acct(amount="9")
    it = sweep.plan(SRC, [f], {f["mint"]: {"symbol": "X", "value_usd": None, "verdict": "BAIT"}}, {f["mint"]}, set(), 0,
                    sells=lambda m, raw: True)["items"][0]
    assert it["action"] == "swap" and "burn" in it["options"]



def test_sweep_amounts_come_from_raw_units_not_the_display_string():
    a = acct(amount="1234567", decimals=6)
    a["ui_amount"] = "1.30000"                 # a Token-2022 multiplier: the display string isn't raw / 10^6
    it = sweep.plan(SRC, [a], {a["mint"]: {"symbol": "X", "value_usd": 5.0, "verdict": "REAL"}}, set(), set(), 0)["items"][0]
    assert it["ui_amount"] == "1.234567"
