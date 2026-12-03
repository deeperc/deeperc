"""TODO-498: the recall harness never reuses a stored report; kicad-cli exports are keyed on the
kicad-cli version; check_report_provenance finds a PDF-free cache by its stamped cache_stem; and
run_checks --resume counts kb/vendor JSON as source.

All fixtures live in tmp dirs; no real report, export, cache or KB file is read or changed.
"""
import json
import os
import sys
import time
import types

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from provenance import check_report_provenance, checker_code_hash, sha256_file  # noqa: E402

_LIVE_CODE = checker_code_hash()


def _cache(parsed_dir, stem, source_hash):
    p = parsed_dir / stem / "auto" / f"{stem}_pin_groups.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"pin_groups": [], "provenance": {"source_hash": source_hash}}))
    return p


def _pdf_free_report(tmp_path, stamped_hash, body_sha, stem="bl4054b-42tprn"):
    net = tmp_path / "board.net"
    net.write_text("(export (version E))")
    part = "BL4054B-42TPRN(SOT23-5)"
    em = {part: {"pdf_path": None, "cache_stem": stem, "cache_tier": "canonical",
                 "source_hash": stamped_hash}}
    if stem is None:
        em[part].pop("cache_stem")
    return {
        "source_netlist": str(net),
        "provenance": {"cache_source_hashes": {part: stamped_hash},
                       "cache_body_sha256s": {part: body_sha},
                       "input_netlist_sha256": sha256_file(net),
                       "checker_code_hash": _LIVE_CODE},
        "extraction_metadata": em,
    }


# ── provenance: PDF-free cache found by cache_stem ───────────────────────────
def test_pdf_free_cache_verified_by_stem_reads_current(tmp_path):
    cp = _cache(tmp_path, "bl4054b-42tprn", "H1")
    rep = _pdf_free_report(tmp_path, "H1", sha256_file(cp))
    assert check_report_provenance(rep, str(tmp_path)) == ("current", [])


def test_pdf_free_cache_hash_changed_reads_stale(tmp_path):
    cp = _cache(tmp_path, "bl4054b-42tprn", "H1")
    rep = _pdf_free_report(tmp_path, "H0", sha256_file(cp))
    verdict, issues = check_report_provenance(rep, str(tmp_path))
    assert verdict == "stale"
    assert [(i["axis"], i["reason"]) for i in issues] == [("cache", "hash_mismatch")]


def test_pdf_free_cache_body_changed_reads_stale(tmp_path):
    _cache(tmp_path, "bl4054b-42tprn", "H1")
    rep = _pdf_free_report(tmp_path, "H1", "0" * 64)
    verdict, issues = check_report_provenance(rep, str(tmp_path))
    assert verdict == "stale"
    assert [(i["axis"], i["reason"]) for i in issues] == [("cache_body", "body_sha_mismatch")]


def test_pdf_free_cache_missing_reads_stale(tmp_path):
    rep = _pdf_free_report(tmp_path, "H1", None)
    verdict, issues = check_report_provenance(rep, str(tmp_path))
    assert verdict == "stale" and issues[0]["reason"] == "cache_missing"


def test_no_pdf_path_and_no_stem_still_reads_stale(tmp_path):
    rep = _pdf_free_report(tmp_path, "H1", None, stem=None)
    verdict, issues = check_report_provenance(rep, str(tmp_path))
    assert verdict == "stale" and issues[0]["reason"] == "no_pdf_path_in_report"


# ── harness: no reuse, and a run that writes nothing never serves the old file ─
def test_stored_report_removed_when_run_writes_nothing(tmp_path, monkeypatch):
    rrh = pytest.importorskip("run_recall_harness")
    rrh._REPORT_FRESHNESS.update(reused_fresh=0, generated_new=0, regenerated=0, rerun_stale=[])
    report_path = tmp_path / "rep.json"
    report_path.write_text(json.dumps({"marker": "STORED"}))
    monkeypatch.setattr(rrh.rct, "run_one", lambda **kw: {"status": "pass"})
    out = rrh.run_pipeline(tmp_path / "x.net", report_path)
    assert "pipeline_error" in out and out.get("marker") != "STORED"
    assert not report_path.exists()
    assert rrh._REPORT_FRESHNESS["regenerated"] == 0 and rrh._REPORT_FRESHNESS["reused_fresh"] == 0


