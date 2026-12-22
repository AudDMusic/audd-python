"""Type checkers use the package's own types only if the marker file from PEP 561 ships with it."""
from __future__ import annotations

from importlib.resources import files


def test_the_marker_for_type_checkers_ships_with_the_package() -> None:
    assert files("audd").joinpath("py.typed").is_file()
