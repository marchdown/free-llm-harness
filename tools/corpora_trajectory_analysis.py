#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
from free_llm_harness.corpora import analyze_corpora, write_corpora_outputs


def main() -> int:
    ap = argparse.ArgumentParser(description="Analyze corpora trajectories and emit tuning recommendations")
    ap.add_argument("--corpora-db", default=os.path.expanduser("~/.corpora-bridge/corpus.db"))
    ap.add_argument("--out-json", default="docs/corpora_trajectory_analysis.json")
    ap.add_argument("--out-md", default="docs/CORPORA_TRAJECTORY_REPORT.md")
    args = ap.parse_args()

    data = analyze_corpora(args.corpora_db)
    write_corpora_outputs(data, args.out_json, args.out_md, args.corpora_db)
    print(f"Wrote {args.out_json}")
    print(f"Wrote {args.out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
