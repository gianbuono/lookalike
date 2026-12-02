"""Record a wallet's CoinGecko transfers as a test fixture (public onchain data, no keys).

    docker compose run --rm dev python tools/record_fixture.py WALLET NAME [--pages 5]
"""
import argparse
import json
import pathlib

from lookalike.coingecko import CoinGecko

FIXTURES = pathlib.Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wallet")
    ap.add_argument("name")
    ap.add_argument("--pages", type=int, default=5)
    args = ap.parse_args()
    cg = CoinGecko()
    rows = cg.wallet_transfers(args.wallet, max_pages=args.pages)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    out = FIXTURES / f"{args.name}.json"
    out.write_text(json.dumps({"wallet": args.wallet, "source": "CoinGecko onchain wallet transfers",
                               "transfers": rows}, indent=1))
    print(f"{len(rows)} transfers -> {out} ({cg.calls} CoinGecko calls)")


if __name__ == "__main__":
    main()
