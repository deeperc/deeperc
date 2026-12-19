"""TODO-690 (Build F): a part with only power and ground pins is looked up in the
caches only, for the supply check only (Ruled Nelson 2026-12-06, TODO-683 item 6).

Synthetic netlists built inline. The cache layer under the resolver is a stand-in
(find_cached_dir_for_part / load_cached_pin_groups patched) serving in-memory pin
groups; the extractor, the vendor resolve and the download seam raise if called.
"""
import importlib.util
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

GROUPS = [
    {"group_name": "Supply", "pin_type": "power", "supply_rail_name": "VCC",
     "supply_min": 1.3, "supply_max": 5.5, "absolute_max_voltage": 6.0,
     "applies_to": "VCC", "example_pins": ["VCC"]},
]
IC_GROUPS = GROUPS + [
    {"group_name": "IO", "pin_type": "input", "applies_to": "IO1",
     "example_pins": ["IO1"], "VIH_min": 2.0, "absolute_max_voltage": 4.0},
]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """world.served: {part string -> stem}; world.lookups: strings find_dir saw."""
    class W:
        served: dict = {}
        lookups: list = []
    w = W()
    w.served, w.lookups = {}, []
    w.l2_notfound, w.l2_calls = set(), []   # strings the vendor stub answers "not found"
    w.expansions = {}                        # saved placeholder expansions: string -> concrete
    w.groups_for = {}                        # stem -> pin groups override
    w.rich = False                           # carry hashes / identity / staged tier

    def find_dir(part_number):
        w.lookups.append(part_number.strip())
        stem = w.served.get(part_number.strip())
        return (tmp_path / "cache" / stem) if stem else None

    def load(pdf_path, *, stem=None):
        if stem in w.served.values():
            groups = w.groups_for.get(stem, IC_GROUPS)
            out = {"pin_groups": [dict(g) for g in groups], "cache_tier": "canonical",
                   "cache_currency": "current"}
            if w.rich:
                out.update({
                    "cache_tier": "staged", "cache_currency": "stale",
                    "cache_body_sha256": "b0d1" * 16,
                    "provenance": {"source_hash": "5a5a" * 16,
                                   "extractor_fingerprint": {"sha256": "fe11" * 16},
                                   "doc_identity": {"verdict": "match"}}})
            return out
        return None

    def boom(*a, **k):
        raise AssertionError("live call")

    def l2(part_number, **k):
        w.l2_calls.append(part_number)
        if part_number in w.l2_notfound:
            return None
        raise AssertionError("live call")

    monkeypatch.setattr(step_03_resolver, "find_cached_dir_for_part", find_dir)
    monkeypatch.setattr(step_03_resolver, "load_cached_pin_groups", load)
    monkeypatch.setattr(pipeline, "_find_pdf_recursive", lambda pn: None)
    monkeypatch.setattr(step_03_resolver, "_l2_vendor_resolve", l2)
    monkeypatch.setattr(extractors, "run_extractor", boom)
    try:
        from steps import step_03_l2_ext
        monkeypatch.setattr(step_03_l2_ext, "resolve_and_download", boom)
        monkeypatch.setattr(step_03_l2_ext, "peek_cached_placeholder_expansion",
                            lambda mpn: ({"concrete": w.expansions[mpn]}
                                         if mpn in w.expansions else None))
    except ImportError:
        pass
    return w


def _netlist(tmp_path, comps):
    """comps: [(ref, value, fields, [(pin_num, pin_name, net)])]."""
    blocks, nets = [], {}
    for ref, value, fields, pins in comps:
        f = "".join(f' (field (name "{n}") "{v}")' for n, v in fields)
        pp = "".join(f' (pin (num "{n}") (name "{nm}"))' for n, nm, _ in pins)
        blocks.append(f'    (comp (ref "{ref}") (value "{value}")'
                      + (f" (fields{f})" if f else "")
                      + f' (libsource (lib "Lib") (part "Sym")) (pins{pp}))')
        for n, _, net in pins:
            nets.setdefault(net, []).append(f'(node (ref "{ref}") (pin "{n}"))')
    body = "".join(f'    (net (code "{i}") (name "{n}") {" ".join(v)})\n'
                   for i, (n, v) in enumerate(nets.items(), 1))
    text = ('(export (version "E")\n  (design (source "t690.net"))\n  (components\n'
            + "\n".join(blocks) + '\n  )\n  (libparts\n  )\n  (nets\n' + body + '  )\n)\n')
    p = tmp_path / "t690.net"
    p.write_text(text)
    return p


