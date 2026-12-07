"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> str:
    """Return the text of a fixture file."""
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def rmp_csv() -> str:
    """BFE quarterly RMP CSV as published in December 2026."""
    return load_fixture("rmp_quartalspreise.csv")
