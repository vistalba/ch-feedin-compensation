"""Exceptions raised by the Swiss feed-in compensation library."""

from __future__ import annotations


class FeedinError(Exception):
    """Base class for all library errors."""


class SourceUnavailableError(FeedinError):
    """A data source could not be reached or answered with a server error."""


class SourceFormatError(FeedinError):
    """A data source answered with content that cannot be interpreted."""


class SourceAuthenticationError(FeedinError):
    """A data source rejected the supplied credentials."""


class NoDataError(FeedinError):
    """A data source answered correctly but has no data for the request."""
