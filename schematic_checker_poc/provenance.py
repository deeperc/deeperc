"""Report-provenance verification (stale-report guard).

Mirrors the cache-provenance precedent (`step_03_resolver.check_cache_provenance`) but for
per-netlist REPORTS: a report stamps the `source_hash` of each cache it consumed
(`build_report` → `report["provenance"]["cache_source_hashes"]`), and this module verifies a
report against the CURRENT caches on read — so a report produced against a since-changed cache
(the RP2040 Phase-B bite) is detectable rather than silently trusted.

Verification compares STORED source_hashes (the report's stamp vs the current cache file's
`provenance.source_hash`) — it does NOT recompute from the PDF, so it needs neither
`pdfplumber`/`ollama` (which `step_03_resolver` pulls in) nor the parse-config constants.
It imports only json/pathlib plus the lightweight, pure-python `steps.checker_registry`
and `cache_paths` (from which `CHECKER_SOURCE_FILES` and the pin_groups cache-path
formula are derived, respectively — neither pulls in `pdfplumber`/`ollama`). That keeps
it cheap to import into the recall harness.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cache_paths


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path) -> str | None:
    """sha256 of a file's bytes, or None if unreadable. Shared by export_net (harness)
    and build_report/check_report_provenance — one light place for content hashing."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


# ── code axis: verdict-affecting source set (Notion 3933272c-88f3-8181) ──────
# Modules whose CHANGE can move a verdict on a FIXED set of cached specs + a fixed netlist.
# Split in two: CORE_PIPELINE_FILES are the non-checker verdict-affecting modules (validator,
# power/voltage inference + confirm, verdict assembly, the net-voltage lever, the peripheral
# KB/roles/coherence, rail-map); the five report-producing checkers are DERIVED from the checker
# registry (steps/checker_registry.py). Deliberately EXCLUDED: orchestration (main.py /
# run_checks.py / pipeline.py — CLI/assembly churn would over-invalidate), and the M-gate
# (peripheral_detectability changes recall HIT/MISS classification — recomputed each harness run —
# but does NOT change the report).
#
# A new/removed checker updates this tuple by editing ONE registry entry — and the
# step_08e-omitted-from-provenance bug class (TODO-168) becomes structurally impossible
# (enforced by test_provenance_registry). A new NON-checker verdict module goes in
# CORE_PIPELINE_FILES below.
from steps import checker_registry as _reg

CORE_PIPELINE_FILES = (
    "steps/step_05_validator.py",
    "steps/step_06_power.py",
    "steps/step_07_confirm.py",
    "steps/step_10_report.py",
    "steps/passive_traversal.py",
    "steps/net_name_utils.py",
    "steps/peripheral_roles.py",
    "steps/peripheral_coherence.py",
    "steps/peripheral_kb.py",
    # Phase 3 (M14 capability misroute): step_08d now emits a VERDICT-MOVING
    # capability FAIL derived from these two modules (cross-net bus pairing +
    # consensus/capability evaluator). They are verdict-affecting but NOT checker-
    # registry entries (step_08d owns the emit, like M6/M12), so they belong here in
    # CORE, not in the registry-derived SOURCE_FILES. Adding them moves
    # checker_code_hash → an announced code-era break (full recall re-measure).
    "steps/peripheral_bus_pairing.py",
    "steps/peripheral_consensus.py",
    # TODO-93 Phase 2 (M15 UART wrong-destination): step_08d now also emits a
    # VERDICT-MOVING UART_CAPABILITY_MISMATCH FAIL decided by this module. Same shape
    # as the two above — verdict-affecting, but step_08d owns the emit, so it is not a
    # checker-registry entry and belongs here in CORE rather than in the registry-derived
    # SOURCE_FILES. Adding it moves checker_code_hash → an announced code-era break.
    "steps/uart_capability.py",
    "steps/rail_map.py",
    "steps/part_class.py",  # TODO-484: supply-pin admission exclusions (pseudo-part + ground/pad)
    "steps/pin_match.py",  # TODO-504: spec-lookup matcher (verdict-affecting; was outside the era hash in step_04b)
    "steps/package_key.py",  # TODO-550: footprint -> package key; picks the per-package pin-number view
    "steps/part_bindings.py",  # TODO-554: explicit part-string -> cache-stem bindings
    "steps/cache_gate.py",  # TODO-718: deterministic cache validation gate (enforcing; ENFORCE is True)
    "steps/step_02_parser.py",  # TODO-569: merged-refdes detection + one-record keep (verdict-affecting)
    "steps/merged_refdes.py",  # TODO-569: relabel/drop of findings resting on a merged refdes
    "steps/pin_supply_map.py",  # TODO-415: curated per-pin supply map read by step_08 (verdict-affecting)
    "steps/component_values.py",  # TODO-581: resistor value parser read by step_08d/08e/08g (verdict-affecting)
)

