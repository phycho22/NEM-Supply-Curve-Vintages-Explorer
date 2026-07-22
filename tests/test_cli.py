"""CLI contracts over the same service used by the checked fixture."""

from __future__ import annotations

import json
from datetime import date
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from nem_curve_explorer import cli
from nem_curve_explorer.config import SUPPORTED_REGION_IDS, load_config, parse_nem_datetime
from nem_curve_explorer.models import BuildResult, BuildStatus

if TYPE_CHECKING:
    from conftest import Checked1230Database


def _patch_service(monkeypatch: pytest.MonkeyPatch, context: Checked1230Database) -> None:
    monkeypatch.setattr(cli, "load_config", lambda _path: object())
    monkeypatch.setattr(cli, "_configure_logging", lambda _config: None)
    monkeypatch.setattr(cli, "_service", lambda _config: context.service)


def test_no_subcommand_prints_help_and_exits_normally() -> None:
    stdout = StringIO()
    assert cli.main([], stdout=stdout) == cli.EXIT_OK
    text = stdout.getvalue()
    assert all(command in text for command in ("build-day", "inspect-curve", "ui"))
    assert "regional price-response curve" in text


@pytest.mark.parametrize("command", ("build-day", "inspect-curve", "ui"))
def test_each_command_exposes_the_supported_region_choice(command: str) -> None:
    parser = cli.build_parser()
    arguments = {
        "build-day": ["build-day", "2026-01-10", "--region", "qld1"],
        "inspect-curve": [
            "inspect-curve",
            "--target",
            "2026-01-10 12:30",
            "--as-of",
            "2026-01-10 12:00",
            "--region",
            "qld1",
        ],
        "ui": ["ui", "--region", "qld1"],
    }
    parsed = parser.parse_args(arguments[command])
    assert parsed.region == "QLD1"
    assert tuple(parser.parse_args(arguments[item]).region for item in arguments) == (
        "QLD1",
        "QLD1",
        "QLD1",
    )
    assert "NSW1" in SUPPORTED_REGION_IDS


def test_inspect_region_override_selects_region_specific_service(
    monkeypatch: pytest.MonkeyPatch,
    checked_1230_database: Checked1230Database,
) -> None:
    configured = load_config()
    seen: list[str] = []

    monkeypatch.setattr(cli, "load_config", lambda _path: configured)
    monkeypatch.setattr(cli, "_configure_logging", lambda _config: None)

    def service_for_region(config: object) -> object:
        seen.append(config.region_id)  # type: ignore[attr-defined]
        return checked_1230_database.service

    monkeypatch.setattr(cli, "_service", service_for_region)
    result = cli.main(
        [
            "inspect-curve",
            "--target",
            "2026-01-10 12:30",
            "--as-of",
            "2026-01-10 12:00",
            "--region",
            "VIC1",
        ],
        stdout=StringIO(),
    )
    assert result == cli.EXIT_OK
    assert seen == ["VIC1"]


def test_ui_region_session_factory_constructs_region_bound_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nem_curve_explorer.ui import app

    config = load_config().with_region("QLD1")
    built_for: list[str] = []
    initialized: list[Path] = []
    launched: dict[str, object] = {}

    class Store:
        def __init__(self, path: Path) -> None:
            self.path = path

        def initialize(self) -> None:
            initialized.append(self.path)

    class Service:
        def __init__(self, store: Store, *, region_id: str) -> None:
            self.store = store
            self.region_id = region_id

    class Builder:
        def __init__(self, region_config: object) -> None:
            self.region_id = region_config.region_id  # type: ignore[attr-defined]
            built_for.append(self.region_id)

        def build_day(self, _delivery_date: date) -> None:
            return None

    def launch(
        service: Service,
        build_day: object,
        default_delivery_date: date,
        *,
        region_session_factory: object,
        default_region_id: str,
    ) -> None:
        launched.update(
            service=service,
            build_day=build_day,
            delivery_date=default_delivery_date,
            default_region_id=default_region_id,
        )
        session = region_session_factory("TAS1")  # type: ignore[operator]
        launched["switched_service"] = session.service

    monkeypatch.setattr(cli, "SQLiteStore", Store)
    monkeypatch.setattr(cli, "CurveService", Service)
    monkeypatch.setattr(cli, "DayBuilder", Builder)
    monkeypatch.setattr(app, "launch_ui", launch)

    assert cli._run_ui(config) == cli.EXIT_OK
    assert launched["default_region_id"] == "QLD1"
    assert launched["service"].region_id == "QLD1"  # type: ignore[union-attr]
    assert launched["switched_service"].region_id == "TAS1"  # type: ignore[union-attr]
    assert built_for == ["QLD1", "TAS1"]
    assert initialized == [config.database_path, config.database_path]


