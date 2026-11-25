"""Effective (corrected) transcript export.

Guards: an export that loses the way back to the audio or the raw STT output, a
corrected line pointing at audio it doesn't cover, excluded speech (bleed, a
voice that is not a participant) leaking into the reference transcript, and an
export that touches the raw transcript.
"""

import hashlib
import json
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from historia import cli
from historia.core.clock import FakeClock
from historia.core.models import ns_to_samples, samples_to_ns
from historia.review.effective import chunk_spans, export_effective
from historia.review.session import ReviewSession
from tests.support.review import assert_evidence_unchanged, evidence_hashes, reviewable_session

ME = "Reviewer"


def _read(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text("utf-8").splitlines()]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _covered(spans: list[dict], chunks: list[dict]) -> list[tuple[int, int]]:
    starts = {c["id"]: c["start_sample"] for c in chunks}
    return [
        (
            starts[s["chunk_id"]] + s["start_sample_in_chunk"],
            starts[s["chunk_id"]] + s["end_sample_in_chunk"],
        )
        for s in spans
    ]


def test_export_reflects_corrections_and_stays_traceable(tmp_path: Path) -> None:
    _, vault = reviewable_session(tmp_path)
    raw_md, raw_jsonl = (
        vault.root / "transcript/transcript.md",
        vault.root / "transcript/segments.jsonl",
    )
    raw_digests = (_digest(raw_md), _digest(raw_jsonl))
    with ReviewSession(vault, FakeClock()) as r:
        a, b, c = r.lines()
        c_start = c.start_offset_ns  # lines are live views: snapshot before correcting
        r.correct_text(a.id, "Seryn ouvre la porte du vaisseau", ME)
        names = {p["display_name"]: p["id"] for p in r.participants()}
        r.set_speaker(b.id, names["Alice"], ME, reason="bleed")
        r.set_bounds(c.id, c_start - 200_000_000, c.end_offset_ns, ME)
        r.mark_unclear(c.id, "crosstalk", ME)
        evidence = evidence_hashes(vault)
        out = export_effective(r, FakeClock(), "C")
        revision = r.revision
    assert_evidence_unchanged(vault, evidence)
    assert (_digest(raw_md), _digest(raw_jsonl)) == raw_digests  # raw exports untouched

    recs = {x["id"]: x for x in _read(out / "effective.jsonl")}
    ra, rb, rc = recs[a.id], recs[b.id], recs[c.id]
    assert ra["text"] == "Seryn ouvre la porte du vaisseau"
    assert ra["raw_text"] == "Sérine ouvre la porte du vaisseau"
    assert ra["corrected"] and len(ra["correction_ids"]) == 1 and ra["revision"] == revision
    # Attributed to Alice, but the audio is still Bob's track.
    assert rb["speaker"]["display_name"] == "Alice"
    assert rb["source"]["heard_on_participant_id"] == names["Bob"]
    assert rc["unclear"] == "crosstalk" and rc["start_offset_ns"] == c_start - 200_000_000

    manifest = vault.read_manifest()
    for rec in recs.values():
        track = next(t for t in manifest["tracks"] if t["id"] == rec["source"]["track_id"])
        chunks = vault.read_chunks(track["participant_id"], track["id"]).records
        covered = _covered(rec["source"]["chunks"], chunks)
        assert covered[0][0] == ns_to_samples(rec["start_offset_ns"])
        assert covered[-1][1] == ns_to_samples(rec["end_offset_ns"])
        raw_file, pointer = rec["source"]["stt_raw"].split("#")
        raw = json.loads((vault.root / raw_file).read_text("utf-8"))
        index = int(pointer.removeprefix("response.segments[").removesuffix("]"))
        assert raw["response"]["segments"][index]["text"].strip() == rec["raw_text"]

    md = (out / "effective.md").read_text("utf-8")
    assert "Seryn ouvre la porte du vaisseau" in md and "Sérine" not in md
    assert (
        f"review revision {revision}" in md
        and "(unclear: crosstalk)" in md
        and "effective.jsonl" in md
    )
    meta = json.loads((out / "effective.json").read_text("utf-8"))
    assert meta["revision"] == revision and meta["corrected_lines"] == 3 and not meta["conflicts"]


