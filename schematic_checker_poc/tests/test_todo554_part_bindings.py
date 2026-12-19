"""TODO-554 — explicit part-string -> cache-stem bindings (steps/part_bindings.py).

TODO-225 retired the one real entry (BINDINGS is {}); the mechanism tests are
driven by a monkeypatched synthetic entry. Every test isolates both cache roots into tmp_path; the real trees are never
read or written.
"""
import hashlib
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pipeline  # noqa: E402
import provenance  # noqa: E402
from steps import part_bindings  # noqa: E402
from steps import step_03_resolver as r3  # noqa: E402

# TODO-728: the original flat finder, captured at import (as test_todo675_finder.py does):
# configure_resolver replaces r3._find_pdf with the recursive one, so a run-time read
# can test the wrong finder.
_FLAT_FIND_PDF = r3._find_pdf

TARGET = "Widget-X(PKG)"
BOUND = "widget-x-real"
SIBLING = "widget-x"


@pytest.fixture(autouse=True)
def _synthetic_binding(monkeypatch):
    monkeypatch.setitem(part_bindings.BINDINGS, TARGET, BOUND)


@pytest.fixture
def roots(tmp_path, monkeypatch):
    """Isolated canonical + staging roots, staging reads OFF (the default)."""
    canonical = tmp_path / "parsed"
    staging = tmp_path / "staged"
    datasheets = tmp_path / "datasheets"
    canonical.mkdir()
    staging.mkdir()
    datasheets.mkdir()
    monkeypatch.setattr(r3, "PARSED_DIR", str(canonical))
    monkeypatch.setattr(r3, "STAGING_DIR", str(staging))
    monkeypatch.setattr(r3, "STAGING_ENABLED", False)
    monkeypatch.setattr(r3, "DATASHEETS_DIR", str(datasheets))
    monkeypatch.setattr(r3, "_manifest_state",
                        {"dir": None, "data": None, "notice_logged": False})
    return {"canonical": canonical, "staging": staging, "datasheets": datasheets}


def _mkdirs(root, *names):
    for n in names:
        (root / n).mkdir(parents=True, exist_ok=True)


def _name(hit):
    return os.path.basename(str(hit)) if hit else None


def _write_cache(parsed_dir, stem):
    d = parsed_dir / stem / "auto"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{stem}_pin_groups.json").write_text(json.dumps({
        "pin_groups": [{"group_name": "Supply (VCC)", "pin_type": "power",
                        "example_pins": ["VCC"]}],
        "default_group": "Supply (VCC)",
        "extraction_meta": {"extractor": "claude-code", "source": "foo.md",
                            "schema_version": 1,
                            "r1_correction": {"date": "2026-08-14"}},
        "provenance": {"source_hash": "deadbeef", "parse_config": {}, "pdf_size": 1},
    }, indent=2))


# ── bound_stem ──────────────────────────────────────────────────────────────

def test_bound_stem_exact():
    assert part_bindings.bound_stem(TARGET) == BOUND
    assert part_bindings.bound_stem(f"  {TARGET}\n") == BOUND


def test_shipped_binding_table(monkeypatch):
    monkeypatch.undo()  # drop the synthetic entry; read the real table
    # TODO-556 decision 20: ESP32-WROOM-32D-4MB (was empty after TODO-225).
    # TODO-724: RP2040, RP2040-B2 and ESP32-WROOM-32 bound past their cache-less
    # exact-named stems.
    assert part_bindings.BINDINGS == {
        "ESP32-WROOM-32D-4MB": "esp32-wroom-32d",
        "RP2040": "sc0914_13_",
        "RP2040-B2": "sc0914_13_",
        "ESP32-WROOM-32": "esp-wroom-32",
    }


@pytest.mark.parametrize("probe", ["widget-x(pkg)", "Widget-X", "Widget"])
def test_bound_stem_is_case_sensitive_and_exact(probe):
    assert part_bindings.bound_stem(probe) is None


def test_every_binding_key_has_an_uppercase_letter():
    # The export collision tools probe with lower-case cache-stem names; an
    # upper-case key can never be hit by them. Guards future entries.
    for key in part_bindings.BINDINGS:
        assert any(c.isupper() for c in key), key


# ── find_cached_dir_for_part ────────────────────────────────────────────────

def test_bound_part_resolves_to_its_stem_despite_sibling(roots):
    _mkdirs(roots["canonical"], SIBLING, BOUND)
    assert _name(r3.find_cached_dir_for_part(TARGET)) == BOUND


def test_unbound_stripped_form_stays_ambiguous(roots):
    # TODO-675 (E1): was SIBLING + BOUND; the exact name "widget-x" now binds,
    # so the refusal fixture has two names tying at the containing tier.
    _mkdirs(roots["canonical"], BOUND, "widget-x-other")
    assert r3.find_cached_dir_for_part("Widget-X") is None


def test_bound_stem_absent_is_a_miss(roots):
    _mkdirs(roots["canonical"], SIBLING)
    assert r3.find_cached_dir_for_part(TARGET) is None


def test_staging_off_ignores_staged_bound_dir(roots):
    _mkdirs(roots["staging"], BOUND)
    assert r3.find_cached_dir_for_part(TARGET) is None


def test_staging_on_finds_staged_bound_dir(roots, monkeypatch):
    _mkdirs(roots["staging"], BOUND)
    monkeypatch.setattr(r3, "STAGING_ENABLED", True)
    hit = r3.find_cached_dir_for_part(TARGET)
    assert hit == roots["staging"] / BOUND


def test_canonical_wins_over_staged(roots, monkeypatch):
    _mkdirs(roots["canonical"], BOUND)
    _mkdirs(roots["staging"], BOUND)
    monkeypatch.setattr(r3, "STAGING_ENABLED", True)
    assert r3.find_cached_dir_for_part(TARGET) == roots["canonical"] / BOUND


