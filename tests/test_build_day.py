from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from nem_curve_explorer.aemo.catalog import (
    CatalogResult,
    SourceDiscoveryError,
    derive_candidate_coverage,
)
from nem_curve_explorer.config import (
    AppConfig,
    SourceCatalogConfig,
    is_native_p30_target,
    nem_datetime,
)
from nem_curve_explorer.models import (
    AvailabilityBasis,
    BuildStatus,
    CurveQualityStatus,
    Product,
    SourceArtifact,
)
from nem_curve_explorer.pipeline.build_day import DayBuilder
from nem_curve_explorer.pipeline.canonicalize import (
    CanonicalArtifactScan,
    CanonicalRegionalBase,
    CanonicalScenarioPrice,
    CanonicalSensitivity,
    MemberStatistics,
    PartialP30Base,
    RawScenarioComponent,
    RawScenarioTracking,
    SourcePointer,
)
from nem_curve_explorer.storage.sqlite_store import SQLiteStore

P5_SHOCKS = {"1": 200.0, "2": -200.0, "3": 350.0}
P30_SHOCKS = {
    "1": 100.0,
    "2": -100.0,
    "3": 200.0,
    "4": -200.0,
    "5": 500.0,
    "6": -500.0,
    "7": 1000.0,
}
REGIONAL_SHOCKS = {
    "NSW1": {Product.P5: P5_SHOCKS, Product.P30: P30_SHOCKS},
    "QLD1": {
        Product.P5: {"8": -150.0, "9": 150.0, "10": 300.0},
        Product.P30: P30_SHOCKS,
    },
}
TABLE_PRODUCTS = {
    "P5MIN_SCENARIODEMAND": Product.P5,
    "P5MIN_SCENARIODEMANDTRK": Product.P5,
    "P5MIN_PRICESENSITIVITIES": Product.P5,
    "P5MIN_REGIONSOLUTION": Product.P5,
    "PREDISPATCHSCENARIODEMAND": Product.P30,
    "PREDISPATCHSCENARIODEMANDTRK": Product.P30,
    "PREDISPATCHPRICESENSITIVITIES": Product.P30,
    "PREDISPATCHPRICE": Product.P30,
    "PREDISPATCHREGIONSUM": Product.P30,
}


def _config(tmp_path: Path, *, region_id: str = "NSW1") -> AppConfig:
    data_dir = tmp_path / "data"
    return AppConfig(
        config_path=tmp_path / "config.json",
        region_id=region_id,
        default_delivery_date=date(2026, 6, 1),
        data_dir=data_dir,
        database_path=data_dir / "processed" / "curves.sqlite3",
        raw_cache_path=data_dir / "raw",
        manifest_path=data_dir / "manifests",
        log_path=data_dir / "logs",
        source_catalog=SourceCatalogConfig(
            nemweb_base_url="https://nemweb.com.au",
            mmsdm_archive_url="https://nemweb.com.au/Data_Archive/Wholesale_Electricity/MMSDM/",
        ),
        http_timeout_seconds=10,
        retry_count=1,
        download_chunk_size=64 * 1024,
    )


def _archive_name(table: str) -> str:
    return f"OFFICIAL_{table}.zip"


def _member_name(table: str, day: date) -> str:
    if table == "PREDISPATCHPRICESENSITIVITIES":
        stamp = day.strftime("%Y%m%d") + "002000"
        return f"PUBLIC_PREDISPATCH_SENSITIVITIES_{stamp}.zip"
    return f"PUBLIC_DVD_{table}_000000010000.CSV"


def _pointer(table: str, day: date, row: int, column: str) -> SourcePointer:
    return SourcePointer(
        archive_name=_archive_name(table),
        member_name=_member_name(table, day),
        row_number=row,
        column_name=column,
    )


