from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = REPOSITORY_ROOT / "Launch NEM Curve Vintage Explorer.cmd"
SETUP = REPOSITORY_ROOT / "Setup NEM Curve Vintage Explorer.cmd"


def test_only_nem_named_public_launch_scripts_are_present() -> None:
    assert LAUNCHER.is_file()
    assert SETUP.is_file()
    assert not (REPOSITORY_ROOT / "Launch NSW Curve Vintage Explorer.cmd").exists()
    assert not (REPOSITORY_ROOT / "Setup NSW Curve Vintage Explorer.cmd").exists()


def test_launcher_is_location_relative_and_uses_windowless_python() -> None:
    source = LAUNCHER.read_text(encoding="utf-8")
    lowered = source.lower()

    assert 'set "app_root=%~dp0"' in lowered
    assert ".venv\\scripts\\pythonw.exe" in lowered
    assert 'start "nem curve vintage explorer"' in lowered
    assert '-m nem_curve_explorer --config "%app_config%" ui' in lowered
    assert "d:\\" not in lowered
    assert "c:\\users\\" not in lowered


def test_launcher_checks_environment_before_starting_ui() -> None:
    source = LAUNCHER.read_text(encoding="utf-8").lower()

    preflight_position = source.index(
        '"%app_python%" -c "import matplotlib, nem_curve_explorer, tkinter"'
    )
    launch_position = source.index('start "nem curve vintage explorer"')
    assert preflight_position < launch_position
    assert "setup nem curve vintage explorer.cmd" in source
    assert "pause" in source


@pytest.mark.skipif(os.name != "nt", reason="executes the Windows command interpreter")
def test_launcher_missing_environment_has_readable_failure(tmp_path: Path) -> None:
    isolated_launcher = tmp_path / LAUNCHER.name
    shutil.copyfile(LAUNCHER, isolated_launcher)

    result = subprocess.run(
        ["cmd.exe", "/d", "/c", str(isolated_launcher)],
        input="\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 1
    assert "is not set up yet" in result.stdout
    assert "Setup NEM Curve Vintage Explorer.cmd" in result.stdout


def test_setup_script_creates_local_editable_environment() -> None:
    source = SETUP.read_text(encoding="utf-8")
    lowered = source.lower()

    assert 'pushd "%~dp0"' in lowered
    assert "-m venv .venv" in lowered
    assert '".venv\\scripts\\python.exe" -m pip install -e .' in lowered
    assert "python 3.12 or newer" in lowered
    assert "d:\\" not in lowered
    assert "c:\\users\\" not in lowered
