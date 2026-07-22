"""Immutable, checksummed downloader for official public AEMO artifacts."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from nem_curve_explorer import __version__
from nem_curve_explorer.config import NEM_TIMEZONE, AppConfig
from nem_curve_explorer.models import SourceArtifact

LOGGER = logging.getLogger(__name__)
USER_AGENT = f"NEM-Curve-Vintage-Explorer/{__version__} (+local research application)"
ACCEPTED_ZIP_CONTENT_TYPES = frozenset(
    {
        "application/zip",
        "application/x-zip-compressed",
        "application/octet-stream",
        "binary/octet-stream",
    }
)
MAX_NESTED_ZIP_DEPTH = 1


class DownloadError(RuntimeError):
    """Raised when official source bytes cannot be retained safely."""


def probe_content_length(artifact: SourceArtifact, config: AppConfig) -> int:
    """Read official size metadata without creating or changing raw files."""
    length_text: str | None = None
    last_error: Exception | None = None
    for attempt in range(config.retry_count + 1):
        request = urllib.request.Request(
            artifact.url,
            method="HEAD",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/zip, application/octet-stream",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=config.http_timeout_seconds) as response:
                content_type = response.headers.get_content_type().lower()
                if content_type not in ACCEPTED_ZIP_CONTENT_TYPES:
                    raise DownloadError(
                        f"Unexpected content type {content_type!r} for ZIP URL {artifact.url}"
                    )
                length_text = response.headers.get("Content-Length")
            last_error = None
            break
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
            transient = 500 <= exc.code < 600 if isinstance(exc, urllib.error.HTTPError) else True
            if attempt >= config.retry_count or not transient:
                raise DownloadError(
                    f"Unable to probe official source {artifact.url}: {exc}"
                ) from exc
            time.sleep(min(2**attempt, 8))
    if last_error is not None and length_text is None:
        raise DownloadError(
            f"Unable to probe official source {artifact.url}: {last_error}"
        ) from last_error
    if length_text is None:
        raise DownloadError(f"Official source did not declare Content-Length: {artifact.url}")
    try:
        length = int(length_text)
    except ValueError as exc:
        raise DownloadError(
            f"Official source declared invalid Content-Length {length_text!r}: {artifact.url}"
        ) from exc
    if length <= 0:
        raise DownloadError(f"Official source declared empty content: {artifact.url}")
    return length


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_member_name(name: str, *, container: str) -> None:
    normalised = name.replace("\\", "/")
    posix_member = PurePosixPath(normalised)
    windows_member = PureWindowsPath(normalised)
    if (
        posix_member.is_absolute()
        or windows_member.drive
        or ".." in posix_member.parts
        or normalised.startswith("/")
    ):
        raise DownloadError(f"Unsafe ZIP member path {name!r} in {container}")


def _validate_open_zip(
    archive: zipfile.ZipFile,
    *,
    container: str,
    nested_depth: int,
) -> None:
    infos = archive.infolist()
    for info in infos:
        _validate_member_name(info.filename, container=container)
    bad_member = archive.testzip()
    if bad_member is not None:
        raise DownloadError(f"ZIP CRC failure for {bad_member!r} in {container}")
    for info in infos:
        if info.is_dir() or not info.filename.lower().endswith(".zip"):
            continue
        if nested_depth >= MAX_NESTED_ZIP_DEPTH:
            raise DownloadError(
                f"Unsupported ZIP nesting deeper than {MAX_NESTED_ZIP_DEPTH} level(s): "
                f"{container}!{info.filename}"
            )
        with (
            archive.open(info) as nested_source,
            tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as spool,
        ):
            while chunk := nested_source.read(1024 * 1024):
                spool.write(chunk)
            spool.seek(0)
            try:
                nested = zipfile.ZipFile(spool)
            except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
                raise DownloadError(
                    f"Invalid nested ZIP {container}!{info.filename}: {exc}"
                ) from exc
            with nested:
                _validate_open_zip(
                    nested,
                    container=f"{container}!{info.filename}",
                    nested_depth=nested_depth + 1,
                )


def validate_zip(path: Path) -> None:
    """Validate outer/nested ZIP structure, safe paths, and member CRCs."""
    try:
        with zipfile.ZipFile(path) as archive:
            _validate_open_zip(archive, container=path.name, nested_depth=0)
    except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise DownloadError(f"Invalid or truncated ZIP file {path}: {exc}") from exc


def _existing_artifact(
    artifact: SourceArtifact,
    *,
    expected_sha256: str | None,
    chunk_size: int,
) -> SourceArtifact:
    path = artifact.local_path
    checksum = sha256_file(path, chunk_size)
    if expected_sha256 is not None and checksum != expected_sha256:
        raise DownloadError(
            f"Immutable cache checksum mismatch for {path}: expected "
            f"{expected_sha256}, got {checksum}"
        )
    validate_zip(path)
    return replace(
        artifact,
        size=path.stat().st_size,
        sha256=checksum,
        retrieved_at=artifact.retrieved_at or datetime.now(tz=NEM_TIMEZONE),
    )


def download_artifact(
    artifact: SourceArtifact,
    config: AppConfig,
    *,
    expected_sha256: str | None = None,
    progress: Callable[[str, int, int | None], None] | None = None,
) -> SourceArtifact:
    """Download missing bytes through `.part`, then atomically retain them.

    Existing raw files are verified and never overwritten. A caller-provided
    checksum (normally read from the prior manifest) detects any local change.
    """
    destination = artifact.local_path.resolve()
    raw_root = config.raw_cache_path.resolve()
    if raw_root != destination and raw_root not in destination.parents:
        raise DownloadError(f"Raw destination escapes configured cache: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        return _existing_artifact(
            artifact, expected_sha256=expected_sha256, chunk_size=config.download_chunk_size
        )

    part_path = destination.with_name(destination.name + ".part")
    if part_path.exists():
        part_path.unlink()
    last_error: Exception | None = None
    for attempt in range(config.retry_count + 1):
        try:
            request = urllib.request.Request(
                artifact.url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/zip, application/octet-stream",
                },
            )
            digest = hashlib.sha256()
            bytes_written = 0
            with urllib.request.urlopen(request, timeout=config.http_timeout_seconds) as response:
                content_type_header = response.headers.get("Content-Type")
                content_type = (
                    response.headers.get_content_type().lower() if content_type_header else ""
                )
                if content_type not in ACCEPTED_ZIP_CONTENT_TYPES:
                    raise DownloadError(
                        f"Unexpected content type {content_type!r} for ZIP URL {artifact.url}"
                    )
                declared_length_text = response.headers.get("Content-Length")
                try:
                    declared_length = (
                        int(declared_length_text) if declared_length_text is not None else None
                    )
                except ValueError as exc:
                    raise DownloadError(
                        f"Response for {artifact.url} has invalid Content-Length "
                        f"{declared_length_text!r}"
                    ) from exc
                if declared_length is not None and declared_length < 0:
                    raise DownloadError(
                        f"Response for {artifact.url} has invalid Content-Length "
                        f"{declared_length_text!r}"
                    )
                with part_path.open("xb") as output:
                    first = True
                    while chunk := response.read(config.download_chunk_size):
                        if first:
                            first = False
                            if not chunk.startswith(b"PK"):
                                raise DownloadError(
                                    f"Official source response is not a ZIP file: {artifact.url}"
                                )
                        output.write(chunk)
                        digest.update(chunk)
                        bytes_written += len(chunk)
                        if progress is not None:
                            progress(artifact.archive_name, bytes_written, declared_length)
                    output.flush()
                    os.fsync(output.fileno())
                if declared_length is not None and bytes_written != declared_length:
                    raise DownloadError(
                        f"Truncated response for {artifact.url}: expected {declared_length} bytes, "
                        f"received {bytes_written}"
                    )
            checksum = digest.hexdigest()
            if expected_sha256 is not None and checksum != expected_sha256:
                raise DownloadError(
                    f"Official URL content changed for {artifact.url}: expected {expected_sha256}, "
                    f"received {checksum}"
                )
            validate_zip(part_path)
            part_path.replace(destination)
            return replace(
                artifact,
                size=bytes_written,
                sha256=checksum,
                retrieved_at=datetime.now(tz=NEM_TIMEZONE),
            )
        except (DownloadError, OSError, urllib.error.URLError, zipfile.BadZipFile) as exc:
            last_error = exc
            if part_path.exists():
                part_path.unlink()
            transient = (
                500 <= exc.code < 600
                if isinstance(exc, urllib.error.HTTPError)
                else isinstance(exc, (urllib.error.URLError, TimeoutError))
            )
            if attempt >= config.retry_count or not transient:
                break
            delay = min(2**attempt, 8)
            LOGGER.warning(
                "Transient download failure for %s (attempt %d/%d); retrying in %ds: %s",
                artifact.url,
                attempt + 1,
                config.retry_count + 1,
                delay,
                exc,
            )
            time.sleep(delay)
    raise DownloadError(f"Unable to download {artifact.url}: {last_error}") from last_error
