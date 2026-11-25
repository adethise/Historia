"""Glossary-hint evaluation (docs/plans/phase-2-hint-evaluation.md).

    uv run python scripts/hint_evaluation.py --copy COPY --real REAL --session ID

Recomputes the checkpoint's scores. COPY is a copy of the Chronicle holding the
hinted comparison runs (A: the shortest explicit list, B: the glossary, C…: longer
explicit lists). REAL is the Chronicle the reviewers work in, with the recorded
listening sample; it is only read. The runs and the sample were made with the
options removed at the checkpoint (last in commit 328fcf6).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from historia.core.clock import SystemClock
from historia.evaluation.hints import Gold, cases, load_sample, run_texts, score
from historia.review.flags import effective_lines
from historia.review.glossary import Glossary
from historia.review.matching import fold
from historia.review.session import ReviewSession
from historia.storage.chronicle import Chronicle


def _source(run: dict) -> dict:
    return ((run.get("stt") or {}).get("guidance") or {}).get("source") or {}


def _settings(detail: dict) -> dict:
    """A run's settings without its hint, to check that only the hint differs."""
    stt = dict(detail.get("stt") or {})
    stt.pop("guidance", None)
    return {"stt": stt, "settings": detail.get("settings")}


def _runs(vault_root: Path, manifest: dict) -> dict[str, dict]:
    """Label the completed comparison runs: explicit lists by size (A = the shortest,
    then C, D…), the glossary run B, the unhinted control run P. Each run's
    settings come from its run.json.

    A run counts only if its settings equal the transcript run's except for the hint
    (protocol); others are listed and skipped."""

    def detail(run_id: str) -> dict:
        return json.loads((vault_root / "stt" / run_id / "run.json").read_text("utf-8"))

    reference = _settings(detail(manifest["current_stt_run"]))
    comp = []
    for r in manifest.get("stt_runs", []):
        if r.get("purpose") == "comparison" and r.get("status") == "completed":
            d = detail(r["id"])
            if _settings(d) != reference:
                print(f"skipped run {r['id']}: settings differ from the transcript run's")
                continue
            comp.append(r | {"stt": d.get("stt")})
    lists = sorted(
        (r for r in comp if "explicit_list" in _source(r)),
        key=lambda r: len(_source(r)["explicit_list"]),
    )
    glossary = [r for r in comp if "glossary_revision" in _source(r)]
    plain = [r for r in comp if not ((r.get("stt") or {}).get("guidance"))]
    if not lists or not glossary:
        raise SystemExit("The copy needs an explicit-list run and a glossary run.")
    out = {"A": lists[0], "B": glossary[-1]}
    if plain:
        out["P"] = plain[-1]  # control: same settings, no hint
    for label, run in zip("CDEFG", lists[1:], strict=False):
        out[label] = run
    return dict(sorted(out.items()))


def _load(copy: Path, session: str, scored: list[str] | None = None):
    """``scored``: the sample's own list of names (names added since are not scored)."""
    chronicle = Chronicle.open(copy)
    review = ReviewSession(chronicle.open_session_vault(session), SystemClock(), write=False)
    assert review.base is not None, "no review base"
    runs = _runs(review.vault.root, review.vault.read_manifest())
    glossary = Glossary(chronicle, SystemClock())
    # Scored names: the glossary, plus every name of an explicit hint list (some
    # are not in the glossary yet); same spelling ignoring case and accents.
    names = {fold(e.canonical): e.canonical for e in glossary.entries.values() if not e.retired}
    for run in runs.values():
        for n in _source(run).get("explicit_list", []):
            names.setdefault(fold(n), n)
    base = review.base.lines
    texts = {label: run_texts(review.vault.root, run["id"], base) for label, run in runs.items()}
    final = scored if scored is not None else sorted(names.values())
    all_cases = cases(base, texts, final)
    info = {
        "base_id": review.base.id,
        "runs": {label: {"id": run["id"], "hints": _source(run)} for label, run in runs.items()},
        "names": final,
    }
    review.close()
    return all_cases, info, runs


def cmd_score(args: argparse.Namespace) -> int:
    real = Chronicle.open(Path(args.real))
    with ReviewSession(real.open_session_vault(args.session), SystemClock(), write=False) as r:
        record = load_sample(r)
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
    all_cases, info, runs = _load(Path(args.copy), args.session, design["names"])
    same = {label: r["id"] for label, r in info["runs"].items()} == {
        label: r["id"] for label, r in design["runs"].items()
    }
    if info["base_id"] != design["base_id"] or not same:
        raise SystemExit("The copy does not hold the runs the sample was drawn from.")
    result = score(all_cases, design, gold, design["names"])
    result["gpu_seconds"] = {label: run.get("duration_s") for label, run in runs.items()}
    out = Path(args.copy) / "evaluation" / "hint-evaluation-score.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    print(f"\nWritten to {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("--copy", "--real", "--session"):
        p.add_argument(name, required=True)
    args = p.parse_args(argv)
    return cmd_score(args)


if __name__ == "__main__":
    raise SystemExit(main())
