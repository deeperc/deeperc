#!/usr/bin/env python3
"""DeepERC slim eval harness: run the checker on small constructed fixtures and score it.

What this is
    eval/fixtures/ holds small netlists written by hand for this purpose: clean seed
    designs, and for each seed one or more mutants that differ from it by a single named
    edit (a supply pin moved to a higher rail, an I2C pull-up removed, SDA and SCL swapped,
    and so on). Each mutant has a label (eval/fixtures/labels/<pair>.json) saying which
    operator made it, which nets and parts it touched, and which finding the checker is
    expected to raise. This script runs the shipped pipeline on every seed and every
    mutant and scores each mutant the same way the project's private recall harness does.

What the numbers are, and are not
    They are "constructed fixtures (n = ...)": a check that each operator's detection
    mechanism works end to end on a design built to exercise it. They are NOT recall on
    real boards, and they are not the project's private recall headline. See
    eval/README.md.

How it runs
    Cache only, no PDFs, no network, no API key: the datasheet store, the staging tier and
    the quarantine tier are pointed at empty temporary directories, the vendor lookup and
    the local-LLM fallback are replaced by stubs that return nothing, the local-LLM
    explanation text is switched off (DEEPERC_NO_LOCAL_LLM=1; it is never scored), and
    every report is written to a temporary directory. The checker reads the shipped datasheet cache
    (schematic_checker_poc/datasheets_parsed/) and the peripheral KB (kb/). main() also
    blocks network access at the socket layer for the whole run; any attempt is an error
    (exit 2), so "no network" is enforced, not just claimed.

Scoring (ported from the private recall harness, run_recall_harness.py)
    HIT          a NEW finding (mutant minus its seed) of the expected checker, violation
                 and severity, on the mutated nets / parts (on the mutated pin for M1/M7).
    MISS         the target was evaluated and no matching new finding appeared.
    UNRESOLVABLE the checker could not decide on the target (missing data); excluded from
                 the denominator, never counted as a MISS.
    UNEVALUABLE / UNDETECTABLE_BY_DESIGN
                 the mutant cannot be evaluated (see the matcher); excluded.
    Injected fixtures (label "source_file": null, "injected": true) have no seed and are
    scored directly on the mutant's own report.
    Precision: every FAIL and WARN any checker raises on a clean seed counts against that
    checker; labels/seeds*.json say each seed is expected to raise none.

Usage (from the repository root)
    python3 eval/run_eval.py              run, print the tables
    python3 eval/run_eval.py --check      also compare with eval/expected_results.json
    python3 eval/run_eval.py --json OUT   also write the full result to OUT
    python3 eval/run_eval.py --write-expected
                                          rewrite eval/expected_results.json from this run
Exit codes: 0 = ran (and, with --check, matched); 1 = --check found a difference;
2 = error (a fixture file differs from MANIFEST.json, a label is malformed, the pipeline
failed on a fixture, or the run tried to open a network connection).
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
FIXTURES = EVAL_DIR / "fixtures"
EXPECTED = EVAL_DIR / "expected_results.json"
SCHEMA = "deeperc-eval/1"

sys.path.insert(0, str(REPO_ROOT))
import run_checks as rct  # noqa: E402  (run_one: the shipped pipeline driver)
import pipeline  # noqa: E402  (POC_DIR is on sys.path via run_checks)
import peripheral_detectability as pdet  # noqa: E402  (swap detectability criterion)
from steps.peripheral_coherence import kb_role_lookup_from  # noqa: E402
from steps.step_08d_peripheral_checker import canonicalize_mpn_for_kb as _canon  # noqa: E402

# The checker each operator exercises (checker_registry names).
OPERATOR_CHECKER = {
    "M1_VOLTAGE_CROSSOVER": "supply",
    "M2_OUTPUT_SHORT": "output_conflict",
    "M3_MISSING_I2C_PULLUP": "peripheral",
    "M4_PULLUP_VALUE_WRONG": "pullup_value",
    "M6_I2C_SDA_SCL_SWAP": "peripheral",
    "M7_VDD_FLOATING": "structural",
    "M12_SPI_MOSI_MISO_SWAP": "peripheral",
    "M14_I2C_CAPABILITY_MISROUTE": "peripheral",
    "M15_UART_WRONG_DESTINATION": "peripheral",
    "M16_SIGNAL_DRIVER_DOMAIN_LIFT": "signal",
    "M99_SPI_SCK_SWAP": "peripheral",
}
# Report section -> checker name, for the precision table.
BUCKET_CHECKER = {
    "results": "signal",
    "power_supply_results": "supply",
    "structural_integrity_results": "structural",
    "peripheral_integrity_results": "peripheral",
    "pullup_value_results": "pullup_value",
    "output_conflict_results": "output_conflict",
    "pullup_presence_results": "pullup_presence",
}
EXCLUDED_BUCKETS = ("UNEVALUABLE", "UNDETECTABLE_BY_DESIGN")


class EvalError(Exception):
    """A fixture, label or pipeline problem: exit 2, never a score."""


# ══ matcher, ported from run_recall_harness.py (keep in step; the private parity test
# ══ compares this script's buckets with the harness's on every fixture) ══════════════
M16_OP = "M16_SIGNAL_DRIVER_DOMAIN_LIFT"


def voltage(report):
    return report.get("results", []) or []


def struct(report):
    return report.get("structural_integrity_results", []) or []


def periph(report):
    return report.get("peripheral_integrity_results", []) or []


def supply(report):
    return report.get("power_supply_results", []) or []


def pullup(report):
    return report.get("pullup_value_results", []) or []


def output_conflict(report):
    return report.get("output_conflict_results", []) or []


def _ssig(r):
    return (r.get("refdes"), r.get("pin"), r.get("status"))


def _psig(r):
    return (r.get("net"), r.get("violation"), r.get("severity"), tuple(r.get("pins", [])))


def _supsig(r):
    return (r.get("refdes"), r.get("supply_pin"), r.get("status"))


def _pusig(r):
    return (r.get("net"), r.get("refdes"), r.get("violation"), r.get("severity"))


def _ocsig(r):
    return (r.get("net"), r.get("status"),
            tuple(sorted(f"{d.get('refdes')}.{d.get('pin_id')}" for d in r.get("drivers", []))))


def _refdes_of_pin(s):
    return str(s).split(".")[0]


_PIN_DECOR_RE = re.compile(r"^(?P<name>.*?)\s*\(pin\s+(?P<num>[^()]+?)\)\s*$")
_M1_HINT_RE = re.compile(r"^supply pin (?P<ref>[^.\s]+)\.(?P<pin>.+?) (?:power symbol|label) @ \(")
_M1_DESC_RE = re.compile(r"^supply pin (?P<ref>[^.\s]+)\.(?P<pin>.+?) moved from ")
_M7_HINT_RE = re.compile(r"^(?P<ref>[^.\s]+)\.(?P<num>\S+) \((?P<name>.+)\) moved from ")
_PIN_SCOPED_OPS = ("M1_VOLTAGE_CROSSOVER", "M7_VDD_FLOATING")


class TargetPinError(ValueError):
    """An M1/M7 label carries no (or an inconsistent) target pin."""


def _bare_pin(s):
    s = str(s if s is not None else "").strip()
    m = _PIN_DECOR_RE.match(s)
    if m:
        return m.group("name"), m.group("num")
    return s, None


def _target_pins(op, sidecar):
    hint = (sidecar.get("mutation_details") or {}).get("location_hint") or ""
    if op == "M1_VOLTAGE_CROSSOVER":
        m = _M1_HINT_RE.match(hint)
        if not m:
            raise TargetPinError(f"M1 location_hint has no 'supply pin <ref>.<pin>' target: {hint!r}")
        d = _M1_DESC_RE.match(sidecar.get("description") or "")
        if d and (d.group("ref"), d.group("pin")) != (m.group("ref"), m.group("pin")):
            raise TargetPinError(f"M1 location_hint {m.group('ref')}.{m.group('pin')} disagrees "
                                 f"with description {d.group('ref')}.{d.group('pin')}")
        return {(m.group("ref"), None, m.group("pin"))}
    if op == "M7_VDD_FLOATING":
        m = _M7_HINT_RE.match(hint)
        if not m:
            raise TargetPinError(f"M7 location_hint has no '<ref>.<pin> (<name>)' target: {hint!r}")
        ref, num = m.group("ref"), m.group("num")
        orphans = [n for n in sidecar.get("affected_nets") or [] if str(n).startswith("FLOATING_")]
        if orphans and f"FLOATING_{ref}_{num}" not in orphans:
            raise TargetPinError(f"M7 location_hint {ref}.{num} disagrees with orphan net(s) {orphans}")
        return {(ref, num, m.group("name"))}
    raise TargetPinError(f"{op} is not a pin-scoped operator")


def _name_matches(t_name, name):
    return name == t_name or re.match(rf"^{re.escape(t_name)}_[A-Za-z0-9]+$", name) is not None


def _on_target_pin(targets, refdes, pin_str):
    name, num = _bare_pin(pin_str)
    for t_ref, t_num, t_name in targets:
        if refdes != t_ref:
            continue
        if t_num is not None and num is not None:
            if t_num == num:
                return True
        elif _name_matches(t_name, name):
            return True
    return False


_NET_BLOCK_RE = re.compile(r'\(net\s+\(code\s+"?[^")]*"?\)\s+\(name\s+"((?:[^"\\]|\\.)*)"\)')
_NODE_RE = re.compile(r'\(node\s+\(ref\s+"((?:[^"\\]|\\.)*)"\)\s+\(pin\s+"((?:[^"\\]|\\.)*)"\)'
                      r'(?:\s+\(pinfunction\s+"((?:[^"\\]|\\.)*)"\))?')


def _export_target_nets(net_path, targets):
    try:
        text = Path(net_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = set()
    starts = [(m.start(), m.group(1)) for m in _NET_BLOCK_RE.finditer(text)]
    for i, (pos, name) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(text)
        for ref, num, fn in _NODE_RE.findall(text[pos:end]):
            for t_ref, t_num, t_name in targets:
                if ref != t_ref:
                    continue
                if (t_num is not None and num == t_num) or (t_num is None and _name_matches(t_name, fn)):
                    found.add(name)
    return found


def m1_export_survival(sidecar, seed_net, mut_net):
    targets = _target_pins("M1_VOLTAGE_CROSSOVER", sidecar)
    a, b = _export_target_nets(seed_net, targets), _export_target_nets(mut_net, targets)
    if not a or not b:
        return None, sorted(a or []), sorted(b or [])
    return a != b, sorted(a), sorted(b)


def check_pin_targets(labels):
    """Every M1/M7 label must resolve to exactly one target pin. -> [(name, error)]."""
    failures = []
    for name, sc in labels:
        op = sc.get("operator_id")
        if op not in _PIN_SCOPED_OPS:
            continue
        try:
            if len(_target_pins(op, sc)) != 1:
                raise TargetPinError("not exactly one target resolved")
        except TargetPinError as e:
            failures.append((name, str(e)))
    return failures


def _via(net_hit, refdes_hit_fn):
    return "NET" if net_hit else ("REFDES_FALLBACK" if refdes_hit_fn() else None)


def _net_leaf(n):
    return (n or "").rsplit("/", 1)[-1]


def new_findings(mut_list, seed_list, sigfn):
    seen = {sigfn(r) for r in seed_list}
    return [r for r in mut_list if sigfn(r) not in seen]


def _m16_target(sc):
    return sc["signal_target"]


def _m16_on_target(tgt, r):
    rcv = r.get("receiver") or {}
    return (r.get("net") == tgt["net"]
            and rcv.get("refdes") == tgt["receiver_refdes"]
            and rcv.get("pin_name") == tgt["receiver_pin_name"])


def _m16_sig(r):
    rcv = r.get("receiver") or {}
    return (r.get("net"), (r.get("driver") or {}).get("refdes"),
            rcv.get("refdes"), rcv.get("pin_name"), r.get("status"))


def classify_catchable(op, sidecar, seed_rep, mut_rep):
    nets = set(n for n in sidecar["affected_nets"] if n)
    comps = set(sidecar["affected_components"])
    nets_leaf = {_net_leaf(n) for n in nets}

    def periph_via(r):
        return _via(_net_leaf(r.get("net")) in nets_leaf,
                    lambda: any(_refdes_of_pin(p) in comps for p in r.get("pins", [])))

    def periph_overlap(r):
        return periph_via(r) is not None

    def unres_via(rows, via_fn):
        return next((via_fn(r) for r in rows if via_fn(r) is not None), None)

    audit = {"matched_finding": None, "target_new_findings": [], "match_via": None}

    if op == "M7_VDD_FLOATING":
        targets = _target_pins(op, sidecar)
        audit["match_via"] = "PIN"
        nf = new_findings(struct(mut_rep), struct(seed_rep), _ssig)
        on_target = [r for r in nf if _on_target_pin(targets, r.get("refdes"), r.get("pin"))]
        audit["target_new_findings"] = on_target
        hit = next((r for r in on_target
                    if r.get("status") in ("FAIL", "WARN") and r.get("pin_kind") == "power"), None)
        if hit:
            audit["matched_finding"] = hit
            return "HIT", audit
        return "MISS", audit

    if op == "M1_VOLTAGE_CROSSOVER":
        targets = _target_pins(op, sidecar)
        audit["match_via"] = "PIN"

        def on_pin(r):
            return _on_target_pin(targets, r.get("refdes"), r.get("supply_pin"))
        nf = new_findings(supply(mut_rep), supply(seed_rep), _supsig)
        on_target = [r for r in nf if on_pin(r)]
        audit["target_new_findings"] = on_target
        hit = next((r for r in on_target if r.get("status") == "FAIL"), None)
        if hit:
            audit["matched_finding"] = hit
            return "HIT", audit
        target_rows = [r for r in supply(mut_rep) if on_pin(r)]
        if any(r.get("status") == "UNRESOLVABLE" for r in target_rows):
            return "UNRESOLVABLE", audit
        if any(r.get("status") == "PASS" for r in target_rows):
            audit["miss_subcause"] = "TARGET_PASS"
        elif not target_rows:
            audit["miss_subcause"] = "TARGET_NOT_EVALUATED"
        else:
            audit["miss_subcause"] = "TARGET_OTHER_STATUS"
        return "MISS", audit

    if op == "M3_MISSING_I2C_PULLUP":
        nf = new_findings(periph(mut_rep), periph(seed_rep), _psig)
        on_target = [r for r in nf if periph_overlap(r)]
        audit["target_new_findings"] = on_target
        hit = next((r for r in on_target
                    if r.get("violation") == "NO_PULLUP_DETECTED" and r.get("severity") == "WARN"), None)
        if hit:
            audit["matched_finding"] = hit
            audit["match_via"] = periph_via(hit)
            return "HIT", audit
        if any(r.get("severity") == "UNRESOLVABLE" for r in periph(mut_rep) if periph_overlap(r)):
            audit["match_via"] = unres_via(
                [r for r in periph(mut_rep) if r.get("severity") == "UNRESOLVABLE"], periph_via)
            return "UNRESOLVABLE", audit
        return "MISS", audit

    if op == "M4_PULLUP_VALUE_WRONG":
        def pullup_via(r):
            return _via(_net_leaf(r.get("net")) in nets_leaf,
                        lambda: r.get("refdes") in comps)

        def pullup_overlap(r):
            return pullup_via(r) is not None
        nf = new_findings(pullup(mut_rep), pullup(seed_rep), _pusig)
        on_target = [r for r in nf if pullup_overlap(r)]
        audit["target_new_findings"] = on_target
        hit = next((r for r in on_target
                    if r.get("severity") in ("FAIL", "WARN")
                    and r.get("violation") == "PULLUP_VALUE_OUT_OF_RANGE"), None)
        if hit:
            audit["matched_finding"] = hit
            audit["match_via"] = pullup_via(hit)
            return "HIT", audit
        if any(r.get("severity") == "UNRESOLVABLE"
               for r in pullup(mut_rep) if pullup_overlap(r)):
            audit["match_via"] = unres_via(
                [r for r in pullup(mut_rep) if r.get("severity") == "UNRESOLVABLE"], pullup_via)
            return "UNRESOLVABLE", audit
        return "MISS", audit

    if op in ("M14_I2C_CAPABILITY_MISROUTE", "M15_UART_WRONG_DESTINATION"):
        want = "CAPABILITY_MISMATCH" if op == "M14_I2C_CAPABILITY_MISROUTE" else "UART_CAPABILITY_MISMATCH"
        nf = new_findings(periph(mut_rep), periph(seed_rep), _psig)
        on_target = [r for r in nf if periph_overlap(r)]
        audit["target_new_findings"] = on_target
        hit = next((r for r in on_target
                    if r.get("violation") == want and r.get("severity") == "FAIL"), None)
        if hit:
            audit["matched_finding"] = hit
            audit["match_via"] = periph_via(hit)
            return "HIT", audit
        if any(r.get("severity") == "UNRESOLVABLE"
               for r in periph(mut_rep) if periph_overlap(r)):
            audit["match_via"] = unres_via(
                [r for r in periph(mut_rep) if r.get("severity") == "UNRESOLVABLE"], periph_via)
            return "UNRESOLVABLE", audit
        return "MISS", audit

    if op == M16_OP:
        tgt = _m16_target(sidecar)
        audit["match_via"] = "PIN"
        seed_sigs = {_m16_sig(r) for r in voltage(seed_rep) if _m16_on_target(tgt, r)}
        on_target = [r for r in voltage(mut_rep)
                     if _m16_on_target(tgt, r) and _m16_sig(r) not in seed_sigs]
        audit["target_new_findings"] = on_target
        hit = next((r for r in on_target
                    if r.get("status") == "FAIL"
                    and (r.get("driver") or {}).get("refdes") == tgt["driver_refdes"]), None)
        if hit:
            audit["matched_finding"] = hit
            return "HIT", audit
        if any(r.get("status") == "UNRESOLVABLE"
               for r in voltage(mut_rep) if _m16_on_target(tgt, r)):
            return "UNRESOLVABLE", audit
        return "MISS", audit

    if op == "M2_OUTPUT_SHORT":
        def oc_via(r):
            return _via(r.get("net") in nets or _net_leaf(r.get("net")) in nets_leaf,
                        lambda: any(d.get("refdes") in comps for d in r.get("drivers", [])))

        def oc_overlap(r):
            return oc_via(r) is not None
        nf = new_findings(output_conflict(mut_rep), output_conflict(seed_rep), _ocsig)
        on_target = [r for r in nf if oc_overlap(r)]
        audit["target_new_findings"] = on_target
        hit = next((r for r in on_target
                    if r.get("violation") == "OUTPUT_CONFLICT"
                    and r.get("status") == "FAIL"), None)
        if hit:
            audit["matched_finding"] = hit
            audit["match_via"] = oc_via(hit)
            return "HIT", audit
        return "MISS", audit

    return "MISS", audit


UNEVALUABLE = "UNEVALUABLE"
SUBCAUSE_FUNDAMENTAL = "fundamental_hw_kb"
SUBCAUSE_COVERAGE = "coverage_gap"
SUBCAUSE_DEGENERATE = "generator_degenerate"
SUBCAUSE_EXPORT_CLASS = "export_classifier_gap"
_M2_EXCLUSION_SUBCAUSE = {
    "M2_NOT_A_DEFECT": "m2_not_a_defect",
    "M2_V11_BIDIR": "m2_v11_bidir_scope",
    "M2_V2_SAME_COMPONENT": "m2_v2_same_component",
    "M2_EXCLUDED_BY_DESIGN": "m2_excluded_by_design",
}


def _m16_evaluable(sc, mut_rep):
    tgt = _m16_target(sc)
    rows = [r for r in voltage(mut_rep) if _m16_on_target(tgt, r)]
    if not rows:
        return False, SUBCAUSE_COVERAGE

    def _no_overvoltage(r):
        v = (r.get("driver") or {}).get("voltage_v")
        rcv = r.get("receiver") or {}
        lim = rcv.get("absolute_max_v")
        if lim is None:
            lim = rcv.get("VIH_max_v")
        return r.get("status") == "PASS" and v is not None and lim is not None and v <= lim
    if all(_no_overvoltage(r) for r in rows):
        return False, SUBCAUSE_DEGENERATE
    return True, None


def _m1_evaluable(sc, mut_rep):
    comps = set(sc["affected_components"])
    sup = [x for x in supply(mut_rep) if x.get("refdes") in comps]
    if not sup:
        return False, SUBCAUSE_COVERAGE
    statuses = [x.get("status") for x in sup]
    if "FAIL" in statuses or "UNRESOLVABLE" in statuses:
        return True, None

    def _no_overvoltage(x):
        a, m = x.get("actual_voltage_v"), x.get("rated_abs_max_v")
        return x.get("status") == "PASS" and a is not None and m is not None and a <= m
    if all(_no_overvoltage(x) for x in sup):
        return False, SUBCAUSE_DEGENERATE
    return True, None


def _m3_evaluable(sc, mut_rep):
    nets = {_net_leaf(n) for n in sc["affected_nets"] if n}
    for p in periph(mut_rep):
        if _net_leaf(p.get("net")) in nets and (
                p.get("violation") == "NO_PULLUP_DETECTED" or p.get("severity") == "FAIL"):
            return True, None
    return False, SUBCAUSE_FUNDAMENTAL


def _m7_evaluable(sc, mut_rep):
    comps = set(sc["affected_components"])
    orphans = []
    for n in sc["affected_nets"]:
        m = re.match(r"FLOATING_(.+)_([A-Za-z0-9]+)$", str(n))
        if m:
            orphans.append((m.group(1), m.group(2)))
    for x in struct(mut_rep):
        if x.get("refdes") in comps and x.get("pin_kind") == "power":
            pin = str(x.get("pin", ""))
            if any(x.get("refdes") == ref and re.search(rf"\(pin {re.escape(num)}\)", pin)
                   for ref, num in orphans):
                return True, None
    return False, SUBCAUSE_EXPORT_CLASS


def _m2_evaluable(sc, mut_rep):
    gc = (sc.get("expected_checker_outcome") or {}).get("gap_category")
    sub = _M2_EXCLUSION_SUBCAUSE.get(gc)
    if sub:
        return False, sub
    return True, None


NONSWAP_EVALUABILITY = {
    "M1_VOLTAGE_CROSSOVER": _m1_evaluable,
    "M3_MISSING_I2C_PULLUP": _m3_evaluable,
    "M7_VDD_FLOATING": _m7_evaluable,
    "M2_OUTPUT_SHORT": _m2_evaluable,
    M16_OP: _m16_evaluable,
}


def classify_expected_zero(sidecar, seed_rep, mut_rep):
    nets = set(n for n in sidecar["affected_nets"] if n)
    comps = set(sidecar["affected_components"])
    hits = []
    for r in new_findings(voltage(mut_rep), voltage(seed_rep),
                          lambda r: (r.get("net"), (r.get("driver") or {}).get("refdes"),
                                     (r.get("receiver") or {}).get("refdes"), r.get("status"))):
        if r.get("status") in ("FAIL", "WARN") and (
                r.get("net") in nets or (r.get("driver") or {}).get("refdes") in comps
                or (r.get("receiver") or {}).get("refdes") in comps):
            hits.append({"source": "step_08", **{k: r.get(k) for k in ("net", "status")}})
    for r in new_findings(struct(mut_rep), struct(seed_rep), _ssig):
        if r.get("status") in ("FAIL", "WARN") and r.get("refdes") in comps:
            hits.append({"source": "structural", "refdes": r.get("refdes"), "status": r.get("status")})
    for r in new_findings(periph(mut_rep), periph(seed_rep), _psig):
        if r.get("severity") in ("FAIL", "WARN") and (
                r.get("net") in nets or any(_refdes_of_pin(p) in comps for p in r.get("pins", []))):
            hits.append({"source": "step_08d", "net": r.get("net"), "violation": r.get("violation"),
                         "severity": r.get("severity")})
    return ("unexpected_nonzero" if hits else "confirmed_zero"), hits


def _role_mismatch_rows(sidecar, rows):
    nets = set(n for n in sidecar["affected_nets"] if n)
    comps = set(sidecar["affected_components"])

    def via(r):
        return _via(r.get("net") in nets,
                    lambda: any(_refdes_of_pin(p) in comps for p in r.get("pins", [])))
    hits = [r for r in rows
            if r.get("violation") == "ROLE_MISMATCH" and r.get("severity") == "FAIL"
            and via(r) is not None]
    return hits, (via(hits[0]) if hits else None)


def classify_swap_coherence(op, sidecar, seed_rep, mut_rep):
    on_target, via = _role_mismatch_rows(
        sidecar, new_findings(periph(mut_rep), periph(seed_rep), _psig))
    audit = {"matched_finding": on_target[0] if on_target else None,
             "target_new_findings": on_target, "match_via": via}
    return ("HIT" if on_target else None), audit


def classify_injected_fixture(sidecar, mut_rep):
    on_target, via = _role_mismatch_rows(sidecar, periph(mut_rep))
    audit = {"matched_finding": on_target[0] if on_target else None,
             "target_new_findings": on_target, "match_via": via}
    return ("HIT" if on_target else "MISS"), audit


def swap_detectability(operator_id, mut_net, sidecar):
    ir = rct.step_02_parser.parse(str(mut_net))
    comps = set(sidecar["affected_components"])
    kb_lookup = kb_role_lookup_from(pipeline.get_peripheral_kb(), _canon, ir)
    swapped_pins = [(c.refdes, p.pin_id, p.pin_name, p.net)
                    for c in ir.components if c.refdes in comps for p in c.pins]
    return pdet.detectable_in_principle(operator_id, swapped_pins, kb_role_lookup=kb_lookup)


# ══ running the pipeline ════════════════════════════════════════════════════════════
def cache_only_l2_stub(part_number, *, expansion_out=None):
    """Stand-in for step_03_resolver._l2_vendor_resolve: cache-only resolution, so a part
    the shipped cache does not cover stays unresolved and is never fetched. Always None.

    Named and module-level (TODO-644, the TODO-310 shape) so the private test
    test_recall_pipeline_integrity.py can check its signature against the real function's;
    an inline lambda whose signature drifted would fail only when a fixture first reaches L2.
    """
    return None


_NET_ATTEMPTS = []


def _block_network():
    """Refuse every Python-level network connection for the rest of the process and record
    each attempt; main() turns any recorded attempt into exit 2."""
    import socket

    def _no_net(*a, **k):
        _NET_ATTEMPTS.append(repr(a)[:120])
        raise OSError("run_eval: network access is blocked (the eval is cache-only)")
    socket.socket.connect = _no_net
    socket.socket.connect_ex = _no_net
    socket.create_connection = _no_net
    socket.getaddrinfo = _no_net


class Runner:
    """Configures the shipped pipeline the way the private recall harness does (cache-only
    resolution, no vendor lookup, no local LLM) with empty datasheet / staging / quarantine
    directories and a temporary report directory."""

    def __init__(self, fixtures: Path, workdir: Path, verbose: bool = False):
        self.fixtures = fixtures
        self.verbose = verbose
        self.work = workdir
        # Explanation text from a local model is never scored, and without this the report
        # step tries localhost:11434 once per process (the network guard would count it).
        os.environ["DEEPERC_NO_LOCAL_LLM"] = "1"
        self.datasheets = workdir / "datasheets"
        for d in (self.datasheets, workdir / "staged", workdir / "quarantine", workdir / "reports"):
            d.mkdir(parents=True, exist_ok=True)
        pipeline.DEFAULT_STAGING_DIR = str(workdir / "staged")
        pipeline.DEFAULT_QUARANTINE_DIR = str(workdir / "quarantine")
        os.chdir(str(rct.POC_DIR))
        pipeline.configure_resolver(str(self.datasheets))
        rct.step_03_resolver._l2_vendor_resolve = cache_only_l2_stub
        rct.step_03_resolver._gemma_fallback = lambda pn: None
        self.seed_reports = {}

    def run(self, net_path: Path, tag: str) -> dict:
        out = self.work / "reports" / f"{tag}.json"
        if out.exists():
            out.unlink()
        console = io.StringIO()
        with contextlib.redirect_stdout(console), contextlib.redirect_stderr(console):
            outcome = rct.run_one(netlist_path=net_path, corpus_dir=self.fixtures,
                                  datasheets_dir=self.datasheets, output_path=out, skip_confirm=True)
        if self.verbose:
            print(console.getvalue(), end="")
        if isinstance(outcome, dict) and outcome.get("status") == "pipeline_error":
            raise EvalError(f"pipeline error on {net_path.name}: {outcome.get('error')} "
                            f"[failed_at_step={outcome.get('failed_at_step')}]\n"
                            + console.getvalue()[-2000:])
        if not out.exists():
            raise EvalError(f"no report produced for {net_path.name}")
        return json.loads(out.read_text())

    def seed(self, source_file: str) -> dict:
        if source_file not in self.seed_reports:
            p = self.fixtures / source_file
            self.seed_reports[source_file] = self.run(p, "seed__" + p.stem)
        return self.seed_reports[source_file]


def score_pair(runner: Runner, sc: dict) -> dict:
    """Bucket one labelled mutant (the private harness's process_one, on .net fixtures)."""
    op = sc["operator_id"]
    eco = sc["expected_checker_outcome"]
    row = {"operator_id": op, "checker": OPERATOR_CHECKER.get(op), "bucket": None,
           "matched_finding": None, "match_via": None, "note": None}
    mut_net = runner.fixtures / sc["bad_file"]
    if sc.get("injected") and sc.get("source_file") is None:
        mut_rep = runner.run(mut_net, "mut__" + mut_net.stem)
        bucket, audit = classify_injected_fixture(sc, mut_rep)
        row.update(bucket=bucket, matched_finding=audit["matched_finding"],
                   match_via=audit["match_via"], note="injected fixture: scored directly, no seed")
        return row
    seed_rep = runner.seed(sc["source_file"])
    mut_rep = runner.run(mut_net, "mut__" + mut_net.stem)
    if op in pdet.SWAP_OPERATORS:
        try:
            detectable, _ev = swap_detectability(op, mut_net, sc)
        except Exception as e:
            row.update(bucket="PROBE_FAILED", note=f"detectability probe failed: {e}")
            return row
        if not detectable:
            row["bucket"] = "UNDETECTABLE_BY_DESIGN"
            return row
        bucket, audit = classify_swap_coherence(op, sc, seed_rep, mut_rep)
        if bucket == "HIT":
            row.update(bucket="HIT", matched_finding=audit["matched_finding"], match_via=audit["match_via"])
            return row
    if op == "M4_PULLUP_VALUE_WRONG":
        bucket, audit = classify_catchable(op, sc, seed_rep, mut_rep)
        if bucket == "HIT":
            row.update(bucket="HIT", matched_finding=audit["matched_finding"], match_via=audit["match_via"])
            return row
    if eco["catchable_today"] in (True, "conditional"):
        bucket, audit = classify_catchable(op, sc, seed_rep, mut_rep)
        if op == "M1_VOLTAGE_CROSSOVER":
            try:
                surv, _s, _m = m1_export_survival(sc, runner.fixtures / sc["source_file"], mut_net)
            except TargetPinError:
                surv = None
            if bucket == "MISS" and surv is False:
                bucket = UNEVALUABLE
                row["unevaluable_subcause"] = SUBCAUSE_DEGENERATE
        pred = NONSWAP_EVALUABILITY.get(op)
        if bucket == "MISS" and pred:
            try:
                ok, subcause = pred(sc, mut_rep)
            except Exception:
                ok, subcause = True, None
            if not ok:
                bucket = UNEVALUABLE
                row["unevaluable_subcause"] = subcause
        row.update(bucket=bucket, matched_finding=audit["matched_finding"], match_via=audit["match_via"])
        if bucket == "MISS" and audit.get("miss_subcause"):
            row["miss_subcause"] = audit["miss_subcause"]
        if audit["target_new_findings"] and not audit["matched_finding"]:
            row["note"] = f"{len(audit['target_new_findings'])} new finding(s) on target but wrong source/type"
    else:
        bucket, hits = classify_expected_zero(sc, seed_rep, mut_rep)
        row["bucket"] = bucket
        if hits:
            row["note"] = f"{len(hits)} unexpected new finding(s)"
    return row


# ══ fixtures, labels, results ═══════════════════════════════════════════════════════
def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify_fixtures(fx: Path) -> str:
    """Every file under fx is listed in MANIFEST.json with its sha256, and vice versa.
    Returns MANIFEST.json's own sha256."""
    man_p = fx / "MANIFEST.json"
    if not man_p.is_file():
        raise EvalError(f"{man_p} missing")
    files = json.loads(man_p.read_text())["files"]
    bad = sorted(rel for rel, want in files.items()
                 if not (fx / rel).is_file() or _sha(fx / rel) != want)
    on_disk = sorted(p.relative_to(fx).as_posix() for p in fx.rglob("*")
                     if p.is_file() and p.name != "MANIFEST.json")
    unlisted = sorted(set(on_disk) - set(files))
    if bad or unlisted:
        raise EvalError(f"fixtures differ from MANIFEST.json: changed/missing {bad[:5]}, unlisted {unlisted[:5]}")
    return _sha(man_p)


def load_labels(fx: Path):
    pairs, seeds = [], {}
    for p in sorted((fx / "labels").glob("*.json")):
        d = json.loads(p.read_text())
        if p.name.startswith("seeds"):
            seeds.update(d)
            continue
        for k in ("operator_id", "bad_file", "affected_nets", "affected_components",
                  "expected_checker_outcome"):
            if k not in d:
                raise EvalError(f"label {p.name} lacks {k!r}")
        if d["operator_id"] not in OPERATOR_CHECKER:
            raise EvalError(f"label {p.name}: unknown operator {d['operator_id']!r}")
        pairs.append((p.stem, d))
    seed_files = {v["seed_file"]: k for k, v in seeds.items()}
    for name, d in pairs:
        if d.get("source_file") is not None and d["source_file"] not in seed_files:
            raise EvalError(f"label {name}: seed {d['source_file']!r} has no entry in labels/seeds*.json")
    return pairs, seeds


def _sev(r):
    for k in ("status", "severity"):
        v = r.get(k)
        if v in ("PASS", "FAIL", "WARN", "UNRESOLVABLE"):
            return v
    return None


def evaluate(fx: Path = FIXTURES, verbose: bool = False) -> dict:
    """Run every seed and mutant; return {"comparable": ..., "detail": ...}."""
    man_sha = verify_fixtures(fx)
    pairs, seeds = load_labels(fx)
    tw = check_pin_targets(pairs)
    if tw:
        raise EvalError(f"M1/M7 label(s) with no single target pin: {tw}")
    with tempfile.TemporaryDirectory(prefix="deeperc_eval_") as td:
        cwd = os.getcwd()
        try:
            runner = Runner(fx, Path(td), verbose=verbose)
            rows = {name: score_pair(runner, sc) for name, sc in pairs}
            precision, seed_detail = {}, {}
            for seed_id, meta in sorted(seeds.items()):
                rep = runner.seed(meta["seed_file"])
                counts = {}
                for section, rows_ in rep.items():
                    if section not in BUCKET_CHECKER or not isinstance(rows_, list):
                        continue
                    for r in rows_:
                        s = _sev(r)
                        if s in ("FAIL", "WARN"):
                            c = counts.setdefault(BUCKET_CHECKER[section], {"FAIL": 0, "WARN": 0})
                            c[s] += 1
                seed_detail[seed_id] = counts
                for chk in BUCKET_CHECKER.values():
                    p = precision.setdefault(chk, {"FAIL": 0, "WARN": 0})
                    for s in ("FAIL", "WARN"):
                        p[s] += counts.get(chk, {}).get(s, 0)
        finally:
            os.chdir(cwd)
    per_checker = {}
    for name, row in rows.items():
        c = per_checker.setdefault(row["checker"], {}).setdefault(
            row["operator_id"], {"n": 0, "HIT": 0, "MISS": 0, "UNRESOLVABLE": 0, "excluded": 0, "other": 0})
        c["n"] += 1
        b = row["bucket"]
        key = b if b in ("HIT", "MISS", "UNRESOLVABLE") else ("excluded" if b in EXCLUDED_BUCKETS else "other")
        c[key] += 1
    comparable = {
        "schema": SCHEMA,
        "fixtures_manifest_sha256": man_sha,
        "n_pairs": len(rows),
        "n_clean_seeds": len(seeds),
        "pairs": {name: {"operator_id": r["operator_id"], "checker": r["checker"], "bucket": r["bucket"]}
                  for name, r in sorted(rows.items())},
        "per_checker": per_checker,
        "precision_on_clean_seeds": precision,
    }
    detail = {
        "pairs": {name: {k: v for k, v in r.items() if k not in ("operator_id", "checker", "bucket")}
                  for name, r in sorted(rows.items())},
        "clean_seed_flags": seed_detail,
    }
    return {"comparable": comparable, "detail": detail}


def _short(f):
    if not f:
        return ""
    keep = ("net", "refdes", "violation", "status", "severity", "supply_pin", "pin", "pins")
    return ", ".join(f"{k}={f[k]}" for k in keep if f.get(k) not in (None, [], ""))


def print_tables(res: dict) -> None:
    c, d = res["comparable"], res["detail"]
    print(f"Constructed fixtures (n = {c['n_pairs']} mutant pairs, {c['n_clean_seeds']} clean seeds)")
    print("These are small hand-written designs that check each operator's mechanism; "
          "they are not recall on real boards.")
    print()
    print(f"{'pair':28} {'operator':32} {'checker':16} {'bucket':14} matched finding")
    for name, r in c["pairs"].items():
        print(f"{name:28} {r['operator_id']:32} {r['checker']:16} {r['bucket']:14} "
              f"{_short(d['pairs'][name].get('matched_finding'))}")
    print()
    print(f"{'checker':16} {'operator':32} {'n':>3} {'HIT':>4} {'MISS':>5} {'UNRES':>6} {'excl':>5} {'other':>6}")
    for chk in sorted(c["per_checker"]):
        for op, t in sorted(c["per_checker"][chk].items()):
            print(f"{chk:16} {op:32} {t['n']:>3} {t['HIT']:>4} {t['MISS']:>5} {t['UNRESOLVABLE']:>6} "
                  f"{t['excluded']:>5} {t['other']:>6}")
    print()
    print(f"Precision on the clean seeds (FAIL / WARN raised; expected 0 / 0), n = {c['n_clean_seeds']} seeds")
    for chk, t in sorted(c["precision_on_clean_seeds"].items()):
        print(f"  {chk:16} FAIL {t['FAIL']}  WARN {t['WARN']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--check", action="store_true", help="compare with eval/expected_results.json")
    ap.add_argument("--json", metavar="OUT", help="write the full result as JSON to OUT")
    ap.add_argument("--write-expected", action="store_true", help="rewrite eval/expected_results.json")
    ap.add_argument("--verbose", action="store_true", help="also print the pipeline's own console output")
    args = ap.parse_args(argv)
    _block_network()
    try:
        res = evaluate(FIXTURES, verbose=args.verbose)
    except EvalError as e:
        print(f"ERROR: {e}")
        return 2
    if _NET_ATTEMPTS:
        print(f"ERROR: {len(_NET_ATTEMPTS)} network connection attempt(s) during the run "
              f"(blocked; the eval must run cache-only): {_NET_ATTEMPTS[:3]}")
        return 2
    print_tables(res)
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=1, sort_keys=True, default=str) + "\n")
    if args.write_expected:
        EXPECTED.write_text(json.dumps(res["comparable"], indent=1, sort_keys=True) + "\n")
        print(f"wrote {EXPECTED.relative_to(REPO_ROOT)}")
    if args.check:
        if not EXPECTED.is_file():
            print(f"ERROR: {EXPECTED.relative_to(REPO_ROOT)} missing")
            return 2
        want = json.loads(EXPECTED.read_text())
        got = json.loads(json.dumps(res["comparable"], sort_keys=True))
        if got != want:
            print("CHECK: FAIL - result differs from eval/expected_results.json:")
            for name in sorted(set(want.get("pairs", {})) | set(got["pairs"])):
                a, b = want.get("pairs", {}).get(name), got["pairs"].get(name)
                if a != b:
                    print(f"  pair {name}: expected {a}, got {b}")
            for k in sorted(set(want) | set(got)):
                if k != "pairs" and want.get(k) != got.get(k):
                    print(f"  {k}: expected {json.dumps(want.get(k), sort_keys=True)}, "
                          f"got {json.dumps(got.get(k), sort_keys=True)}")
            return 1
        print("CHECK: PASS - matches eval/expected_results.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
