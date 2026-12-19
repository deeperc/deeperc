"""Typed PipelineFailure + its three per-driver surfaces (Phase 4, spec §3.4).

Fixture: the parse-error board from the driver-agreement recon (STM32F030K6.kicad_sch —
a schematic source, not a .net export → step_02 raises). It is asserted through all three
driver presentations of the SAME unified failure:

  * SEMANTIC   — run_board returns a typed PipelineFailure(kind="parse", stage="02")
  * SURFACE 1  — main.py: stderr `[STEP 02] …` + exit 1, no report
  * SURFACE 2  — corpus full-run: eligibility catches the parse (board is skipped)
  * SURFACE 3  — corpus --board: D7b — surfaces the failure + exits NONZERO
                 (it used to print `0 PASS 0 WARN 0 FAIL` and exit 0)
"""
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
POC = REPO / "schematic_checker_poc"
sys.path.insert(0, str(POC))
sys.path.insert(0, str(REPO))

import pipeline
import run_checks as rct

PARSE_BOARD = next(REPO.glob("netlist_corpus/**/STM32F030K6.kicad_sch"), None)

# TODO-426: main.py's exit code must gate on the cross-axis classify_report() verdict,
# not just the signal-only (step_08) fail bucket — my_stm32_board_i2c_swap has a
# peripheral-only FAIL (SDA/SCL swap) with a zero signal-bucket fail count, so the old
# `report["summary"]["fail"]` check exited 0 on a has_fail board.
I2C_SWAP_BOARD = REPO / "examples" / "my_stm32_board_i2c_swap" / "my_stm32_board_i2c_swap.net"
# TODO-428: repointed from an unmanifested netlist_corpus board to the shipped,
# manifested corrected twin — this fixture (and therefore this test) now exists
# and runs in a public clone, not only in the private corpus checkout. The twin
# is the swap board with its I2C2 SDA/SCL crossing fixed; it passes with the swap
# board's 2 unrelated peripheral UNRESOLVABLE findings present (logs/recon_417_428.md
# Part 2 / Notion TODO-428's ruled semantics: UNRESOLVABLE never blocks a pass). Since
# schema 1.0 (TODO-558) that verdict reads pass_with_unresolvable, still exit 0.
ALL_PASS_BOARD = (REPO / "examples" / "my_stm32_board_i2c_fixed" /
                  "my_stm32_board_i2c_fixed.net")


@pytest.mark.skipif(PARSE_BOARD is None, reason="parse-error fixture board not on disk")
def test_run_board_returns_typed_parse_failure():
    ctx = pipeline.PipelineContext(netlist_path=str(PARSE_BOARD), skip_confirm=True)
    outcome = pipeline.run_board(ctx)
    assert isinstance(outcome, pipeline.PipelineFailure)
    assert outcome.kind == "parse"
    assert outcome.stage == "02"
    assert outcome.detail.startswith("ERROR:")
    assert "kicad_sch" in outcome.detail.lower() or "not a netlist" in outcome.detail.lower()


@pytest.mark.skipif(PARSE_BOARD is None, reason="parse-error fixture board not on disk")
def test_surface2_corpus_fullrun_eligibility_skips_it():
    eligible, resolved, blocking, nonblocking = rct.is_eligible(
        PARSE_BOARD, REPO / "netlist_corpus" / "datasheets")
    assert eligible is False
    assert any("PARSE_ERROR" in b for b in blocking)


@pytest.mark.skipif(PARSE_BOARD is None, reason="parse-error fixture board not on disk")
def test_run_one_maps_failure_to_pipeline_error(tmp_path):
    result = rct.run_one(
        netlist_path=PARSE_BOARD, corpus_dir=REPO / "netlist_corpus",
        datasheets_dir=REPO / "netlist_corpus" / "datasheets",
        output_path=tmp_path / "r.json", skip_confirm=True)
    assert result["status"] == "pipeline_error"
    assert result["failed_at_step"] == "step_02"