class OfflineCanonicalSources:
    """Small canonical full-day source set; no raw archive or network is touched."""

    def __init__(self, config: AppConfig, day: date, *, interrupt_scan: bool = False) -> None:
        self.config = config
        self.day = day
        self.interrupt_scan = interrupt_scan
        self.download_requests = 0
        self.retrieval_count = 0
        self.scan_count = 0
        self.size_probe_requests = 0
        self.expected_checksums: list[str | None] = []
        self._retained: dict[str, SourceArtifact] = {}
        self.artifacts = tuple(
            SourceArtifact(
                url=f"https://nemweb.com.au/official/{table}.zip",
                archive_name=_archive_name(table),
                local_path=config.raw_cache_path / _archive_name(table),
                product=product,
                source_table=table,
                historical_available_at=None,
                availability_basis=None,
            )
            for table, product in TABLE_PRODUCTS.items()
        )

    def catalog(self, delivery_date: date, config: AppConfig) -> CatalogResult:
        assert delivery_date == self.day
        assert config is self.config
        return CatalogResult(
            coverage=derive_candidate_coverage(delivery_date),
            artifacts=self.artifacts,
            catalog_urls=("https://nemweb.com.au/official/",),
        )

    def size_probe(self, artifact: SourceArtifact, config: AppConfig) -> int:
        assert config is self.config
        assert artifact.source_table in TABLE_PRODUCTS
        self.size_probe_requests += 1
        return 256

    def downloader(
        self,
        artifact: SourceArtifact,
        config: AppConfig,
        *,
        expected_sha256: str | None = None,
    ) -> SourceArtifact:
        assert config is self.config
        self.download_requests += 1
        self.expected_checksums.append(expected_sha256)
        retained = self._retained.get(artifact.url)
        if retained is not None:
            assert expected_sha256 in {None, retained.sha256}
            return retained
        self.retrieval_count += 1
        payload = artifact.source_table.encode("ascii").ljust(256, b"\0")
        artifact.local_path.parent.mkdir(parents=True, exist_ok=True)
        artifact.local_path.write_bytes(payload)
        checksum = hashlib.sha256(payload).hexdigest()
        assert expected_sha256 in {None, checksum}
        retained = replace(
            artifact,
            size=len(payload),
            sha256=checksum,
            retrieved_at=nem_datetime(date(2026, 7, 21)),
        )
        self._retained[artifact.url] = retained
        return retained

    def scanner(
        self,
        artifact: SourceArtifact,
        *,
        targets: frozenset,
        region_id: str,
    ) -> CanonicalArtifactScan:
        self.scan_count += 1
        if self.interrupt_scan:
            raise KeyboardInterrupt
        assert region_id == self.config.region_id
        expected_targets = tuple(sorted(targets))
        assert len(expected_targets) == 288
        table = artifact.source_table
        member = _member_name(table, self.day)
        effective_from = nem_datetime(self.day - timedelta(days=30))
        product = TABLE_PRODUCTS[table]
        version = "fixture-p5-v1" if product is Product.P5 else "fixture-p30-v1"
        components: tuple[RawScenarioComponent, ...] = ()
        tracking: tuple[RawScenarioTracking, ...] = ()
        sensitivities: tuple[CanonicalSensitivity, ...] = ()
        p5_bases: tuple[CanonicalRegionalBase, ...] = ()
        p30_prices: tuple[PartialP30Base, ...] = ()
        p30_regions: tuple[PartialP30Base, ...] = ()

        if table in {"P5MIN_SCENARIODEMAND", "PREDISPATCHSCENARIODEMAND"}:
            shocks = REGIONAL_SHOCKS[self.config.region_id][product]
            components = tuple(
                RawScenarioComponent(
                    product=product,
                    effective_from=effective_from,
                    effective_version=version,
                    scenario_id=scenario_id,
                    region_id=self.config.region_id,
                    delta_mw=shock,
                    source=_pointer(table, self.day, row, "DELTAMW"),
                )
                for row, (scenario_id, shock) in enumerate(shocks.items(), start=2)
            )
        elif table in {"P5MIN_SCENARIODEMANDTRK", "PREDISPATCHSCENARIODEMANDTRK"}:
            tracking = (
                RawScenarioTracking(
                    product=product,
                    effective_from=effective_from,
                    effective_version=version,
                    source=_pointer(table, self.day, 2, "VERSIONNO"),
                ),
            )
        elif table == "P5MIN_PRICESENSITIVITIES":
            sensitivities = tuple(
                self._p5_sensitivity(target, index + 2)
                for index, target in enumerate(expected_targets)
            )
        elif table == "P5MIN_REGIONSOLUTION":
            p5_bases = tuple(
                self._p5_base(target, index + 2) for index, target in enumerate(expected_targets)
            )
        elif table == "PREDISPATCHPRICESENSITIVITIES":
            compatible = tuple(
                target for target in expected_targets if is_native_p30_target(target)
            )[:1]
            sensitivities = tuple(
                self._p30_sensitivity(target, index + 2) for index, target in enumerate(compatible)
            )
        elif table == "PREDISPATCHPRICE":
            compatible = tuple(
                target for target in expected_targets if is_native_p30_target(target)
            )[:1]
            p30_prices = tuple(
                self._p30_base(target, index + 2, include_requirement=False)
                for index, target in enumerate(compatible)
            )
        elif table == "PREDISPATCHREGIONSUM":
            compatible = tuple(
                target for target in expected_targets if is_native_p30_target(target)
            )[:1]
            p30_regions = tuple(
                self._p30_base(target, index + 2, include_requirement=True)
                for index, target in enumerate(compatible)
            )

        row_count = (
            len(components)
            + len(tracking)
            + len(sensitivities)
            + len(p5_bases)
            + len(p30_prices)
            + len(p30_regions)
        )
        return CanonicalArtifactScan(
            artifact=artifact,
            members=(MemberStatistics(member, table, 1, row_count),),
            source_record_count=row_count,
            intervention_rejection_count=(2 if table == "P5MIN_PRICESENSITIVITIES" else 0),
            numeric_messages=(
                ("retained invalid numeric value in an out-of-curve source field",)
                if table == "P5MIN_REGIONSOLUTION"
                else ()
            ),
            scenario_components=components,
            scenario_tracking=tracking,
            sensitivities=sensitivities,
            p5_bases=p5_bases,
            p30_price_bases=p30_prices,
            p30_region_bases=p30_regions,
        )

    def _p5_sensitivity(self, target, row: int) -> CanonicalSensitivity:
        run_timestamp = target - timedelta(minutes=10)
        base_rrp = 50.0
        return CanonicalSensitivity(
            product=Product.P5,
            run_id=f"P5-{target:%Y%m%d%H%M}",
            run_timestamp=run_timestamp,
            target_datetime=target,
            region_id=self.config.region_id,
            intervention=0,
            period_id=None,
            available_at=target - timedelta(minutes=5),
            availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
            scenario_prices=tuple(
                CanonicalScenarioPrice(
                    scenario_id=scenario_id,
                    price_per_mwh=base_rrp + shock * 0.02,
                    source=_pointer(
                        "P5MIN_PRICESENSITIVITIES",
                        self.day,
                        row,
                        f"RRP{scenario_id}",
                    ),
                )
                for scenario_id, shock in REGIONAL_SHOCKS[self.config.region_id][Product.P5].items()
            ),
        )

    def _p5_base(self, target, row: int) -> CanonicalRegionalBase:
        return CanonicalRegionalBase(
            product=Product.P5,
            run_id=f"P5-{target:%Y%m%d%H%M}",
            run_timestamp=target - timedelta(minutes=10),
            target_datetime=target,
            region_id=self.config.region_id,
            intervention=0,
            period_id=None,
            total_demand_mw=9000.0,
            dispatchable_load_mw=10.0,
            base_rrp_per_mwh=50.0,
            requirement_source=_pointer(
                "P5MIN_REGIONSOLUTION", self.day, row, "TOTALDEMAND+DISPATCHABLELOAD"
            ),
            rrp_source=_pointer("P5MIN_REGIONSOLUTION", self.day, row, "RRP"),
        )

    def _p30_sensitivity(self, target, row: int) -> CanonicalSensitivity:
        base_rrp = 40.0
        return CanonicalSensitivity(
            product=Product.P30,
            run_id=f"P30-{target:%Y%m%d%H%M}",
            run_timestamp=target - timedelta(minutes=10),
            target_datetime=target,
            region_id=self.config.region_id,
            intervention=0,
            period_id="1",
            available_at=target - timedelta(minutes=10),
            availability_basis=AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP,
            scenario_prices=tuple(
                CanonicalScenarioPrice(
                    scenario_id=scenario_id,
                    price_per_mwh=base_rrp + shock * 0.01,
                    source=_pointer(
                        "PREDISPATCHPRICESENSITIVITIES",
                        self.day,
                        row,
                        f"RRPEEP{scenario_id}",
                    ),
                )
                for scenario_id, shock in REGIONAL_SHOCKS[self.config.region_id][
                    Product.P30
                ].items()
            ),
        )

    def _p30_base(self, target, row: int, *, include_requirement: bool) -> PartialP30Base:
        table = "PREDISPATCHREGIONSUM" if include_requirement else "PREDISPATCHPRICE"
        return PartialP30Base(
            run_id=f"P30-{target:%Y%m%d%H%M}",
            run_timestamp=target - timedelta(minutes=10),
            target_datetime=target,
            region_id=self.config.region_id,
            intervention=0,
            period_id="1",
            total_demand_mw=8950.0 if include_requirement else None,
            dispatchable_load_mw=5.0 if include_requirement else None,
            base_rrp_per_mwh=None if include_requirement else 40.0,
            source=_pointer(
                table,
                self.day,
                row,
                "TOTALDEMAND+DISPATCHABLELOAD" if include_requirement else "RRP",
            ),
        )


