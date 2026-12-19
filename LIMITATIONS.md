# Limitations

- Coverage is bounded by what's in `kb/` plus your cached extractions (needs `--staging` until promoted). Anything
  outside both is reported `UNRESOLVABLE`, by design — absence of evidence is
  never converted into a verdict.
- A part number sold by several makers (for example `AMS1117-3.3`) is checked
  against the one datasheet its cache entry was read from, whoever made the
  part on your board. The schematic's manufacturer field and datasheet link are
  not compared with it. A result without a "not locally verified" or "differs
  from cache source" note means your local PDF is the file the cache was read
  from, not that it comes from your part's maker.
- This tool complements KiCad's ERC; it does not replace it. It targets defect
  classes ERC cannot express (role/net-name coherence, per-part voltage limits,
  pull-up presence) and assumes you still run ERC for structural rule checking.
- Netlists from KiCad 7, 8 and 9 are untested: the gate corpus, the recall
  seeds and the examples hold exports from KiCad 5, 6 and 10 and a few
  unversioned development builds only (census of 2026-12-18).
- MCU-side SPI role checks (MOSI/MISO/SCK on generic pin names such
  as PA6/PA7) come from the peripheral knowledge base, which carries
  SPI roles for STM32 F1, F3, F4 and RP2040 — both fixed
  pin-function parts. On matrix-routed MCUs (ESP32) an MCU-side SPI
  swap is not detected unless the peripheral IC's pin names carry the
  role. Chip-select (NSS/CS) is not checked — present in both KBs'
  `signal` field for data completeness, but SPI_NSS is deliberately
  outside the coherence group a swap check compares against, so it
  produces no findings either way.
- KB SPI signal roles assume the MCU is the bus master: RP2040's roles
  are derived from its RX/TX pin-function names (RX→MISO, TX→MOSI),
  and STM32's alternate-function table names the pins directly as
  MOSI/MISO — both are correct only when the MCU operates as SPI
  master. A KB-role-vs-net-name mismatch not corroborated by another
  device's own pin function (as on a correctly wired slave-mode STM32
  or RP2040 board, where TX/RX invert) is reported WARN, not FAIL.
- Report explanation text is LLM-generated where a local model is available;
  when it isn't, findings carry a one-line note instead. Verdicts are never
  affected either way. Model text is used only for signal- and supply-check
  FAIL findings whose stated comparison holds, and only when a local model is
  available; WARN and unresolvable findings always carry the fixed text.
  Verdicts never depend on it. Structural findings' evidence tiers appear in
  the JSON report regardless; the console only shows a summary subset. If a
  local model server is listening on port 11434 but does not answer, the first
  FAIL finding waits up to 60 s for explanation text (set
  `DEEPERC_LLM_TIMEOUT_S` to change the figure); after that first failure the
  run skips the local model for its remaining findings and uses the canned
  note at once. Set `DEEPERC_NO_LOCAL_LLM=1` to skip the local model entirely.
  Verdicts are unaffected either way. In the JSON
  report, `explanation_source` on each signal and supply FAIL, WARN or
  UNRESOLVABLE finding says which it carries: `local_model` or `canned`. PASS
  findings carry no explanation, and the field is null.
- Sheet-local (`/`-prefixed) POWER labels are classified as rails on the
  VDD/VBAT/VBUS/VIN/VOUT branches (plus a VSYS token), as of TODO-452/TODO-197.
  Three honest residuals remain: the PWR and VREF branches stay unslashed by
  ruling (not extended); a concatenated name such as `TPSVIN` (no separator
  between the token and the rail name) is not recognized; and a `PWRBUTTON`-
  class name still matches the bare `PWR` prefix. Affected supply checks
  report `UNRESOLVABLE`, never a guessed `FAIL`/`PASS`.
- The supply-path walk follows a diode (a `D` part or a two-pin `CR` part) only
  when its pin names say which end is the anode and which the cathode (`A`/`ANODE`,
  `K`/`C`/`CATHODE`). A diode whose pins are not named that way (for example pins
  named `1` and `2`) is not followed: the supply check reports `UNRESOLVABLE`.