@pytest.mark.skipif(PARSE_BOARD is None, reason="parse-error fixture board not on disk")
def test_surface1_main_py_exit1_stderr(tmp_path):
    r = subprocess.run(
        [sys.executable, str(POC / "main.py"), "--netlist", str(PARSE_BOARD), "--skip-confirm"],
        capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 1
    assert "[STEP 02]" in r.stderr
    assert not (tmp_path / "report.json").exists()


@pytest.mark.skipif(PARSE_BOARD is None, reason="parse-error fixture board not on disk")
def test_surface3_corpus_board_d7b_exits_nonzero(tmp_path):
    r = subprocess.run(
        [sys.executable, str(REPO / "run_checks.py"), "--board", str(PARSE_BOARD),
         "--skip-confirm", "--output-dir", str(tmp_path)],
        capture_output=True, text=True)
    assert r.returncode != 0, "D7b: --board must exit nonzero on a pipeline failure"
    assert "PIPELINE ERROR" in r.stderr
    # and it must NOT emit the misleading all-zero success line
    assert "0 PASS  0 WARN  0 FAIL" not in r.stdout


@pytest.mark.skipif(not I2C_SWAP_BOARD.exists(), reason="i2c-swap demo fixture not on disk")
def test_main_py_exits_1_on_cross_axis_has_fail(tmp_path):
    # my_stm32_board_i2c_swap's fail lives in the peripheral bucket, not the signal
    # bucket — the old `summary["fail"]` gate exited 0 here (the TODO-426 defect).
    r = subprocess.run(
        [sys.executable, str(POC / "main.py"), "--netlist", str(I2C_SWAP_BOARD),
         "--skip-confirm"],
        capture_output=True, text=True, cwd=tmp_path)
    assert "has_fail" in r.stdout
    assert r.returncode == 1


@pytest.mark.skipif(not ALL_PASS_BOARD.exists(), reason="passing fixture not on disk")
def test_main_py_exits_0_on_pass_with_unresolvable(tmp_path):
    r = subprocess.run(
        [sys.executable, str(POC / "main.py"), "--netlist", str(ALL_PASS_BOARD),
         "--skip-confirm"],
        capture_output=True, text=True, cwd=tmp_path)
    assert "[VERDICT] pass_with_unresolvable" in r.stdout
    assert r.returncode == 0

    # TODO-428: pin the ruled semantics (a pass WITH UNRESOLVABLE findings
    # present, never blocked by them) on this exact fixture, so a future
    # verdict-vocabulary change fails loudly here rather than silently.
    import json
    r2 = subprocess.run(
        [sys.executable, str(REPO / "run_checks.py"), "--board", str(ALL_PASS_BOARD),
         "--skip-confirm", "--output-dir", str(tmp_path)],
        capture_output=True, text=True)
    assert r2.returncode == 0
    report = json.loads((tmp_path / "reports" / "my_stm32_board_i2c_fixed.json").read_text())
    assert report["summary"]["total_unresolvable"] == 2
    assert report["summary"]["total_fail"] == 0


# ── TODO-753 (G7) ───────────────────────────────────────────────────────────

@pytest.mark.skipif(PARSE_BOARD is None, reason="parse-error fixture board not on disk")
def test_g7_main_py_removes_preexisting_report_on_failed_run(tmp_path):
    (tmp_path / "report.json").write_text('{"stale": true}')
    r = subprocess.run(
        [sys.executable, str(POC / "main.py"), "--netlist", str(PARSE_BOARD), "--skip-confirm"],
        capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 1
    assert "removing existing" in r.stdout
    assert not (tmp_path / "report.json").exists()


@pytest.mark.skipif(PARSE_BOARD is None, reason="parse-error fixture board not on disk")
def test_g7_board_mode_removes_preexisting_report_on_failed_run(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    stale = reports / (PARSE_BOARD.stem + ".json")
    stale.write_text('{"stale": true}')
    r = subprocess.run(
        [sys.executable, str(REPO / "run_checks.py"), "--board", str(PARSE_BOARD),
         "--skip-confirm", "--output-dir", str(tmp_path)],
        capture_output=True, text=True)
    assert r.returncode != 0
    assert not stale.exists() or "stale" not in stale.read_text()
