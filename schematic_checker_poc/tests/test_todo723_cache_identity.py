"""TODO-723 -- cache identity: "current" needs a PDF hash match, bindings name
their PDF, loading never writes. No network, no extractor; temporary trees only
(T8 reads the real caches).
"""
import hashlib
import json
import logging
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pipeline  # noqa: E402
from steps import part_bindings  # noqa: E402
from steps import step_03_resolver as r3  # noqa: E402
from steps import step_10_report  # noqa: E402

# Captured at import, like test_todo675_finder: configure_resolver later swaps
# r3._find_pdf for the recursive finder.
_FLAT_FIND = r3._find_pdf

PARSED_REAL = Path(__file__).resolve().parent.parent / "datasheets_parsed"
STAGED_REAL = Path(__file__).resolve().parent.parent / "datasheets_staged"

TARGET = "Widget-X(PKG)"
BOUND = "widget-x-real"
RIGHT = b"%PDF-1.4 the right datasheet\n" * 20
WRONG = b"%PDF-1.4 some other datasheet\n" * 20


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture(autouse=True)
def _reset_manifest_and_warnings():
    r3._manifest_state.update({"dir": None, "data": None, "notice_logged": False})
    part_bindings._WARNED_WRONG_BYTES.clear()
    yield
    r3._manifest_state.update({"dir": None, "data": None, "notice_logged": False})
    part_bindings._WARNED_WRONG_BYTES.clear()


@pytest.fixture
def bound(monkeypatch):
    monkeypatch.setitem(part_bindings.BINDINGS, TARGET, BOUND)
    monkeypatch.setitem(part_bindings.BOUND_PDF_SHA256, BOUND, _sha(RIGHT))


@pytest.fixture
def roots(tmp_path, monkeypatch):
    canonical, staging, ds = tmp_path / "parsed", tmp_path / "staged", tmp_path / "ds"
    for d in (canonical, staging, ds):
        d.mkdir()
    monkeypatch.setattr(r3, "PARSED_DIR", str(canonical))
    monkeypatch.setattr(r3, "STAGING_DIR", str(staging))
    monkeypatch.setattr(r3, "STAGING_ENABLED", False)
    monkeypatch.setattr(r3, "DATASHEETS_DIR", str(ds))
    return {"canonical": canonical, "staging": staging, "datasheets": ds}


