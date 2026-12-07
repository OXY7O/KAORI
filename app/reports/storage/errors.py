"""Canonical Report Storage failures."""


class ReportStorageUnavailable(RuntimeError):
    """Raised when a configured artifact backend cannot be reached safely."""


class ReportStorageReferenceInvalid(ValueError):
    """The stored URI or scoped object key cannot be used as an artifact reference."""


class ReportStorageConfigurationUnavailable(ValueError):
    """The committed Report Storage target cannot be qualified for presentation."""