# CHECKER_SOURCE_FILES = CORE + the registry-derived checker files (08/08b/08c/08d/08e/08g,
# m2_output_conflict — 7 members; see steps/checker_registry.py's REGISTRY).
# step_08e ENTERS the code axis here for the first time = the folded TODO-168 stopgap (a single
# era break, DECISION D2). From this commit forward every cached report reads stale on the code
# axis — BY DESIGN; the full recall re-run is Phase 5, not this task. (checker_code_hash sorts the
# tuple before hashing, so only the ADDED member — step_08e — moves the era, not the reordering.)
CHECKER_SOURCE_FILES = CORE_PIPELINE_FILES + _reg.SOURCE_FILES


def checker_code_hash(base_dir=None) -> str | None:
    """sha256 over the CONTENTS of the verdict-affecting source set — sorted rel-paths, each
    ``path\\0bytes\\0`` concatenated (deterministic). CONTENT-hash, NOT git_sha: git_sha
    over-invalidates (any commit) and lies on a dirty tree (the retired-mtime-guard reasoning).
    base_dir defaults to this module's dir (= the POC dir where steps/ lives). None if not one
    source file is readable — an unlocatable base degrades to 'no code axis', never a false hash."""
    base = Path(base_dir) if base_dir else Path(__file__).resolve().parent
    h = hashlib.sha256()
    any_read = False
    for rel in sorted(CHECKER_SOURCE_FILES):
        try:
            data = (base / rel).read_bytes()
        except OSError:
            continue
        any_read = True
        h.update(rel.encode("utf-8")); h.update(b"\0"); h.update(data); h.update(b"\0")
    return h.hexdigest() if any_read else None


def _cache_path_for_pdf(pdf_path: str, parsed_dir: str) -> Path:
    """Same layout as step_03_resolver.get_pin_groups_cache_path (pure path derivation,
    TODO-343: both now delegate to cache_paths.pin_groups_cache_path). Imports
    step_03_resolver.canonical_pdf_stem (TODO-321) LOCALLY rather than at module level:
    that module pulls in pdfplumber + llm.ollama_client, which this module's docstring
    deliberately avoids at import time (cheap import into the recall harness)."""
    from steps.step_03_resolver import canonical_pdf_stem
    stem = canonical_pdf_stem(pdf_path)
    return cache_paths.pin_groups_cache_path(parsed_dir, stem)


def _cache_path_for_meta(meta: dict, parsed_dir: str) -> Path | None:
    """The pin-groups cache a report part was served from (TODO-498): derived from its
    pdf_path when there is one (as before), else from the stamped extraction_metadata
    cache_stem (a cache served without a PDF — the PDF-free caches, pdf_path None). Always
    under parsed_dir (the canonical tier), as the pdf_path branch has always been: a part
    served from the staged tier therefore compares against the canonical copy, which can
    only read stale, never falsely current. None if the report names neither."""
    pdf_path = (meta or {}).get("pdf_path")
    if pdf_path:
        return _cache_path_for_pdf(pdf_path, parsed_dir)
    stem = (meta or {}).get("cache_stem")
    if stem:
        return cache_paths.pin_groups_cache_path(parsed_dir, stem)
    return None


def current_cache_source_hash(pdf_path: str, parsed_dir: str,
                              cache_path: Path | None = None) -> tuple[str | None, str]:
    """Returns (source_hash | None, status) for the CURRENT on-disk cache of this part.
    status ∈ 'ok' | 'missing' | 'unreadable' | 'no_hash'. cache_path (TODO-498), when given,
    is used as-is instead of deriving it from pdf_path."""
    cp = cache_path if cache_path is not None else _cache_path_for_pdf(pdf_path, parsed_dir)
    if not cp.exists():
        return None, "missing"
    try:
        d = json.loads(cp.read_text())
    except (OSError, json.JSONDecodeError):
        return None, "unreadable"
    h = (d.get("provenance") or {}).get("source_hash")
    return (h, "ok") if h else (None, "no_hash")


