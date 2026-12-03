"""TODO-606 — parts marked not fitted are left out at parse (step_02).

Rulings: TODO-606 Rulings page, round "2026-11-29 (after recon r1)", decisions 1-4.
Covers:
  * each marker class of candidate C2 on the value and on the MPN field, and
    KiCad's dnp flag on any part class (an IC too);
  * the strings that are NOT markers: a bare NC, trailing short forms
    (22pF_NM, 100 NF), part numbers that merely start with NA or contain DNP
    letters, and a user field Mounted = No; a part with one of those AND the dnp
    flag is left out by the flag;
  * what leaves the IR: the component, its (ref, pin) nodes on every net, its
    pin types and its merged-refdes entry; a net emptied by the drop is removed,
    a net that had no node to begin with is kept; NetlistIR.not_fitted lists the
    parts, sorted by refdes;
  * the NOT_FITTED disclosure: its keys, the registry appending it after the
    MERGED_REFDES entries, and a report carrying it validating against
    docs/report_schema.json (and failing without marker / value).
"""
import json
import sys
from pathlib import Path

import jsonschema
import pytest

POC = Path(__file__).resolve().parent.parent
REPO = POC.parent
sys.path.insert(0, str(POC))

from llm import ollama_client  # noqa: E402
from steps import checker_registry, step_02_parser  # noqa: E402
from steps.step_02_parser import (  # noqa: E402
    KICAD_DNP, NOT_FITTED, NotFitted, not_fitted_disclosures, not_fitted_marker, parse_netlist,
)
from steps.step_10_report import build_report  # noqa: E402

SCHEMA = json.loads((REPO / "docs" / "report_schema.json").read_text())
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


# ── markers ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, marker", [
    ("NA(10k/R0402)", "NA_PAREN"),
    ("NA(NCP303LSN27T1G(SOT-23-5))", "NA_PAREN"),
    ("na (47uF/6.3V)", "NA_PAREN"),
    ("NA/R0603", "NA_SEP"),
    ("NA", "NA_SEP"),
    ("NA_10k", "NA_SEP"),
    ("NA 100nF", "NA_SEP"),
    ("DNP", "EXACT_STRONG"),
    ("dnf", "EXACT_STRONG"),
    ("NOT FITTED", "EXACT_STRONG"),
    ("Not_Populated", "EXACT_STRONG"),
    ("DO NOT POPULATE", "EXACT_STRONG"),
    ("do-not-mount", "EXACT_STRONG"),
    ("UNPOPULATED", "EXACT_STRONG"),
    ("NOFIT", "EXACT_STRONG"),
    ("NF", "EXACT_SHORT"),
    ("NM", "EXACT_SHORT"),
    ("np", "EXACT_SHORT"),
    ("N/F", "EXACT_SHORT"),
    ("N.F.", "EXACT_SHORT"),
    ("10k DNP", "AFFIX_STRONG"),
    ("DNP_100nF", "AFFIX_STRONG"),
    ("4.7k/DNF", "AFFIX_STRONG"),
    ("100n (NOT FITTED)", "AFFIX_STRONG"),
])
def test_marker_on_the_value(value, marker):
    assert not_fitted_marker(value, value) == marker


def test_marker_on_the_mpn_field_only():
    assert not_fitted_marker("10k", "DNP") == "EXACT_STRONG"
    assert not_fitted_marker("ATMEGA32U4-AU", "NA(ATMEGA32U4-AU)") == "NA_PAREN"


def test_first_class_across_both_strings_wins():
    # value AFFIX_STRONG, part number NA_PAREN: NA_PAREN is tested first
    assert not_fitted_marker("10k DNP", "NA(10k)") == "NA_PAREN"


@pytest.mark.parametrize("value", [
    "NC", "nc", "22pF_NM", "100 NF", "10k_NP", "NC_DNPX", "NAU8822", "NA555", "NAND2",
    "ADNPX", "SN74LVC1G14", "10k", "", "DNPX", "XDNS",
])
def test_not_a_marker(value):
    assert not_fitted_marker(value, value) is None


def test_dnp_flag_is_the_last_test():
    assert not_fitted_marker("ATMEGA32U4-XU", "ATMEGA32U4-XU", True) == KICAD_DNP
    assert not_fitted_marker("NC", "NC", True) == KICAD_DNP
    assert not_fitted_marker("22pF_NM", "22pF_NM", True) == KICAD_DNP
    assert not_fitted_marker("DNP", "DNP", True) == "EXACT_STRONG"
    assert not_fitted_marker("ATMEGA32U4-XU", "ATMEGA32U4-XU", False) is None