- A part whose only connected pins are power and ground is never looked up online
  or extracted live; its supply pins are checked only when its datasheet data is
  already cached. Without cached data a recognized supply pin reads
  `UNRESOLVABLE`, and a supply pin with an unrecognized name (for example
  `VCCINT_N11`) gets no row. A part number that looks like a connector (for
  example one containing `conn` or `usb`) is never looked up.
- Pull-up presence is decided by a walk that only traverses two-pin passives.
  Resistor networks and arrays (multi-pin `RN*`/`RP*` parts) are not traversed,
  because the netlist does not encode which internal element pairs with which
  package pin — and the checker does not attempt to pair them. On any of the
  five pull-up presence checks, and on the peripheral checker's I2C pull-up check,
  when a multi-pin resistor package is on the net
  and no discrete pull-up is found, the checker reports the pull path as
  indeterminate (`UNRESOLVABLE`, `PULL_PATH_INDETERMINATE`) rather than a
  missing pull-up.
  A pull-up whose resistor value cannot be read (a bare package size such as
  `1206`, a value such as `10,000`) is reported as `UNRESOLVABLE`
  (`PULL_VALUE_UNREADABLE`), not as present and not as missing.
- The internal `QSPI_SS` pull-up (enabled at reset) is credited for RP2040 and RP2350 by the flash chip-select pull-up check, with any flash part, when the flash CS shares a net directly with that pin; the RP2350 hardware design guide warns that some flash parts may need an external CS pull-up for the power-on window.
- KiCad names a no-connect pin's net `unconnected-(REFDES-PINNAME-PadN)`, which
  embeds the pin's role text. The net-name classifier reads those names
  truthfully on purpose; each peripheral checker then excludes them with its
  own containment guard (three copies, pinned to one pattern by a test). No
  shipped check is affected. The limitation is structural: a new consumer of
  net-name roles that does not add the guard will treat no-connect pins as bus
  members.
- Extracted datasheet values pass a small deterministic validation twice. At
  use time the check is visible: a supply range that fails it (for example a
  minimum equal to its maximum, or an absolute maximum below the operating
  maximum) makes every check on that pin report
  `UNRESOLVABLE`, with the reason named in the evidence. At extraction time
  the same check runs in advisory mode only: it emits an info-level log line,
  and the cache file is written as extracted. A cache entry therefore carries
  no mark that it was flagged, and a report built from a clean cache cannot
  show that a value was ever questioned. If you need that audit trail, run
  the extraction with info-level logging enabled (`main.py` logs at INFO by
  default and has no flag; `run_checks.py` raises logging from WARNING to INFO
  with `--verbose` / `-v`).
- The supply check decides which pins are supply pins in two ways. A
  pin whose name is on a fixed list (VCC, VDD, VIN, AVDD and similar,
  with voltage or bank suffixes) is always checked. On a part with
  extracted datasheet data, any other pin is checked only when the
  part's extracted power group lists that pin and gives a rated
  maximum; ground, pad, passive and connector pins are never admitted
  this way. A supply pin with an unlisted name on a part with no
  extracted data, or listed only in a group without a rated maximum,
  is not checked and produces no finding.
- Signal checks look up each receiver pin in the part's extracted pin
  groups by name, or by pin number where the extraction carries pin
  numbers, after removing KiCad markup such as ~{..}. A pin that no
  group lists falls back to the part's default group; a check on such
  a pin can pass but is never reported as a failure or warning,
  because the default group is not evidence for that pin.
- In v0.4.0 the pin numbers were removed from the shipped extractions
  for 95 of the 112 parts then shipped, because they had not been checked against each
  datasheet's pin table; each such file carries
  `extraction_meta.pin_numbers_removed`. v0.5.0 restores pin numbers on
  39 of those 95, per package, where each number was checked against the
  datasheet's own pin table (834 pin-number pairs, under
  `example_pins_by_package`). v0.6.0 drops 25 of them, on four parts
  where one package's map gave a pin number two different names, so
  809 ship. On those 39 parts a pin binds by number
  when the board's footprint names a package the datasheet lists, and by
  name otherwise; on the other 56 a pin binds by name. A pin that binds
  by name and whose symbol name is not a datasheet pin name, common on
  generic op-amp and discrete symbols, is not found: it falls back to the
  part's default group and loses its direction, and with no pin on the
  net identified as an output the signal check picks the driver by
  highest supply voltage, then by pin order.
  Counted by the same definition (files carrying `extraction_meta.pin_numbers_removed`),
  the widened v0.7.0 cache list of 624 parts has 130 such files: 50 of them
  carry restored pin numbers per package (979 pairs under `example_pins_by_package`) and
  bind by number as above, and the other 80 bind by name.
