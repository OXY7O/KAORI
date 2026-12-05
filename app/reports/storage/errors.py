"""Canonical Report Storage runtime failure."""


class ReportStorageUnavailable(RuntimeError):
    """Raised when a configured artifact backend cannot be reached safely."""
