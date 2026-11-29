"""Glossary suggestions, reviewed bulk correction, and name clusters (ADR 0010).

Guards: bulk correction modifying unrelated speech, ambiguous speech turned into
an asserted name (Seryn vs the word sérine, Marata vs a literal marathon, Tech vs
Tech Tina), English and sci-fi terms rewritten, and review knowledge lost when an
older backup is restored and the session is transcribed again.
"""

import shutil
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.glossary import open_glossary
from historia.review.matching import fold
from historia.review.session import ReviewSession
from historia.review.suggestions import (
    CLUSTER,
    Cluster,
    Occurrence,
    apply_cluster,
    apply_occurrences,
    dismiss_cluster,
    known_variant_suggestions,
    name_clusters,
    occurrences,
)
from historia.transcription.run import transcribe_session
from tests.support.review import (
    FIXTURE_SCRIPT,
    ScriptedStt,
    assert_evidence_unchanged,
    evidence_hashes,
    scripted_session,
)

ME = "Ana"


@pytest.fixture
def world(tmp_path: Path):
    chronicle, vault = scripted_session(tmp_path, FIXTURE_SCRIPT)
    glossary, _ = open_glossary(chronicle, FakeClock(), tmp_path / "appdata")
    return chronicle, vault, glossary


def _texts(review: ReviewSession) -> list[str]:
    return [x.text for x in review.lines()]


def test_fixture_session_has_one_line_per_script_line(world) -> None:
    _, vault, _ = world
    with ReviewSession(vault, FakeClock(), write=False) as r:
        assert _texts(r) == [t for _, t in FIXTURE_SCRIPT]
        assert [r.participant_name(x.participant_id) for x in r.lines()] == [
            who for who, _ in FIXTURE_SCRIPT
        ]


def test_known_variant_ticks_the_name_but_not_the_ordinary_word(world) -> None:
    _, vault, g = world
    eid = g.add_entry("Seryn", ME, variants=["Sérine"])
    with ReviewSession(vault, FakeClock()) as r:
        occ = occurrences(r, g, g.entries[eid])
        by_text = {(r.line(o.line_id).text, o.found): o for o in occ}
        assert by_text[("Sérine ouvre la porte du vaisseau", "Sérine")].preselected
        word = by_text[("la sérine est un acide aminé", "sérine")]
        assert not word.preselected and word.ambiguous  # listen first, never ticked
        assert ("Seryn a raison", "Seryn") not in by_text  # already right
        queue = known_variant_suggestions(r, g)
        assert {r.line(o.line_id).text for o in queue} == {
            "Sérine ouvre la porte du vaisseau",
            "Sérine et Tech Tina arrivent",
            "direction marathon avec Sérine",
        }


def test_ambiguous_variant_marathon_stays_unticked(world) -> None:
    _, vault, g = world
    eid = g.add_entry("Marata", ME, variants=["Maratha", "marathon"], ambiguous={"marathon"})
    with ReviewSession(vault, FakeClock()) as r:
        occ = occurrences(r, g, g.entries[eid])
        ticked = {o.found for o in occ if o.preselected}
        unticked = sorted(r.line(o.line_id).text for o in occ if not o.preselected)
        assert ticked == {"Maratha"}
        assert unticked == ["direction marathon avec Sérine", "on court un marathon demain matin"]


def test_tech_tina_short_form_is_offered_but_never_inside_the_full_name(world) -> None:
    _, vault, g = world
    eid = g.add_entry("Tech Tina", ME, variants=["Tech"], ambiguous={"Tech"})
    with ReviewSession(vault, FakeClock()) as r:
        occ = occurrences(r, g, g.entries[eid])
        assert [(r.line(o.line_id).text, o.found, o.preselected) for o in occ] == [
            ("Tech nous attend au hangar", "Tech", False)
        ]
        applied = apply_occurrences(r, occ, ME)
        assert r.line(occ[0].line_id).text == "Tech Tina nous attend au hangar"
        assert applied.batch_id and not applied.skipped


def test_english_and_scifi_terms_are_never_touched(world) -> None:
    _, vault, g = world
    for name, variants in (("Seryn", ["Sérine"]), ("Marata", ["Maratha"]), ("Tech Tina", [])):
        g.add_entry(name, ME, variants=variants)
    with ReviewSession(vault, FakeClock()) as r:
        scifi = next(x for x in r.lines() if "hyperespace" in x.text)
        for entry in g.active_entries():
            assert not [o for o in occurrences(r, g, entry) if o.line_id == scifi.id]


