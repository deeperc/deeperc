"""TODO-657: wild_ingest root tie-break for true-orphan sheets (TODO-651 Rulings, 2026-12-04,
decision 3). Fixtures are synthetic and built in tmp_path."""
from preprocess.wild_ingest import classify_repo, ingest_repos


def _sheet(path, *children):
    body = "".join('(sheet (property "Sheetfile" "%s"))\n' % c for c in children)
    path.write_text("(kicad_sch (version 20230121)\n%s)\n" % body)


def _project(tmp_path, stem="proj", pros=1):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / (stem + ".kicad_pro")).write_text("{}")
    for i in range(1, pros):
        (tmp_path / ("extra%d.kicad_pro" % i)).write_text("{}")
    return tmp_path


def test_a_true_orphan_resolves_to_stem_sheet(tmp_path):
    d = _project(tmp_path)
    _sheet(d / "proj.kicad_sch", "child.kicad_sch")
    _sheet(d / "child.kicad_sch")
    _sheet(d / "orphan.kicad_sch")
    c = classify_repo(d)
    assert c.status == "CLEAR"
    assert c.root.name == "proj.kicad_sch"
    assert [s.name for s in c.skipped] == ["orphan.kicad_sch"]
    assert "orphan.kicad_sch" in c.reason


def test_a_skip_is_disclosed_in_wrapper_result(tmp_path):
    d = _project(tmp_path)
    _sheet(d / "proj.kicad_sch")
    _sheet(d / "orphan.kicad_sch")
    out = ingest_repos([d], tmp_path / "out", dry_run=True)
    assert out["results"][0]["status"] == "CLEAR"
    assert out["results"][0]["skipped"] == ["orphan.kicad_sch"]


def test_b_case_mismatched_reference_stays_ambiguous(tmp_path):
    d = _project(tmp_path)
    _sheet(d / "proj.kicad_sch", "Other.kicad_sch")
    _sheet(d / "other.kicad_sch")
    c = classify_repo(d)
    assert c.status == "AMBIGUOUS"
    assert "letter case" in c.reason
    assert "other.kicad_sch" in c.reason and "Other.kicad_sch" in c.reason


def test_c_orphan_that_references_a_child_stays_ambiguous(tmp_path):
    d = _project(tmp_path)
    _sheet(d / "proj.kicad_sch")
    _sheet(d / "extra.kicad_sch", "leaf.kicad_sch")
    _sheet(d / "leaf.kicad_sch")
    c = classify_repo(d)
    assert c.status == "AMBIGUOUS"
    assert "need exactly 1" in c.reason
    assert not c.skipped


def test_d_two_zero_incoming_none_named_by_stem(tmp_path):
    d = _project(tmp_path)
    _sheet(d / "one.kicad_sch")
    _sheet(d / "two.kicad_sch")
    c = classify_repo(d)
    assert c.status == "AMBIGUOUS"


def test_e_orphan_plus_unreached_cycle_still_fails_reach_check(tmp_path):
    d = _project(tmp_path)
    _sheet(d / "proj.kicad_sch")
    _sheet(d / "orphan.kicad_sch")
    _sheet(d / "cyca.kicad_sch", "cycb.kicad_sch")
    _sheet(d / "cycb.kicad_sch", "cyca.kicad_sch")
    c = classify_repo(d)
    assert c.status == "AMBIGUOUS"
    assert "does not reach 2 file(s)" in c.reason
    assert "orphan.kicad_sch" not in c.reason


def test_two_kicad_pro_files_unchanged(tmp_path):
    d = _project(tmp_path, pros=2)
    _sheet(d / "proj.kicad_sch")
    _sheet(d / "orphan.kicad_sch")
    c = classify_repo(d)
    assert c.status == "MULTI_PROJECT"
    assert not c.skipped