def _builder(
    config: AppConfig,
    sources: OfflineCanonicalSources,
    *,
    progress=None,
    free_bytes: int = 2**30,
) -> tuple[DayBuilder, SQLiteStore]:
    store = SQLiteStore(config.database_path)
    return (
        DayBuilder(
            config,
            store=store,
            catalog=sources.catalog,
            downloader=sources.downloader,
            scanner=sources.scanner,
            size_probe=sources.size_probe,
            free_space=lambda _path: free_bytes,
            progress=progress,
        ),
        store,
    )


def test_full_day_build_is_auditable_idempotent_and_offline(tmp_path: Path) -> None:
    day = date(2026, 6, 1)
    config = _config(tmp_path)
    sources = OfflineCanonicalSources(config, day)
    progress: list[str] = []
    builder, store = _builder(config, sources, progress=progress.append)

    result = builder.build_day(day)

    assert result.status is BuildStatus.SUCCESS
    assert result.delivery_date == day
    assert (result.derived_source_start, result.derived_source_end) == (
        day - timedelta(days=1),
        day,
    )
    assert result.source_file_count == 9
    assert result.source_member_count == 9
    assert result.source_record_count == 591
    assert result.target_count == 288
    assert result.p5_vintage_count == 288
    assert result.p30_vintage_count == 1
    assert result.native_point_count == 1160
    assert result.as_of_state_count == 289
    assert result.composite_available_count == 1
    assert result.fusion_failure_count == 288
    assert result.warning_count == 3
    assert result.rejection_count == 2
    assert result.database_path == config.database_path.resolve()
    assert result.manifest_path == (config.manifest_path / f"{day}.manifest.json").resolve()
    assert sources.retrieval_count == 9
    assert sources.scan_count == 9
    assert sources.size_probe_requests == 9

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["build_status"] == BuildStatus.SUCCESS.value
    assert manifest["nem_timezone"] == "NEM time (fixed AEST / UTC+10)"
    assert manifest["candidate_source_coverage"]["source_start"] == "2026-05-31"
    assert manifest["candidate_source_coverage"]["source_end"] == "2026-06-01"
    assert manifest["download_preflight"] == {
        "free_bytes": 2**30,
        "minimum_working_reserve_bytes": 64 * 1024 * 1024,
        "missing_compressed_bytes": 9 * 256,
    }
    assert len(manifest["sources"]) == 9
    assert all(len(source["sha256"]) == 64 for source in manifest["sources"])
    assert len(manifest["target_source_coverage"]) == 288
    assert manifest["target_source_coverage"][0]["P5"]["vintage_count"] == 1
    assert manifest["target_source_coverage"][0]["P30"]["vintage_count"] == 0
    assert manifest["target_source_coverage"][5]["P30"]["vintage_count"] == 1
    assert manifest["rejection_counts"] == {"total": 2}
    assert {warning["code"] for warning in manifest["warnings"]} == {
        "INVALID_NUMERIC_SOURCE_VALUE",
        "P5_LASTCHANGED_PROXY",
        "P5_BASE_PUBLICATION_CROSSCHECK_NOT_RETAINED",
    }
    assert manifest["audit_counts"] == [
        {
            "actual": 288,
            "difference": 0,
            "expected": 288,
            "explanation": (
                "Every target should have at least one native vintage after a full build"
            ),
            "matches": True,
            "name": "delivery targets",
        },
        {
            "actual": 0,
            "difference": 0,
            "expected": 0,
            "explanation": "matched",
            "matches": True,
            "name": "timing rejects",
        },
    ]

    counts = store.table_counts()
    assert counts["source_file"] == 9
    assert counts["scenario_offset"] == 10
    assert counts["curve_vintage"] == 289
    assert counts["curve_point"] == 1160
    assert counts["asof_state"] == 289
    assert counts["derived_curve"] == 289
    assert counts["derived_point"] == 9
    assert counts["build_warning"] == 3
    assert counts["source_rejection"] == 1
    assert store.integrity_report().ok

    assert store.available_delivery_days() == (day,)

    half_hour_target = nem_datetime(day) + timedelta(minutes=30)
    half_hour_states = store.asof_states_for_target(half_hour_target)
    assert len(half_hour_states) == 2
    assert half_hour_states[0].latest_p5_vintage_id is None
    assert half_hour_states[1].latest_p5_vintage_id is not None
    assert half_hour_states[0].latest_p30_vintage_id == half_hour_states[1].latest_p30_vintage_id
    assert any(message.startswith("Building delivery day 2026-06-01") for message in progress)
    assert any(message.startswith("Parsing OFFICIAL_") for message in progress)
    assert progress[-1] == "Phase 16/16: build marked successful after integrity checks."

    core_before = {
        table: counts[table]
        for table in (
            "source_file",
            "scenario_offset",
            "curve_vintage",
            "curve_point",
            "asof_state",
            "derived_curve",
            "derived_point",
            "derived_point_source",
        )
    }
    rerun = builder.build_day(day)
    core_after = store.table_counts()
    assert rerun.status is BuildStatus.SUCCESS
    assert rerun == replace(result, summary=rerun.summary)
    assert {table: core_after[table] for table in core_before} == core_before
    assert core_after["build_run"] == 2
    assert sources.download_requests == 18
    assert sources.retrieval_count == 9
    assert sources.size_probe_requests == 9
    assert sources.expected_checksums[:9] == [None] * 9
    assert all(checksum is not None for checksum in sources.expected_checksums[9:])
    assert store.integrity_report().ok