def test_bulk_apply_changes_only_ticked_tokens_and_undoes_exactly(world) -> None:
    _, vault, g = world
    eid = g.add_entry("Seryn", ME, variants=["Sérine"])
    evidence = evidence_hashes(vault)
    with ReviewSession(vault, FakeClock()) as r:
        before = _texts(r)
        occ = occurrences(r, g, g.entries[eid])
        chosen = [o for o in occ if o.preselected]
        batch = apply_occurrences(r, chosen, ME).batch_id
        after = _texts(r)
        changed = [(b, a) for b, a in zip(before, after, strict=True) if b != a]
        assert changed == [
            ("Sérine ouvre la porte du vaisseau", "Seryn ouvre la porte du vaisseau"),
            ("Sérine et Tech Tina arrivent", "Seryn et Tech Tina arrivent"),
            ("direction marathon avec Sérine", "direction marathon avec Seryn"),
        ]
        origin = r.state.applied[-1]["origin"]
        assert origin["generator"] == "known-variant@1"
        r.revert_batch(batch, ME)
        assert _texts(r) == before
    assert_evidence_unchanged(vault, evidence)


def test_a_line_edited_since_the_list_is_skipped_and_the_others_corrected(world) -> None:
    _, vault, g = world
    eid = g.add_entry("Seryn", ME, variants=["Sérine"])
    with ReviewSession(vault, FakeClock()) as r:
        occ = [o for o in occurrences(r, g, g.entries[eid]) if o.preselected]
        edited = occ[0].line_id
        r.correct_text(edited, "quelque chose de différent", ME)
        applied = apply_occurrences(r, occ, ME)
        assert applied.skipped == (edited,)
        assert r.line(edited).text == "quelque chose de différent"  # left as edited
        others = {o.line_id for o in occ} - {edited}
        assert others and all("Seryn" in r.line(i).text for i in others)


@pytest.mark.parametrize("heard", ["Noc Noc", "knock knock"])
def test_a_two_part_name_heard_as_two_words_is_one_correction(tmp_path: Path, heard) -> None:
    """Real session (2026-11-30): "Nok-Nok" heard as "Noc Noc" or "knock knock".
    Both "Noc" rows were widened to the same two words, the second replacement found
    the line already changed, and the card was refused as if the reviewer had edited
    a line. "knock knock" is not widened (it sounds less like the name than one
    "knock"), so each word used to become "Nok-Nok" ("Nok-Nok Nok-Nok")."""
    chronicle, vault = scripted_session(
        tmp_path, [("Alice", f"il y a {heard} mais vous avez pas confiance")]
    )
    g, _ = open_glossary(chronicle, FakeClock(), tmp_path / "appdata")
    a, b = heard.split()
    with ReviewSession(vault, FakeClock()) as r:
        line = r.lines()[0]
        occ = [
            Occurrence(line.id, 7, 7 + len(a), a, "", None, CLUSTER, False, True),
            Occurrence(line.id, 8 + len(a), 8 + len(heard) - 1, b, "", None, CLUSTER, False, True),
        ]
        assert [line.text[o.start : o.end] for o in occ] == [a, b]
        card = Cluster(key=f"{CLUSTER}|{a}", occurrences=occ)
        card.spellings.update([a, b])
        _, applied = apply_cluster(r, g, card, "Nok-Nok", occ, ME)
        assert r.line(line.id).text == "il y a Nok-Nok mais vous avez pas confiance"
        assert applied.batch_id and not applied.skipped


def test_a_one_word_name_said_twice_stays_twice(tmp_path: Path) -> None:
    chronicle, vault = scripted_session(tmp_path, [("Alice", "Wugim Wugim reviens")])
    g, _ = open_glossary(chronicle, FakeClock(), tmp_path / "appdata")
    with ReviewSession(vault, FakeClock()) as r:
        line = r.lines()[0]
        occ = [
            Occurrence(line.id, s, s + 5, "Wugim", "Vugim", None, CLUSTER, False, True)
            for s in (0, 6)
        ]
        apply_occurrences(r, occ, ME)
        assert r.line(line.id).text == "Vugim Vugim reviens"


def test_a_read_only_review_is_refused_before_the_glossary_is_touched(world) -> None:
    _, vault, g = world
    with ReviewSession(vault, FakeClock(), write=False) as r:
        family = next(c for c in name_clusters(r, g) if "Wugim" in c.spellings)
        with pytest.raises(Exception, match="read-only"):
            apply_cluster(r, g, family, "Vugim", family.occurrences, ME)
    assert g.find_canonical("Vugim") is None


def test_dismissed_suggestion_stays_dismissed_after_restart(world) -> None:
    _, vault, g = world
    eid = g.add_entry("Seryn", ME, variants=["Sérine"])
    with ReviewSession(vault, FakeClock()) as r:
        first = known_variant_suggestions(r, g)[0]
        r.dismiss(first.key, ME)
    with ReviewSession(vault, FakeClock()) as r:
        keys = {o.key for o in occurrences(r, g, g.entries[eid])}
        assert first.key not in keys and len(keys) == 3  # 2 names + the ordinary word


