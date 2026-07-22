# Official data sources

## Authority and evidence boundary

Production market data come only from official AEMO/NEMWEB locations:

- [MMSDM historical archive](https://nemweb.com.au/Data_Archive/Wholesale_Electricity/MMSDM/)
- [retained predispatch sensitivity reports](https://nemweb.com.au/Reports/ARCHIVE/Predispatch_Sensitivities/)
- [retained P5 reports used for publication cross-checks](https://nemweb.com.au/Reports/ARCHIVE/P5_Reports/)
- [AEMO MMS data-model reports](https://nemweb.com.au/Reports/Current/MMSDataModelReport/Electricity/)

No mirror, operational database, realised-dispatch table, or later validation record
is an input. Archive behavior is preserved when it differs from documentation; the
application records a warning and takes the interpretation that prevents future
information leakage.

## Required source tables

The streaming parser accepts only explicitly reviewed table identities and versions:

| Product | Canonical table | Retained AEMO identity | Version | Role |
|---|---|---|---:|---|
| P5 | `P5MIN_SCENARIODEMAND` | `P5MIN / SCENARIODEMAND` | 1 | Scenario/region demand components |
| P5 | `P5MIN_SCENARIODEMANDTRK` | `P5MIN / SCENARIODEMANDTRK` | 1 | Effective mapping version |
| P5 | `P5MIN_PRICESENSITIVITIES` | `P5MIN / PRICESENSITIVITIES` | 1 | Scenario RRP observations |
| P5 | `P5MIN_REGIONSOLUTION` | `P5MIN / REGIONSOLUTION` | 10 | Base demand, dispatchable load, RRP |
| P30 | `PREDISPATCHSCENARIODEMAND` | `PREDISPATCH / SCENARIO_DEMAND` | 1 | Scenario/region demand components |
| P30 | `PREDISPATCHSCENARIODEMANDTRK` | `PREDISPATCH / SCENARIO_DEMAND_TRK` | 1 | Effective mapping version |
| P30 | `PREDISPATCHPRICESENSITIVITIES` | `PREDISPATCH / PRICESENSITIVITIES` | 1 | Scenario RRP observations |
| P30 | `PREDISPATCHPRICE` | `PREDISPATCH / REGION_PRICES` | 2 | Native base RRP |
| P30 | `PREDISPATCHREGIONSUM` | `PREDISPATCH / REGION_SOLUTION` | 9 | Base demand and dispatchable load |

Columns are mapped from each archive's `I` header, never by fixed position.
`aemo_header_stream_v1` centralizes the reviewed aliases. An unknown table/version,
malformed row, unsafe member path, or invalid number is rejected with archive,
member, and row context. Native base and sensitivity input is restricted to
non-intervention records for the selected region. Scenario mapping components for
all regions remain available to reject multi-region cases correctly. Supported
region IDs are NSW1 (including ACT), QLD1, VIC1, SA1, and TAS1.

Sensitivity results join the exact effective mapping version and natural run/case,
target, region, intervention, scenario, and period keys. Mapping IDs are not a
permanent hard-coded join mechanism. Other-region, multi-region, and empty/zero
components may be reconciled during streaming but do not extend the selected
region's own-demand axis.

## Discovery and lookback

The user supplies a delivery date only. `derive_candidate_coverage` covers the prior
NEM day through the selected day because P30 first contains a target before its
delivery day. For 2026-01-10 the candidate range is therefore 2026-01-09 through
2026-01-10, both in fixed AEST.

The official directory listing is read for each required month. Discovery selects:

- ordinary per-table `DATA` archives for both mapping families and P5 sensitivity;
- per-table `P5MIN_ALL_DATA` regional solution;
- per-table `PREDISP_ALL_DATA` price and regional summary; and
- retained weekly P30 sensitivity archives whose inclusive filename date range
  overlaps the candidate coverage.

The monolithic monthly MMSDM bundle is not downloaded. Nested ZIP handling is
limited to the retained official P30 sensitivity packaging. After parsing, actual
first/last eligible vintage times are written to the manifest; expected horizons do
not manufacture missing source records.

## Historical availability timestamps

NEM time is fixed AEST (`UTC+10`) even in January. Source text is normalized to an
aware ISO-8601 representation and the original field/member remains in provenance.
Download time and filesystem modification time are never historical availability.

| Product | Evidence used | Stored basis | Limitation |
|---|---|---|---|
| P5 | Sensitivity `LASTCHANGED` | `LASTCHANGED_PROXY` | The inspected monthly archive does not preserve exact public posting time. A visible warning is mandatory. |
| P30 | Timestamp in each retained sensitivity archive member filename | `ARCHIVE_FILENAME_TIMESTAMP` | Only real retained publications exist; no synthetic five-minute P30 rows are created. |

Where available, the P5 proxy is cross-checked against the corresponding retained
daily P5 base-report control timestamp. The production table-level build does not
download the much larger daily report solely to improve a proxy, so unavailable
cross-check evidence is recorded as a warning rather than invented.

For the checked 2026-01-10 12:30 fixture, the final P5 proxy is
`2026-01-10 12:27:42+10:00`; its daily base member records a `12:27:06` control
timestamp. The final eligible P30 filename publication is
`2026-01-10 12:08:25+10:00`, and the earliest retained P30 publication for that
target is `2026-01-09 12:47:17+10:00`.

## Immutable cache and manifest policy

Each missing archive is streamed to an in-cache `.part` file with an explicit
timeout, descriptive user agent, content-type/content-length checks, and bounded
exponential retry. ZIP paths (outer and supported nested members), CRC, and structure
are validated before atomic rename. SHA-256 is computed from retained bytes.

An existing file is verified and reused. A different checksum for an existing URL
or retained path is a hard failure; the downloader never overwrites the evidence.
HTML responses, truncated streams, unsafe paths, and invalid ZIPs are not treated as
data. SQLite records URL, local file, member, table/version, size, checksum,
retrieval time, historical availability/basis, parser version, and row counts.

`data/manifests/YYYY-MM-DD.manifest.json` for NSW1, and
`data/manifests/YYYY-MM-DD.REGION_ID.manifest.json` for another region, is
deterministic JSON
with the requested day, region/time basis, candidate and actual coverage, every
catalog/source/member, checksums and sizes, application/schema/parser/composite
versions, build times, warnings, rejections, audit counts, and final `BuildResult`.
JSON is an audit summary; SQLite remains the processed source of truth.

## Runtime placement

The authoritative repository and importable source are at
`D:\nem_curve_explorer_source`. The checked-in `config.json` uses `./data`, so its
`raw`, `manifests`, `processed`, `logs`, and transient `work` children sit in the
same self-contained repository tree. The old separate source/data layout is no
longer required. Downloaded and generated contents are excluded from Git, so a clone
contains no retained market archives or production database; users choose the
regions and delivery days to download. Checked source fixtures remain under
`tests/fixtures/`. These locations are configuration, not application-code
constants. An alternate configuration may use another root, with relative
`data_dir` values resolved from the configuration file.

The official archive cache can be reused across region builds, while canonical
records, build visibility, manifests, targets, as-of states, and service queries are
explicitly region-scoped. The current `p5_anchor_p30_shape_v1` composite is NSW1-only;
other regions retain their raw P5/P30 curves and report an explicit composite
case-alignment limitation rather than borrowing NSW data.

## Checked offline fixture

`tests/fixtures/checked_1230/` contains 12 P5 and 48 P30 vintages for NSW1 target
2026-01-10 12:30. Each selected official row retains the URL, archive/member,
AEMO header identity, source row number, original values, and SHA-256 evidence. It
is a bounded HTTP Range extract rather than a retained full-archive set. Exact inner
ZIP/CSV or row hashes are present where obtainable; the absent full-outer checksum
is explicitly `null`.

This bounded fixture verifies parsing-independent economics and service history
offline. It is not loaded by normal `build-day`, and its Range extraction does not
claim that complete outer archives were downloaded.

## Verified real-source build (2026-07-21)

The official-source `build-day 2026-01-10` run completed against the retained data
set. It retained 9 archives and 344 source members, streamed 1,990,783 records, and
produced these processed totals:

| Metric | Actual |
|---|---:|
| NSW1 targets | 288 |
| P5 / P30 vintages | 3,456 / 2,664 |
| Native points | 35,136 |
| Base / own-shock scenario points | 6,120 / 29,016 |
| As-of states | 18,728 |
| Composite available / unavailable | 560 / 18,168 |
| Warnings / rejected records | 2 / 0 |

Every bounded January audit metric matched its expectation, and the real-source
integration test passed. Under the checked-in configuration, the manifest is
`data/manifests/2026-01-10.manifest.json`; SQLite is
`data/processed/nem_curve_explorer.sqlite3`.

The two warnings remain visible rather than being repaired away. In particular, the
P5 sensitivity timing limitation described above still applies: `LASTCHANGED` is
stored and displayed as `LASTCHANGED_PROXY`, never as an exact public publication
timestamp. Expected counts do not alter source selection or stored rows.