def test_qld_build_uses_region_mapping_manifest_and_database_partition(
    tmp_path: Path,
) -> None:
    day = date(2026, 6, 1)
    config = _config(tmp_path, region_id="QLD1")
    sources = OfflineCanonicalSources(config, day)
    builder, store = _builder(config, sources)

    result = builder.build_day(day)

    assert result.status is BuildStatus.SUCCESS
    assert result.region_id == "QLD1"
    assert result.manifest_path == (config.manifest_path / f"{day}.QLD1.manifest.json").resolve()
    assert result.p5_vintage_count == 288
    assert result.p30_vintage_count == 1
    assert result.composite_available_count == 0
    assert result.fusion_failure_count == result.as_of_state_count
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["region"] == "QLD1"
    assert manifest["database_schema_version"] == "2"
    assert not any(warning["code"] == "AUDIT_MISMATCH" for warning in manifest["warnings"])
    with store.connection(read_only=True) as connection:
        assert {
            str(row[0])
            for row in connection.execute("SELECT DISTINCT region_id FROM curve_vintage")
        } == {"QLD1"}
        p5_shocks = {
            float(row[0])
            for row in connection.execute(
                """
                SELECT DISTINCT point.delta_mw
                FROM curve_point point
                JOIN curve_vintage vintage USING (vintage_id)
                WHERE vintage.region_id = 'QLD1' AND vintage.product = 'P5'
                  AND point.is_base = 0
                """
            )
        }
    assert p5_shocks == {-150.0, 150.0, 300.0}
    assert store.available_delivery_days(region_id="QLD1") == (day,)
    assert store.available_delivery_days(region_id="NSW1") == ()
    assert store.integrity_report().ok


