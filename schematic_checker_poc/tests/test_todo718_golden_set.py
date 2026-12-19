"""TODO-718 R4: golden regression set from Muse's cache findings (v0.6.0).

Each fixture row names a cache field and its ground-truth value (expected) or
expression (expr). The test serves the field the way the pipeline does (the
pin-group cache after the cache gate's load seam) and compares. Rows marked
known_mismatch mismatch today; any other row that mismatches fails the test.
A refused field serves as CACHE_GATE_REJECTED.
"""
import copy
import json
import re
from pathlib import Path

import pytest

from steps import cache_gate
from steps.step_05_validator import CACHE_GATE_REJECTED

HERE = Path(__file__).resolve().parent
PARSED = HERE.parent / "datasheets_parsed"
FIXTURE = json.loads((HERE / "fixtures" / "todo718_golden.json").read_text())
ROWS = FIXTURE["rows"]
_CACHE = {}


def _served_group(stem, group_name):
    if stem not in _CACHE:
        cache = json.loads((PARSED / stem / "auto" / f"{stem}_pin_groups.json").read_text())
        cache_gate.gate_loaded(cache, stem, enforce=True)
        _CACHE[stem] = cache
    groups = [g for g in _CACHE[stem]["pin_groups"] if g.get("group_name") == group_name]
    assert len(groups) == 1, f"{stem}: {len(groups)} groups named {group_name!r}"
    return groups[0]


def served(row):
    g = _served_group(row["stem"], row["group_name"])
    field = row["field"]
    m = re.fullmatch(r"(\w+)_alts\[(\d+)\]", field)
    if m:
        alts = g.get(m.group(1) + "_alts") or []
        k = int(m.group(2))
        alt = alts[k] if k < len(alts) and isinstance(alts[k], dict) else {}
        refused = cache_gate.refused_reason(g, field)
        return (CACHE_GATE_REJECTED.value if refused else alt.get("value"), alt.get("expr"))
    if cache_gate.refused_reason(g, field):
        return (CACHE_GATE_REJECTED.value, g.get(field + "_expr"))
    return (g.get(field), g.get(field + "_expr"))


def _norm(e):
    return None if e is None else re.sub(r"\s+", "", str(e))


def matches(row):
    value, expr = served(row)
    if _norm(expr) != _norm(row["expr"]):
        return False
    if row["expected"] is None or value is None:
        return value is None and row["expected"] is None
    if isinstance(value, str):
        return False
    return abs(float(value) - float(row["expected"])) <= 1e-9


def _id(r):
    return f"{r['stem']}|{r['group_name']}|{r['field']}"


@pytest.mark.parametrize("row", ROWS, ids=[_id(r) for r in ROWS])
def test_golden_row(row):
    ok = matches(row)
    if row.get("known_mismatch"):
        return  # known today; starting to match is not a failure
    assert ok, f"{_id(row)}: served {served(row)!r}, expected {row['expected']!r} / expr {row['expr']!r}"


def test_verdict_changing_count(capsys):
    mism = [r for r in ROWS if not matches(r)]
    vc = [r for r in mism if r["checker_read"]]
    with capsys.disabled():
        print(f"\nTODO-718 golden set: {len(ROWS)} rows, {len(ROWS) - len(mism)} matching, "
              f"{len(mism)} mismatching, verdict-changing (checker_read) {len(vc)}")
    assert {_id(r) for r in mism} <= {_id(r) for r in ROWS if r.get("known_mismatch")}