def check_report_provenance(report: dict, parsed_dir: str,
                            base_dir=None) -> tuple[str, list[dict]]:
    """Verify a report against current state on THREE axes:

    - **cache axis** (`provenance.cache_source_hashes`): each stamped part-hash vs the current
      datasheet cache's stored source_hash (catches a since-changed cache; 832d548).
    - **input axis** (`provenance.input_netlist_sha256`): the stamped netlist hash vs the current
      `source_netlist` file (catches a since-changed / stale-export input; fa2a6e3).
    - **code axis** (`provenance.checker_code_hash`): the stamped verdict-affecting source hash vs
      a current recompute (catches a checker-code change — else the recall harness reuses a report
      built by OLD code and a new detector never runs on its own baselined mutants → false 0 HITs).

    Plus one OPTIONAL axis (TODO-401):

    - **cache-body axis** (`provenance.cache_body_sha256s`): each stamped part-sha vs the sha256
      of the current cache file's bytes (same `_cache_path_for_pdf` path as the cache axis).
      Catches a same-PDF re-extraction, which leaves source_hash unchanged. A mismatch stales the
      report; ABSENCE is not counted — it never demotes a report that matches on the three axes
      below to legacy_unverified. None entries are vacuous matches, as for source_hash.

    Combine rule: **'stale' if ANY present axis mismatches; 'current' only if ALL THREE axes are
    present AND match; otherwise 'legacy_unverified'.** The code axis is load-bearing: a pre-1.4
    report (no `checker_code_hash`) can NOT read 'current' even with matching cache+input — it
    routes to legacy_unverified so the harness re-runs it under the new code. (All post-1.4 reports
    stamp all three fields, so matching runs still read 'current' → idempotent.)
    "Can't confirm current" (cache/netlist/source missing or unreadable) counts as a mismatch.
    A part with no pdf_path is found by its stamped cache_stem (TODO-498); with neither, it is
    a mismatch ("no_pdf_path_in_report").

    Since TODO-498 the recall harness no longer reuses reports (it regenerates every one), so
    this verdict decides nothing there; run_checks --resume logs it.

    Returns (verdict, issues) where issues is a list of dicts for logging.
    """
    prov = report.get("provenance") or {}
    issues: list[dict] = []
    mismatch = False

    # ── cache axis ──────────────────────────────────────────────────────────
    stamped = prov.get("cache_source_hashes")
    cache_present = stamped is not None
    if cache_present:
        em = report.get("extraction_metadata") or {}
        for part, stamped_hash in stamped.items():
            if stamped_hash is None:
                continue  # unresolved / legacy — nothing to compare (vacuous match)
            cp = _cache_path_for_meta(em.get(part) or {}, parsed_dir)
            if cp is None:
                issues.append({"axis": "cache", "part": part, "reason": "no_pdf_path_in_report",
                               "stamped": stamped_hash, "current": None})
                mismatch = True
                continue
            cur, status = current_cache_source_hash(None, parsed_dir, cache_path=cp)
            if status != "ok":
                issues.append({"axis": "cache", "part": part, "reason": f"cache_{status}",
                               "stamped": stamped_hash, "current": None})
                mismatch = True
            elif cur != stamped_hash:
                issues.append({"axis": "cache", "part": part, "reason": "hash_mismatch",
                               "stamped": stamped_hash, "current": cur})
                mismatch = True

    # ── cache-body axis (TODO-401, optional: absence is not counted) ─────────
    stamped_body = prov.get("cache_body_sha256s")
    if stamped_body is not None:
        em = report.get("extraction_metadata") or {}
        for part, stamped_sha in stamped_body.items():
            if stamped_sha is None:
                continue  # unresolved / fresh / legacy — vacuous match
            cp = _cache_path_for_meta(em.get(part) or {}, parsed_dir)
            if cp is None:
                issues.append({"axis": "cache_body", "part": part,
                               "reason": "no_pdf_path_in_report",
                               "stamped": stamped_sha, "current": None})
                mismatch = True
                continue
            cur = sha256_file(cp)
            if cur is None:
                issues.append({"axis": "cache_body", "part": part,
                               "reason": "cache_missing_or_unreadable",
                               "stamped": stamped_sha, "current": None})
                mismatch = True
            elif cur != stamped_sha:
                issues.append({"axis": "cache_body", "part": part,
                               "reason": "body_sha_mismatch",
                               "stamped": stamped_sha, "current": cur})
                mismatch = True

    # ── input axis (netlist identity) ───────────────────────────────────────
    stamped_input = prov.get("input_netlist_sha256")
    input_present = stamped_input is not None
    if input_present:
        cur_input = sha256_file(report.get("source_netlist")) if report.get("source_netlist") else None
        if cur_input is None:
            issues.append({"axis": "input", "reason": "netlist_missing_or_unreadable",
                           "stamped": stamped_input, "current": None})
            mismatch = True
        elif cur_input != stamped_input:
            issues.append({"axis": "input", "reason": "input_hash_mismatch",
                           "stamped": stamped_input, "current": cur_input})
            mismatch = True

    # ── code axis (verdict-affecting source identity) ────────────────────────
    stamped_code = prov.get("checker_code_hash")
    code_present = stamped_code is not None
    if code_present:
        cur_code = checker_code_hash(base_dir)
        if cur_code is None:
            issues.append({"axis": "code", "reason": "checker_source_unreadable",
                           "stamped": stamped_code, "current": None})
            mismatch = True
        elif cur_code != stamped_code:
            issues.append({"axis": "code", "reason": "checker_code_hash_mismatch",
                           "stamped": stamped_code, "current": cur_code})
            mismatch = True

    if mismatch:
        return "stale", issues
    if cache_present and input_present and code_present:
        return "current", issues
    return "legacy_unverified", issues
