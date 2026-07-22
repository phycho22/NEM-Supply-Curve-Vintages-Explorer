"""Offline tests for immutable, checksummed AEMO source retrieval."""

from __future__ import annotations

import hashlib
import io
import urllib.error
import zipfile
from datetime import date
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from nem_curve_explorer.aemo import fetch
from nem_curve_explorer.aemo.fetch import (
    DownloadError,
    download_artifact,
    probe_content_length,
    sha256_file,
    validate_zip,
)
from nem_curve_explorer.config import AppConfig, SourceCatalogConfig
from nem_curve_explorer.models import AvailabilityBasis, Product, SourceArtifact


class FakeResponse(io.BytesIO):
    def __init__(
        self,
        payload: bytes,
        *,
        content_type: str = "application/zip",
        content_length: str | None = None,
    ) -> None:
        super().__init__(payload)
        headers = Message()
        headers["Content-Type"] = content_type
        if content_length is not None:
            headers["Content-Length"] = content_length
        self.headers = headers


def zip_bytes(members: dict[str, str | bytes] | None = None) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in (members or {"source.csv": "header\nvalue"}).items():
            archive.writestr(name, payload)
    return output.getvalue()


def config_for(tmp_path: Path, *, retries: int = 0, chunk_size: int = 7) -> AppConfig:
    data_dir = tmp_path / "data"
    return AppConfig(
        config_path=tmp_path / "config.json",
        region_id="NSW1",
        default_delivery_date=date(2026, 1, 10),
        data_dir=data_dir,
        database_path=data_dir / "processed" / "curves.sqlite3",
        raw_cache_path=data_dir / "raw",
        manifest_path=data_dir / "manifests",
        log_path=data_dir / "logs",
        source_catalog=SourceCatalogConfig(
            nemweb_base_url="https://nemweb.example.invalid",
            mmsdm_archive_url="https://nemweb.example.invalid/archive/",
        ),
        http_timeout_seconds=11,
        retry_count=retries,
        download_chunk_size=chunk_size,
    )


def artifact_for(config: AppConfig, *, name: str = "PUBLIC_SOURCE.zip") -> SourceArtifact:
    return SourceArtifact(
        url=f"https://nemweb.example.invalid/{name}",
        archive_name=name,
        local_path=config.raw_cache_path / "2026" / name,
        product=Product.P5,
        source_table="P5MIN_PRICESENSITIVITIES",
        historical_available_at=None,
        availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
    )


def install_response(
    monkeypatch: pytest.MonkeyPatch,
    response: FakeResponse,
    calls: list[tuple[Any, int]],
) -> None:
    def fake_urlopen(request: Any, *, timeout: int):
        calls.append((request, timeout))
        return response

    monkeypatch.setattr(fetch.urllib.request, "urlopen", fake_urlopen)


def test_sha256_file_reads_in_chunks(tmp_path: Path) -> None:
    path = tmp_path / "bytes.bin"
    path.write_bytes(b"abcdefghijk")

    assert sha256_file(path, chunk_size=3) == hashlib.sha256(b"abcdefghijk").hexdigest()


def test_successful_download_uses_part_file_checksums_and_atomic_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)
    artifact = artifact_for(config)
    payload = zip_bytes()
    calls: list[tuple[Any, int]] = []
    install_response(
        monkeypatch,
        FakeResponse(payload, content_length=str(len(payload))),
        calls,
    )
    progress: list[tuple[str, int, int | None, bool, bool]] = []

    def capture_progress(name: str, written: int, total: int | None) -> None:
        progress.append(
            (
                name,
                written,
                total,
                artifact.local_path.exists(),
                artifact.local_path.with_name(artifact.local_path.name + ".part").exists(),
            )
        )

    retained = download_artifact(artifact, config, progress=capture_progress)

    assert artifact.local_path.read_bytes() == payload
    assert not artifact.local_path.with_name(artifact.local_path.name + ".part").exists()
    assert retained.size == len(payload)
    assert retained.sha256 == hashlib.sha256(payload).hexdigest()
    assert retained.retrieved_at is not None
    assert retained.retrieved_at.isoformat().endswith("+10:00")
    assert len(calls) == 1
    request, timeout = calls[0]
    assert timeout == 11
    assert request.full_url == artifact.url
    assert request.get_header("User-agent") == fetch.USER_AGENT
    assert progress[-1][:3] == (artifact.archive_name, len(payload), len(payload))
    assert all(
        not destination_exists and part_exists for *_, destination_exists, part_exists in progress
    )


