"""Sanitized Report Storage readiness projections; no provider access."""

from __future__ import annotations

from typing import Any


def _format_storage_backend_label(backend_name: str) -> str:
    normalized = str(backend_name or '').lower().strip()
    if normalized == 's3':
        return 'S3-compatible storage'
    if normalized == 'local':
        return 'Local filesystem'
    return 'Report storage'


def unsupported_status(normalized_backend: str) -> dict[str, Any]:
    return {
        'backend': normalized_backend or 'unknown',
        'label': _format_storage_backend_label(normalized_backend),
        'configured': False,
        'reachable': False,
        'available': False,
        'read_available': False,
        'write_available': False,
        'state': 'unsupported',
        'status': 'Needs Review',
        'tone': 'amber',
        'icon': 'circle-alert',
        'title': 'Storage Configuration Needs Review',
        'description': 'The configured report storage backend is not supported.',
        'action_label': 'Review Storage',
    }


def development_configuration_required_status() -> dict[str, Any]:
    return {
        'backend': 's3',
        'label': 'S3-compatible storage',
        'configured': False,
        'reachable': False,
        'available': False,
        'read_available': False,
        'write_available': False,
        'state': 'misconfigured',
        'status': 'Configuration Required',
        'tone': 'amber',
        'icon': 'database',
        'title': 'Configure Report S3 Storage',
        'description': 'Save, verify and apply an encrypted S3 configuration in Reports Storage. Legacy credentials are not used in development.',
        'action_label': 'Configure Storage',
    }


def credential_source_unqualified_status() -> dict[str, Any]:
    return {
        'backend': 's3',
        'label': 'S3-compatible storage',
        'configured': False,
        'reachable': False,
        'available': False,
        'read_available': False,
        'write_available': False,
        'state': 'misconfigured',
        'status': 'Needs Review',
        'tone': 'amber',
        'icon': 'cloud-off',
        'title': 'Storage Credential Source Is Unqualified',
        'description': 'Review the selected revision and approved storage destination.',
        'action_label': 'Review Storage',
    }


def local_status(readable: bool, writable: bool, available: bool) -> dict[str, Any]:
    return {
        'backend': 'local',
        'label': 'Local filesystem',
        'configured': True,
        'reachable': readable,
        'available': available,
        'read_available': readable,
        'write_available': writable,
        'state': 'ready' if available else 'unavailable',
        'status': 'Connected' if available else 'Needs Review',
        'tone': 'green' if available else 'amber',
        'icon': 'hard-drive' if available else 'circle-alert',
        'title': 'Local Report Storage Is Ready' if available else 'Local Report Storage Needs Review',
        'description': (
            'The local report storage path is writable.'
            if available
            else 'KAORI cannot write to the configured local report storage path. Existing report records remain available.'
        ),
        'action_label': 'Review Storage',
    }


def s3_configuration_incomplete_status() -> dict[str, Any]:
    return {
        'backend': 's3',
        'label': 'S3-compatible storage',
        'configured': False,
        'reachable': False,
        'available': False,
        'read_available': False,
        'write_available': False,
        'state': 'misconfigured',
        'status': 'Needs Review',
        'tone': 'amber',
        'icon': 'cloud-off',
        'title': 'S3 Storage Configuration Is Incomplete',
        'description': (
            'KAORI will keep report pages available, but generation and download actions remain paused until the bucket and S3 dependency are configured.'
        ),
        'action_label': 'Review Storage',
    }


def openbao_unqualified_status() -> dict[str, Any]:
    return {
        'backend': 's3',
        'label': 'S3-compatible storage',
        'configured': True,
        'reachable': False,
        'available': False,
        'read_available': False,
        'write_available': False,
        'write_verification_required': True,
        'state': 'misconfigured',
        'status': 'Needs Review',
        'tone': 'amber',
        'icon': 'shield-alert',
        'title': 'Report Storage Credential Source Needs Review',
        'description': (
            'The legacy OpenBao credential source could not be qualified before S3 access. '
            'Review the worker credential authority, then verify storage. '
            'Existing report records remain available.'
        ),
        'action_label': 'Verify Storage',
    }


def s3_unreachable_status() -> dict[str, Any]:
    return {
        'backend': 's3',
        'label': 'S3-compatible storage',
        'configured': True,
        'reachable': False,
        'available': False,
        'read_available': False,
        'write_available': False,
        'state': 'unavailable',
        'status': 'Disconnected',
        'tone': 'amber',
        'icon': 'cloud-off',
        'title': 'S3 Report Storage Is Temporarily Unavailable',
        'description': (
            'KAORI could not reach the configured S3 or MinIO endpoint. Report pages and database records remain available; S3-dependent generation, verification, and downloads are paused until connectivity returns. Artifacts on other reachable backends remain usable.'
        ),
        'action_label': 'Retry Connection',
    }


def s3_write_verification_required_status() -> dict[str, Any]:
    return {
        'backend': 's3',
        'label': 'S3-compatible storage',
        'configured': True,
        'reachable': True,
        'available': False,
        'read_available': True,
        'write_available': False,
        'write_verification_required': True,
        'state': 'degraded',
        'status': 'Verification Required',
        'tone': 'amber',
        'icon': 'shield-alert',
        'title': 'S3 Storage Is Reachable but Write Verification Is Required',
        'description': (
            'KAORI can reach the configured S3 or MinIO bucket, but a previous write or strong verification failure remains unresolved. '
            'New report generation stays paused until Test Storage succeeds.'
        ),
        'action_label': 'Verify Storage',
    }


def s3_connected_status() -> dict[str, Any]:
    return {
        'backend': 's3',
        'label': 'S3-compatible storage',
        'configured': True,
        'reachable': True,
        'available': True,
        'read_available': True,
        'write_available': True,
        'write_verification_required': False,
        'state': 'ready',
        'status': 'Connected',
        'tone': 'green',
        'icon': 'cloud-check',
        'title': 'S3 Report Storage Is Connected',
        'description': 'KAORI can reach the configured S3 or MinIO bucket for report artifacts.',
        'action_label': 'Test Storage',
    }