def test_non_bound_part_unchanged(roots):
    _mkdirs(roots["canonical"], "esp32-wroom-32e-n4", "esp32-wroom-32e-n16")
    assert _name(r3.find_cached_dir_for_part("ESP32-WROOM-32E-N4")) == "esp32-wroom-32e-n4"


# ── warm shortcut end to end ────────────────────────────────────────────────

def test_warm_shortcut_serves_bound_part_without_a_pdf(roots):
    _mkdirs(roots["canonical"], SIBLING)  # the empty sibling
    _write_cache(roots["canonical"], BOUND)
    doc = pipeline._try_warm_cache_shortcut(TARGET, frozenset())
    assert doc is not None
    assert doc["pdf_stem"] == BOUND
    assert doc["pdf_path"] is None
    assert doc["resolver"] == "cache_warm_no_pdf"


# ── era membership ──────────────────────────────────────────────────────────

def test_part_bindings_is_an_era_member():
    assert "steps/part_bindings.py" in provenance.CORE_PIPELINE_FILES
    assert "steps/part_bindings.py" in provenance.CHECKER_SOURCE_FILES


# ── TODO-724: bindings that outrank a cache-less exact-named stem ───────────

@pytest.mark.parametrize("part,stem", [
    ("RP2040", "sc0914_13_"),
    ("RP2040-B2", "sc0914_13_"),
    ("ESP32-WROOM-32", "esp-wroom-32"),
])
def test_todo724_shipped_bindings_pin_the_stem(monkeypatch, part, stem):
    monkeypatch.undo()
    assert part_bindings.bound_stem(part) == stem


@pytest.mark.parametrize("part,stem", [
    ("RP2040", "sc0914_13_"),
    ("RP2040-B2", "sc0914_13_"),
    ("ESP32-WROOM-32", "esp-wroom-32"),
])
def test_todo724_md_only_exact_stem_does_not_shadow_binding(roots, monkeypatch, part, stem):
    monkeypatch.undo()
    monkeypatch.setattr(r3, "PARSED_DIR", str(roots["canonical"]))
    monkeypatch.setattr(r3, "STAGING_DIR", str(roots["staging"]))
    monkeypatch.setattr(r3, "STAGING_ENABLED", False)
    # the exact-named stem holds only a .md, as rp2040 / rp2040-b2 / esp32-wroom-32 do
    md_only = roots["canonical"] / part.lower() / "auto"
    md_only.mkdir(parents=True)
    (md_only / f"{part.lower()}.md").write_text("# datasheet text")
    _write_cache(roots["canonical"], stem)
    assert _name(r3.find_cached_dir_for_part(part)) == stem


# ── TODO-724: the PDF finder honours bindings ────────────────────────────────

def _pdf_tree(tmp_path, monkeypatch, names):
    ds = tmp_path / "ds"
    for n in names:
        p = ds / os.path.dirname(n)
        p.mkdir(parents=True, exist_ok=True)
        (ds / n).write_bytes(b"%PDF-1.4 " + n.encode())
        # TODO-723: a bound stem's PDF must have the bound bytes; the dummy's own
        # hash goes into the table (the table is restored by monkeypatch).
        _stem = os.path.splitext(os.path.basename(n))[0].lower()
        if _stem in part_bindings.BOUND_PDF_SHA256:
            monkeypatch.setitem(part_bindings.BOUND_PDF_SHA256, _stem,
                                hashlib.sha256((ds / n).read_bytes()).hexdigest())
    monkeypatch.setattr(r3, "DATASHEETS_DIR", str(ds))
    return ds


@pytest.mark.parametrize("part", sorted(
    k for k in part_bindings.BINDINGS if k != TARGET))
@pytest.mark.parametrize("finder", ["recursive", "flat"])
def test_todo724_pdf_finder_stem_equals_cache_finder_stem(
        part, finder, tmp_path, monkeypatch):
    stem = part_bindings.BINDINGS[part]
    parsed = tmp_path / "parsed"
    (parsed / stem).mkdir(parents=True)
    monkeypatch.setattr(r3, "PARSED_DIR", str(parsed))
    monkeypatch.setattr(r3, "STAGING_DIR", str(tmp_path / "staged"))
    # the exact-named PDF also exists; the bound one must still win
    _pdf_tree(tmp_path, monkeypatch, [f"misc/{stem}.PDF", f"vendor/{part}.pdf"])
    find = pipeline._find_pdf_recursive if finder == "recursive" else _FLAT_FIND_PDF
    if finder == "flat":
        _pdf_tree(tmp_path, monkeypatch, [f"{stem}.PDF", f"{part}.pdf"])
    pdf = find(part)
    assert pdf is not None
    assert r3.canonical_pdf_stem(pdf) == stem
    assert r3.find_cached_dir_for_part(part).name == stem


@pytest.mark.parametrize("finder", ["recursive", "flat"])
def test_todo724_bound_stem_without_pdf_returns_none(finder, tmp_path, monkeypatch):
    names = ["other.pdf"] if finder == "flat" else ["misc/other.pdf", f"v/{TARGET}.pdf"]
    _pdf_tree(tmp_path, monkeypatch, names + [f"{TARGET}.pdf"])
    find = pipeline._find_pdf_recursive if finder == "recursive" else _FLAT_FIND_PDF
    assert find(TARGET) is None


def test_todo724_unbound_part_keeps_ordinary_finder(tmp_path, monkeypatch):
    _pdf_tree(tmp_path, monkeypatch, ["v/gadget.pdf"])
    assert pipeline._find_pdf_recursive("Gadget").endswith("gadget.pdf")
