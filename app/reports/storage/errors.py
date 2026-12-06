"""Canonical Report Storage failures."""


class ReportStorageUnavailable(RuntimeError):
    """Raised when a configured artifact backend cannot be reached safely."""


class ReportStorageConfigurationUnavailable(ValueError):
    """The committed Report Storage target cannot be qualified for presentation."""
