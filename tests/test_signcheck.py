import base64

import pytest
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

from lookalike import signcheck
from lookalike.signcheck import LinkError, check, parse_link, resolve, transfer_request
from lookalike.solana_tx import TOKEN_PROGRAM

SYSTEM = "11111111111111111111111111111111"
TOKEN = str(TOKEN_PROGRAM)
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
OWNER = Keypair().pubkey()
FRIEND, THIEF = Keypair().pubkey(), Keypair().pubkey()          # wallets: on the curve
ACCT = Pubkey.new_unique()                                       # the owner's USDC account
MYSTERY = Pubkey.new_unique()                                    # a program nobody knows


def b64(*ixs):
    msg = MessageV0.try_compile(OWNER, list(ixs), [], Hash.default())
    return base64.b64encode(bytes(VersionedTransaction.populate(msg, [Signature.default()]))).decode()


def wallet(lamports):
    return {"lamports": lamports, "owner": SYSTEM, "data": ["", "base64"]}


def usdc_account(owner, amount, delegate=None):
    info = {"mint": USDC, "owner": str(owner), "tokenAmount": {"amount": str(amount), "decimals": 6}}
    if delegate:
        info["delegate"] = str(delegate)
    return {"lamports": 2_039_280, "owner": TOKEN, "data": {"parsed": {"type": "account", "info": info}}}


def run(tx, before, after, sim_ok=True, recipient=None):
    """check() with the chain faked: `before`/`after` map address -> account (missing = doesn't exist)."""
    def get_accounts(keys):
        return [before.get(k) for k in keys]

    def simulate(tx_b64, watch):
        return {"ok": sim_ok, "error": None if sim_ok else "Not enough SOL.",
                "accounts_after": [after.get(k) for k in watch]}
    rc = recipient or (lambda a: {"name": "recipient", "level": "ok", "title": "Known recipient", "detail": ""})
    return check(tx, str(OWNER), lookup_table=lambda a: [], get_accounts=get_accounts, simulate=simulate,
                 recipient_check=rc, token_names=lambda mints: {})


def levels(r):
    return {c["name"]: c["level"] for c in r["checks"]}


def test_a_clean_transfer_to_a_known_contact_passes():
    tx = b64(transfer(TransferParams(from_pubkey=OWNER, to_pubkey=FRIEND, lamports=10**9)))
    r = run(tx, {str(OWNER): wallet(5 * 10**9), str(FRIEND): wallet(10**9)},
            {str(OWNER): wallet(4 * 10**9 - 5000), str(FRIEND): wallet(2 * 10**9)})
    assert r["status"] == "ok" and r["summary"] == "No known threat in the checks performed."
    assert r["changes"] == [{"mint": "SOL", "symbol": "SOL", "amount": "-1", "usd": None}] and r["fee_sol"] == "0.000005"
    assert levels(r) == {"changes": "ok", "control": "ok", "programs": "ok", "recipient": "ok"}
    assert "1 SOL" in [c for c in r["checks"] if c["name"] == "recipient"][0]["title"]


def test_sol_sent_to_a_twin_is_blocked_through_the_twin_score():
    tx = b64(transfer(TransferParams(from_pubkey=OWNER, to_pubkey=THIEF, lamports=10**9)))
    twin = lambda a: {"name": "recipient", "level": "block", "title": "This is a fake address", "detail": "x"}
    r = run(tx, {str(OWNER): wallet(5 * 10**9)}, {str(OWNER): wallet(4 * 10**9), str(THIEF): wallet(10**9)}, recipient=twin)
    assert r["status"] == "blocked" and "fake address" in r["summary"]


def test_an_injected_approve_blocks():
    approve = Instruction(TOKEN_PROGRAM, bytes([4]) + (10**9).to_bytes(8, "little"),
                          [AccountMeta(ACCT, False, True), AccountMeta(THIEF, False, False), AccountMeta(OWNER, True, False)])
    r = run(b64(approve), {str(OWNER): wallet(10**9), str(ACCT): usdc_account(OWNER, 500)},
            {str(OWNER): wallet(10**9 - 5000), str(ACCT): usdc_account(OWNER, 500, delegate=THIEF)})
    assert r["status"] == "blocked" and levels(r)["control"] == "block"
    detail = [c for c in r["checks"] if c["name"] == "control"][0]["detail"]
    assert detail.count("permission to move") == 1 and "your USDC" in detail


def test_a_delegate_set_deep_inside_an_unknown_program_is_caught_by_the_simulation():
    hidden = Instruction(MYSTERY, bytes([7]), [AccountMeta(OWNER, True, True), AccountMeta(ACCT, False, True)])
    r = run(b64(hidden), {str(OWNER): wallet(10**9), str(ACCT): usdc_account(OWNER, 500)},
            {str(OWNER): wallet(10**9 - 5000), str(ACCT): usdc_account(OWNER, 500, delegate=THIEF)})
    assert r["status"] == "blocked" and levels(r)["programs"] == "warn"
    assert "unknown program" in r["programs"][0]