def test_name_cluster_groups_spellings_and_one_decision_fixes_them(world) -> None:
    _, vault, g = world
    with ReviewSession(vault, FakeClock()) as r:
        clusters = name_clusters(r, g)
        family = next(c for c in clusters if "Wugim" in c.spellings)
        assert set(family.spellings) == {"Vugim", "Wugim", "Vouguim"}
        serine = next(c for c in clusters if "Sérine" in c.spellings)
        assert {"Sérine", "Seryn", "sérine"} <= set(serine.spellings)
        word = next(o for o in serine.occurrences if o.found == "sérine")
        assert not word.preselected  # the amino acid is not ticked
        assert not any("Discord" in c.spellings for c in clusters)  # single, rare

        entry_id, applied = apply_cluster(
            r,
            g,
            family,
            "Vugim",
            [o for o in family.occurrences if o.preselected],
            ME,
        )
        batch = applied.batch_id
        assert sorted(
            x.text for x in r.lines() if "gim" in x.text.lower() or "guim" in x.text.lower()
        ) == [
            "Vugim attaque",
            "Vugim recule",
            "Vugim tombe",
        ]
        entry = g.entries[entry_id]
        assert set(entry.variants) == {"wugim", "vouguim"}
        assert entry.variants["wugim"].origin["batch_id"] == batch
        assert entry.variants["wugim"].origin["session_id"] == vault.id
        assert not any("Wugim" in c.spellings for c in name_clusters(r, g))  # resolved


def test_unticked_spelling_is_recorded_as_not_this_name(world) -> None:
    _, vault, g = world
    with ReviewSession(vault, FakeClock()) as r:
        serine = next(c for c in name_clusters(r, g) if "Sérine" in c.spellings)
        chosen = [o for o in serine.occurrences if o.found in ("Sérine", "Seryn")]
        entry_id, _ = apply_cluster(r, g, serine, "Seryn", chosen, ME)
        assert g.is_rejected("sérine", entry_id) is False  # same folded form as a kept one
        assert "sérine" in {x.text.split()[1] for x in r.lines() if "acide" in x.text}


def test_not_a_name_is_remembered_across_sessions(world, tmp_path) -> None:
    chronicle, vault, g = world
    with ReviewSession(vault, FakeClock()) as r:
        family = next(c for c in name_clusters(r, g) if "Wugim" in c.spellings)
        dismiss_cluster(r, g, family, ME)
        assert not any("Wugim" in c.spellings for c in name_clusters(r, g))
    assert all(g.is_rejected(s, None) for s in ("Vugim", "Wugim", "Vouguim"))


def test_glossary_survives_backup_restore_and_retranscription(tmp_path: Path) -> None:
    """User requirement (2026-11-22): review, grow the glossary, restore an earlier
    backup, transcribe the same session again: the glossary is still there and
    drives suggestions; rejected spellings stay rejected."""
    chronicle, vault = scripted_session(tmp_path, FIXTURE_SCRIPT)
    appdata = tmp_path / "appdata"
    backup = tmp_path / "backup"
    shutil.copytree(chronicle.root, backup)  # before any review

    g, _ = open_glossary(chronicle, FakeClock(), appdata)
    with ReviewSession(vault, FakeClock()) as r:
        line = r.lines()[0]
        r.correct_text(line.id, "Seryn ouvre la porte du vaisseau", ME)
        g.add_entry(
            "Seryn",
            ME,
            variants=["Sérine"],
            origin={"type": "correction", "session_id": vault.id},
        )
        family = next(c for c in name_clusters(r, g) if "Wugim" in c.spellings)
        apply_cluster(
            r,
            g,
            family,
            "Vugim",
            [o for o in family.occurrences if o.found != "Vouguim"],
            ME,
        )
    assert g.is_rejected("Vouguim", g.find_canonical("Vugim").id)

    shutil.rmtree(chronicle.root)  # restore the earlier backup: no review, no glossary
    shutil.copytree(backup, chronicle.root)
    texts = [t for name in ("Alice", "Bob", "Cat") for who, t in FIXTURE_SCRIPT if who == name]
    report = transcribe_session(chronicle, vault.id, ScriptedStt(texts), FakeClock())
    assert report.status == "completed"

    g2, rec = open_glossary(chronicle, FakeClock(), appdata)
    assert rec.added_to_chronicle == g.revision and "restored" in rec.message()
    assert sorted(g2.hotword_terms()) == ["Seryn", "Vugim"]
    with ReviewSession(vault, FakeClock()) as r:
        assert r.base is None and r.stt_run_id == report.run_id  # a fresh review
        queue = known_variant_suggestions(r, g2)
        pairs = {(o.found, o.proposed) for o in queue}
        assert ("Sérine", "Seryn") in pairs and ("Wugim", "Vugim") in pairs
        assert ("Vouguim", "Vugim") not in pairs  # rejected before the restore
        vugim = g2.find_canonical("Vugim").id
        for c in name_clusters(r, g2):  # may come back as a name of its own, never as Vugim
            assert not (c.entry_id == vugim and any(fold(s) == "vouguim" for s in c.spellings))
            assert not (c.hint == "Vugim" and any(fold(s) == "vouguim" for s in c.spellings))