def test_excluded_lines_are_left_out_and_counted(tmp_path: Path) -> None:
    _, vault = reviewable_session(tmp_path)
    with ReviewSession(vault, FakeClock()) as r:
        line = r.lines()[2]
        r.exclude(line.id, "non_participant", ME, reason="a guest's voice")
        out = export_effective(r, FakeClock())
    ids = {x["id"] for x in _read(out / "effective.jsonl")}
    assert line.id not in ids and len(ids) == 2
    meta = json.loads((out / "effective.json").read_text("utf-8"))
    assert meta["excluded_lines"] == [{"id": line.id, "reason": "non_participant"}]
    assert line.text not in (out / "effective.md").read_text("utf-8")


def test_export_before_review_is_the_raw_transcript(tmp_path: Path) -> None:
    _, vault = reviewable_session(tmp_path)
    with ReviewSession(vault, FakeClock()) as r:
        out = export_effective(r, FakeClock())
        assert r.base is None  # exporting does not start a review
    recs = _read(out / "effective.jsonl")
    raw = _read(vault.root / "transcript/segments.jsonl")
    assert [x["text"] for x in recs] == [x["text"] for x in raw]
    assert all(x["revision"] == 0 and not x["corrected"] for x in recs)


def test_split_parts_point_at_exactly_their_audio(tmp_path: Path) -> None:
    _, vault = reviewable_session(tmp_path)
    with ReviewSession(vault, FakeClock()) as r:
        line = r.lines()[1]
        mid = line.start_offset_ns + 777_777_777
        ev = r.split(line.id, mid, "on passe en hyperespace", "avec Maratha", ME)
        recs, _ = __import__("historia.review.effective", fromlist=["x"]).effective_records(r)
        chunks = r.track_chunks(line.track_id)
    parts = [x for x in recs if x["parent_line_id"] == line.id]
    assert [x["id"] for x in parts] == [c["id"] for c in ev["after"]["children"]]
    left, right = parts
    assert _covered(left["source"]["chunks"], chunks)[-1][1] == ns_to_samples(mid)
    assert _covered(right["source"]["chunks"], chunks)[0][0] == ns_to_samples(mid)
    assert all(w["start_offset_ns"] < mid for w in left["raw_words"])
    assert all(w["start_offset_ns"] >= mid for w in right["raw_words"])


CHUNKS = [
    {"id": f"c{i}", "path": f"{i}.ogg", "start_sample": i * 48_000 * 5, "sample_count": 48_000 * 5}
    for i in range(4)
]


@settings(max_examples=200, deadline=None)
@given(
    start=st.integers(0, 4 * 5 * 48_000 - 2),
    length=st.integers(1, 4 * 5 * 48_000),
)
def test_chunk_spans_cover_bounds_exactly(start: int, length: int) -> None:
    end = min(start + length, 4 * 5 * 48_000)
    spans = chunk_spans(CHUNKS, samples_to_ns(start), samples_to_ns(end))
    covered = _covered(spans, CHUNKS)
    assert covered[0][0] == ns_to_samples(samples_to_ns(start))
    assert covered[-1][1] == ns_to_samples(samples_to_ns(end))
    for (_, e1), (s2, _) in zip(covered, covered[1:], strict=False):
        assert e1 == s2  # contiguous, no gap, no overlap


def test_cli_status_export_history(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    chronicle, vault = reviewable_session(tmp_path)
    with ReviewSession(vault, FakeClock()) as r:
        line = r.lines()[0]
        r.correct_text(line.id, "Seryn ouvre la porte du vaisseau", ME, reason="misheard name")
    args = ["review", "status", "--chronicle", str(chronicle.root), "--session", vault.id]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Revision: 1" in out and "1 corrected" in out
    assert cli.main(["review", "export", *args[2:]]) == 0
    assert (vault.root / "transcript/effective.md").is_file()
    capsys.readouterr()
    assert cli.main(["review", "history", *args[2:], "--line", line.id]) == 0
    out = capsys.readouterr().out
    assert "Sérine ouvre" in out and "Seryn ouvre" in out and "misheard name" in out