def test_an_unknown_program_that_changes_nothing_is_still_not_passed():
    r = run(b64(Instruction(MYSTERY, bytes([1]), [AccountMeta(OWNER, True, True)])),
            {str(OWNER): wallet(10**9)}, {str(OWNER): wallet(10**9 - 5000)})
    assert r["status"] == "warn" and levels(r)["programs"] == "warn"
    assert r["changes"] == [] and "Nothing leaves or arrives" in r["checks"][0]["detail"]


def test_usdc_drained_to_another_wallet_shows_what_leaves_and_who_gets_it():
    thief_acct = Pubkey.new_unique()
    move = Instruction(TOKEN_PROGRAM, bytes([3]) + (400).to_bytes(8, "little"),
                       [AccountMeta(ACCT, False, True), AccountMeta(thief_acct, False, True), AccountMeta(OWNER, True, False)])
    seen = []
    r = run(b64(move), {str(OWNER): wallet(10**9), str(ACCT): usdc_account(OWNER, 500_000_000),
                        str(thief_acct): usdc_account(THIEF, 0)},
            {str(OWNER): wallet(10**9 - 5000), str(ACCT): usdc_account(OWNER, 100_000_000),
             str(thief_acct): usdc_account(THIEF, 400_000_000)},
            recipient=lambda a: seen.append(a) or {"name": "recipient", "level": "warn", "title": "New address", "detail": ""})
    assert seen == [str(THIEF)] and {"mint": USDC, "symbol": "USDC", "amount": "-400", "usd": None} in r["changes"]
    assert "400 USDC" in r["checks"][0]["detail"] and r["status"] == "warn"


def test_a_durable_nonce_warns():
    nonce_acct = Pubkey.new_unique()
    advance = Instruction(Pubkey.from_string(SYSTEM), (4).to_bytes(4, "little"),
                          [AccountMeta(nonce_acct, False, True),
                           AccountMeta(Pubkey.from_string("SysvarRecentB1ockHashes11111111111111111111"), False, False),
                           AccountMeta(OWNER, True, False)])
    tx = b64(advance, transfer(TransferParams(from_pubkey=OWNER, to_pubkey=FRIEND, lamports=1000)))
    r = run(tx, {str(OWNER): wallet(10**9)}, {str(OWNER): wallet(10**9 - 6000), str(FRIEND): wallet(1000)})
    assert levels(r)["nonce"] == "warn" and r["status"] == "warn"


def test_a_failing_simulation_or_garbage_is_never_a_pass():
    tx = b64(transfer(TransferParams(from_pubkey=OWNER, to_pubkey=FRIEND, lamports=10**12)))
    r = run(tx, {str(OWNER): wallet(10**9)}, {}, sim_ok=False)
    assert r["status"] == "warn" and levels(r)["simulation"] == "warn"
    assert run("bm90IGEgdHJhbnNhY3Rpb24=", {}, {})["status"] == "unverified"


def test_a_wallet_that_isnt_asked_to_sign_is_told_so():
    other = Keypair().pubkey()
    tx = b64(transfer(TransferParams(from_pubkey=OWNER, to_pubkey=FRIEND, lamports=1)))
    r = check(tx, str(other), lookup_table=lambda a: [], get_accounts=lambda k: [None] * len(k),
              simulate=lambda t, w: {"ok": True, "accounts_after": [None] * len(w)})
    assert levels(r)["signer"] == "warn"


# -- links ----------------------------------------------------------------------------------------------------
def test_link_forms():
    assert parse_link(f"solana:{FRIEND}?amount=1.5&spl-token={USDC}&label=Ana")[1]["amount"] == "1.5"
    assert parse_link("solana:https%3A%2F%2Fpay.example.com%2Ftx%3Fid%3D1") == ("request", "https://pay.example.com/tx?id=1")
    assert parse_link("solana-action:https://act.example.com/donate") == ("action", "https://act.example.com/donate")
    assert parse_link("https://dial.to/?action=solana-action%3Ahttps%3A%2F%2Fact.example.com%2Fd") == \
        ("action", "https://act.example.com/d")
    with pytest.raises(LinkError):
        parse_link("solana:notanaddress")
    with pytest.raises(LinkError):
        parse_link("http://example.com")


