"""Argparse command line using the same builder and curve service as Tkinter."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import TextIO

from nem_curve_explorer.config import (
    SUPPORTED_REGION_IDS,
    AppConfig,
    ConfigurationError,
    load_config,
    parse_nem_datetime,
)
from nem_curve_explorer.curves.service import CurveService, CurveServiceError
from nem_curve_explorer.models import BuildResult, BuildStatus, CurveBundle, NativeCurve
from nem_curve_explorer.pipeline.build_day import DayBuilder
from nem_curve_explorer.storage.sqlite_store import SQLiteStore

EXIT_OK = 0
EXIT_OPERATIONAL_FAILURE = 1
EXIT_USAGE = 2
EXIT_DATA_UNAVAILABLE = 3


def _primitive(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _primitive(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, tuple):
        return [_primitive(item) for item in value]
    if isinstance(value, list):
        return [_primitive(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _primitive(item) for key, item in value.items()}
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nem-curve-explorer",
        description="Build and inspect historical NEM regional price-response curve vintages.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="configuration JSON (or set NEM_CURVE_EXPLORER_CONFIG)",
    )
    commands = parser.add_subparsers(dest="command")

    build = commands.add_parser("build-day", help="download and build one NEM delivery day")
    build.add_argument("delivery_date", help="YYYY-MM-DD")
    build.add_argument(
        "--region",
        type=str.upper,
        choices=SUPPORTED_REGION_IDS,
        help="NEM region (default: region_id from configuration; ACT uses NSW1)",
    )
    build.add_argument("--json", action="store_true", help="emit machine-readable BuildResult")

    inspect = commands.add_parser("inspect-curve", help="inspect one exact persisted as-of state")
    inspect.add_argument("--target", required=True, help="fixed NEM target, e.g. 2026-01-10 12:30")
    inspect.add_argument("--as-of", required=True, help="exact persisted NEM as-of state")
    inspect.add_argument(
        "--region",
        type=str.upper,
        choices=SUPPORTED_REGION_IDS,
        help="NEM region (default: region_id from configuration; ACT uses NSW1)",
    )
    inspect.add_argument("--json", action="store_true", help="emit machine-readable CurveBundle")
    inspect.add_argument("--plot", action="store_true", help="show one Matplotlib absolute plot")

    ui = commands.add_parser("ui", help="open the Tkinter launcher without rebuilding")
    ui.add_argument(
        "--region",
        type=str.upper,
        choices=SUPPORTED_REGION_IDS,
        help="initial NEM region (default: region_id from configuration; ACT uses NSW1)",
    )
    return parser


def _configure_logging(config: AppConfig) -> None:
    config.log_path.mkdir(parents=True, exist_ok=True)
    log_file = config.log_path / "nem_curve_explorer.log"
    root = logging.getLogger()
    if not any(
        isinstance(handler, logging.FileHandler)
        and Path(handler.baseFilename).resolve() == log_file.resolve()
        for handler in root.handlers
    ):
        handler = logging.FileHandler(log_file, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    root.setLevel(logging.INFO)


def _selection_line(name: str, selection: object) -> str:
    status = selection.availability_status.value
    if selection.available_at is None:
        return f"{name}: {status} — {selection.unavailable_reason}"
    age = (
        "unknown"
        if selection.source_age_seconds is None
        else f"{selection.source_age_seconds / 60:.2f} minutes"
    )
    return (
        f"{name}: {status}; source={selection.available_at.isoformat()} "
        f"basis={selection.availability_basis.value}; run={selection.run_id}; age={age}"
    )


def _native_table(name: str, curve: NativeCurve | None) -> list[str]:
    if curve is None:
        return []
    lines = [
        f"{name} points (quality={curve.quality_status.value}, support={curve.support_mw}):",
        "  shock_MW  requirement_MW  price_$/MWh  relative_$/MWh  origin  point_id",
    ]
    lines.extend(
        "  "
        f"{point.shock_mw:8.1f}  {point.absolute_requirement_mw:14.6f}  "
        f"{point.price_per_mwh:11.6f}  {point.relative_price_per_mwh:14.6f}  "
        f"{point.origin.value}  {point.point_id}"
        for point in curve.points
    )
    return lines


def format_bundle(bundle: CurveBundle) -> str:
    lines = [
        f"{bundle.region_id} regional price-response curve bundle (not a generator bid stack)",
        f"Region: {bundle.region_id}",
        f"Target: {bundle.target_datetime.isoformat()}",
        f"As-of: {bundle.as_of_datetime.isoformat()}",
        f"Minutes to target: {bundle.minutes_to_target:.4f}",
        f"Native P30 target compatible: {bundle.target_p30_compatible}",
        _selection_line("P5", bundle.p5_selection),
        _selection_line("P30", bundle.p30_selection),
        (
            f"Composite: {bundle.composite_curve.status.value}; method="
            f"{bundle.composite_curve.method_version}; reason="
            f"{bundle.composite_curve.failure_reason or 'available (uncalibrated)'}"
        ),
        (
            "Common-shock gaps: "
            f"-200={bundle.diagnostics.p5_p30_gap_minus_200!r}, "
            f"+200={bundle.diagnostics.p5_p30_gap_plus_200!r} $/MWh"
        ),
    ]
    lines.extend(_native_table("P5 observed", bundle.p5_curve))
    lines.extend(_native_table("P30 observed", bundle.p30_curve))
    if bundle.composite_curve.points:
        lines.extend(
            (
                "Composite derived points:",
                "  shock_MW  requirement_MW  price_$/MWh  relative_$/MWh  origin  source_point_ids",
            )
        )
        for point in bundle.composite_curve.points:
            source_ids = ",".join(str(item.native_point_id) for item in point.source_points)
            lines.append(
                "  "
                f"{point.shock_mw:8.1f}  {point.absolute_requirement_mw:14.6f}  "
                f"{point.absolute_price_per_mwh:11.6f}  "
                f"{point.relative_price_per_mwh:14.6f}  {point.origin.value}  {source_ids}"
            )
    for warning in bundle.diagnostics.timing_warnings:
        lines.append(f"Timing warning: {warning}")
    for message in bundle.diagnostics.source_quality_messages:
        lines.append(f"Source-quality warning: {message}")
    return "\n".join(lines)


def format_build_result(result: BuildResult) -> str:
    return "\n".join(
        (
            f"Build status: {result.status.value}",
            f"Delivery day / region: {result.delivery_date} / {result.region_id}",
            "Derived source coverage: "
            f"{result.derived_source_start} to {result.derived_source_end}",
            f"Sources: {result.source_file_count} archives, {result.source_member_count} members, "
            f"{result.source_record_count} records",
            f"Targets/vintages/points: {result.target_count} targets, "
            f"{result.p5_vintage_count} P5, {result.p30_vintage_count} P30, "
            f"{result.native_point_count} native points",
            f"As-of/composite: {result.as_of_state_count} states, "
            f"{result.composite_available_count} available, "
            f"{result.fusion_failure_count} unavailable",
            f"Warnings/rejections: {result.warning_count} / {result.rejection_count}",
            f"Manifest: {result.manifest_path}",
            f"Database: {result.database_path}",
            f"Summary: {result.summary}",
        )
    )


def _plot_bundle(bundle: CurveBundle) -> None:
    try:
        import matplotlib.pyplot as plt
    except ImportError as exc:  # pragma: no cover - depends on optional GUI environment
        raise RuntimeError(f"Matplotlib is unavailable: {exc}") from exc
    figure, axis = plt.subplots()
    series = (
        (bundle.p5_curve, "P5 observed", "o-"),
        (bundle.p30_curve, "P30 observed", "s--"),
    )
    for curve, label, style in series:
        if curve is not None:
            axis.plot(
                [point.absolute_requirement_mw for point in curve.points],
                [point.price_per_mwh for point in curve.points],
                style,
                label=label,
            )
    if bundle.composite_curve.points:
        axis.plot(
            [point.absolute_requirement_mw for point in bundle.composite_curve.points],
            [point.absolute_price_per_mwh for point in bundle.composite_curve.points],
            "^:",
            label="Composite derived",
        )
    axis.set_xlabel(f"Forecast {bundle.region_id} regional requirement under scenario (MW)")
    axis.set_ylabel(f"Forecast {bundle.region_id} regional price ($/MWh)")
    axis.grid(True)
    axis.legend()
    figure.tight_layout()
    plt.show()


def _run_build(args: argparse.Namespace, config: AppConfig, stdout: TextIO) -> int:
    def progress(message: str) -> None:
        print(message, file=sys.stderr)

    result = DayBuilder(config, progress=progress).build_day(args.delivery_date)
    if args.json:
        print(json.dumps(_primitive(result), indent=2, sort_keys=True), file=stdout)
    else:
        print(format_build_result(result), file=stdout)
    return EXIT_OK if result.status is BuildStatus.SUCCESS else EXIT_OPERATIONAL_FAILURE


def _service(config: AppConfig) -> CurveService:
    if not config.database_path.is_file():
        raise FileNotFoundError(
            f"Processed database does not exist: {config.database_path}; run build-day first"
        )
    return CurveService(SQLiteStore(config.database_path), region_id=config.region_id)


def _run_inspect(args: argparse.Namespace, config: AppConfig, stdout: TextIO) -> int:
    service = _service(config)
    bundle = service.get_curve_bundle(
        parse_nem_datetime(args.target), parse_nem_datetime(args.as_of)
    )
    if args.json:
        print(json.dumps(_primitive(bundle), indent=2, sort_keys=True), file=stdout)
    else:
        print(format_bundle(bundle), file=stdout)
    if args.plot:
        _plot_bundle(bundle)
    return EXIT_OK


def _run_ui(config: AppConfig) -> int:
    from nem_curve_explorer.ui.app import RegionSession, launch_ui

    def session_for_region(region_id: str) -> RegionSession:
        region_config = config.with_region(region_id)
        store = SQLiteStore(region_config.database_path)
        # Initialization is idempotent and also applies supported schema
        # migrations before a region-bound service starts reading the store.
        store.initialize()
        service = CurveService(store, region_id=region_config.region_id)
        builder = DayBuilder(region_config)
        return RegionSession(service=service, build_day=builder.build_day)

    initial = session_for_region(config.region_id)
    launch_ui(
        initial.service,
        initial.build_day,
        config.default_delivery_date,
        region_session_factory=session_for_region,
        default_region_id=config.region_id,
    )
    return EXIT_OK


def main(argv: list[str] | None = None, *, stdout: TextIO | None = None) -> int:
    output = stdout or sys.stdout
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(output)
        return EXIT_OK
    try:
        config = load_config(args.config)
        if args.region is not None:
            config = config.with_region(args.region)
        _configure_logging(config)
        if args.command == "build-day":
            return _run_build(args, config, output)
        if args.command == "inspect-curve":
            return _run_inspect(args, config, output)
        if args.command == "ui":
            return _run_ui(config)
        parser.error(f"unknown command {args.command!r}")
    except (ConfigurationError, ValueError, FileNotFoundError, CurveServiceError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_DATA_UNAVAILABLE
    except (OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_OPERATIONAL_FAILURE
    return EXIT_USAGE