- UART is checked as device-relative capability, not as pin-role coherence: a
  TX or RX signal landing on a KB-known pin with no UART capability is a FAIL,
  and nothing else is evaluated. A TX↔RX swap between two UART-capable
  devices produces no finding — not even `UNRESOLVABLE` — because each side is
  a plausible UART endpoint on its own and the check never compares the two.
  The generic output-conflict check can catch a TX-to-TX net only when KiCad
  types both pins strictly as outputs, and then reports it as an output
  conflict, not a UART issue.
- The output-conflict check does not look for two sources on a supply pin that is
  passed through between two connectors (the same pin number and name, both typed
  `power_out`). Only memory parts (flash, PSRAM, SRAM, FRAM and EEPROM, recognised by
  part number) whose data outputs share a net and have separate chip-select pins are
  assumed to be selected one at a time; any other part with a chip select and a data
  output (a MAX7219 or MAX7221 display driver, whose DOUT is never high-impedance) counts
  alone, so two of them on one net are a conflict.
- A non-supply pin of an IC tied to a rail is compared with its absolute maximum (over it
  is a FAIL); pins with no usable limit, or on a rail whose voltage is not confirmed, are
  listed as not checked.

## Board verdicts

- Board verdicts rank `FAIL > WARN > PASS > UNRESOLVABLE`. A board with at
  least one PASS and no FAIL or WARN reports `all_pass` only when no check was
  `UNRESOLVABLE`; when some were, it reports `pass_with_unresolvable`, so
  nothing failed or warned among the checks that could run, but not every
  check ran. `has_warn` and `has_fail` boards can carry `UNRESOLVABLE` findings
  too. `main.py` prints the count on an `[UNRESOLVABLE]` line under its
  `[VERDICT]` line, and the JSON report lists each unevaluated finding.
  The seven verdicts, with the exit code each gives for `main.py` and for
  `run_checks.py --board`:
  - `all_pass` — at least one PASS, nothing else (exit 0; 0).
  - `pass_with_unresolvable` — PASS plus some `UNRESOLVABLE`, no WARN or FAIL
    (exit 0; 0).
  - `has_warn` — at least one WARN, no FAIL (exit 0; 0).
  - `has_fail` — at least one FAIL (`main.py` exit 1; `run_checks.py --board`
    exit 0).
  - `has_unresolvable_only` — every check was `UNRESOLVABLE` (exit 0; 0).
  - `no_checkable_nets` — no check produced a result (exit 0; 0).
  - `pipeline_error` — the run failed before a verdict (`main.py` exit 1 and
    writes no report; `run_checks.py --board` exit 1).

## When the shipped cache refuses to serve a part

The cached extractions that ship in `schematic_checker_poc/datasheets_parsed/`
are listed, with a SHA-256 each, in `CACHE_MANIFEST.json` in that directory.
Every time a shipped cache file is about to be served, its on-disk hash is
checked against the manifest. Three outcomes:

1. **Match** — served as shipped cache. This is every run on a clean clone.
2. **Mismatch, but the part's datasheet PDF is on disk and its content hash
   matches the cache's recorded source** — served, with a warning, as a
   legitimate local re-extraction rather than as shipped cache. (`--refresh`
   never modifies the canonical file; it extracts into staging for that run.)
3. **Mismatch and no PDF verifies it** — refused; with a non-matching PDF
   on disk and a key, the part is extracted live instead of reported
   UNRESOLVABLE. A refusal never falls through to staging, even with
   `--staging`. The run log carries:

```
[STEP 03] REFUSING cache <path> — shipped-cache manifest integrity check
FAILED (expected sha256 <a>, found <b>) and no local PDF verifies it. This
part will be reported UNRESOLVABLE; supply the datasheet PDF or restore the
published cache file.
```

   and every datasheet-backed check on that part reports `UNRESOLVABLE` with
   the same " (no part data in the cache — see LIMITATIONS.md to add parts)"
   text as a part that was never cached. Nothing is served from a file that
   cannot be traced to either the published manifest or a datasheet you hold.