def test_a_blink_with_one_action_is_resolved_to_its_transaction_and_many_actions_ask_for_a_choice():
    calls = []

    def fake(method, url, body=None):
        calls.append((method, url, body))
        if url.endswith("/one") and method == "GET":
            return {"title": "Donate", "label": "Donate 1 SOL"}
        if url.endswith("/many"):
            return {"title": "Tip", "links": {"actions": [{"label": "0.1", "href": "/tip?a=0.1"},
                                                          {"label": "Custom", "href": "/tip?a={amount}",
                                                           "parameters": [{"name": "amount"}]}]}}
        return {"transaction": "TX", "message": "thanks"}
    one = resolve("solana-action:https://act.example.com/one", str(OWNER), fetch=fake)
    assert one["transaction"] == "TX" and calls[-1] == ("POST", "https://act.example.com/one", {"account": str(OWNER)})
    many = resolve("https://act.example.com/many", str(OWNER), fetch=fake)
    assert "transaction" not in many and [a["href"] for a in many["actions"]] == \
        ["https://act.example.com/tip?a=0.1", "https://act.example.com/tip?a={amount}"]
    picked = resolve(None, str(OWNER), action="https://act.example.com/tip?a=0.1", fetch=fake)
    assert picked["transaction"] == "TX"


def test_links_to_private_addresses_are_never_fetched(monkeypatch):
    monkeypatch.setattr(signcheck.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("10.0.0.5", 443))])
    with pytest.raises(LinkError, match="private"):
        signcheck.fetch("GET", "https://internal.example.com/x")
    with pytest.raises(LinkError, match="https"):
        signcheck.fetch("GET", "http://example.com/x")
    with pytest.raises(LinkError, match="port"):
        signcheck.fetch("GET", "https://example.com:8000/x")


def test_a_solana_pay_transfer_request_checks_who_and_what():
    fields = parse_link(f"solana:{THIEF}?amount=20&spl-token={USDC}&label=Shop")[1]
    r = transfer_request(fields, str(OWNER),
                         recipient_check=lambda a: {"name": "recipient", "level": "block", "title": "This is a fake address", "detail": ""},
                         token_check=lambda m: {"name": "token", "level": "ok", "title": "Real USDC", "detail": ""})
    assert r["status"] == "blocked" and "20 USDC" in r["checks"][0]["detail"]


def test_each_unknown_program_gets_its_contract_check():
    seen = []

    def contract(pid):
        seen.append(pid)
        return {"name": "contract", "level": "warn", "title": "x: a brand-new program one key can change",
                "detail": "", "contract": {"address": pid}}
    tx = b64(Instruction(MYSTERY, bytes([1]), [AccountMeta(OWNER, True, True)]))
    r = check(tx, str(OWNER), lookup_table=lambda a: [], get_accounts=lambda k: [wallet(10**9)] + [None] * (len(k) - 1),
              simulate=lambda t, w: {"ok": True, "accounts_after": [wallet(10**9 - 5000)] + [None] * (len(w) - 1)},
              contract=contract)
    assert seen == [str(MYSTERY)] and levels(r)["contract"] == "warn" and "programs" not in levels(r)


# -- CoinGecko on every change: dollars, the token that arrives, and its market ---------------------------------
MEME = str(Pubkey.new_unique())


def meme_account(owner, amount):
    info = {"mint": MEME, "owner": str(owner), "tokenAmount": {"amount": str(amount), "decimals": 6}}
    return {"lamports": 2_039_280, "owner": TOKEN, "data": {"parsed": {"type": "account", "info": info}}}


def buy(verdict="REAL", pools=None, meme_price=0.001, got=1_000_000_000):
    """Pay 1 SOL, get `got` base units of MEME, with CoinGecko faked."""
    mine = Pubkey.new_unique()
    tx = b64(Instruction(MYSTERY, bytes([1]), [AccountMeta(OWNER, True, True), AccountMeta(mine, False, True)]))
    before = {str(OWNER): wallet(5 * 10**9)}
    after = {str(OWNER): wallet(4 * 10**9 - 5000), str(mine): meme_account(OWNER, got)}
    return check(tx, str(OWNER), lookup_table=lambda a: [], get_accounts=lambda k: [before.get(x) for x in k],
                 simulate=lambda t, w: {"ok": True, "accounts_after": [after.get(x) for x in w]},
                 prices=lambda mints: {"So11111111111111111111111111111111111111112": 150.0, MEME: meme_price},
                 token_verdict=lambda m: ({"verdict": verdict, "reason": "listed on CoinGecko as meme",
                                           "imitates": {"name": "Bonk", "mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"}}, "MEME"),
                 market=lambda m: pools if pools is not None else {"pools": 3, "liquidity_usd": 250_000, "volume_24h_usd": 90_000, "dex": "raydium"})


def test_changes_are_shown_in_dollars_with_coingecko_prices():
    r = buy()
    assert {c["symbol"]: c["usd"] for c in r["changes"]} == {"SOL": 150.0, "MEME": 1.0}
    assert "1 SOL ($150)" in r["checks"][0]["detail"] and "CoinGecko" in r["checks"][0]["detail"]