def test_existing_valid_cache_is_verified_without_network_or_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)
    artifact = artifact_for(config)
    payload = zip_bytes({"source.csv": "retained immutable bytes"})
    artifact.local_path.parent.mkdir(parents=True)
    artifact.local_path.write_bytes(payload)
    checksum = hashlib.sha256(payload).hexdigest()

    def forbidden_urlopen(*args: object, **kwargs: object) -> None:
        raise AssertionError("network must not be used for a retained source")

    monkeypatch.setattr(fetch.urllib.request, "urlopen", forbidden_urlopen)

    retained = download_artifact(artifact, config, expected_sha256=checksum)

    assert retained.sha256 == checksum
    assert retained.size == len(payload)
    assert artifact.local_path.read_bytes() == payload


def test_existing_cache_checksum_mismatch_is_not_repaired_or_redownloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)
    artifact = artifact_for(config)
    retained_bytes = zip_bytes({"source.csv": "unexpected retained bytes"})
    artifact.local_path.parent.mkdir(parents=True)
    artifact.local_path.write_bytes(retained_bytes)
    monkeypatch.setattr(
        fetch.urllib.request,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("immutable cache must not be overwritten"),
    )

    with pytest.raises(DownloadError, match="Immutable cache checksum mismatch"):
        download_artifact(artifact, config, expected_sha256="0" * 64)

    assert artifact.local_path.read_bytes() == retained_bytes


def test_existing_cache_must_still_be_a_valid_zip(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    artifact = artifact_for(config)
    artifact.local_path.parent.mkdir(parents=True)
    artifact.local_path.write_bytes(b"not a ZIP")
    checksum = hashlib.sha256(b"not a ZIP").hexdigest()

    with pytest.raises(DownloadError, match="Invalid or truncated ZIP"):
        download_artifact(artifact, config, expected_sha256=checksum)

    assert artifact.local_path.read_bytes() == b"not a ZIP"


def test_destination_must_remain_within_configured_raw_cache(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    escaped = artifact_for(config)
    escaped = SourceArtifact(
        url=escaped.url,
        archive_name=escaped.archive_name,
        local_path=tmp_path / "outside.zip",
        product=escaped.product,
        source_table=escaped.source_table,
        historical_available_at=escaped.historical_available_at,
        availability_basis=escaped.availability_basis,
    )

    with pytest.raises(DownloadError, match="escapes configured cache"):
        download_artifact(escaped, config)


@pytest.mark.parametrize(
    ("payload", "content_type", "content_length", "message"),
    [
        (b"<html>error</html>", "text/html", None, "Unexpected content type"),
        (zip_bytes(), "application/json", None, "Unexpected content type"),
        (b"plain non-ZIP bytes", "application/zip", None, "not a ZIP file"),
        (b"PK malformed ZIP bytes", "application/zip", None, "Invalid or truncated ZIP"),
        (zip_bytes(), "application/zip", "999999", "Truncated response"),
        (zip_bytes(), "application/zip", "not-an-integer", "invalid Content-Length"),
    ],
)
def test_bad_http_content_is_rejected_and_partial_file_is_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    content_type: str,
    content_length: str | None,
    message: str,
) -> None:
    config = config_for(tmp_path)
    artifact = artifact_for(config)
    calls: list[tuple[Any, int]] = []
    install_response(
        monkeypatch,
        FakeResponse(payload, content_type=content_type, content_length=content_length),
        calls,
    )

    with pytest.raises(DownloadError, match=message):
        download_artifact(artifact, config)

    assert not artifact.local_path.exists()
    assert not artifact.local_path.with_name(artifact.local_path.name + ".part").exists()


def test_expected_checksum_detects_changed_url_content_before_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)
    artifact = artifact_for(config)
    changed_payload = zip_bytes({"source.csv": "changed at the same official URL"})
    calls: list[tuple[Any, int]] = []
    install_response(monkeypatch, FakeResponse(changed_payload), calls)

    with pytest.raises(DownloadError, match="Official URL content changed"):
        download_artifact(artifact, config, expected_sha256="f" * 64)

    assert not artifact.local_path.exists()
    assert not artifact.local_path.with_name(artifact.local_path.name + ".part").exists()