Damaged files are handled the same fail-closed way. A pin-groups cache that
cannot be read gives `UNRESOLVABLE` for that part, with a warning on stderr and
no extraction. A damaged `CACHE_MANIFEST.json` is treated as a mismatch: the
cache is refused unless a local PDF verifies it. A damaged PDF ends like a
missing one (`UNRESOLVABLE`).

**What it means.** A shipped cache file was modified — edited by hand, partially
written, or replaced — and there is no local datasheet to vouch for the new
contents. It is not a tool fault and not a bad part; it is the check that keeps
"Cache-sourced" from meaning "whatever is on disk."

**How to recover.** Either restores the verdicts:

- Put the published file back:
  `git checkout -- schematic_checker_poc/datasheets_parsed/<stem>/auto/<stem>_pin_groups.json`
- Or place the part's datasheet PDF under `netlist_corpus/datasheets/` and
  re-run; if the cache was produced from that PDF, outcome 2 applies. If it
  was not, `--refresh <stem>` re-extracts from it for that run only (needs an
  extraction backend; see the README) and does not repair the refused file.

**What it never touches.** Only files listed in the manifest are governed.
Caches you extract for your own parts are unlisted; they are written to
staging and are not served by default (`--staging`, and only when no canonical
entry exists). A tree with no manifest at all (a
development checkout) runs with no governance and reports `cache_version` as
null in the report header.

## Extending coverage

A finding tagged `"evidence_tier": "not_cache_derived"` whose text ends
`"(no part data in the cache — see LIMITATIONS.md to add parts)"` (or the
structural/supply variant, `"(netlist evidence only — no part data in the
cache)"`) means exactly one thing: the part it cites never produced a cached
datasheet extraction this run — either no extraction was ever attempted for
it, or it was attempted and found nothing to serve. Nothing was hidden or
guessed; the check that would need that part's spec ran honestly with the
evidence it actually had (netlist topology only, or KB alt-function data).

**What "the cache" is.** A shipped, manifest-verified library of
datasheet-derived part data — a set of `pin_groups` extractions, one per
covered part, produced once by reading a vendor datasheet PDF and never
regenerated from anything else at check time. Datasheet-backed checks
(supply-voltage limits, structural pin-kind cross-checks, driver/receiver
voltage compatibility) consume this cache and only this cache; they never
touch KiCad's own schematic pin definitions or infer a value from context.

**Cache remedy — add the part's datasheet.** Two things close the gap for a
specific part:

1. Place the part's datasheet PDF under `netlist_corpus/datasheets/` (any
   subdirectory).
2. Run the checker once against a board that references the part, with an
   Anthropic API key configured (`.env`'s `ANTHROPIC_API_KEY`, or the
   environment variable directly):

   ```bash
   cd schematic_checker_poc
   python3 main.py \
       --netlist ../netlist_corpus/your_board.net \
       --datasheets-dir ../netlist_corpus/datasheets \
       --skip-confirm
   ```

   There is no separate "extract this one part" command — pointing
   `--netlist` at a board that cites the new part is how it gets extracted.
   The extraction is written to the staging tier, keyed to the source PDF's
   content hash (`source_hash`); a default run does not read it and calls the
   API again when the PDF and a key are present (run with `--staging` to read
   it). If a vendor revises the datasheet later, `--refresh <pdf-filename-stem>`
   forces a fresh extraction for that run only; the canonical cache is never
   modified (a `.pre_reextract` sidecar is a copy of an earlier staged file,
   made only if one existed). Without a key, `--refresh` leaves the part with
   no pin groups for that run.

   See the main [README](README.md#extracting-your-own-parts) for the full
   procedure, including the no-key degradation behavior and the experimental
   local-only backend.

**KB remedy — author a knowledge-base entry.** The `results` and
`peripheral_integrity_results` findings whose evidence names a KB gap (e.g.
"MPN(s) not in KB") aren't fixed by an extraction at all — they need a
structured peripheral role/topology entry in `kb/`, a different axis from
the datasheet-extraction cache above (pin-group values vs. alt-function/role
data). The tooling used to build and extend the KB is not part of this
release; a documented authoring path is planned (see the main
[README](README.md#kb-authoring)) — until it lands, a KB gap for a part is
an honest, permanent `UNRESOLVABLE` for that specific check, not something
a local extraction run can close.