def test_getting_far_less_than_you_give_warns():
    assert levels(buy(meme_price=0.001))["value"] == "warn"
    assert "value" not in levels(buy(meme_price=0.15))


def test_a_fake_token_arriving_blocks_and_a_real_one_with_a_market_passes():
    fake = buy(verdict="IMPERSONATOR")
    assert fake["status"] == "blocked" and "fake MEME" in fake["summary"] and "market" not in levels(fake)
    real = buy(verdict="REAL", meme_price=0.15)
    assert levels(real)["token"] == "ok" and levels(real)["market"] == "ok" and "raydium" in \
        [c for c in real["checks"] if c["name"] == "market"][0]["detail"]


def test_no_market_blocks_a_purchase_and_a_thin_one_warns():
    assert levels(buy(pools={"pools": 0}))["market"] == "block"
    assert levels(buy(meme_price=0.15, pools={"pools": 1, "liquidity_usd": 3000, "volume_24h_usd": 0}))["market"] == "warn"


def sell_check(sell):
    mine = Pubkey.new_unique()
    tx = b64(Instruction(MYSTERY, bytes([1]), [AccountMeta(OWNER, True, True), AccountMeta(mine, False, True)]))
    before, after = {str(OWNER): wallet(5 * 10**9)}, {str(OWNER): wallet(4 * 10**9), str(mine): meme_account(OWNER, 10**9)}
    r = check(tx, str(OWNER), lookup_table=lambda a: [], get_accounts=lambda k: [before.get(x) for x in k],
              simulate=lambda t, w: {"ok": True, "accounts_after": [after.get(x) for x in w]},
              token_verdict=lambda m: ({"verdict": "UNKNOWN", "reason": "not listed on CoinGecko"}, "NEW"),
              market=lambda m: {"pools": 0}, sell_back=lambda m, raw: sell)
    return [c for c in r["checks"] if c["name"] == "market"][0]


def test_no_coingecko_pool_but_jupiter_can_sell_it_only_warns():
    row = sell_check({"ok": True, "out_sol": "0.9", "route": ["Pump.fun"]})
    assert row["level"] == "warn" and "Jupiter can sell it back" in row["detail"] and "Pump.fun" in row["detail"]


def test_no_market_anywhere_blocks_and_a_silent_jupiter_still_blocks_a_purchase():
    assert sell_check({"ok": False})["level"] == "block" and "Neither CoinGecko nor Jupiter" in sell_check({"ok": False})["detail"]
    assert sell_check(None)["level"] == "block"


def _transfer_ix(src, dst, owner, amount):
    data = bytes([3]) + amount.to_bytes(8, "little")                      # SPL Token Transfer
    return Instruction(TOKEN_PROGRAM, data, [AccountMeta(src, False, True), AccountMeta(dst, False, True),
                                             AccountMeta(owner, True, False)])


def test_a_drain_hidden_behind_many_writable_accounts_is_still_seen():
    # QA round: 45 throwaway writable accounts listed before the victim's USDC account used to push it past the
    # 40 compared, and the drain came back "No known threat". The signer's own token accounts now go first.
    pads = [Pubkey.new_unique() for _ in range(45)]
    pad_ixs = [transfer(TransferParams(from_pubkey=OWNER, to_pubkey=p, lamports=0)) for p in pads]
    loot = Pubkey.new_unique()
    tx = b64(*pad_ixs[:20], _transfer_ix(ACCT, loot, OWNER, 5_000_000), *pad_ixs[20:])
    before = {str(OWNER): wallet(10**9), str(ACCT): usdc_account(OWNER, 5_000_000)}
    after = {str(OWNER): wallet(10**9), str(ACCT): usdc_account(OWNER, 0)}
    r = run(tx, before, after)
    assert {"mint": USDC, "symbol": "USDC", "amount": "-5", "usd": None} in r["changes"], r["changes"]
    assert any("Leaves your wallet: 5 USDC" in c["detail"] for c in r["checks"])


def test_more_of_your_accounts_than_we_compare_fails_closed():
    mine = [Pubkey.new_unique() for _ in range(signcheck.MAX_WATCH + 2)]
    tx = b64(*[_transfer_ix(a, Pubkey.new_unique(), OWNER, 1) for a in mine[:6]],
             *[transfer(TransferParams(from_pubkey=OWNER, to_pubkey=a, lamports=0)) for a in mine[6:]])
    before = {str(OWNER): wallet(10**9), **{str(a): usdc_account(OWNER, 1) for a in mine}}
    r = run(tx, before, before)
    assert r["status"] != "ok" and levels(r).get("accounts") == "warn"
