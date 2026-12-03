from solders.pubkey import Pubkey

from lookalike import cleanup
from lookalike.solana_tx import TOKEN_2022_PROGRAM, TOKEN_PROGRAM, SendError

OWNER = "Ew27TZEomVnSN4nZQHPs6tcWJn2z2ES7CGKrDR2RhLRX"
MINTS = [str(Pubkey.new_unique()) for _ in range(6)]


def acct(mint, amount="1000", state="initialized", close_authority=None, withheld=0, delegate=None,
         program=str(TOKEN_PROGRAM)):
    return {"address": str(Pubkey.new_unique()), "mint": mint, "program": program, "amount": amount,
            "ui_amount": amount, "decimals": 6, "lamports": 2_039_280, "state": state,
            "close_authority": close_authority, "extensions": [], "withheld": withheld,
            "delegate": delegate, "delegated_amount": "5" if delegate else None}


VERDICTS = {MINTS[0]: {"verdict": "IMPERSONATOR", "symbol": "USDC"}, MINTS[1]: {"verdict": "BAIT", "symbol": "WIN"},
            MINTS[2]: {"verdict": "REAL", "symbol": "JUP"}, MINTS[3]: {"verdict": "UNKNOWN", "symbol": "X"},
            MINTS[4]: {"verdict": "BAIT", "symbol": "ICE"}, MINTS[5]: {"verdict": "BAIT", "symbol": "FEE"}}


def test_only_fake_tokens_are_planned_and_blocked_ones_say_why():
    accts = [acct(MINTS[0]), acct(MINTS[1], amount="0"), acct(MINTS[2]), acct(MINTS[3]),
             acct(MINTS[4], state="frozen"), acct(MINTS[5], withheld=7), acct("NotRatedMint1111111111111111111111")]
    clean, skipped = cleanup.plan_cleanup(accts, VERDICTS, OWNER)
    # real, unknown, unrated: never touched; held Token-2022 fees no longer block (they're harvested first)
    assert [a["symbol"] for a in clean] == ["USDC", "WIN", "FEE"]
    assert {a["symbol"]: a["reason"] for a in skipped}.keys() == {"ICE"}
    assert "froze" in skipped[0]["reason"]


def test_cleanup_burns_non_empty_accounts_then_closes_them():
    clean, _ = cleanup.plan_cleanup([acct(MINTS[0], amount="2500000"), acct(MINTS[1], amount="0")], VERDICTS, OWNER)
    tx, lamports, n = cleanup.build_cleanup(OWNER, clean)
    ixs = tx.message.instructions
    assert n == 2 and lamports == 2 * 2_039_280 and len(ixs) == 3          # burn + close, close
    burn = bytes(ixs[0].data)
    assert burn[0] == 15 and int.from_bytes(burn[1:9], "little") == 2_500_000 and burn[9] == 6
    assert [bytes(i.data)[0] for i in ixs[1:]] == [9, 9]


def test_cleanup_caps_a_transaction_and_needs_something_to_do():
    many = [acct(MINTS[0]) for _ in range(12)]
    clean, _ = cleanup.plan_cleanup(many, VERDICTS, OWNER)
    assert cleanup.build_cleanup(OWNER, clean)[2] == cleanup.MAX_CLEAN_PER_TX
    try:
        cleanup.build_cleanup(OWNER, [])
        assert False
    except SendError:
        pass


def test_revoke_only_delegated_accounts_in_their_own_program():
    accts = [acct(MINTS[2], delegate="Drainer1111111111111111111111111111111111"),
             acct(MINTS[3], delegate="Drainer2222222222222222222222222222222222", program=str(TOKEN_2022_PROGRAM)),
             acct(MINTS[0])]
    tx, n = cleanup.build_revoke(OWNER, accts)
    ixs = tx.message.instructions
    keys = tx.message.account_keys
    assert n == 2 and [bytes(i.data) for i in ixs] == [bytes([5]), bytes([5])]
    assert {str(keys[i.program_id_index]) for i in ixs} == {str(TOKEN_PROGRAM), str(TOKEN_2022_PROGRAM)}