def test_stale_part_is_removed_before_a_fresh_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)
    artifact = artifact_for(config)
    part = artifact.local_path.with_name(artifact.local_path.name + ".part")
    part.parent.mkdir(parents=True)
    part.write_bytes(b"stale partial response")
    payload = zip_bytes()
    calls: list[tuple[Any, int]] = []
    install_response(monkeypatch, FakeResponse(payload), calls)

    download_artifact(artifact, config)

    assert artifact.local_path.read_bytes() == payload
    assert not part.exists()


def test_transient_url_failure_retries_with_bounded_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path, retries=2)
    artifact = artifact_for(config)
    payload = zip_bytes()
    attempts = 0

    def flaky_urlopen(request: Any, *, timeout: int):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise urllib.error.URLError("temporary connection failure")
        return FakeResponse(payload)

    delays: list[int] = []
    monkeypatch.setattr(fetch.urllib.request, "urlopen", flaky_urlopen)
    monkeypatch.setattr(fetch.time, "sleep", delays.append)

    retained = download_artifact(artifact, config)

    assert retained.sha256 == hashlib.sha256(payload).hexdigest()
    assert attempts == 2
    assert delays == [1]


def test_head_probe_retries_transient_failure_with_bounded_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path, retries=2)
    artifact = artifact_for(config)
    attempts = 0
    delays: list[int] = []

    def flaky_urlopen(request: Any, *, timeout: int):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise urllib.error.URLError("temporary HEAD failure")
        return FakeResponse(b"", content_length="123")

    monkeypatch.setattr(fetch.urllib.request, "urlopen", flaky_urlopen)
    monkeypatch.setattr(fetch.time, "sleep", delays.append)

    assert probe_content_length(artifact, config) == 123
    assert attempts == 2
    assert delays == [1]


def test_non_transient_http_error_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path, retries=3)
    artifact = artifact_for(config)
    attempts = 0

    def missing_urlopen(request: Any, *, timeout: int):
        nonlocal attempts
        attempts += 1
        raise urllib.error.HTTPError(request.full_url, 404, "not found", Message(), None)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", missing_urlopen)
    monkeypatch.setattr(fetch.time, "sleep", lambda _: pytest.fail("404 must not be retried"))

    with pytest.raises(DownloadError, match="404"):
        download_artifact(artifact, config)

    assert attempts == 1


@pytest.mark.parametrize("unsafe_name", ["../escape.csv", "/absolute.csv", "C:/escape.csv"])
def test_validate_zip_rejects_unsafe_outer_paths(tmp_path: Path, unsafe_name: str) -> None:
    path = tmp_path / "unsafe.zip"
    path.write_bytes(zip_bytes({unsafe_name: "source"}))

    with pytest.raises(DownloadError, match="Unsafe ZIP member path"):
        validate_zip(path)


def test_validate_zip_checks_nested_zip_structure_and_paths(tmp_path: Path) -> None:
    invalid_nested = tmp_path / "invalid-nested.zip"
    invalid_nested.write_bytes(zip_bytes({"publication.zip": b"not a ZIP"}))
    unsafe_nested = tmp_path / "unsafe-nested.zip"
    unsafe_nested.write_bytes(
        zip_bytes({"publication.zip": zip_bytes({"../escape.csv": "source"})})
    )

    with pytest.raises(DownloadError, match="Invalid nested ZIP"):
        validate_zip(invalid_nested)
    with pytest.raises(DownloadError, match="Unsafe ZIP member path"):
        validate_zip(unsafe_nested)
