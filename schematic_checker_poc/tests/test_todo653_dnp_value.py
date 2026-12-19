"""TODO-653: a dnp property marks a part not fitted only when it carries no
value, or a value (trimmed, case-folded) in {1, yes, y, true, x, dnp}."""
import pytest

from steps.step_02_parser import KICAD_DNP, parse_netlist


def _comp(ref, prop):
    return (f'(comp (ref "{ref}") (value "10k") (footprint "Lib:FP") '
            f'(libsource (lib "L") (part "P")) {prop} (sheetpath (names "/")))')


CASES = [
    ("R1", '(property (name "dnp"))', True),
    ("R2", '(property (name "DNP") (value "0"))', False),
    ("R3", '(property (name "DNP") (value "1"))', True),
    ("R4", '(property (name "DNP") (value "No"))', False),
    ("R5", '(property (name "dnp") (value " TRUE "))', True),
    ("R6", '(property (name "DNP") (value "maybe"))', False),
    ("R7", "", False),
    ("R8", '(property (name "DNP") (value ""))', False),
    ("R9", '(property (name "DNP") (value "false"))', False),
    ("R10", '(property (name "DNP") (value "X"))', True),
    ("R11", '(property (name "other") (value "1"))', False),
]


@pytest.fixture
def ir(tmp_path):
    comps = " ".join(_comp(r, p) for r, p, _ in CASES)
    nets = " ".join(f'(net (code "{i}") (name "/N{i}") (node (ref "{r}") (pin "1")))'
                    for i, (r, _, _) in enumerate(CASES, 1))
    path = tmp_path / "board.net"
    path.write_text(f"(export (version \"E\") (components {comps}) (nets {nets}))")
    return parse_netlist(path)


@pytest.mark.parametrize("ref,prop,not_fitted", CASES, ids=[c[0] for c in CASES])
def test_dnp_value_rule(ir, ref, prop, not_fitted):
    dropped = {n.refdes: n.marker for n in ir.not_fitted}
    kept = {c.refdes for c in ir.components}
    if not_fitted:
        assert dropped.get(ref) == KICAD_DNP
        assert ref not in kept
    else:
        assert ref not in dropped
        assert ref in kept
