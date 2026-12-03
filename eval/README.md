# eval/ — constructed-fixture evaluation

`eval/run_eval.py` runs the checker on a small set of netlists written by hand for this
purpose and scores, for each checker, whether it raises the finding each fixture was built
to trigger. It needs no datasheet PDFs, no network and no API key: it reads the shipped
datasheet cache (`schematic_checker_poc/datasheets_parsed/`) and the peripheral KB (`kb/`).

```bash
python3 eval/run_eval.py            # run and print the tables (a few seconds)
python3 eval/run_eval.py --check    # also compare with eval/expected_results.json
```

Exit codes: `0` ran (and, with `--check`, matched), `1` `--check` found a difference,
`2` error (a fixture file differs from `fixtures/MANIFEST.json`, a label is malformed, the
pipeline failed on a fixture, or the run tried to open a network connection, which the script
blocks). In the public repository `make test` runs `--check` as its last step
(`make eval-check`), and so does CI on every pull request.

## What the numbers are, and what they are not

The output is reported as **constructed fixtures (n = …)**. Each fixture is a small design
built to exercise one detection mechanism, and each mutant differs from its clean seed by one
named edit. A HIT means the mechanism works end to end on that design: netlist parsing, part
resolution against the shipped cache, the checker, and the finding landing on the right
net or pin.

These numbers are **not recall on real boards**. Real designs are larger, messier and use
parts the shipped cache may not cover, so a real board can hit an UNRESOLVABLE (missing data)
where a fixture hits a FAIL. They are also not the project's own recall figure, which is
measured privately on a corpus of real boards and their mutants and is not part of this
repository.

All fixtures are the project's own work, written from scratch; none is derived from a
third-party design.

## The fixtures

`fixtures/seeds/` holds 8 clean designs, `fixtures/mutants/` 22 mutants, and
`fixtures/labels/` one label per mutant plus `seeds.json` / `seeds_carried.json` for the
seeds. `fixtures/MANIFEST.json` pins every file by sha256; the script refuses to run if any
file differs from it or is not listed.

| operator | checker | what the mutant does | pairs |
|---|---|---|---|
| M1 voltage crossover | supply | moves an MCU supply pin from +3V3 to +5V | 2 |
| M2 output short | output_conflict | merges two push-pull output nets | 2 |
| M3 missing I2C pull-up | peripheral | deletes an I2C pull-up resistor | 2 |
| M4 pull-up value wrong | pullup_value | changes an I2C pull-up to 100k or 100 ohm | 2 |
| M6 I2C SDA/SCL swap | peripheral | swaps SDA and SCL at a peripheral | 2 |
| M7 floating supply pin | structural | moves a supply pin onto its own floating net | 2 |
| M12 SPI MOSI/MISO swap | peripheral | swaps MOSI and MISO | 2 |
| M14 I2C capability misroute | peripheral | reroutes SDA or SCL to an MCU pin with no I2C function | 2 |
| M15 UART wrong destination | peripheral | moves a UART line to an MCU pin with no UART function | 2 |
| M16 signal driver domain lift | signal | moves a logic driver's supply to 5 V while it drives a 3.3 V input | 2 |
| M99 SPI SCK swap | peripheral | swaps SCK with a data line | 2 |

Two of the mutants (`m6_wild_shaped_swap`, `m12_wild_shaped_swap`) are already-swapped
designs with no seed; their labels carry `"source_file": null` and `"injected": true` and they
are scored directly on the mutant's own report.

## Scoring

For each mutant the script runs the pipeline on the mutant and on its seed and looks at the
findings that are new in the mutant:

- **HIT**: a new finding of the expected checker, violation and severity on the mutated
  nets or parts (on the mutated pin for M1 and M7).
- **MISS**: the target was evaluated and no matching new finding appeared.
- **UNRESOLVABLE**: the checker could not decide on the target because data was missing; it
  is excluded from the denominator and never counted as a MISS.
- **excluded** (UNEVALUABLE, UNDETECTABLE_BY_DESIGN): the mutant cannot be evaluated, for
  example a swap that erased the only evidence of which pin was which.

**Precision** is counted on the 8 clean seeds: every FAIL and every WARN any checker raises
on a seed counts against that checker. Each seed's label says it is expected to raise none.

## Labels

A label (`fixtures/labels/<pair>.json`) gives `operator_id`, `source_file` (the seed) and
`bad_file` (the mutant), `expected_checker_outcome` (`catchable_today`, `precondition`,
`expected_finding`, `gap_category`), `mutation_details` (`edit`, `args`, `location_hint`),
`affected_nets`, `affected_components`, `ground_truth_rule`, the seed and mutant sha256 and a
`construction` note. M16 labels also carry `signal_target` (net, driver, receiver pin).

## Changing the fixtures or the expected results

`eval/expected_results.json` holds the bucket of every pair, the per-checker tallies and the
precision table. A change to the checker that moves any bucket makes `--check` fail; that is
the point. After a reviewed change, regenerate it with
`python3 eval/run_eval.py --write-expected` and commit it with the change that moved it.
A new fixture needs its `.net` file(s), a label, a `MANIFEST.json` entry for every new file,
and a regenerated `expected_results.json`.