def _run(tmp_path, comps):
    path = _netlist(tmp_path, comps)
    out_json = tmp_path / "r.json"
    ctx = pipeline.PipelineContext(netlist_path=str(path), skip_confirm=True,
                                   output_path=str(out_json))
    out = pipeline.run_board(ctx)
    assert not isinstance(out, pipeline.PipelineFailure), out
    return ctx, json.loads(out_json.read_text())


def _po(ref="U1", value="TDX690SUP", rail="+5V", fields=()):
    return (ref, value, list(fields), [("1", "VCC", rail), ("2", "GND", "GND")])


def _vcc_row(report, ref="U1"):
    rows = [r for r in report["power_supply_results"] if r["refdes"] == ref]
    assert len(rows) == 1, rows
    return rows[0]


def test_power_only_part_on_5v_passes_from_cache(tmp_path, world):
    world.served["TDX690SUP"] = "tdx690sup"
    ctx, rep = _run(tmp_path, [_po()])
    r = _vcc_row(rep)
    assert r["status"] == "PASS" and r["actual_voltage_v"] == 5.0
    assert r["evidence_tier"] != "not_cache_derived"
    assert "TDX690SUP" in rep["extraction_metadata"]


def test_power_only_part_on_12v_fails(tmp_path, world):
    world.served["TDX690SUP"] = "tdx690sup"
    _, rep = _run(tmp_path, [_po(rail="+12V")])
    assert _vcc_row(rep)["status"] == "FAIL"


def test_power_only_part_without_cache_stays_unresolvable(tmp_path, world):
    ctx, rep = _run(tmp_path, [_po()])
    r = _vcc_row(rep)
    assert r["status"] == "UNRESOLVABLE"
    assert r["unresolvable_reason"] == "SPEC_NOT_EXTRACTED"
    assert r["evidence_tier"] == "not_cache_derived"
    assert "TDX690SUP" not in rep["extraction_metadata"]
    assert ctx.power_only_groups == {}


def _signal_board(sup_cached):
    return [
        ("U9", "TDX690DRV", [], [("1", "OUT", "/SIGX"), ("2", "GND", "GND"),
                                  ("3", "VCC", "+3V3")]),
        ("U1", "TDX690SUP", [], [("1", "VCC", "/SIGX"), ("2", "GND", "GND")]),
    ]


def test_power_only_part_gets_no_signal_endpoints(tmp_path, world):
    world.served["TDX690DRV"] = "tdx690drv"
    ctx0, rep0 = _run(tmp_path, _signal_board(False))
    world.served["TDX690SUP"] = "tdx690sup"
    ctx1, rep1 = _run(tmp_path, _signal_board(True))
    assert not any(k[0] == "U1" for k in ctx1.pin_specs)
    assert "U1" not in ctx1.seen_parts and "TDX690SUP" not in ctx1.seen_parts
    assert "TDX690SUP" in ctx1.power_only_groups
    assert rep1["results"] == rep0["results"]


def test_placeholder_part_number_served_by_fallback_field(tmp_path, world):
    world.served["TDX690FIELD"] = "tdx690field"
    ctx, rep = _run(tmp_path, [_po(value="~", fields=[("Part Number", "TDX690FIELD")])])
    comp = next(c for c in ctx.ir.components if c.refdes == "U1")
    assert comp.part_key == "TDX690FIELD"
    assert "TDX690FIELD" in rep["extraction_metadata"]
    assert rep["extraction_metadata"]["TDX690FIELD"]["served_from"]["field"]
    assert _vcc_row(rep)["status"] == "PASS"
    assert comp.resolved_mpn == "TDX690FIELD"  # TODO-764 R1 (F6): the part number served


def test_kept_part_and_power_only_part_share_one_entry_and_one_lookup(tmp_path, world):
    world.served["TDX690SUP"] = "tdx690sup"
    kept = ("U2", "TDX690SUP", [], [("1", "IO1", "/SIGY"), ("2", "GND", "GND"),
                                     ("3", "VCC", "+3V3")])
    _, solo_rep = _run(tmp_path, [kept])
    solo = world.lookups.count("TDX690SUP")
    world.lookups.clear()
    ctx, rep = _run(tmp_path, [kept, _po()])
    assert world.lookups.count("TDX690SUP") == solo
    assert "TDX690SUP" in ctx.seen_parts and "TDX690SUP" not in ctx.power_only_groups
    assert list(rep["extraction_metadata"]).count("TDX690SUP") == 1
    # TODO-690 fix T6: the power-only part is served from the shared entry
    r = _vcc_row(rep)
    assert r["status"] == "PASS" and r["actual_voltage_v"] == 5.0
    assert r["evidence_tier"] != "not_cache_derived"
    assert _vcc_row(rep, "U2") == _vcc_row(solo_rep, "U2")