def test_new_report_counted_generated_new(tmp_path, monkeypatch):
    rrh = pytest.importorskip("run_recall_harness")
    rrh._REPORT_FRESHNESS.update(reused_fresh=0, generated_new=0, regenerated=0, rerun_stale=[])
    report_path = tmp_path / "rep.json"

    def fake_run_one(**kw):
        report_path.write_text(json.dumps({"marker": "NEW"}))
    monkeypatch.setattr(rrh.rct, "run_one", fake_run_one)
    assert rrh.run_pipeline(tmp_path / "x.net", report_path)["marker"] == "NEW"
    assert rrh._REPORT_FRESHNESS["generated_new"] == 1


# ── harness: export key carries the kicad-cli version ────────────────────────
def _fake_kicad(monkeypatch, rrh, version, exports):
    def fake_run(cmd, **kw):
        if cmd[:2] == ["kicad-cli", "version"]:
            if version is None:
                return types.SimpleNamespace(returncode=1, stdout="", stderr="no")
            return types.SimpleNamespace(returncode=0, stdout=version + "\n", stderr="")
        assert cmd[:4] == ["kicad-cli", "sch", "export", "netlist"]
        dest = cmd[cmd.index("--output") + 1]
        with open(dest, "w") as f:
            f.write(f"EXPORT {version}")
        exports.append(dest)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(rrh.subprocess, "run", fake_run)
    monkeypatch.setattr(rrh, "_KICAD_CLI_VERSION", [])
    rrh._EXPORT_FRESHNESS.update(exported=0, reused_fresh=0, reexported_stale=0)


def test_export_key_net_source_is_bare_sha(tmp_path):
    rrh = pytest.importorskip("run_recall_harness")
    src = tmp_path / "m.net"; src.write_text("X")
    assert rrh.export_key(src, sha256_file(src)) == sha256_file(src)


def test_sch_export_keyed_on_kicad_version(tmp_path, monkeypatch):
    rrh = pytest.importorskip("run_recall_harness")
    exports = []
    _fake_kicad(monkeypatch, rrh, "10.0.1", exports)
    src = tmp_path / "s.kicad_sch"; src.write_text("(kicad_sch)")
    dest = tmp_path / "exp" / "s.net"
    srch = tmp_path / "exp" / "s.net.srchash"

    assert rrh.export_net(src, dest) == (True, "exported")
    assert srch.read_text() == f"{sha256_file(src)} kicad-cli 10.0.1"
    assert rrh.export_net(src, dest) == (True, "cached") and len(exports) == 1

    _fake_kicad(monkeypatch, rrh, "10.0.2", exports)        # kicad-cli upgraded
    assert rrh.export_net(src, dest) == (True, "reexported_stale") and len(exports) == 2
    assert srch.read_text() == f"{sha256_file(src)} kicad-cli 10.0.2"


def test_legacy_sha_only_sidecar_reexports_sch(tmp_path, monkeypatch):
    rrh = pytest.importorskip("run_recall_harness")
    exports = []
    _fake_kicad(monkeypatch, rrh, "10.0.1", exports)
    src = tmp_path / "s.kicad_sch"; src.write_text("(kicad_sch)")
    dest = tmp_path / "exp" / "s.net"; dest.parent.mkdir(parents=True)
    dest.write_text("OLD")
    (tmp_path / "exp" / "s.net.srchash").write_text(sha256_file(src))  # pre-TODO-498 sidecar
    assert rrh.export_net(src, dest) == (True, "reexported_stale") and len(exports) == 1


def test_unknown_kicad_version_never_reuses(tmp_path, monkeypatch):
    rrh = pytest.importorskip("run_recall_harness")
    exports = []
    _fake_kicad(monkeypatch, rrh, None, exports)
    src = tmp_path / "s.kicad_sch"; src.write_text("(kicad_sch)")
    dest = tmp_path / "exp" / "s.net"
    srch = tmp_path / "exp" / "s.net.srchash"
    srch.parent.mkdir(parents=True)
    srch.write_text(sha256_file(src))                         # a leftover sha-only sidecar
    assert rrh.export_net(src, dest)[0] and not srch.exists()
    assert rrh.export_net(src, dest)[1] == "reexported_stale" and len(exports) == 2


# ── run_checks --resume: kb/vendor JSON counts as source ─────────────────────
def test_resume_mtime_guard_counts_kb_json(tmp_path, monkeypatch):
    rct = pytest.importorskip("run_checks")
    kb = tmp_path / "kb" / "vendor" / "x"
    kb.mkdir(parents=True)
    j = kb / "part.json"; j.write_text("{}")
    future = time.time() + 10 * 365 * 86400
    os.utime(j, (future, future))
    monkeypatch.setattr(rct, "PROJECT_ROOT", tmp_path)
    assert rct.newest_checker_source_mtime() == pytest.approx(future)
