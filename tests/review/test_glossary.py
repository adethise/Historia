"""Campaign glossary durability and matching (ADR 0010).

Guards: losing review knowledge when an older backup is restored (user
requirement, 2026-11-22), the two glossary copies diverging, a variant folding
before its entry, and matching helpers that would merge ordinary words into names.
"""

import json
import shutil
import uuid
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.glossary import Glossary, GlossaryError, open_glossary
from historia.review.matching import (
    changed_phrases,
    fold,
    looks_like_name,
    phonetic,
    phrase_matches,
    similarity,
    tokens,
)
from historia.storage.chronicle import Chronicle
from historia.storage.journal import append_jsonl

ME = "Ana"


@pytest.fixture
def chron(tmp_path: Path) -> Chronicle:
    return Chronicle.create(tmp_path / "Chronicle", "C", FakeClock())


@pytest.fixture
def mirror(tmp_path: Path) -> Path:
    return tmp_path / "appdata" / "glossaries"


def test_entry_with_variants_survives_restart_in_both_copies(chron, mirror) -> None:
    clock = FakeClock()  # every event gets the same timestamp: order must still hold
    g = Glossary(chron, clock, mirror)
    eid = g.add_entry("Seryn", ME, variants=["Sérine"], origin={"type": "test"})
    g.add_variant(eid, "Serine", ME)  # folds to the same spelling: already known
    assert g.add_variant(eid, "Céryne", ME)
    again = Glossary(chron, clock, mirror)
    entry = again.entries[eid]
    assert entry.canonical == "Seryn" and set(entry.variants) == {"serine", "ceryne"}
    assert not again.problems
    assert g.path.read_bytes().count(b"\n") == g.mirror_path.read_bytes().count(b"\n") == 3


def test_restoring_an_older_chronicle_backup_keeps_the_glossary(chron, mirror, tmp_path) -> None:
    g, _ = open_glossary(chron, FakeClock(), mirror)
    g.add_entry("Marata", ME, variants=["Maratha"])
    backup = tmp_path / "backup"
    shutil.copytree(chron.root, backup)  # the backup has only Marata
    g.add_entry("Tech Tina", ME, variants=["Tech"], ambiguous={"Tech"})
    rid = g.find_canonical("Marata").id
    g.add_variant(rid, "marathon", ME, ambiguous=True)

    shutil.rmtree(chron.root)  # restore the older backup over the Chronicle
    shutil.copytree(backup, chron.root)
    g2, report = open_glossary(chron, FakeClock(), mirror)
    assert report.added_to_chronicle == 3 and "restored from your local copy" in report.message()
    assert {e.canonical for e in g2.active_entries()} == {"Marata", "Tech Tina"}
    assert g2.find_canonical("Marata").variants["marathon"].ambiguous
    _, again = open_glossary(chron, FakeClock(), mirror)
    assert again.restored == 0 and again.message() is None  # reconciling is idempotent


def test_new_machine_gets_the_chronicle_glossary(chron, mirror, tmp_path) -> None:
    g = Glossary(chron, FakeClock(), mirror)
    g.add_entry("Seryn", ME, variants=["Sérine"])
    other_machine = tmp_path / "other" / "glossaries"
    g2, report = open_glossary(chron, FakeClock(), other_machine)
    assert report.added_to_mirror == 2 and g2.find_canonical("Seryn") is not None
    assert (other_machine / chron.id / "glossary.jsonl").is_file()


def test_torn_line_in_one_copy_is_repaired_from_the_other(chron, mirror) -> None:
    g = Glossary(chron, FakeClock(), mirror)
    g.add_entry("Seryn", ME, variants=["Sérine"])
    data = g.path.read_bytes()
    g.path.write_bytes(data[: len(data) - 20])  # crash mid-append in the Chronicle copy
    g2, report = open_glossary(chron, FakeClock(), mirror)
    assert any("torn" in u for u in report.unreadable)
    assert report.added_to_chronicle == 1
    assert "serine" in g2.find_canonical("Seryn").variants
    assert g2.path.read_bytes().endswith(b"\n")  # the torn bytes are isolated


def test_export_and_import_merge_by_union(chron, mirror, tmp_path) -> None:
    g = Glossary(chron, FakeClock(), mirror)
    g.add_entry("Seryn", ME, variants=["Sérine"])
    exported = tmp_path / "glossary-export.jsonl"
    assert g.export_to(exported) == 2
    other = Chronicle.create(tmp_path / "Other", "O", FakeClock())
    h = Glossary(other, FakeClock(), mirror)
    h.add_entry("Marata", ME)
    assert len(h.import_preview(exported)) == 2
    assert h.import_from(exported) == 2
    assert h.import_preview(exported) == [] and h.import_from(exported) == 0
    assert {e.canonical for e in h.active_entries()} == {"Seryn", "Marata"}


def test_rejected_spellings_are_remembered(chron, mirror) -> None:
    g = Glossary(chron, FakeClock(), mirror)
    eid = g.add_entry("Scorn", ME)
    g.reject_spelling("Discord", ME, entry_id=eid, note="the app, said for real")
    g2 = Glossary(chron, FakeClock(), mirror)
    assert g2.is_rejected("discord", eid) and not g2.is_rejected("discord", None)
    g2.withdraw_rejection("Discord", ME, entry_id=eid)
    assert not Glossary(chron, FakeClock(), mirror).is_rejected("Discord", eid)


def test_invalid_changes_are_refused_and_write_nothing(chron, mirror) -> None:
    g = Glossary(chron, FakeClock(), mirror)
    g.add_entry("Seryn", ME)
    with pytest.raises(GlossaryError, match="already"):
        g.add_entry("seryn", ME)
    with pytest.raises(GlossaryError, match="reviewer name"):
        g.add_entry("Marata", "")
    assert g.revision == 1


