"""CLI: ``python -m tools.eval.gif_sr build|score``."""

from __future__ import annotations

import argparse
from pathlib import Path

from tools.eval.gif_sr.corpus import build_synthetic_corpus
from tools.eval.gif_sr.score import score_corpus


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gif_sr", description="GIF super-resolution evaluation harness")
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="write a synthetic corpus outside the repo")
    build.add_argument("-o", "--output", type=Path, required=True)
    build.add_argument("--seed", type=int, default=0)

    score = sub.add_parser("score", help="score a corpus and write an HTML contact sheet")
    score.add_argument("-c", "--corpus", type=Path, required=True)
    score.add_argument("-r", "--report", type=Path, required=True)
    score.add_argument(
        "--weights", type=Path, default=None, help="directory with optional LPIPS, DISTS, and MUSIQ files"
    )

    args = parser.parse_args(argv)
    if args.command == "build":
        root = build_synthetic_corpus(args.output, seed=args.seed)
        print(root)
        return 0
    report = score_corpus(args.corpus, args.report, weights_dir=args.weights)
    cases = report.get("cases", [])
    gifs = report.get("gifs", [])
    print(f"cases={len(cases) if isinstance(cases, list) else 0} gifs={len(gifs) if isinstance(gifs, list) else 0}")
    print(args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