def test_missing_exact_p5_base_is_retained_as_a_failed_native_vintage(
    tmp_path: Path,
) -> None:
    day = date(2026, 6, 6)
    config = _config(tmp_path)
    sources = OfflineCanonicalSources(config, day)

    def scanner(artifact: SourceArtifact, **kwargs: object) -> CanonicalArtifactScan:
        scan = sources.scanner(artifact, **kwargs)
        if artifact.source_table == "P5MIN_REGIONSOLUTION":
            return replace(scan, p5_bases=scan.p5_bases[1:])
        return scan

    store = SQLiteStore(config.database_path)
    result = DayBuilder(
        config,
        store=store,
        catalog=sources.catalog,
        downloader=sources.downloader,
        scanner=scanner,
        size_probe=sources.size_probe,
        free_space=lambda _path: 2**30,
    ).build_day(day)

    assert result.status is BuildStatus.SUCCESS
    first_target = nem_datetime(day) + timedelta(minutes=5)
    with store.connection(read_only=True) as connection:
        row = connection.execute(
            """
            SELECT vintage_id FROM curve_vintage
            WHERE product = 'P5' AND target_datetime = ?
            """,
            (first_target.isoformat(timespec="seconds"),),
        ).fetchone()
    assert row is not None
    curve = store.load_native_curve(int(row["vintage_id"]))
    assert curve.quality_status is CurveQualityStatus.FAILED
    assert curve.base_requirement_mw is None
    assert curve.base_rrp_per_mwh is None
    assert curve.points == ()
    assert curve.unavailable_reason is not None
    assert "missing exact P5 base record" in curve.unavailable_reason
    assert store.available_delivery_days() == (day,)