def test_retire_rename_and_hotword_terms(chron, mirror) -> None:
    g = Glossary(chron, FakeClock(), mirror)
    a = g.add_entry("Seryn", ME)
    b = g.add_entry("Marata", ME)
    g.rename(a, "Séryn", ME)
    g.retire(b, ME)
    assert g.hotword_terms() == ["Séryn"]
    g.restore(b, ME)
    assert sorted(g.hotword_terms()) == ["Marata", "Séryn"]


# -- matching ------------------------------------------------------------------------------


def test_tokens_strip_elisions_and_punctuation() -> None:
    toks = tokens("Alors, d'Anastasia et l’Ordre: Tech-Tina !")
    assert [t.text for t in toks] == ["Alors", "Anastasia", "et", "Ordre", "Tech-Tina"]
    text = "Alors, d'Anastasia"
    t = toks[1]
    assert text[t.start : t.end] == "Anastasia"


def test_changed_phrases_reports_name_edits() -> None:
    assert changed_phrases("Sérine ouvre la porte", "Seryn ouvre la porte") == [("Sérine", "Seryn")]
    assert changed_phrases("salut Tech ça va", "salut Tech Tina ça va") == [("Tech", "Tech Tina")]
    assert changed_phrases("on va au marathon", "on va au Marata") == [("marathon", "Marata")]
    assert changed_phrases("même texte", "même texte") == []


def test_phrase_matches_whole_tokens_only() -> None:
    text = "Sérine, sérine et Sérinette d'Sérine"
    assert len(phrase_matches(text, "Sérine")) == 3  # not inside "Sérinette"
    assert phrase_matches("salut Tech Tina", "Tech Tina") == [(6, 15)]


def test_phonetic_groups_spellings_but_not_ordinary_words() -> None:
    family = ["Vugim", "Wugim", "Vouguim", "Voguim"]
    assert len({phonetic(x) for x in family}) <= 2
    assert all(similarity("Vugim", x) >= 0.6 for x in family)
    assert similarity("Vugim", "vin") < 0.6
    assert similarity("Seryn", "Sérine") >= 0.6
    assert fold("Sérine") == "serine"


def test_looks_like_name() -> None:
    assert looks_like_name("Seryn") and looks_like_name("Tech Tina")
    assert not looks_like_name("marathon") and not looks_like_name("Tech tina")


def test_older_entries_with_a_category_still_load_and_new_ones_have_none(chron, mirror) -> None:
    """Categories were dropped (ADR 0010 amendment): a category describes an entity,
    and an entry is a spelling. Glossaries written before keep their events
    unchanged and still load; the category in them is ignored."""
    g = Glossary(chron, FakeClock(), mirror)
    g.add_entry("Warg", ME, variants=["Varg"])
    events = [json.loads(line) for line in g.path.read_text(encoding="utf-8").splitlines()]
    created = next(e for e in events if e["type"] == "entry_created")
    assert "kind" not in created
    # An entry as earlier versions wrote it, appended to the Chronicle copy.
    old = dict(created, id=str(uuid.uuid4()), entry_id=str(uuid.uuid4()))
    old.update(canonical="Lébéda", kind="place", lamport=created["lamport"] + 10)
    append_jsonl(g.path, old)
    h = Glossary(chron, FakeClock(), mirror)
    assert not h.problems
    assert sorted(e.canonical for e in h.active_entries()) == ["Lébéda", "Warg"]


def test_removed_entry_is_gone_for_good_and_survives_restore(chron, mirror, tmp_path) -> None:
    """User request (2026-11-22): remove entries added by mistake, not only retire
    them. Removal is an event too, so the union merge cannot bring the entry back."""
    g, _ = open_glossary(chron, FakeClock(), mirror)
    keep = g.add_entry("Vugim", ME, variants=["Wugim"])
    wrong = g.add_entry("Je", ME, variants=["Jeu"])
    g.reject_spelling("Jet", ME, entry_id=wrong, note="unticked in a name cluster")
    g.reject_spelling("Discord", ME)  # "not a name": not about the entry, stays
    backup = tmp_path / "backup"
    shutil.copytree(chron.root, backup)  # a backup from before the removal

    g.remove_entry(wrong, ME)
    assert wrong not in g.entries and g.find_canonical("Je") is None
    assert g.hotword_terms() == ["Vugim"] and g.entries_with_variant("Jeu") == []
    assert not g.is_rejected("Jet", wrong) and g.is_rejected("Discord", None)
    with pytest.raises(GlossaryError, match="unknown"):
        g.remove_entry(wrong, ME)  # nothing left to remove

    shutil.rmtree(chron.root)  # restore the older backup: it still has "Je"
    shutil.copytree(backup, chron.root)
    g2, report = open_glossary(chron, FakeClock(), mirror)
    assert report.added_to_chronicle == 1  # the removal, put back from the local copy
    assert set(g2.entries) == {keep} and not g2.problems

    # An edit to the entry made on another copy before it saw the removal is ignored.
    created = next(e for e in g2.events if e["type"] == "entry_created" and e["entry_id"] == wrong)
    late = dict(
        created,
        id=str(uuid.uuid4()),
        type="variant_added",
        spelling="Jeux",
        ambiguous=False,
        lamport=max(e["lamport"] for e in g2.events) + 1,
    )
    append_jsonl(g2.path, late)
    g3 = Glossary(chron, FakeClock(), mirror)
    assert set(g3.entries) == {keep} and not g3.problems
    g3.add_entry("Je", ME)  # the spelling is free again
