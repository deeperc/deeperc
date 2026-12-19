"""TODO-728: bindings everywhere. is_eligible, the vendor lookup and the datasheet
downloader honour steps/part_bindings.py, as the PDF finder and the cache finder
already do (TODO-724, TODO-723).

Temporary trees and synthetic netlists only. The vendor lookup, the download seam
and the extractor raise if called, except where a test says otherwise.
"""
import hashlib
import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
POC = REPO / "schematic_checker_poc"
sys.path.insert(0, str(POC))
sys.path.insert(0, str(REPO))

import download_datasheets as dl  # noqa: E402
import pipeline  # noqa: E402
import run_checks as rct  # noqa: E402
from steps import part_bindings  # noqa: E402
from steps import step_03_resolver as r3  # noqa: E402

BOUND_PART = "RP2040"
BOUND_STEM = "sc0914_13_"
assert part_bindings.bound_stem(BOUND_PART) == BOUND_STEM


# ── helpers ──────────────────────────────────────────────────────────────────

def _bound_pdf(monkeypatch, path: Path, payload: bytes = b"%PDF-1.4 bound\n") -> Path:
    """Write a file with the bound stem's name; the sha256 table (restored by
    monkeypatch) is pointed at its bytes, so it counts as the bound datasheet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    monkeypatch.setitem(part_bindings.BOUND_PDF_SHA256, BOUND_STEM,
                        hashlib.sha256(payload).hexdigest())
    return path


def _plain_pdf(path: Path, payload: bytes = b"%PDF-1.4 other\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _fake_ir(parts):
    comps = [SimpleNamespace(refdes=f"U{i + 1}", part_number=p, value=p, footprint="",
                             libsource_part="", fallback_fields=[])
             for i, p in enumerate(parts)]
    return SimpleNamespace(components=comps)


def _finders_see(tmp_path, monkeypatch, parts=(BOUND_PART,)):
    """(is_eligible resolved list, _find_pdf_recursive result) on tmp_path/ds."""
    ds = tmp_path / "ds"
    ds.mkdir(exist_ok=True)
    monkeypatch.setattr(r3, "DATASHEETS_DIR", str(ds))
    monkeypatch.setattr(rct.step_02_parser, "parse", lambda p: _fake_ir(list(parts)))
    _ok, resolved, _blocking, _nb = rct.is_eligible(tmp_path / "x.net", ds)
    return resolved, pipeline._find_pdf_recursive(parts[0])


# ── T1 / T2: is_eligible and the pipeline's finder agree ─────────────────────

@pytest.mark.parametrize("ext", [".pdf", ".PDF"])
def test_t1_only_the_bound_pdf_both_find_it(tmp_path, monkeypatch, ext):
    _bound_pdf(monkeypatch, tmp_path / "ds" / "vendor" / f"{BOUND_STEM}{ext}")
    resolved, found = _finders_see(tmp_path, monkeypatch)
    assert resolved == [BOUND_PART]
    assert found is not None and r3.canonical_pdf_stem(found) == BOUND_STEM


def test_t2_only_the_parts_own_name_neither_finds_it(tmp_path, monkeypatch):
    _plain_pdf(tmp_path / "ds" / "rp2040.pdf")
    resolved, found = _finders_see(tmp_path, monkeypatch)
    assert resolved == [] and found is None


def test_t2_wrong_bytes_under_the_bound_name_neither_finds_it(tmp_path, monkeypatch):
    _plain_pdf(tmp_path / "ds" / "v" / f"{BOUND_STEM}.pdf", b"%PDF-1.4 not the datasheet\n")
    resolved, found = _finders_see(tmp_path, monkeypatch)
    assert resolved == [] and found is None


def test_unbound_part_keeps_the_finder_and_any_case_extension(tmp_path, monkeypatch):
    assert "Widgetz" not in part_bindings.BINDINGS
    _plain_pdf(tmp_path / "ds" / "v" / "widgetz.PDF")
    resolved, found = _finders_see(tmp_path, monkeypatch, parts=("Widgetz",))
    assert resolved == ["Widgetz"] and found is not None


# ── resolver / pipeline fixture ──────────────────────────────────────────────

_BOARD = '''(export (version "E")
  (components
    (comp (ref "U1")
      (value "{mpn}")
      (fields
        (field (name "MPN") "{mpn}"){extra})
      (pins
        (pin (num "10") (name "GPIO0") (type "bidirectional"))
        (pin (num "23") (name "IOVDD") (type "power_in"))
        (pin (num "22") (name "GND") (type "power_in")))))
  (nets
    (net (name "VCC_3V3")
      (node (ref "U1") (pin "23")))
    (net (name "GND")
      (node (ref "U1") (pin "22")))
    (net (name "SIGNAL_QA")
      (node (ref "U1") (pin "10")))))
'''


class _Guards:
    def __init__(self):
        self.l2_calls = []
        self.extract_calls = []
        self.l2_allowed = False


@pytest.fixture
def env(tmp_path, monkeypatch):
    ds, parsed = tmp_path / "datasheets", tmp_path / "parsed"
    ds.mkdir()
    parsed.mkdir()
    monkeypatch.setattr(pipeline, "DEFAULT_DATASHEETS_DIR", str(ds))
    monkeypatch.setattr(pipeline, "DEFAULT_PARSED_DIR", str(parsed))
    monkeypatch.setattr(r3, "PARSED_DIR", str(parsed))
    monkeypatch.setattr(r3, "DATASHEETS_DIR", str(ds))
    monkeypatch.setattr(r3, "STAGING_DIR", str(parsed))
    monkeypatch.setattr(pipeline, "DEFAULT_STAGING_DIR", str(parsed))
    monkeypatch.setattr(r3, "QUARANTINE_DIR", str(tmp_path / "quarantine"))
    monkeypatch.setattr(pipeline, "DEFAULT_QUARANTINE_DIR", str(tmp_path / "quarantine"))
    monkeypatch.setattr(r3, "_find_pdf", pipeline._find_pdf_recursive)

    g = _Guards()

    def l2(part_number, **k):
        g.l2_calls.append(part_number)
        if not g.l2_allowed:
            raise AssertionError(f"vendor lookup must not run (called for {part_number!r})")
        return None

    def get_extractor(*a, **k):
        g.extract_calls.append(a)
        raise AssertionError("extractor must not run")

    monkeypatch.setattr(r3, "_l2_vendor_resolve", l2)
    monkeypatch.setattr(pipeline.extractors, "get_extractor", get_extractor)
    return SimpleNamespace(ds=ds, parsed=parsed, tmp=tmp_path, g=g)


def _board(tmp_path, mpn, extra=""):
    p = tmp_path / "board.net"
    p.write_text(_BOARD.format(mpn=mpn, extra=extra))
    return p


def _run(env, mpn=BOUND_PART, extra="", refresh=frozenset()):
    ctx = pipeline.PipelineContext(
        netlist_path=str(_board(env.tmp, mpn, extra)), skip_confirm=True,
        output_path=str(env.tmp / "r.json"), refresh_stems=refresh)
    out = pipeline.run_board(ctx)
    return ctx, out


def _seed_cache(env, monkeypatch, stem, pin_groups, pdf_name=None):
    """Save a real pin-groups cache for `stem` from a PDF named like it, then
    remove the PDF (the cache stays; the PDF is not in the store)."""
    name = pdf_name or stem
    pdf = _plain_pdf(env.ds / f"{name}.pdf", b"%PDF-1.4 seed " + stem.encode())
    if stem == BOUND_STEM:
        monkeypatch.setitem(part_bindings.BOUND_PDF_SHA256, BOUND_STEM,
                            hashlib.sha256(pdf.read_bytes()).hexdigest())
    r3.save_pin_groups_cache(str(pdf), {"pin_groups": pin_groups}, extractor="gemma")
    pdf.unlink()
    assert list(env.parsed.rglob(f"{stem}_pin_groups.json"))


_GROUPS = [{"group_name": "IO", "pin_type": "gpio", "applies_to": ["GPIO0"],
            "example_pins": ["GPIO0"], "VIH_min": 2.0, "VIL_max": 0.8,
            "absolute_max_voltage": 3.6}]


# ── T3: resolve_and_parse ────────────────────────────────────────────────────

def test_t3_bound_part_without_pdf_never_reaches_the_vendor_lookup(env):
    _plain_pdf(env.ds / "unrelated_part.pdf")
    with pytest.raises(FileNotFoundError) as ei:
        r3.resolve_and_parse(BOUND_PART)
    msg = str(ei.value)
    assert msg.startswith(f"No datasheet found for '{BOUND_PART}'")
    assert f"bound to '{BOUND_STEM}'" in msg and "not in the PDF store" in msg
    assert env.g.l2_calls == []


def test_t3_control_unbound_part_without_pdf_still_calls_the_vendor_lookup(env):
    env.g.l2_allowed = True
    with pytest.raises(FileNotFoundError) as ei:
        r3.resolve_and_parse("ZZUNBOUND1234")
    assert str(ei.value).startswith("No datasheet found for 'ZZUNBOUND1234'")
    assert env.g.l2_calls == ["ZZUNBOUND1234"]


# ── T4 / T5: a whole run_board ───────────────────────────────────────────────

def _unresolvable_rows(report):
    return [json.dumps(v) for v in report.values()
            if "UNRESOLVABLE" in json.dumps(v)]


def test_t4_bound_part_no_pdf_no_cache_is_unresolvable(env):
    ctx, out = _run(env)
    assert not isinstance(out, pipeline.PipelineFailure), out
    report = json.loads((env.tmp / "r.json").read_text())
    entry = report["extraction_metadata"][BOUND_PART]
    assert entry["resolved"] is False
    assert entry["resolve_error"].startswith(f"No datasheet found for '{BOUND_PART}'")
    assert "UNRESOLVABLE" in json.dumps(report)
    assert env.g.l2_calls == [] and env.g.extract_calls == []


def test_t4_bound_part_no_pdf_fallback_field_served_from_the_cache(env, monkeypatch):
    _seed_cache(env, monkeypatch, "fbpart1234", _GROUPS)
    ctx, out = _run(env, extra=' (field (name "Manufacturer Part") "FBPART1234")')
    assert not isinstance(out, pipeline.PipelineFailure), out
    assert ctx.served_from["U1"] == {"source": "component", "field": "Manufacturer Part"}
    entry = ctx.extraction_metadata[ctx.part_keys["U1"]]
    assert entry["cache_stem"] == "fbpart1234"
    assert env.g.l2_calls == [] and env.g.extract_calls == []


def test_t5_bound_part_no_pdf_bound_cache_loads_and_is_served(env, monkeypatch):
    _seed_cache(env, monkeypatch, BOUND_STEM, _GROUPS)
    ctx, out = _run(env)
    assert not isinstance(out, pipeline.PipelineFailure), out
    entry = ctx.extraction_metadata[BOUND_PART]
    assert entry["cache_stem"] == BOUND_STEM
    assert entry["cache_currency"] == "current_no_pdf_verify"
    assert env.g.l2_calls == [] and env.g.extract_calls == []


# ── T6: --refresh of the bound stem ──────────────────────────────────────────

def test_t6_refresh_of_bound_stem_without_pdf_is_a_refresh_failure(env, monkeypatch):
    _seed_cache(env, monkeypatch, BOUND_STEM, _GROUPS)
    cache_before = {p: p.read_bytes() for p in env.parsed.rglob("*") if p.is_file()}
    ctx, out = _run(env, refresh=frozenset({BOUND_STEM}))
    assert isinstance(out, pipeline.PipelineFailure)
    assert out.kind == "refresh"
    assert env.g.l2_calls == [] and env.g.extract_calls == []
    assert {p: p.read_bytes() for p in env.parsed.rglob("*") if p.is_file()} == cache_before


# ── T7: the downloader ───────────────────────────────────────────────────────

U_OK = "https://vendor.example/zzq1234a.pdf"


class _Resp:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code, self._body = status, body
        self.headers = dict(headers or {})

    def iter_content(self, chunk_size=8192):
        yield self._body

    def json(self):
        return {}

    def raise_for_status(self):
        pass

    def close(self):
        pass


class _Session:
    def __init__(self):
        self.calls, self.headers = [], {}

    def _req(self, method, url, **k):
        self.calls.append((method, url))
        if url == U_OK:
            return _Resp(200, b"%PDF-1.4\nok\n%%EOF", {"Content-Type": "application/pdf"})
        return _Resp(404)

    def get(self, url, **k):
        return self._req("get", url, **k)

    def head(self, url, **k):
        return self._req("head", url, **k)


@pytest.mark.parametrize("force", [False, True])
def test_t7_downloader_skips_a_bound_part(tmp_path, monkeypatch, capsys, force):
    def _no_net(*a, **k):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", _no_net)
    monkeypatch.setattr(socket, "getaddrinfo", _no_net)
    monkeypatch.setattr(dl, "_resolve_host", lambda host, port=None: ["93.184.216.34"],
                        raising=False)
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "manifest.json").write_text("{}")
    session = _Session()
    monkeypatch.setattr(sys, "argv", ["download_datasheets.py", "--corpus-dir", str(corpus),
                                      "--delay-multiplier", "0", *(["--force"] if force else [])])
    monkeypatch.setattr(dl, "collect_all_mpns",
                        lambda *a, **k: ({BOUND_PART: {"schematics": []},
                                          "ZZQ1234A": {"schematics": []}}, 1))
    monkeypatch.setattr(dl, "detect_manufacturer", lambda m: None)
    monkeypatch.setattr(dl, "candidate_urls",
                        lambda m, mfr: [U_OK] if m == "ZZQ1234A" else
                        (_ for _ in ()).throw(AssertionError("candidate_urls for a bound part")))
    monkeypatch.setattr(dl.requests, "Session", lambda: session)
    monkeypatch.delenv("NEXAR_CLIENT_ID", raising=False)
    monkeypatch.delenv("NEXAR_CLIENT_SECRET", raising=False)

    assert dl.main() == 0
    out = capsys.readouterr().out

    assert not any("rp2040" in u.lower() for _, u in session.calls)
    assert session.calls and all(u == U_OK for _, u in session.calls)
    files = sorted(p.name for p in (corpus / "datasheets").rglob("*.pdf"))
    assert files == ["zzq1234a.pdf"]                       # nothing for RP2040
    bound_lines = [ln for ln in out.splitlines() if ln.startswith("[1/2] RP2040")]
    assert len(bound_lines) == 1 and BOUND_STEM in bound_lines[0]
    assert "Already cached:    1" in out                   # stats["skipped"]
    assert "Downloaded (new):  1" in out
