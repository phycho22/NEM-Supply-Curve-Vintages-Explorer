# Acceptance traceability

`Offline verified` means an offline test exercises the behavior. `Automated UI
startup passed; visual pending` means hidden Tk and application processes started
without standard-error output, but no visible desktop interaction is claimed.
`Real-source verified` means the official January build completed and its integration
audit passed against the retained official source set.

The checked fixture covers 12 P5 and 48 P30 official-row vintages for 12:30. The
separate full-source January audit is verified; visual desktop interaction remains
unclaimed.

Region-selection behavior is tested independently of that NSW1 fixture. Supported
IDs are NSW1 (including ACT), QLD1, VIC1, SA1, and TAS1; raw curves and build/query
state are region-scoped, while the current composite method remains NSW1-only.

| # | Requirement | Implementation | Test/status |
|---:|---|---|---|
| 1 | Double-click entry reaches launcher with region/date/build/local-days/open/status | Root `Setup NEM Curve Vintage Explorer.cmd` and `Launch NEM Curve Vintage Explorer.cmd`; `ui.app.LauncherWindow`, `run_build_worker`, `launch_ui` | Command-script tests in `tests/test_windows_launcher.py` plus worker tests offline verified; hidden `python -m nem_curve_explorer ui` startup remained alive for 5 seconds with empty stderr; automated UI startup passed, visual/manual interaction pending |
| 2 | Date derives lookback; no source date input | `aemo.catalog.derive_candidate_coverage`, `discover_official_artifacts`; `DayBuilder.build_day` | Catalog tests plus successful official build from 9 automatically selected archives; real-source verified |
| 3 | Completed day shows 288 targets and capability text | `config.delivery_targets`; `ui.day_window.complete_capability_rows`, `DeliveryDayWindow` | `test_target_grid.py::test_delivery_grid_has_all_288_strict_interval_endings`; `test_ui_state.py::test_day_rows_always_include_288_and_unambiguous_final_interval`; offline verified, visual pending |
| 4 | Curve window fixes its target | `ui.curve_window.FixedTargetTimeline`, `CurveWindow`; `DeliveryDayWindow.open_selected` | `test_ui_state.py::test_fixed_target_timeline_never_changes_target_or_accepts_future_state`; offline verified, visual pending |
| 5 | States obey `available_at < as_of < target` | `pipeline.asof_state.decision_states`, `select_latest_eligible`, `build_asof_references`; `CurveService.get_curve_bundle` | Strict bucket/selection tests in `test_asof_selection.py`; `test_curve_service.py::test_exact_state_and_strict_source_boundaries_prevent_later_information_leakage`; offline verified |
| 6 | Source times/bases, P30 age, minutes-to-target visible | `SourceSelection`, `CurveBundle`; `format_source_selection`, `format_source_age`, `CurveWindow._load_index`; `cli.format_bundle` | `test_curve_service.py::test_final_checked_state_has_exact_bases_gaps_times_ages_and_proxy_warning`; values verified, visual pending |
| 7 | P30 is one native vintage referenced by many states | `asof_state.latest_p30_vintage_id`; `SQLiteStore.upsert_asof_states`; exact service loads | P30 reuse/no-duplication tests in `test_sqlite_store.py` and `test_asof_selection.py`; `test_curve_service.py::test_later_states_refresh_only_the_newly_eligible_native_product`; offline verified |
| 8 | Three controls; composite-only changes visibility | `CurveControlState`, `control_state_for_bundle`, `composite_only_visibility`, `CurveWindow._sync_controls` | `test_ui_state.py::test_composite_only_changes_visibility_not_bundle_or_availability`; offline verified, visual pending |
| 9 | Before P5, show P30 and disabled reasons | `CurveService.get_curve_bundle`; `control_state_for_bundle`, `format_bundle_status` | `test_ui_state.py::test_before_p5_only_p30_control_is_enabled`; `test_curve_service.py::test_checked_early_state_is_p30_only_with_actual_first_publication`; fixture verified |
| 10 | Non-half-hour is P5-only with exact reason | `config.is_native_p30_target`; `build_asof_references`; `CurveService.get_curve_bundle` | Non-half-hour tests in `test_asof_selection.py`, `test_curve_service.py`, and `test_ui_state.py`; offline verified |
| 11 | One absolute-default chart; relative toggle | `ViewMode`, `plot_series_for_bundle`, `CurveChart.update` | `test_ui_state.py::test_absolute_default_and_relative_native_coordinates`, `::test_chart_reuses_three_line_objects_and_changes_one_axes_labels`; chart state verified, visual pending |
| 12 | Points queryable by origin/provenance | Point models; `PlotPoint`, `format_point_detail`, `CurveChart.nearest_visible_point` | Composite lineage test and `test_january_10_audit.py::test_checked_final_lineage_names_exact_native_point_ids_and_roles`; fixture verified, mouse visual pending |
| 13 | Fusion failure preserves raw curves and exact reason | `curves.composite.calculate_composite`; `CurveService`; `control_state_for_bundle` | Zero-price/missing-anchor tests in `test_composite.py`; `test_curve_service.py::test_checked_1135_keeps_suspicious_p5_and_p30_visible_but_fusion_fails`; fixture verified |
| 14 | No extrapolation, monotonic repair, clipping, or bid claims | `construct_native_curve`; `calculate_composite`; chart plots returned points only | `test_native_curves.py::test_native_curve_preserves_negative_non_monotone_observations_without_extrapolation`; exact-grid tests in `test_composite.py`; offline verified |
| 15 | Downloader/parser/store/service/UI boundaries | Modules mapped in `architecture.md`; service is UI/CLI contract | `test_catalog.py`, `test_fetch.py`, `test_parser.py`, `test_sqlite_store.py`, `test_curve_service.py`, `test_ui_state.py`; component behavior verified |
| 16 | `build_day` returns range, paths, counts, warnings/rejects | `models.BuildResult`; `DayBuilder.build_day`; `cli.format_build_result` | Official result: 9 archives, 344 members, 1,990,783 records, 288 targets, 6,120 vintages, 35,136 points, 18,728 states, 560 available composites, 2 warnings, 0 rejects; real-source verified |
| 17 | Native points once; indexes and normalized lineage | `storage/schema.sql`; store upsert/load/integrity methods | Schema/idempotence/lineage tests and production-database checks in the passed real-source integration audit; verified |
| 18 | Future validation cannot enter earlier bundle | No realised/validation source exists; exact state/timing checks | Strict equality/at-target tests in `test_composite.py` and service leakage test; offline verified for current scope |
| 19 | Stage 1 works without Tk/network/full day | `tests/conftest.py`; `tests/fixtures/checked_1230/`; native/composite/store/service | `test_january_10_audit.py`, `test_curve_service.py`, `test_native_curves.py`, `test_composite.py`; fixture verified, explicitly not full-day |
| 20 | Isolated config and stable service boundary | `config.load_config` relative paths/`NEM_CURVE_EXPLORER_CONFIG`; `CurveService`; no operational input | Temporary configs/databases in build/store/service fixtures; offline isolation verified |
| 21 | Axis limits remain stable across the complete stored vintage history of one fixed target | `models.AxisBounds`, `TargetPlotEnvelope`; `SQLiteStore.load_target_plot_history`; `CurveService.get_target_plot_envelope`, `curves.service.padded_axis_bounds`; `ui.curve_window.AxisRangeMode`, `CurveChart` | `test_plot_envelope.py` proves exact-target/distinct-vintage/active-successful-composite scope, finite/suspicious/negative handling, independent absolute/relative padding, and no bundle or selection effect; `test_ui_state.py` proves full-history default and stable limits across slider/visibility changes, coordinate-mode switching, current-state bounds, reset, guide exclusion, and artist reuse; offline verified |
| 22 | Native forecast requirement and RRP are directly visible and separately identified for P5 and P30 | `models.ForecastReference`; `CurveService.get_curve_bundle`; `ui.curve_window.format_forecast_readout`, `forecast_reference_visibility`, `CurveChart` reusable guide/marker artists | `test_curve_service.py` proves zero-shock point/vintage provenance, checked final P5/P30 values, early/11:35/non-half-hour behavior, and no composite forecast; `test_ui_state.py` proves vertical demand/horizontal price guides, distinct/queryable markers, Composite-only P5 anchoring, visibility, relative zero guides/readout, legend exclusion, and artist reuse; offline fixture verified, visual pending |
| 23 | User selects a state/NEM region and every build/window/query remains region-scoped | `config.SUPPORTED_REGIONS`, `AppConfig.with_region`; `cli --region`; `ui.app.RegionSessionManager`, `LauncherWindow`; region keys and constraints in storage/pipeline/service | `test_config.py` and `test_cli.py` cover all five IDs and region-bound dependency creation; `test_ui_state.py` covers accessible labels, session isolation, mismatch rejection, and fixed-region child windows; `test_composite.py` covers the explicit non-NSW fusion result; offline verified |

## Implementation gates

| Gate | Evidence | Status |
|---|---|---|
| Stage 1 | Native/composite, bounded-audit, service-history suites | Fixture verified, including 11:35 failure, 11:40 availability, final bases/gaps and lineage |
| Stage 2 | Catalog, fetch, parser, scenario-map and SQLite suites | Offline verified with actual header identities and row provenance |
| Stage 3 | `test_build_day.py`; `pipeline.audit.run_delivery_day_audit` | Official build and every bounded January audit metric verified; real-source integration test passed |
| Stage 4 | `test_ui_state.py`; three window classes | Region selector and non-visual state verified; hidden Tk startup passed for 3 seconds and application startup for 5 seconds with empty stderr; visual/manual interaction inspection pending |
| Stage 5 | README, architecture, data sources, this matrix | Implemented with verified full-source totals and retained timing warnings |

January expectations are queried only by `run_delivery_day_audit`; they never alter
source/native records. All expected metrics matched the retained official build.
With the checked-in repository-relative configuration, the manifest is
`data/manifests/2026-01-10.manifest.json`, and the authoritative database is
`data/processed/nem_curve_explorer.sqlite3`.
