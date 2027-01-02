"""Async administration starter."""

from pathlib import Path
from tomllib import loads

__version__: str = loads(
    Path(__file__).resolve().parents[1].joinpath("pyproject.toml").read_text(encoding="utf-8")
)["project"]["version"]