def _write_pdf(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def _write_cache(root: Path, stem: str, prov: dict) -> Path:
    d = root / stem / "auto"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{stem}_pin_groups.json"
    p.write_text(json.dumps({
        "pin_groups": [{"group_name": "Supply (VCC)", "pin_type": "power",
                        "example_pins": ["VCC"]}],
        "default_group": "Supply (VCC)",
        "extraction_meta": {"extractor": "claude-code", "schema_version": 1},
        "provenance": prov,
    }, indent=2))
    return p


# ── T1 ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ext", [None, "gemma_mineru"])
def test_t1_non_haiku_current_needs_the_recorded_bytes(ext, tmp_path):
    recorded = _write_pdf(tmp_path / "a" / "FOO123.pdf", RIGHT)
    cached = {"provenance": r3.build_provenance(recorded, extractor_impl=ext)}
    assert ("extractor_impl" in cached["provenance"]) == (ext is not None)
    assert r3.check_cache_provenance(recorded, cached) == "current"
    other = _write_pdf(tmp_path / "b" / "FOO123.pdf", b"X" * len(RIGHT))
    assert os.path.getsize(other) == os.path.getsize(recorded)
    assert r3.check_cache_provenance(other, cached) == "stale"


# ── T2 ───────────────────────────────────────────────────────────────────────

def test_t2_haiku_without_recorded_sha_and_unreadable_pdf_is_not_current(tmp_path):
    cached = {"provenance": {"source_hash": "abc", "extractor_impl": "haiku_pdfplumber",
                             "pdf_size": 10}}
    assert r3.check_cache_provenance(str(tmp_path / "GONE.pdf"), cached) != "current"
    # also: no recorded sha against a readable PDF is never current
    pdf = _write_pdf(tmp_path / "X.pdf", RIGHT)
    assert r3.check_cache_provenance(pdf, {"provenance": {
        "source_hash": "abc", "extractor_impl": "haiku_pdfplumber"}}) != "current"


# ── T3 ───────────────────────────────────────────────────────────────────────

def test_t3_check_raising_serves_legacy_unverified(roots, monkeypatch):
    pdf = _write_pdf(roots["datasheets"] / "foo123.pdf", RIGHT)
    _write_cache(roots["canonical"], "foo123", r3.build_provenance(pdf))

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(r3, "check_cache_provenance", boom)
    loaded = r3.load_cached_pin_groups(pdf)
    assert loaded is not None and loaded["pin_groups"]
    assert loaded["cache_currency"] == "legacy_unverified"
    assert (step_10_report._tier_for_status(loaded["cache_currency"])
            == step_10_report.TIER_CACHE_UNVERIFIED)


# ── T4 ───────────────────────────────────────────────────────────────────────

def _manifested_gemma_cache(roots, tmp_path):
    pdf = _write_pdf(roots["datasheets"] / "foo123.pdf", RIGHT)
    cp = _write_cache(roots["canonical"], "foo123",
                      r3.build_provenance(pdf, extractor_impl="gemma_mineru"))
    (roots["canonical"] / "CACHE_MANIFEST.json").write_text(json.dumps({
        "schema_version": 1, "cache_version": "t", "file_count": 1,
        "files": {"foo123/auto/foo123_pin_groups.json": "0" * 64}}))  # altered bytes
    r3._manifest_state.update({"dir": None, "data": None, "notice_logged": False})
    assert cp.exists()
    return pdf


def test_t4_manifest_mismatch_refused_with_other_bytes(roots, tmp_path):
    pdf = _manifested_gemma_cache(roots, tmp_path)
    Path(pdf).write_bytes(b"Y" * len(RIGHT))          # same size, other bytes
    assert r3.load_cached_pin_groups(pdf) is None


def test_t4_manifest_mismatch_served_with_recorded_pdf(roots, tmp_path):
    pdf = _manifested_gemma_cache(roots, tmp_path)
    loaded = r3.load_cached_pin_groups(pdf)
    assert loaded is not None and loaded["cache_currency"] == "current"


# ── T5 ───────────────────────────────────────────────────────────────────────

def test_t5_recursive_finder_picks_the_right_bytes_not_the_first(bound, roots):
    ds = roots["datasheets"]
    _write_pdf(ds / "a" / f"{BOUND}.pdf", WRONG)
    right = _write_pdf(ds / "b" / f"{BOUND}.pdf", RIGHT)
    assert pipeline._find_pdf_recursive(TARGET) == right


@pytest.mark.skipif(_FLAT_FIND.__name__ != "_find_pdf" or
                    getattr(_FLAT_FIND, "__module__", "") != r3.__name__,
                    reason="flat finder already swapped")
def test_t5_flat_finder_picks_the_right_bytes_not_the_first(bound, roots):
    ds = roots["datasheets"]
    _write_pdf(ds / "Widget-X-Real.pdf", WRONG)     # 'W' sorts before 'w'
    right = _write_pdf(ds / f"{BOUND}.pdf", RIGHT)
    if len(os.listdir(ds)) < 2:                     # case-insensitive filesystem
        pytest.skip("filesystem cannot hold both names")
    assert _FLAT_FIND(TARGET) == right


def test_t5_bound_pdf_is_order_independent(bound, tmp_path):
    w = _write_pdf(tmp_path / "a" / f"{BOUND}.pdf", WRONG)
    r = _write_pdf(tmp_path / "b" / f"{BOUND}.pdf", RIGHT)
    assert part_bindings.bound_pdf(TARGET, [w, r]) == (True, r)
    assert part_bindings.bound_pdf(TARGET, [r, w]) == (True, r)


# ── T6 ───────────────────────────────────────────────────────────────────────

def test_t6_only_wrong_bytes_binds_nothing_and_warns_once(bound, roots, caplog, monkeypatch):
    ds = roots["datasheets"]
    wrong = _write_pdf(ds / "sub" / f"{BOUND}.pdf", WRONG)
    _write_cache(roots["canonical"], BOUND, {"source_hash": "deadbeef"})
    with caplog.at_level(logging.WARNING, logger=part_bindings.logger.name):
        assert pipeline._find_pdf_recursive(TARGET) is None
        assert pipeline._find_pdf_recursive(TARGET) is None
    msgs = [r.getMessage() for r in caplog.records if wrong in r.getMessage()]
    assert len(msgs) == 1 and "not that datasheet" in msgs[0]
    # flat finder: same answer
    flat_dir = roots["datasheets"].parent / "flat"
    flat_dir.mkdir()
    _write_pdf(flat_dir / f"{BOUND}.pdf", WRONG)
    monkeypatch.setattr(r3, "DATASHEETS_DIR", str(flat_dir))
    assert _FLAT_FIND(TARGET) is None
    monkeypatch.setattr(r3, "DATASHEETS_DIR", str(ds))
    # normal resolution: the bound cache is served without a PDF
    monkeypatch.setattr(r3, "_find_pdf", pipeline._find_pdf_recursive)
    doc = pipeline._try_warm_cache_shortcut(TARGET, frozenset())
    assert doc is not None and doc["pdf_path"] is None
    cached = pipeline._load_cached_pin_groups_for_doc(doc, doc["pdf_stem"])
    assert cached["cache_currency"] == "current_no_pdf_verify"


def test_t6_stem_without_expected_sha_returns_none(monkeypatch, tmp_path):
    monkeypatch.setitem(part_bindings.BINDINGS, TARGET, BOUND)
    p = _write_pdf(tmp_path / f"{BOUND}.pdf", RIGHT)
    assert part_bindings.bound_pdf(TARGET, [p]) == (True, None)


# ── T7 / T8 ──────────────────────────────────────────────────────────────────

def test_t7_sha_table_covers_exactly_the_bound_stems():
    assert set(part_bindings.BOUND_PDF_SHA256) == set(part_bindings.BINDINGS.values())
    for v in part_bindings.BOUND_PDF_SHA256.values():
        assert re.fullmatch(r"[0-9a-f]{64}", v)


def test_t8_expected_sha_equals_the_cache_record():
    compared = 0
    for stem, sha in part_bindings.BOUND_PDF_SHA256.items():
        for root in (PARSED_REAL, STAGED_REAL):
            f = root / stem / "auto" / f"{stem}_pin_groups.json"
            if f.exists():
                prov = json.loads(f.read_text()).get("provenance") or {}
                assert prov.get("source_pdf_sha256") == sha, (stem, root.name)
                compared += 1
                break
    assert compared >= 1


# ── T9 ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tier", ["canonical", "staging"])
def test_t9_loading_never_writes(tier, roots, monkeypatch):
    monkeypatch.setattr(r3, "STAGING_ENABLED", True)
    pdf = _write_pdf(roots["datasheets"] / "legacypart.pdf", RIGHT)
    cp = _write_cache(roots[tier], "legacypart",
                      {"doc_identity": {"class": "STRONG", "tier": 1, "depth": 0, "ratio": 1.0}})
    before = cp.read_bytes()
    for _ in range(2):
        loaded = r3.load_cached_pin_groups(pdf)
        assert loaded["cache_currency"] == "legacy_unverified"
        assert cp.read_bytes() == before
    assert not cp.with_name(cp.name + ".prebackfill").exists()
    assert not list(cp.parent.glob("*.prebackfill"))
    assert not (roots["canonical" if tier == "staging" else "staging"] / "legacypart").exists()