def test_complete_retained_manifest_supports_offline_catalog_rerun(
    tmp_path: Path,
) -> None:
    day = date(2026, 6, 4)
    config = _config(tmp_path)
    sources = OfflineCanonicalSources(config, day)
    builder, store = _builder(config, sources)
    assert builder.build_day(day).status is BuildStatus.SUCCESS

    def unavailable_catalog(_day: date, _config: AppConfig) -> CatalogResult:
        raise SourceDiscoveryError("official catalog unavailable in offline test")

    def forbidden_probe(_artifact: SourceArtifact, _config: AppConfig) -> int:
        raise AssertionError("retained artifact size must avoid an HTTP HEAD probe")

    offline_builder = DayBuilder(
        config,
        store=store,
        catalog=unavailable_catalog,
        downloader=sources.downloader,
        scanner=sources.scanner,
        size_probe=forbidden_probe,
        free_space=lambda _path: 2**30,
    )
    result = offline_builder.build_day(day)

    assert result.status is BuildStatus.SUCCESS
    assert result.warning_count == 4
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["catalog_basis"] == "retained_manifest_offline"
    assert "OFFLINE_CATALOG_REUSE" in {warning["code"] for warning in manifest["warnings"]}
    assert all(checksum is not None for checksum in sources.expected_checksums[-9:])
    assert store.integrity_report().ok