def test_connector_like_part_is_never_looked_up(tmp_path, world):
    world.served["Conn_PWR_VCC"] = "conn_pwr_vcc"
    ctx, rep = _run(tmp_path, [_po(value="Conn_PWR_VCC")])
    assert "Conn_PWR_VCC" not in world.lookups
    assert ctx.power_only_groups == {}
    assert "Conn_PWR_VCC" not in rep["extraction_metadata"]


def test_resolved_mpn_stays_none_after_a_hit(tmp_path, world):
    world.served["TDX690SUP"] = "tdx690sup"
    ctx, _ = _run(tmp_path, [_po()])
    comp = next(c for c in ctx.ir.components if c.refdes == "U1")
    assert comp.resolved_mpn is None
    assert comp.part_key is None


# ── TODO-690 fix build: shared fallback MPN, failed shipped entries, value strings ──

MPN = "TDX690FB"


def _fb_po(ref, rail, value="~"):
    return _po(ref=ref, value=value, rail=rail, fields=[("Part Number", MPN)])


def _kept(ref="U2", value="TDX690KEPT", fields=()):
    return (ref, value, list(fields), [("1", "IO1", "/SIGY"), ("2", "GND", "GND"),
                                       ("3", "VCC", "+3V3")])


def _srow(rep, ref):
    rows = [r for r in rep["power_supply_results"] if r["refdes"] == ref]
    assert len(rows) == 1, rows
    return {k: v for k, v in rows[0].items() if k not in ("explanation", "explanation_source")}


def test_t1_two_power_only_parts_share_one_fallback_entry(tmp_path, world):
    world.served[MPN] = "tdx690fb"
    ctx, rep = _run(tmp_path, [_fb_po("U1", "+5V"), _fb_po("U3", "+12V")])
    assert _vcc_row(rep, "U1")["status"] == "PASS"
    assert _vcc_row(rep, "U3")["status"] == "FAIL"
    for c in ctx.ir.components:
        assert c.part_key == MPN
    assert list(ctx.power_only_groups) == [MPN]
    assert list(rep["extraction_metadata"]) == [MPN]


def test_t2_kept_part_and_power_only_part_share_only_the_fallback_mpn(tmp_path, world):
    world.served[MPN] = "tdx690fb"
    world.l2_notfound.add("TDX690KEPT")
    kept = _kept(fields=[("Part Number", MPN)])
    _, solo = _run(tmp_path, [kept])
    ctx, rep = _run(tmp_path, [kept, _fb_po("U1", "+5V")])
    assert _vcc_row(rep)["status"] == "PASS"
    assert next(c for c in ctx.ir.components if c.refdes == "U1").part_key == MPN
    assert _srow(rep, "U2") == _srow(solo, "U2")
    assert rep["extraction_metadata"][MPN] == solo["extraction_metadata"][MPN]
    assert MPN not in ctx.power_only_groups and MPN in ctx.seen_parts


def test_t3_kept_part_shipped_string_is_the_fallback_mpn(tmp_path, world):
    world.served[MPN] = "tdx690fb"
    kept = _kept(value=MPN)
    _, solo = _run(tmp_path, [kept])
    ctx, rep = _run(tmp_path, [kept, _fb_po("U1", "+5V")])
    assert _vcc_row(rep)["status"] == "PASS"
    assert next(c for c in ctx.ir.components if c.refdes == "U1").part_key == MPN
    assert _srow(rep, "U2") == _srow(solo, "U2")
    assert rep["extraction_metadata"][MPN] == solo["extraction_metadata"][MPN]
    assert MPN not in ctx.power_only_groups


def test_t4_existing_entry_without_groups_gives_no_part_key(tmp_path, world):
    world.served[MPN] = "tdx690fb"
    world.groups_for["tdx690fb"] = []
    kept = _kept(value=MPN)
    _, solo = _run(tmp_path, [kept])
    ctx, rep = _run(tmp_path, [kept, _fb_po("U1", "+5V")])
    assert next(c for c in ctx.ir.components if c.refdes == "U1").part_key is None
    r = _vcc_row(rep)
    assert r["status"] == "UNRESOLVABLE" and r["unresolvable_reason"] == "SPEC_NOT_EXTRACTED"
    assert rep["extraction_metadata"][MPN] == solo["extraction_metadata"][MPN]
    assert not ctx.power_only_groups


