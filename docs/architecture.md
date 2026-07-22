# Architecture

## Product boundary

The application reconstructs the ex-ante information history of P5 and P30 regional
price-response curves for NSW1 (including ACT), QLD1, VIC1, SA1, and TAS1. It neither
predicts prices nor reconstructs offers, units, dispatch, realised outcomes, or
generator bid stacks. Region and fixed target are the primary browsing identity;
moving the slider changes only the as-of decision state.

## Dependency direction

```text
Tkinter windows / inspect CLI
              |
              v
        CurveService
          /       \
         v         v
 curve construction  SQLiteStore

DayBuilder
  |--> official catalog and immutable downloader
  |--> streaming parser and canonicaliser
  |--> SQLiteStore
  |--> as-of reference builder
  `--> composite engine and audit
```

The boundaries are direct Python modules rather than framework layers:

| Boundary | Implementation | Owns | Must not own |
|---|---|---|---|
| Configuration/time | `config.py` | Region catalog, relative paths, fixed UTC+10, target grid | Machine-local timezone |
| Domain | `models.py` | Frozen dataclasses and explicit enums | Mutable global state |
| Catalog/download | `aemo/catalog.py`, `aemo/fetch.py` | Coverage, official URLs, cache, SHA-256, ZIP validation | Curve economics or UI |
| Parser/canonicaliser | `aemo/parse.py`, `pipeline/canonicalize.py`, `aemo/scenario_map.py` | Headers/versions, streaming, provenance, mappings | Composite calculations |
| Storage | `storage/sqlite_store.py`, `storage/schema.sql` | Transactions, relationships, indexed retrieval, integrity | Widgets or discovery |
| Time-state builder | `pipeline/asof_state.py` | Eligible-vintage references | Copies of points |
| Curve engine | `curves/native.py`, `curves/composite.py` | Coordinates, quality, fusion, lineage | HTTP, CSV, Tk objects |
| Application service | `curves/service.py` | Exact state retrieval, immutable `CurveBundle`, target-scoped plot context | Nearby-time scanning or UI policy |
| Orchestration/audit | `pipeline/build_day.py`, `pipeline/audit.py` | Build, manifest, reconciliation, success/failure | Hidden data repair |
| Desktop UI | `ui/app.py`, `ui/day_window.py`, `ui/curve_window.py` | Controls, chart updates, point display | SQL or fusion formulas |

Both `inspect-curve` and `CurveWindow` call
`CurveService.get_curve_bundle(target_datetime, as_of_datetime)`. The GUI cannot
become an alternative data pipeline.

## Data lifecycle

The self-contained repository is `D:\nem_curve_explorer_source`. Its checked-in
`config.json` sets `data_dir` to `./data`, resolved relative to that configuration
file rather than the process working directory. Immutable market data and generated
runtime products therefore live below the repository while remaining excluded from
Git. This layout is configuration, not a code dependency: `AppConfig` resolves paths
and tests use temporary roots or alternate configuration files.

1. `DayBuilder.build_day` validates the date and creates the 288 interval endings
   `(day 00:00, next day 00:00]` in fixed NEM time.
2. `derive_candidate_coverage` starts at the prior NEM day for the retained P30
   horizon. `discover_official_artifacts` selects only required table archives and
   the overlapping retained weekly P30 sensitivity archive.
3. `download_artifact` downloads only missing bytes to a `.part` file, validates
   content and ZIP members, computes SHA-256, and atomically renames. Existing raw
   bytes are never overwritten by different bytes.
4. `iter_archive_records` maps AEMO columns from each `I` header, validates the
   table/version, streams `D` records (including explicit nested ZIPs), and preserves
   archive/member/row provenance. `scan_artifact` filters non-intervention rows for
   the selected region.
5. Effective scenario mappings and native curves are written idempotently.
   Suspicious or incomplete observations remain stored with explicit quality state.
6. `build_asof_references` writes only vintage IDs for decision states; it never
   duplicates `curve_point` rows.
7. The versioned composite is cached with normalized point lineage. It is
   reproducible from native points and its method version.
8. Timing, quality, duplicate, foreign-key, and index checks run for every region;
   the bounded January audit additionally runs only for its checked NSW1 date. The
   manifest and successful `build_run` are finalized only after integrity passes.
   Exceptions remain `FAILED` and failed days are not listed.

The launcher selects one region-bound service/builder session at a time. Changing
the selection refreshes that region's completed days while already-open windows
retain their original region and fixed target. Builds run in a worker thread and
send events to Tk's main thread through a queue. Widgets are touched only on the
main thread. Storage operations open their own connections rather than sharing a
connection between unrelated threads. The root
`Setup NEM Curve Vintage Explorer.cmd` creates and validates the local virtual
environment; `Launch NEM Curve Vintage Explorer.cmd` then starts the same UI entry
point through `pythonw.exe`. Both resolve the repository from the command file's own
location and do not introduce an alternative application or data path.

## Strict information clock

All database timestamps are aware ISO-8601 values with `+10:00`. Eligibility is:

```text
available_at < as_of < target
```

Equality with as-of excludes a source; a source at or after target is never eligible.
`decision_states` starts at the first five-minute bucket end strictly after earliest
availability, continues through bucket ends, and adds `target - 1 second` when needed
to retain the final information set. Ambiguous same-key/same-availability records
fail instead of being resolved by row order.

The region-bound service first loads the exact indexed `asof_state` for the selected
region and target; it does not scan nearby timestamps on every slider update. One
P30 vintage may be referenced by many states, so its publication time is unchanged
while displayed source age increases.

## Target-specific plot context

`CurveService.get_target_plot_envelope` is a display-only contract separate from
`get_curve_bundle`. `SQLiteStore.load_target_plot_history` bounds retrieval to the
selected region and exact target and returns finite drawable points, including
suspicious raw curves, from distinct P5 and P30 vintage IDs referenced by that
target's `asof_state` rows, plus successful derived curves for the service's active
composite method. Unreferenced vintages, other regions or targets, failed composites,
non-finite coordinates, and source records at or after the target do not affect the
result. Repeated references to an unchanged P30 vintage are deduplicated before
extrema are calculated.

The immutable `TargetPlotEnvelope` contains separate absolute and relative
`AxisBounds`, state/vintage/composite counts, method version, and an explicit scope.
Native relative coordinates use each product's own base; composite relative
coordinates retain their stored meaning. Relative bounds always contain `(0, 0)`.
`curves.service.padded_axis_bounds` adds `AXIS_PADDING_FRACTION` (5 percent of each
non-zero span) on both sides. A zero-span axis is centered on the observation using
`REQUIREMENT_FALLBACK_SPAN_MW = 10.0` or
`PRICE_FALLBACK_SPAN_PER_MWH = 1.0`, so limits never depend on Matplotlib warnings.

`CurveWindow` calculates this envelope once for its fixed target. `Full target
history` is the default `AxisRangeMode`; slider and series-visibility changes do not
recompute its limits, and a manual zoom/pan remains until `Reset axes`. This stable
frame intentionally uses later stored vintages as retrospective display context, but
it cannot enter `CurveBundle`, source selection, quality, fusion, provenance, CLI
curve values, or the strict information clock. The window says so visibly. `Current
state` instead bounds only currently drawable curve coordinates with the same padding
helper. Switching coordinate modes or selecting `Reset axes` applies the corresponding
bounds; neither mode recreates the Figure or Axes, and guide artists never participate
in limit calculation.

## Native curves

P5 and P30 are built independently:

```text
base requirement = TOTALDEMAND + DISPATCHABLELOAD
absolute requirement(delta) = base requirement + delta
relative price(delta) = scenario RRP(delta) - own base RRP
```

P5 uses the matching P5 regional-solution base RRP. P30 uses matching
`PREDISPATCHPRICE`. The raw P30 line retains its own base requirement and RRP;
re-anchoring it would hide a vintage change and turn a native observation into a
derived series. Points are sorted by the selected region's own-demand shock and are
never smoothed, clipped, forced monotone, extrapolated, or substituted.

Only targets at exact `00` or `30` minutes with zero seconds have native P30 support.
An adjacent/enclosing P30 period has different delivery semantics, so all other
targets are deliberately P5-only.

## Native forecast references

Each available product exposes an immutable `ForecastReference` for its exact native
zero-shock point, retaining the native point ID, vintage ID, source time/basis,
run/case, and quality. Its coordinates are the native base requirement and base RRP;
the UI neither searches plotted arrays nor interpolates, averages, or substitutes a
forecast. P5 and P30 remain separate market cases. The composite zero-shock point is
the P5 anchor and does not create a third forecast reference.

In Absolute view, `CurveChart` reuses one vertical dashed inelastic-demand line, one
horizontal dotted price-reading guide, and one highlighted/queryable base marker per
visible native reference. The P5 reference is visible with P5 or Composite; this
keeps the P5 anchor visible in Composite-only mode. The P30 reference is visible only
with P30. Before P5 availability only an available P30 reference is shown; at an
incomplete but finite P5 state its valid base remains visible even if fusion fails;
a non-half-hour target has no P30 reference. Missing or non-finite base coordinates
produce the existing explicit unavailability/quality reason rather than a substitute.

Relative diagnostic view uses one shared vertical and horizontal zero guide at
`(0 MW, 0 $/MWh change)` and draws no absolute-price guide. The adjacent `Base
forecasts` readout still identifies both products' absolute values and states that
the composite anchor is the P5 base. Reference artists are created once, updated in
place, excluded from the three-series legend and data-limit calculations, and use
`draw_idle` with the existing curve artists.

## Composite `p5_anchor_p30_shape_v1`

This method is defined only for NSW1. Other selected regions retain and display
their valid raw P5/P30 curves, but fusion returns `CASE_ALIGNMENT_INVALID` with an
explicit NSW1-only reason. No NSW curve or calibration is substituted into another
region. The formulas below therefore describe the checked NSW1 method only.

Let `g_k(delta) = P_k(delta) - P_k(0)`. At compatible targets the grid is
`-500, -200, -100, 0, +100, +200, +350, +500, +1000 MW`. Absolute coordinates use:

```text
requirement = D5(0) + delta
price = P5(0) + F(delta)
```

P5 directly supplies `-200, 0, +200, +350`. For a P30-derived interior point
between anchors `a` and `b`:

```text
t = (delta - a) / (b - a)
F(delta) = g30(delta)
         + (1 - t) * (g5(a) - g30(a))
         + t       * (g5(b) - g30(b))
