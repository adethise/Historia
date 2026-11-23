"""Glossary-hint evaluation (docs/plans/phase-2-hint-evaluation.md).

    uv run python scripts/hint_evaluation.py draw --copy COPY --real REAL --session ID --author A
    uv run python scripts/hint_evaluation.py score --copy COPY --real REAL --session ID

COPY is a copy of the Chronicle holding the two hinted comparison runs (run A: an
explicit list, run B: the glossary). REAL is the Chronicle the reviewers work in:
``draw`` writes its verification sample there (Historia must be closed), ``score``
only reads it. Nothing else in REAL is changed.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

from historia.core.clock import SystemClock
from historia.evaluation.hints import Gold, cases, draw, run_texts, score
from historia.review.flags import (
    effective_lines,
    load_verification_sample,
    write_verification_sample,
)
from historia.review.glossary import Glossary
from historia.review.session import ReviewSession
from historia.storage.chronicle import Chronicle


def _runs(manifest: dict) -> tuple[dict, dict]:
    comp = [
        r
        for r in manifest.get("stt_runs", [])
        if r.get("purpose") == "comparison" and r.get("status") == "completed"
    ]

    def source(r: dict) -> dict:
        return ((r.get("stt") or {}).get("guidance") or {}).get("source") or {}

    a = [r for r in comp if "explicit_list" in source(r)]
    b = [r for r in comp if "glossary_revision" in source(r)]
    if not a or not b:
        raise SystemExit("The copy needs one explicit-list run and one glossary run.")
    return a[-1], b[-1]


def _load(copy: Path, session: str):
    chronicle = Chronicle.open(copy)
    review = ReviewSession(chronicle.open_session_vault(session), SystemClock(), write=False)
    assert review.base is not None, "no review base"
    run_a, run_b = _runs(review.vault.read_manifest())
    names = sorted(
        e.canonical for e in Glossary(chronicle, SystemClock()).entries.values() if not e.retired
    )
    base = review.base.lines
    a = run_texts(review.vault.root, run_a["id"], base)
    b = run_texts(review.vault.root, run_b["id"], base)
    all_cases = cases(base, a, b, names)
    info = {
        "base_id": review.base.id,
        "run_a": run_a["id"],
        "run_b": run_b["id"],
        "names": names,
        "list_a": (run_a.get("stt") or {}).get("guidance", {}).get("source", {}),
    }
    review.close()
    return all_cases, info, (run_a, run_b)


def cmd_draw(args: argparse.Namespace) -> int:
    all_cases, info, _ = _load(Path(args.copy), args.session)
    seed = random.SystemRandom().randrange(2**32)
    design = draw(all_cases, seed) | info
    real = Chronicle.open(Path(args.real))
    with ReviewSession(real.open_session_vault(args.session), SystemClock()) as review:
        if review.base is None or review.base.id != info["base_id"]:
            raise SystemExit("The copy and the real Chronicle have different review bases.")
        line_ids = design.pop("line_ids")
        write_verification_sample(review, line_ids, args.author, design)
    print(f"Verification sample: {len(line_ids)} lines, seed {seed}")
    for stratum, ids in design["strata"].items():
        print(f"  {stratum}: {len(ids)} drawn of {design['population'].get(stratum, 0)}")
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    all_cases, info, runs = _load(Path(args.copy), args.session)
    real = Chronicle.open(Path(args.real))
    with ReviewSession(real.open_session_vault(args.session), SystemClock(), write=False) as r:
        record = load_verification_sample(r)
        if record is None:
            raise SystemExit("No verification sample in the real Chronicle.")
        design = record["design"]
        gold = {}
        for line_id in record["line_ids"]:
            parts = effective_lines(r, [line_id])
            gold[line_id] = Gold(
                text=" ".join(p.text for p in parts),
                verified=bool(parts) and all(p.reviewed for p in parts),
                cant_tell=any(p.unclear is not None for p in parts),
            )
    result = score(all_cases, design, gold, design["names"])
    result["gpu_seconds"] = {k: run.get("duration_s") for k, run in zip("AB", runs, strict=True)}
    out = Path(args.copy) / "evaluation" / "hint-evaluation-score.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    print(f"\nWritten to {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, func in (("draw", cmd_draw), ("score", cmd_score)):
        s = sub.add_parser(name)
        s.add_argument("--copy", required=True)
        s.add_argument("--real", required=True)
        s.add_argument("--session", required=True)
        if name == "draw":
            s.add_argument("--author", required=True)
        s.set_defaults(func=func)
    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