def test_t5_failed_kept_entry_does_not_block_the_fallback_fields(tmp_path, world):
    world.served[MPN] = "tdx690fb"
    world.l2_notfound.add("TDX690GONE")
    kept = _kept(value="TDX690GONE")
    _, solo = _run(tmp_path, [kept])
    world.l2_calls.clear()
    ctx, rep = _run(tmp_path, [kept, _po(value="TDX690GONE", rail="+5V",
                                         fields=[("Part Number", MPN)])])
    assert set(world.l2_calls) == {"TDX690GONE"}
    assert next(c for c in ctx.ir.components if c.refdes == "U1").part_key == MPN
    assert _vcc_row(rep)["status"] == "PASS"
    assert MPN in ctx.power_only_groups
    assert rep["extraction_metadata"]["TDX690GONE"] == solo["extraction_metadata"]["TDX690GONE"]
    assert rep["extraction_metadata"]["TDX690GONE"]["resolved"] is False


def _signal_world(world):
    drv = [{"group_name": "Out", "pin_type": "output", "applies_to": "OUT",
            "example_pins": ["OUT"], "absolute_max_voltage": 4.0}] + GROUPS
    world.groups_for["tdx690drv"] = drv
    world.served["TDX690DRV"] = "tdx690drv"
    world.served["TDX690RX"] = "tdx690rx"


def _signal_comps():
    return [
        ("U9", "TDX690DRV", [], [("1", "OUT", "/SIGX"), ("2", "GND", "GND"),
                                  ("3", "VCC", "+3V3")]),
        ("U8", "TDX690RX", [], [("1", "IO1", "/SIGX"), ("2", "GND", "GND"),
                                 ("3", "VCC", "+3V3")]),
        ("U1", "TDX690SUP", [], [("1", "VCC", "/SIGX"), ("2", "GND", "GND")]),
    ]


def test_t7_signal_rows_equal_on_hit_and_miss_and_are_not_empty(tmp_path, world):
    _signal_world(world)
    _, miss = _run(tmp_path, _signal_comps())
    world.served["TDX690SUP"] = "tdx690sup"
    ctx, hit = _run(tmp_path, _signal_comps())
    assert "TDX690SUP" in ctx.power_only_groups
    assert len(miss["results"]) >= 1
    assert hit["results"] == miss["results"]


def test_t8_metadata_entry_equals_a_kept_parts_entry(tmp_path, world):
    world.rich = True
    world.served["TDX690SUP"] = "tdx690sup"
    kept = _kept(value="TDX690SUP")
    _, k_rep = _run(tmp_path, [kept])
    ctx, p_rep = _run(tmp_path, [_po()])
    assert "TDX690SUP" in ctx.power_only_groups
    k, p = k_rep["extraction_metadata"]["TDX690SUP"], p_rep["extraction_metadata"]["TDX690SUP"]
    for f in ("source_hash", "extractor_fingerprint_sha256", "cache_body_sha256",
              "doc_identity", "cache_tier", "cache_currency", "cache_stem"):
        assert k[f] is not None, f
        assert p[f] is not None, f
        assert p[f] == k[f], f
    assert p == k
    assert "staged_cache_notice" in k_rep
    assert p_rep["staged_cache_notice"] == k_rep["staged_cache_notice"]


@pytest.mark.skipif(
    importlib.util.find_spec("steps.step_03_l2_ext") is None,
    reason="needs the private step_03_l2_ext seam, which the public export does not ship",
)
def test_t9_value_string_never_reads_a_saved_expansion(tmp_path, world):
    world.served["TDX690SUP"] = "tdx690sup"
    world.expansions["500mA"] = "TDX690SUP"
    assert step_03_resolver.resolve_cache_only("500mA") is None
    # control: the same record under a string that is not value-shaped is served
    world.expansions["TDX690ALIAS"] = "TDX690SUP"
    doc = step_03_resolver.resolve_cache_only("TDX690ALIAS")
    assert doc is not None and doc["resolved_mpn"] == "TDX690SUP"
    # shipped string
    ctx, rep = _run(tmp_path, [_po(value="500mA")])
    r = _vcc_row(rep)
    assert r["status"] == "UNRESOLVABLE" and r["evidence_tier"] == "not_cache_derived"
    assert not ctx.power_only_groups
    # fallback field value
    ctx, rep = _run(tmp_path, [_po(value="~", fields=[("Part Number", "500mA")])])
    r = _vcc_row(rep)
    assert r["status"] == "UNRESOLVABLE" and r["evidence_tier"] == "not_cache_derived"
    assert not ctx.power_only_groups
