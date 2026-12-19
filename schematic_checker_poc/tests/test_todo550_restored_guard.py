"""TODO-550 D8 backfill guard: every tracked cache listed as restored carries example_pins_by_package,
and its per-package pairs are exactly extraction_meta.pin_numbers_checked.restored. A later re-extraction
or backfill that drops or rewrites the restored pairs fails here. The stem list is written by
tools/pin_restore/restore.py --apply (tests/fixtures/todo550_restored_stems.json)."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from steps.pin_match import split_entry  # noqa: E402

POC = Path(__file__).resolve().parent.parent
FIXTURE = POC / "tests" / "fixtures" / "todo550_restored_stems.json"
STEMS = json.loads(FIXTURE.read_text())["restored_stems"]


SHIPPED_STEMS_FILE = POC.parent / "export" / "shipped_cache_stems.txt"


def _shipped_stems(path=SHIPPED_STEMS_FILE):
    """The ship-list's stems, or None when the file is absent (then nothing is skipped)."""
    if not path.is_file():
        return None
    return {l for l in path.read_text().splitlines() if l.strip() and not l.lstrip().startswith("#")}


def skip_reason(stem, parsed_dir, shipped):
    """TODO-617 (C4): a stem whose pin_groups file is absent AND that is not in the shipped stems
    file is skipped with a reason naming it (the public export carries only the shipped caches).
    A stem that IS on the ship-list but whose file is absent is not skipped: it fails."""
    if (Path(parsed_dir) / stem / "auto" / f"{stem}_pin_groups.json").exists():
        return None
    if shipped is not None and stem not in shipped:
        return (f"{stem}: no pin_groups file and not in export/shipped_cache_stems.txt "
                "(not part of this tree's shipped caches)")
    return None


def _cache(stem):
    return json.loads((POC / "datasheets_parsed" / stem / "auto" / f"{stem}_pin_groups.json").read_text())


def test_skip_rule(tmp_path):
    (tmp_path / "have" / "auto").mkdir(parents=True)
    (tmp_path / "have" / "auto" / "have_pin_groups.json").write_text("{}")
    shipped = {"have", "shipped_but_absent"}
    assert skip_reason("have", tmp_path, shipped) is None                # present: runs
    assert skip_reason("have", tmp_path, None) is None
    reason = skip_reason("espc3fn4", tmp_path, shipped)                  # absent, not shipped: skipped
    assert reason and "espc3fn4" in reason
    assert skip_reason("shipped_but_absent", tmp_path, shipped) is None  # absent but shipped: fails
    assert skip_reason("espc3fn4", tmp_path, None) is None               # no stems file: never skip


@pytest.mark.parametrize("stem", sorted(STEMS))
def test_restored_cache_carries_its_pairs(stem):
    why = skip_reason(stem, POC / "datasheets_parsed", _shipped_stems())
    if why:
        pytest.skip(why)
    c = _cache(stem)
    meta = c["extraction_meta"]["pin_numbers_checked"]
    restored = {(r["group"], r["package"], r["number"], r["name"]) for r in meta["restored"]}
    assert len(meta["restored"]) == STEMS[stem] == len(restored)
    have = set()
    for gi, g in enumerate(c["pin_groups"]):
        names = {split_entry(e)[2] for e in g.get("example_pins") or [] if split_entry(e)[0] == "name"}
        for K, ents in (g.get("example_pins_by_package") or {}).items():
            assert K in meta["packages"]
            for e in ents:
                kind, n, nm = split_entry(e)
                assert kind == "pair" and nm in names
                have.add((gi, K, n, nm))
    assert have == restored


def test_fixture_total():
    d = json.loads(FIXTURE.read_text())
    assert sum(STEMS.values()) == d["restored_pairs"]
