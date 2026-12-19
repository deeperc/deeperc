"""TODO-677: corpus-mode report names, schematic skip reason, hash-checked resume,
and the output-dir path fallback in run_checks.

Everything here fakes ``run_one`` / ``is_eligible`` / ``_init_resolver``: no pipeline,
no network, tmp_path only.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))

import run_checks as rct  # noqa: E402

NET_TEXT = "(export (version D))\n"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _sha8(rel: str) -> str:
    return hashlib.sha256(rel.encode()).hexdigest()[:8]


# ── D1: names ────────────────────────────────────────────────────────────────
def test_non_colliding_name_unchanged_from_base(tmp_path):
    c = tmp_path
    (c / "sub").mkdir()
    p1, p2 = c / "Board.net", c / "sub" / "x.kicad_sch"
    names = rct.assign_report_names([p1, p2], c)
    assert names[p1] == "board.json"
    assert names[p2] == "sub__x.json"


def test_final_extension_only_is_stripped(tmp_path):
    c = tmp_path
    p = c / "a.network" / "z.net"
    assert rct.report_filename(p, c) == "a.network__z.json"


def test_anywhere_strip_pair_no_longer_collides(tmp_path):
    # BASE stripped ".net" anywhere, so both became "awork__z.json".
    c = tmp_path
    pa, pb = c / "a.network" / "z.net", c / "awork" / "z.net"
    names = rct.assign_report_names([pa, pb], c)
    assert names[pa] == "a.network__z.json"
    assert names[pb] == "awork__z.json"


@pytest.mark.parametrize("a,b", [
    ("a/b.net", "a__b.net"),
    ("Board.net", "board.net"),
])
def test_collision_pairs_get_distinct_names(tmp_path, a, b):
    c = tmp_path
    pa, pb = c / a, c / b
    names = rct.assign_report_names([pa, pb], c)
    assert names[pa] != names[pb]
    assert names[pa].lower() != names[pb].lower()
    assert names[pa].endswith(f"_{_sha8(a)}.json")
    assert names[pb].endswith(f"_{_sha8(b)}.json")


# ── harness: drive main() with fakes ─────────────────────────────────────────
def _fake_report(netlist_path, output_path, input_sha=None, extra_prov=None):
    prov = {"input_netlist_sha256": input_sha or _sha(netlist_path)}
    prov.update(extra_prov or {})
    report = {
        "schema_version": 1, "source_netlist": str(netlist_path),
        "provenance": prov,
        "summary": {"total_nets_checked": 1, "pass": 1, "warn": 0, "fail": 0,
                    "unresolvable": 0},
        "results": [{"status": "PASS"}],
        "power_supply_results": [], "structural_integrity_results": [],
        "peripheral_integrity_results": [], "pullup_value_results": [],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report))


def _drive(monkeypatch, corpus, out, extra=(), prior_existed=None):
    calls = []

    def fake_run_one(netlist_path, corpus_dir, datasheets_dir, output_path,
                     skip_confirm, tracer_net=None):
        if prior_existed is not None:
            prior_existed[str(output_path)] = output_path.exists()
        calls.append(netlist_path)
        _fake_report(netlist_path, output_path)
        return {"status": "all_pass", "fail_count": 0, "warn_count": 0,
                "pass_count": 1, "nets_checked": 1, "wall_time_seconds": 0.0,
                "step_times_seconds": {}}

    monkeypatch.setattr(rct, "run_one", fake_run_one)
    monkeypatch.setattr(rct, "_init_resolver", lambda *a, **k: None)
    monkeypatch.setattr(rct, "is_eligible",
                        lambda p, d: (True, ["U1"], [], []))
    monkeypatch.setattr(rct, "newest_checker_source_mtime", lambda: 0.0)
    ds = corpus / "_ds"
    ds.mkdir(exist_ok=True)
    monkeypatch.setattr(sys, "argv", [
        "run_checks.py", "--corpus-dir", str(corpus), "--datasheets-dir", str(ds),
        "--output-dir", str(out), "--skip-confirm", *extra])
    rct.main()
    return calls


def _board(corpus, rel):
    p = corpus / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(NET_TEXT + rel)
    return p


@pytest.mark.parametrize("a,b", [
    ("a/b.net", "a__b.net"),
    ("Board.net", "board.net"),
])
def test_collision_pairs_give_distinct_reports(tmp_path, monkeypatch, a, b):
    corpus, out = tmp_path / "corpus", tmp_path / "out"
    _board(corpus, a)
    _board(corpus, b)
    if (corpus / a).samefile(corpus / b):
        pytest.skip("filesystem is case-insensitive")
    calls = _drive(monkeypatch, corpus, out)
    assert len(calls) == 2
    reports = sorted(p.name for p in (out / "reports").glob("*.json"))
    assert len(reports) == 2
    summary = json.loads((out / "summary.json").read_text())
    assert len({r["report"] for r in summary["per_netlist"]}) == 2


# ── D1: --board overwrite warning ────────────────────────────────────────────
def test_board_mode_warns_when_overwriting_other_source(tmp_path, monkeypatch, capsys):
    out = tmp_path / "out"
    b1 = _board(tmp_path / "one", "same.net")
    b2 = _board(tmp_path / "two", "same.net")
    (out / "reports").mkdir(parents=True)
    _fake_report(b1, out / "reports" / "same.json")

    monkeypatch.setattr(rct, "_init_resolver", lambda *a, **k: None)

    def fake_run_one(netlist_path, corpus_dir, datasheets_dir, output_path,
                     skip_confirm, tracer_net=None):
        _fake_report(netlist_path, output_path)
        return {"status": "all_pass", "fail_count": 0, "warn_count": 0,
                "pass_count": 1, "nets_checked": 1, "wall_time_seconds": 0.0}

    monkeypatch.setattr(rct, "run_one", fake_run_one)
    monkeypatch.setattr(rct, "_render_findings", lambda r: "")
    monkeypatch.setattr(sys, "argv", [
        "run_checks.py", "--corpus-dir", str(tmp_path / "two"),
        "--datasheets-dir", str(tmp_path), "--output-dir", str(out),
        "--board", str(b2), "--skip-confirm"])
    with pytest.raises(SystemExit):
        rct.main()
    err = capsys.readouterr().err
    assert "overwriting same.json" in err
    assert str(b1) in err and str(b2) in err
    assert (out / "reports" / "same.json").exists()  # name unchanged: <stem>.json


# ── D2: schematic with a sibling .net ────────────────────────────────────────
def test_schematic_beside_net_is_skipped_with_own_counter(tmp_path, monkeypatch):
    corpus, out = tmp_path / "corpus", tmp_path / "out"
    _board(corpus, "d/b.net")
    _board(corpus, "d/b.kicad_sch")      # sibling .net present -> skipped
    _board(corpus, "d/lone.kicad_sch")   # no sibling .net -> behaves as today
    calls = _drive(monkeypatch, corpus, out)
    assert sorted(p.name for p in calls) == ["b.net", "lone.kicad_sch"]
    summary = json.loads((out / "summary.json").read_text())
    assert summary["skipped_schematic_net_present"] == 1
    assert summary["skipped_parse_error"] == 0
    det = [s for s in summary["skipped_details"]
           if s["reason"] == "schematic_net_present"]
    assert [s["netlist"] for s in det] == ["d/b.kicad_sch"]
    # the .net keeps its un-suffixed name: the skipped schematic is not a collision
    assert (out / "reports" / "d__b.json").exists()


# ── D3: resume ───────────────────────────────────────────────────────────────
def _prepare_resume(tmp_path, monkeypatch):
    corpus, out = tmp_path / "corpus", tmp_path / "out"
    board = _board(corpus, "x.net")
    _drive(monkeypatch, corpus, out)               # first run writes the report
    rp = out / "reports" / "x.json"
    future = time.time() + 1000
    os.utime(rp, (future, future))
    return corpus, out, board, rp


def test_resume_reuses_a_current_report(tmp_path, monkeypatch, capsys):
    corpus, out, board, rp = _prepare_resume(tmp_path, monkeypatch)
    capsys.readouterr()
    calls = _drive(monkeypatch, corpus, out, extra=("--resume",))
    assert calls == []
    assert "resumed from report" in capsys.readouterr().out


def test_resume_reruns_when_netlist_changed(tmp_path, monkeypatch, capsys):
    corpus, out, board, rp = _prepare_resume(tmp_path, monkeypatch)
    board.write_text(NET_TEXT + "changed")
    capsys.readouterr()
    calls = _drive(monkeypatch, corpus, out, extra=("--resume",))
    assert calls == [board]
    assert "input axis" in capsys.readouterr().out


def test_resume_reruns_on_cache_hash_mismatch(tmp_path, monkeypatch, capsys):
    corpus, out, board, rp = _prepare_resume(tmp_path, monkeypatch)
    report = json.loads(rp.read_text())
    # a stamped part hash with no resolvable cache = cache-axis mismatch
    report["provenance"]["cache_source_hashes"] = {"U1": "deadbeef"}
    report["extraction_metadata"] = {}
    rp.write_text(json.dumps(report))
    os.utime(rp, (time.time() + 1000,) * 2)
    capsys.readouterr()
    calls = _drive(monkeypatch, corpus, out, extra=("--resume",))
    assert calls == [board]
    outtxt = capsys.readouterr().out
    assert "provenance stale on cache axis" in outtxt


@pytest.mark.parametrize("payload", ["not json {", "[1, 2]", '{"summary": 5}'])
def test_resume_reruns_unreadable_report(tmp_path, monkeypatch, capsys, payload):
    corpus, out, board, rp = _prepare_resume(tmp_path, monkeypatch)
    rp.write_text(payload)
    os.utime(rp, (time.time() + 1000,) * 2)
    capsys.readouterr()
    calls = _drive(monkeypatch, corpus, out, extra=("--resume",))
    assert calls == [board]
    assert "unreadable report" in capsys.readouterr().out


def test_old_report_removed_before_rerun(tmp_path, monkeypatch):
    corpus, out, board, rp = _prepare_resume(tmp_path, monkeypatch)
    seen = {}
    _drive(monkeypatch, corpus, out, prior_existed=seen)   # no --resume: reruns
    assert seen == {str(rp): False}


# ── D4: output dir outside the project root / symlinked ──────────────────────
def test_output_dir_outside_root_finishes_with_summary(tmp_path, monkeypatch):
    corpus, out = tmp_path / "corpus", tmp_path / "elsewhere" / "out"
    _board(corpus, "x.net")
    _drive(monkeypatch, corpus, out)
    summary = json.loads((out / "summary.json").read_text())
    rep = summary["per_netlist"][0]["report"]
    assert Path(rep).is_absolute() and Path(rep).exists()


def test_symlinked_output_dir_finishes_with_summary(tmp_path, monkeypatch):
    corpus = tmp_path / "corpus"
    real = tmp_path / "real_out"
    real.mkdir()
    link = tmp_path / "link_out"
    link.symlink_to(real, target_is_directory=True)
    _board(corpus, "x.net")
    _drive(monkeypatch, corpus, link)
    assert (real / "summary.json").exists()
    assert (real / "summary.csv").exists()
