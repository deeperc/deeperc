"""TODO-113 (v0.7.0 build 5; Rulings batch 4 decision 1, D1-D4): passive gate in
front of live extraction.

Synthetic netlists built inline. resolve_and_parse is stood in with a fake
document (so a part reaches the extraction point), the pin-group cache is a
stand-in serving a fixed set of stems, and run_extractor is patched to record
its calls and return None. Nothing reads or writes a real cache.
"""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
POC = REPO / "schematic_checker_poc"
sys.path.insert(0, str(POC))
sys.path.insert(0, str(REPO))

import pipeline  # noqa: E402
from steps import extractors, step_03_resolver  # noqa: E402

CACHED = {"tdx113cached"}   # stems the stand-in cache serves


def _netlist(tmp_path: Path, comps: list[dict]) -> Path:
    blocks = []
    for c in comps:
        blocks.append(
            f'    (comp (ref "{c["ref"]}") (value "{c["value"]}")'
            f' (libsource (lib "{c.get("lib", "Lib")}") (part "{c.get("part", "Sym")}"))'
            + (f' (footprint "{c["fp"]}")' if c.get("fp") else "")
            + ' (pins (pin (num "1") (name "IO1")) (pin (num "2") (name "GND"))))')
    sig = " ".join(f'(node (ref "{c["ref"]}") (pin "1"))' for c in comps)
    gnd = " ".join(f'(node (ref "{c["ref"]}") (pin "2"))' for c in comps)
    text = ('(export (version "E")\n  (design (source "t113.net"))\n'
            '  (components\n' + "\n".join(blocks) + '\n  )\n  (libparts\n  )\n'
            f'  (nets\n    (net (code "1") (name "SIG1") {sig})\n'
            f'    (net (code "2") (name "GND") {gnd})\n  )\n)\n')
    path = tmp_path / "t113.net"
    path.write_text(text)
    return path


@pytest.fixture
def rec(monkeypatch):
    calls = []

    def resolve(part_number):
        stem = part_number.strip().lower()
        return {"pdf_path": f"/nonexistent/{stem}.pdf", "markdown_text": "x",
                "mineru_used": False, "resolver": "t113", "resolved_mpn": part_number}

    def load(pdf_path, *, stem=None):
        s = stem or Path(pdf_path).stem
        if s in CACHED:
            return {"pin_groups": [], "cache_tier": "canonical", "cache_currency": "current"}
        return None

    def extract(impl, ctx):
        calls.append(ctx.part_number)
        return None

    monkeypatch.setattr(pipeline, "_try_warm_cache_shortcut", lambda pn, rw: None)
    monkeypatch.setattr(step_03_resolver, "resolve_and_parse", resolve)
    monkeypatch.setattr(step_03_resolver, "load_cached_pin_groups", load)
    monkeypatch.setattr(extractors, "get_extractor", lambda: object())
    monkeypatch.setattr(extractors, "run_extractor", extract)
    return calls


def _run(path: Path, tmp_path: Path):
    ctx = pipeline.PipelineContext(netlist_path=str(path), skip_confirm=True,
                                   output_path=str(tmp_path / "r.json"))
    out = pipeline.run_board(ctx)
    assert not isinstance(out, pipeline.PipelineFailure), out
    return ctx, json.loads((tmp_path / "r.json").read_text())


def test_gated_passive_not_extracted_and_ends_unserved(tmp_path, rec):
    ctx, _ = _run(_netlist(tmp_path, [{"ref": "C1", "value": "TDX113CAPPART"}]), tmp_path)
    assert rec == []
    # same end state as the cache_only branch: resolved, no pin groups
    assert ctx.seen_parts["TDX113CAPPART"] is None
    assert ctx.extraction_metadata["TDX113CAPPART"]["pin_groups"] == []


@pytest.mark.parametrize("ref", ["R7", "L2", "FB3", "C10"])
def test_each_passive_prefix_is_gated(tmp_path, rec, ref):
    _run(_netlist(tmp_path, [{"ref": ref, "value": "TDX113PASSIVE"}]), tmp_path)
    assert rec == []


def test_u_part_is_extracted(tmp_path, rec):
    _run(_netlist(tmp_path, [{"ref": "U1", "value": "TDX113ICPART"}]), tmp_path)
    assert rec == ["TDX113ICPART"]


@pytest.mark.parametrize("ref", ["LED1", "CR1", "FBX", "RN1", "D1", "Q1"])
def test_non_digit_follow_or_other_prefix_not_gated(tmp_path, rec, ref):
    _run(_netlist(tmp_path, [{"ref": ref, "value": "TDX113NOTGATED"}]), tmp_path)
    assert rec == ["TDX113NOTGATED"]


def test_classed_part_with_passive_refdes_is_extracted(tmp_path, rec):
    # a jumper (0R footprint/part name) is classed by classify_part -> not gated
    comp = {"ref": "R5", "value": "TDX113JUMPER", "part": "R0402_0R_JUMPER"}
    ir_comp = type("C", (), {"refdes": "R5", "footprint": "", "libsource_lib": "Lib",
                             "libsource_part": "R0402_0R_JUMPER",
                             "libsource_description": ""})()
    if pipeline.part_class_mod.classify_part(ir_comp) is None:
        pytest.skip("classify_part does not class this stand-in jumper")
    _run(_netlist(tmp_path, [comp]), tmp_path)
    assert rec == ["TDX113JUMPER"]


@pytest.mark.parametrize("first,second", [("C1", "U1"), ("U1", "C1")])
def test_shared_key_with_ungated_part_is_extracted_either_order(tmp_path, rec, first, second):
    _run(_netlist(tmp_path, [{"ref": first, "value": "TDX113SHARED"},
                             {"ref": second, "value": "TDX113SHARED"}]), tmp_path)
    assert rec == ["TDX113SHARED"]


def test_cached_passive_still_served_from_cache(tmp_path, rec):
    ctx, _ = _run(_netlist(tmp_path, [{"ref": "C1", "value": "TDX113CACHED"}]), tmp_path)
    assert rec == []
    assert ctx.seen_parts["TDX113CACHED"] is not None
    assert ctx.seen_parts["TDX113CACHED"]["cache_tier"] == "canonical"


def test_predicate_function_directly():
    mk = lambda r: type("C", (), {"refdes": r, "footprint": "", "libsource_lib": "",
                                  "libsource_part": "", "libsource_description": ""})()
    assert pipeline._is_gated_passive(mk("C12"))
    assert pipeline._is_gated_passive(mk("FB1"))
    assert not pipeline._is_gated_passive(mk("U3"))
    assert not pipeline._is_gated_passive(mk("LED1"))
    assert not pipeline._is_gated_passive(mk("FBX"))
    assert not pipeline._is_gated_passive(mk("CR1"))
