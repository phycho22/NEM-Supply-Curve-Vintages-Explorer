"""NEM Curve Vintage Explorer."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("nem-curve-explorer")
except PackageNotFoundError:  # pragma: no cover - source tree without installation
    __version__ = "0.1.0"

__all__ = ["__version__"]