# ── parse ────────────────────────────────────────────────────────────────────

def _comp(ref, value, *, mpn=None, dnp=False, mounted=None, sheet="/"):
    fields = []
    if mpn is not None:
        fields.append(f'(field (name "MPN") "{mpn}")')
    if mounted is not None:
        fields.append(f'(field (name "Mounted") "{mounted}")')
    f = f"(fields {' '.join(fields)})" if fields else ""
    p = '(property (name "dnp"))' if dnp else ""
    return (f'(comp (ref "{ref}") (value "{value}") (footprint "Lib:FP") {f} '
            f'(libsource (lib "L") (part "P")) {p} (sheetpath (names "{sheet}")))')


def _net(code, name, nodes):
    ns = " ".join(f'(node (ref "{r}") (pin "{p}") (pintype "{t}"))' for r, p, t in nodes)
    return f'(net (code "{code}") (name "{name}") {ns})'


def _netlist(tmp_path, comps, nets):
    text = ('(export (version "E") (components ' + " ".join(comps) + ") (nets "
            + " ".join(nets) + "))")
    path = tmp_path / "board.net"
    path.write_text(text)
    return parse_netlist(path)


@pytest.fixture
def board(tmp_path):
    comps = [
        _comp("U1", "STM32F103C8T6"),
        _comp("U8", "NA(NCP303LSN27T1G(SOT-23-5))"),
        _comp("R3", "10k", mpn="DNP"),
        _comp("U2", "ATMEGA32U4-XU", dnp=True),
        _comp("C5", "22pF_NM"),
        _comp("J1", "NC"),
        _comp("R9", "4.7k", mounted="No"),
    ]
    nets = [
        _net("1", "/RST", [("U1", "7", "input"), ("U8", "1", "output"), ("R3", "1", "passive")]),
        _net("2", "/ONLY_DNP", [("U8", "2", "power_in"), ("R3", "2", "passive")]),
        _net("3", "/QSPI_SS", [("U1", "12", "bidirectional"), ("U2", "3", "input")]),
        _net("4", "/X", [("C5", "1", "passive"), ("J1", "1", "passive"),
                         ("R9", "1", "passive"), ("U1", "13", "bidirectional")]),
        _net("5", "/EMPTY", []),
    ]
    return _netlist(tmp_path, comps, nets)


def test_marked_parts_leave_the_components(board):
    assert [c.refdes for c in board.components] == ["U1", "C5", "J1", "R9"]


def test_not_fitted_lists_them_sorted(board):
    assert [(n.refdes, n.marker, n.value, n.part_number) for n in board.not_fitted] == [
        ("R3", "EXACT_STRONG", "10k", "DNP"),
        ("U2", KICAD_DNP, "ATMEGA32U4-XU", "ATMEGA32U4-XU"),
        ("U8", "NA_PAREN", "NA(NCP303LSN27T1G(SOT-23-5))", "NA(NCP303LSN27T1G(SOT-23-5))"),
    ]


def test_nodes_leave_every_net_and_emptied_nets_go(board):
    nets = {n.name: n.pins for n in board.nets}
    assert nets["/RST"] == [("U1", "7")]
    assert nets["/QSPI_SS"] == [("U1", "12")]
    assert "/ONLY_DNP" not in nets
    assert nets["/EMPTY"] == []          # had no node to begin with: kept
    assert [r for r, _ in nets["/X"]] == ["C5", "J1", "R9", "U1"]


def test_pintypes_and_pins_of_kept_parts(board):
    assert {r for r, _ in board.pintypes} == {"U1", "C5", "J1", "R9"}
    u1 = next(c for c in board.components if c.refdes == "U1")
    assert sorted((p.pin_id, p.net) for p in u1.pins) == [
        ("12", "/QSPI_SS"), ("13", "/X"), ("7", "/RST")]


def test_unmarked_netlist_is_unchanged(tmp_path):
    ir = _netlist(tmp_path, [_comp("U1", "STM32F103C8T6"), _comp("R1", "10k")],
                  [_net("1", "/A", [("U1", "1", "output"), ("R1", "1", "passive")])])
    assert ir.not_fitted == []
    assert [c.refdes for c in ir.components] == ["U1", "R1"]
    assert [(n.name, n.pins) for n in ir.nets] == [("/A", [("U1", "1"), ("R1", "1")])]


