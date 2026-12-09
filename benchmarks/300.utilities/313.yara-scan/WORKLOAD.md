# YARA scanning workload

## Inputs and rules

The host generates synthetic binary files and `manifest.json` with the configuration, dataset
identity, file IDs, object keys, sizes and SHA-256 hashes for the requested profile.

| Profile | Files | Total | File sizes |
| --- | ---: | ---: | --- |
| test | 16 | 256 KiB | 16 × 16 KiB |
| small | 16 | 8 MiB | 8 × 256 KiB, 4 × 512 KiB, 4 × 1 MiB |
| medium | 16 | 64 MiB | 8 × 2 MiB, 4 × 4 MiB, 4 × 8 MiB |
| large | 16 | 256 MiB | 8 × 8 MiB, 4 × 16 MiB, 4 × 32 MiB |

Inputs are deterministic for a given configuration. SHAKE-256 background data
excludes the reserved signature-start bytes Q/q. Two files contain positive signatures,
and the remaining files are negative. Near matches change a required signature
byte and are spread through each file outside the positive-signature area.
Default seed is 1 and near-match density is 128 records/MiB, plus one per file when nonzero.

The ruleset has 80 public rules with five patterns each and a private header helper.
It contains 392 literals and eight hex patterns, with lengths of 8–24 bytes.
Conditions use any-of, three-of-five, all-of, grouped and header-qualified matches.
Literal modifiers include ASCII, wide, fullword and nocase. Change `RULE_BLOCKS`
in `python/ruleset.py` to scale from 1 to 16 blocks of 80 rules, then rebuild.
Input bytes stay unchanged. Added rule blocks do not match the generated inputs.

## Computation and output

The invocation provides storage locations, dataset and ruleset identities,
configuration, selected file IDs and initialization mode. The handler initializes
or reuses rules, downloads the manifest, then downloads, hashes and scans each file.
It checks integrity and deletes each local input before downloading the next, then
uploads one JSON report.

The report contains `schema_version`, `dataset_id`, `selection_id`,
`ruleset_sha256` and `files`. Each file entry contains `id`, `bytes`, `sha256`
and `matched_rules`, a sorted unique list of `namespace:rule` identities.
Identical selections produce identical canonical UTF-8 JSON with a trailing newline.
The response contains `result: {bucket, key, sha256}` and `measurement`.

Durations are in microseconds: `dependency_import_time`, `rule_initialization_time`,
`manifest_download_time`, `download_time`, `hash_time`,
`scan_time`, `report_time`, `upload_time` and `total_time`. Total covers the handler,
excluding wrapper/module imports and provider startup. Scan time includes native
scanning and Python match construction. Measurements also record initialization
mode, cache hit, engine/artifact identity, input/output bytes and file count.

## Configuration

Optional `benchmarks-data/300.utilities/313.yara-scan/yara-config.json`:

```json
{
  "profiles": {"small": {"seed": 1, "near_records_per_mib": 128}},
  "initialization": "load",
  "file_ids": ["file-0000", "file-0001"]
}
```

Omit `file_ids` to scan all files. Selection controls batching without changing
dataset identity. Profile overrides accept integer `seed`, `near_records_per_mib`
in [0,8192], and a `file_sizes` list of integer lengths at least 4096 bytes.
Near-match records must fit after the first 1024 bytes. Use `--update-storage` after
changing profiles or generation settings.
Direct invocation events accept `scan_timeout`, defaulting to 30 seconds per file.

## Execution and validation

The implementation pins `yara-python==4.5.4`. Tested configurations use native
Python 3.11/x86-64 code packages on local SeBS and AWS Lambda. The packaging hook
compiles rules and saves metadata. Default `load` mode verifies and loads the
artifact once. Explicit `compile` mode compiles once instead. Warm calls reuse
rules, and initialization mode cannot change within a reused process.
Cross-architecture builds require a native target builder. Container paths that
bypass the hook need explicit compile mode. Other runtimes/providers are unverified.

With `--validate`, the host regenerates inputs and evaluates matches without YARA.
It downloads the report and checks its digest and exact canonical bytes, including
file hashes and rule identities, outside handler timing.

Run `python -B -m unittest discover -s tests -v` from this directory with Python 3.11
and `python/requirements.txt` installed. Packaging tests need `zip` and SeBS sources.