def test_incomplete_retained_cache_does_not_mask_catalog_failure(
    tmp_path: Path,
) -> None:
    day = date(2026, 6, 5)
    config = _config(tmp_path)
    sources = OfflineCanonicalSources(config, day)
    builder, store = _builder(config, sources)
    assert builder.build_day(day).status is BuildStatus.SUCCESS
    sources.artifacts[0].local_path.unlink()
    download_requests = sources.download_requests

    def unavailable_catalog(_day: date, _config: AppConfig) -> CatalogResult:
        raise SourceDiscoveryError("official catalog unavailable in offline test")

    offline_builder = DayBuilder(
        config,
        store=store,
        catalog=unavailable_catalog,
        downloader=sources.downloader,
        scanner=sources.scanner,
        size_probe=sources.size_probe,
        free_space=lambda _path: 2**30,
    )
    result = offline_builder.build_day(day)

    assert result.status is BuildStatus.FAILED
    assert "retained manifest catalog is incomplete" in result.summary
    assert sources.download_requests == download_requests
    assert store.available_delivery_days() == (day,)


def test_disk_preflight_failure_never_calls_downloader_and_records_failure(
    tmp_path: Path,
) -> None:
    day = date(2026, 6, 2)
    config = _config(tmp_path)
    sources = OfflineCanonicalSources(config, day)
    progress: list[str] = []
    builder, store = _builder(config, sources, progress=progress.append, free_bytes=0)

    result = builder.build_day(day)

    assert result.status is BuildStatus.FAILED
    assert result.target_count == 288
    assert "Insufficient disk space" in result.summary
    assert sources.download_requests == 0
    assert sources.scan_count == 0
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["build_status"] == BuildStatus.FAILED.value
    assert manifest["failure"]["type"] == "DownloadError"
    assert store.table_counts()["build_run"] == 1
    with store.connection(read_only=True) as connection:
        row = connection.execute("SELECT status, summary FROM build_run").fetchone()
    assert row["status"] == BuildStatus.FAILED.value
    assert "Insufficient disk space" in row["summary"]
    assert store.available_delivery_days() == ()
    assert progress[-1].startswith("Build failed: DownloadError")


def test_keyboard_interrupt_marks_running_build_failed_before_reraising(
    tmp_path: Path,
) -> None:
    day = date(2026, 6, 3)
    config = _config(tmp_path)
    sources = OfflineCanonicalSources(config, day, interrupt_scan=True)
    builder, store = _builder(config, sources)

    with pytest.raises(KeyboardInterrupt):
        builder.build_day(day)

    manifest_path = config.manifest_path / f"{day}.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["build_status"] == BuildStatus.FAILED.value
    assert manifest["failure"] == {
        "message": "Build interrupted by user",
        "type": "KeyboardInterrupt",
    }
    with store.connection(read_only=True) as connection:
        row = connection.execute("SELECT status, finished_at, summary FROM build_run").fetchone()
    assert row["status"] == BuildStatus.FAILED.value
    assert row["finished_at"] is not None
    assert row["summary"] == "Build interrupted by user"
    assert store.available_delivery_days() == ()
