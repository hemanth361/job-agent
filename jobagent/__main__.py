"""CLI: python -m jobagent run --profile profile.yaml --out ./out"""
import argparse
import logging
from pathlib import Path

from jobagent.llm import LLMChain
from jobagent.pipeline import run


def main() -> None:
    ap = argparse.ArgumentParser(prog="jobagent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="discover, score, tailor and write today's digest")
    r.add_argument("--profile", type=Path, required=True)
    r.add_argument("--out", type=Path, default=Path("out"))
    r.add_argument("--no-llm", action="store_true", help="deterministic tailoring only")
    r.add_argument("--tailor-at", type=float, default=70)
    r.add_argument("--limit", type=int, default=30)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    digest = run(args.profile, args.out, chain=None if args.no_llm else LLMChain(),
                 tailor_at=args.tailor_at, limit=args.limit)
    print(f"digest: {digest}")


if __name__ == "__main__":
    main()