```

`-100` uses `[-200, 0]`; `+100` uses `[0, +200]`. The tails are:

```text
delta < -200: F(delta) = g5(-200) + g30(delta) - g30(-200)
delta > +350: F(delta) = g5(+350) + g30(delta) - g30(+350)
```

`g30(+350)` is interpolated only from observed P30 `+200` and `+500`. P5 has
priority at common shocks. Diagnostics are `g5(-200)-g30(-200)` and
`g5(+200)-g30(+200)`; no confidence score or disagreement threshold is invented.

Each derived point records its origin, both native vintage IDs, and every exact
native point/role used. Missing anchors/scenarios, source quality, timing, case
alignment, and native-target incompatibility produce explicit failure statuses.
Fusion failure never removes a valid raw curve.

## SQLite relationships

`source_file` and `scenario_offset` retain source identity and mapping provenance.
`curve_vintage` owns one product/run/target/base and `curve_point` its observations.
`asof_state` references selected P5/P30 vintages. `derived_curve` references the
state and vintages; `derived_point_source` normalizes every derived-to-native
point/role edge. `build_source_file` links reusable artifacts to builds.
Build, vintage, and as-of identities include `region_id`, so successful local days
and curve states cannot collide across the five selectable regions.

Foreign keys, strict tables, unique/check constraints, WAL, transactions, and
target/as-of/source indexes are explicit in `schema.sql`.
`SQLiteStore.integrity_report` runs `PRAGMA integrity_check`,
`PRAGMA foreign_key_check`, duplicate/orphan queries, and expected-index checks.

## Out of scope

The first stage excludes simultaneous multi-region surfaces and cross-region fusion,
unit attribution, generator bids/offers, dispatch replay, realised dispatch,
next-day bid validation, forecasting, ML, weather, live trading, and web delivery.
A future validation branch may compare outcomes but must never alter or enter an
earlier ex-ante `CurveBundle`.
