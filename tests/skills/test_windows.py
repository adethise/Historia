"""Guards against: lines lost, doubled, or sent without agreement."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from historia.core.models import NS_PER_S
from historia.skills.classify.prompt import (
    GlossaryTerm,
    Seat,
    render_system,
    render_window,
    speaker_tags,
)
from historia.skills.classify.windows import SourceLine, WindowParams, plan_windows
from tests.support.discourse import line


@settings(max_examples=150, deadline=None)
@given(
    gaps=st.lists(st.integers(0, 40), min_size=0, max_size=260),
    withheld=st.sets(st.integers(0, 259)),
    lo=st.integers(1, 30),
    extra=st.integers(0, 40),
    context=st.integers(0, 30),
)
def test_every_visible_line_is_a_target_exactly_once(gaps, withheld, lo, extra, context) -> None:
    rows, t = [], 0
    for i, g in enumerate(gaps):
        t += g * NS_PER_S // 4
        hide = i in withheld
        rows.append(
            SourceLine(f"L{i}", f"p{i % 3}", t, t + NS_PER_S, "" if hide else "x", withheld=hide)
        )
    params = WindowParams(lo, lo + extra, context, min_tail=5)
    windows = plan_windows(rows, params)
    seen = [x for w in windows for x in w.target_ids]
    assert sorted(seen) == sorted(r.id for r in rows if not r.withheld)
    for w in windows:
        assert 1 <= len(w.target_ids) <= params.max_lines
        assert not {r.id for r in w.rows if r.withheld} & w.target_ids
        starts = [r.start_ns for r in w.rows]
        assert starts == sorted(starts)
    assert windows == plan_windows(list(reversed(rows)), params)  # order-independent


def test_windows_are_cut_at_the_longest_silence() -> None:
    rows = [line(i) for i in range(150)]
    late = [
        SourceLine(r.id, r.participant_id, r.start_ns + 9 * NS_PER_S, r.end_ns + 9 * NS_PER_S, "x")
        for r in rows[73:]
    ]
    windows = plan_windows(rows[:73] + late)
    assert len(windows[0].target_ids) == 73
    assert windows[0].rows[-1].id == "L97"  # 25 context lines after
    assert windows[1].rows[0].id == "L48"


def test_a_tiny_last_window_is_avoided() -> None:
    sizes = [len(w.target_ids) for w in plan_windows([line(i) for i in range(101)])]
    assert sum(sizes) == 101 and min(sizes) >= 20


def test_withheld_lines_carry_no_text_and_are_shown_only_as_a_gap() -> None:
    with pytest.raises(ValueError):
        line(1, "secret", withheld=True)
    rows = [line(0, "un"), line(1, "", "p2", withheld=True), line(2, "deux")]
    w = plan_windows(rows)[0]
    text = render_window(w, [Seat("p1", "gm")])  # p2 has no seat at all
    assert text.count("--- speech withheld ---") == 1
    assert "un" in text and "deux" in text and "P2" not in text


def test_rendering_numbers_marks_and_gaps() -> None:
    rows = [line(i, f"mot{i}") for i in range(130)]
    rows[70] = line(70, "mot70", overlaps=True, unclear=True)
    seats = [Seat("p1", "player", ("Seryn",))]
    first, second = plan_windows(rows)
    text = render_window(second, seats)
    for n, r in second.numbered().items():
        mark = ">" if r.id in second.target_ids else " "
        assert f"{mark} {n:>3} | " in text
    assert "L70" not in text  # no internal ids
    assert "P1 ~ | mot70 (unclear)" in text
    assert "without speech" not in text
    late = [line(0, "un"), line(8, "deux")]
    assert "--- 11 s without speech ---" in render_window(plan_windows(late)[0], seats)
    assert first.target_ids.isdisjoint(second.target_ids)
    numbers = second.target_numbers()
    assert numbers == list(range(numbers[0], numbers[-1] + 1))
    assert text.endswith(
        f"Label the {len(numbers)} target line(s) marked with >, lines {numbers[0]} to "
        f"{numbers[-1]}. Do not label the other lines."
    )


def test_prompt_never_contains_identities() -> None:
    seats = [Seat("part-uuid-1", "gm"), Seat("part-uuid-2", "player", ("Seryn", "Bob le chien"))]
    system = render_system(seats, [GlossaryTerm("Vugim", ("vous guip",))])
    assert "part-uuid" not in system
    assert "- P1: player, plays Seryn, Bob le chien" in system
    assert "- Vugim (heard as: vous guip)" in system
    assert "Nobody is marked as game master" not in system
    assert "Nobody is marked as game master" in render_system([Seat("a")], [])


def test_speaker_tags_are_stable_and_distinct() -> None:
    seats = [Seat("a", "gm"), Seat("b", "player"), Seat("c"), Seat("d", "gm"), Seat("e", "player")]
    assert speaker_tags(seats) == {"a": "GM", "b": "P1", "c": "S1", "d": "GM2", "e": "P2"}