def test_merged_refdes_entry_of_a_dropped_part_goes(tmp_path):
    comps = [_comp("U5", "DNP", sheet="/a/"), _comp("U5", "DNP", sheet="/b/"),
             _comp("U6", "MEM", sheet="/a/"), _comp("U6", "MEM", sheet="/b/"),
             _comp("U1", "MCU")]
    nets = [_net("1", "/D", [("U1", "1", "output"), ("U5", "1", "input"), ("U6", "1", "input")])]
    ir = _netlist(tmp_path, comps, nets)
    assert sorted(ir.merged_refdes) == ["U6"]
    assert [n.refdes for n in ir.not_fitted] == ["U5"]


def test_dnp_flag_on_any_record_of_a_merged_refdes(tmp_path):
    comps = [_comp("U5", "MEM", sheet="/a/"), _comp("U5", "MEM", sheet="/b/", dnp=True),
             _comp("U1", "MCU")]
    nets = [_net("1", "/D", [("U1", "1", "output"), ("U5", "1", "input")])]
    ir = _netlist(tmp_path, comps, nets)
    assert [(n.refdes, n.marker) for n in ir.not_fitted] == [("U5", KICAD_DNP)]
    assert ir.merged_refdes == {}


# ── disclosure ───────────────────────────────────────────────────────────────

def test_disclosure_entries(board):
    assert not_fitted_disclosures(board) == [
        {"refdes": "R3", "part_number": "DNP", "checker": "all", "reason": NOT_FITTED,
         "marker": "EXACT_STRONG", "value": "10k"},
        {"refdes": "U2", "part_number": "ATMEGA32U4-XU", "checker": "all", "reason": NOT_FITTED,
         "marker": KICAD_DNP, "value": "ATMEGA32U4-XU"},
        {"refdes": "U8", "part_number": "NA(NCP303LSN27T1G(SOT-23-5))", "checker": "all",
         "reason": NOT_FITTED, "marker": "NA_PAREN", "value": "NA(NCP303LSN27T1G(SOT-23-5))"},
    ]


def test_disclosure_is_empty_without_the_field():
    class Old:
        pass
    assert not_fitted_disclosures(Old()) == []


def test_registry_appends_after_merged_refdes(monkeypatch):
    ir = step_02_parser.NetlistIR(source_file="t", components=[], nets=[])
    ir.merged_refdes = {"X9": step_02_parser.MergedRefdes(
        records=0, sheet_paths=[], part_numbers=[], collided_pins={"1": ["A", "B"]}, test="pins")}
    ir.not_fitted = [NotFitted(refdes="U8", part_number="NA(X)", value="NA(X)", marker="NA_PAREN")]
    monkeypatch.setattr(checker_registry.step_08_checker, "run",
                        lambda *a, **k: (k["not_checked_out"].append({"reason": "NON_IC_PART"}), [])[1])

    class Ctx:
        pass
    ctx = Ctx()
    ctx.ir, ctx.pin_specs, ctx.confirmed_voltages, ctx.rail_provenance = ir, {}, {}, {}
    ctx.not_checked_parts, ctx.seen_parts = [], {}
    assert checker_registry._run_signal(ctx) == []
    assert [e["reason"] for e in ctx.not_checked_parts] == ["NON_IC_PART", "MERGED_REFDES", NOT_FITTED]


def _report(tmp_path, monkeypatch, entries):
    def _down(*a, **k):
        raise RuntimeError("no local model in tests")
    monkeypatch.setattr(ollama_client, "generate", _down)
    out = tmp_path / "report.json"
    build_report(source_netlist="board.net", results=[], confirmed_voltages={},
                 extraction_metadata={}, output_path=str(out), components=[],
                 not_checked_parts=entries)
    return json.loads(out.read_text())


def _errors(report):
    return sorted((list(e.absolute_path), e.message) for e in VALIDATOR.iter_errors(report))


def test_report_with_not_fitted_validates(tmp_path, monkeypatch, board):
    rep = _report(tmp_path, monkeypatch, not_fitted_disclosures(board))
    assert _errors(rep) == []
    assert [e["reason"] for e in rep["not_checked_parts"]] == [NOT_FITTED] * 3
    assert rep["summary"]["not_checked_parts"] == 3


@pytest.mark.parametrize("key", ["marker", "value", "refdes", "checker"])
def test_schema_requires_the_not_fitted_keys(tmp_path, monkeypatch, board, key):
    entries = not_fitted_disclosures(board)
    del entries[0][key]
    assert _errors(_report(tmp_path, monkeypatch, entries))


def test_schema_knows_not_fitted():
    node = SCHEMA["properties"]["not_checked_parts"]["items"]["properties"]["reason"]
    assert NOT_FITTED in node["x-known-codes"] and NOT_FITTED in node["description"]