def test_inspect_text_uses_same_checked_service_bundle(
    monkeypatch: pytest.MonkeyPatch, checked_1230_database: Checked1230Database
) -> None:
    _patch_service(monkeypatch, checked_1230_database)
    stdout = StringIO()
    target, as_of = "2026-01-10 12:30", "2026-01-10 12:29:59"
    result = cli.main(["inspect-curve", "--target", target, "--as-of", as_of], stdout=stdout)
    direct = checked_1230_database.service.get_curve_bundle(
        parse_nem_datetime(target), parse_nem_datetime(as_of)
    )
    text = stdout.getvalue()
    assert result == cli.EXIT_OK
    assert direct.composite_curve.status.value in text
    assert direct.composite_curve.method_version in text
    assert direct.p5_selection.available_at.isoformat() in text
    assert direct.p30_selection.available_at.isoformat() in text
    assert f"-200={direct.diagnostics.p5_p30_gap_minus_200!r}" in text
    assert "P5 observed points" in text and "P30 observed points" in text
    assert "Composite derived points" in text
    assert "not a generator bid stack" in text


def test_inspect_json_serializes_the_same_bundle_without_an_alternate_path(
    monkeypatch: pytest.MonkeyPatch, checked_1230_database: Checked1230Database
) -> None:
    _patch_service(monkeypatch, checked_1230_database)
    stdout = StringIO()
    target, as_of = "2026-01-10 12:30", "2026-01-10 12:00"
    result = cli.main(
        ["inspect-curve", "--target", target, "--as-of", as_of, "--json"],
        stdout=stdout,
    )
    direct = checked_1230_database.service.get_curve_bundle(
        parse_nem_datetime(target), parse_nem_datetime(as_of)
    )
    assert result == cli.EXIT_OK
    assert json.loads(stdout.getvalue()) == cli._primitive(direct)


def test_missing_exact_state_returns_data_unavailable_exit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    checked_1230_database: Checked1230Database,
) -> None:
    _patch_service(monkeypatch, checked_1230_database)
    result = cli.main(
        [
            "inspect-curve",
            "--target",
            "2026-01-10 12:30",
            "--as-of",
            "2026-01-10 12:01",
        ],
        stdout=StringIO(),
    )
    assert result == cli.EXIT_DATA_UNAVAILABLE
    assert "No exact as-of state" in capsys.readouterr().err


def test_build_day_parses_date_and_failed_result_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = BuildResult(
        delivery_date=date(2026, 1, 10),
        region_id="NSW1",
        derived_source_start=date(2026, 1, 9),
        derived_source_end=date(2026, 1, 10),
        source_file_count=0,
        source_member_count=0,
        source_record_count=0,
        target_count=288,
        p5_vintage_count=0,
        p30_vintage_count=0,
        native_point_count=0,
        as_of_state_count=0,
        composite_available_count=0,
        fusion_failure_count=0,
        warning_count=1,
        rejection_count=0,
        manifest_path=Path("data/manifests/2026-01-10.manifest.json"),
        database_path=Path("data/processed/nem_curve_explorer.sqlite3"),
        status=BuildStatus.FAILED,
        summary="official source unavailable",
    )
    seen: list[str] = []

    class FailedBuilder:
        def __init__(self, _config: object, *, progress: object) -> None:
            assert callable(progress)

        def build_day(self, delivery_date: str) -> BuildResult:
            seen.append(delivery_date)
            return failed

    monkeypatch.setattr(cli, "load_config", lambda _path: object())
    monkeypatch.setattr(cli, "_configure_logging", lambda _config: None)
    monkeypatch.setattr(cli, "DayBuilder", FailedBuilder)
    stdout = StringIO()
    result = cli.main(["build-day", "2026-01-10", "--json"], stdout=stdout)
    payload = json.loads(stdout.getvalue())
    assert result == cli.EXIT_OPERATIONAL_FAILURE
    assert seen == ["2026-01-10"]
    assert payload["status"] == "FAILED"
    assert payload["target_count"] == 288
    assert payload["summary"] == "official source unavailable"
