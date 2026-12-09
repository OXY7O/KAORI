from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from flask import request
from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from werkzeug.datastructures import FileStorage
from wtforms import BooleanField, IntegerField, PasswordField, RadioField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, NumberRange, Optional, ValidationError

from app.integrations.storage.object_storage.providers.minio.application.contracts import MinioRegistrationInput
from app.integrations.storage.object_storage.providers.minio.compatibility import (
    SUPPORTED_RELEASE,
    evaluate_minio_release,
)
from app.kubernetes.cluster.constants import ENVIRONMENTS
from app.security.public_ca import validate_public_ca

_CA_LIMIT = 128 * 1024

if TYPE_CHECKING:
    from app.models.minio import MinioInstance


class MinioInstanceForm(FlaskForm):
    def __init__(self, *args, existing_instance: MinioInstance | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.existing_instance = existing_instance
        self._qualified_ca_pem: str | None = None
        if existing_instance is not None and not self.is_submitted():
            self.ca_trust_mode.data = 'custom' if existing_instance.tls_ca_pem else 'system'
        if existing_instance is not None:
            self.secret_key.render_kw = {
                **(self.secret_key.render_kw or {}),
                'placeholder': 'Leave blank to keep the current secret key',
            }

    name = StringField(
        'Connection Name',
        validators=[DataRequired(), Length(min=2, max=160)],
        render_kw={'placeholder': 'MinIO Production'},
    )
    environment = SelectField('Environment', choices=ENVIRONMENTS, validators=[DataRequired()])
    description = TextAreaField(
        'Description',
        validators=[Optional(), Length(max=2000)],
        render_kw={'rows': 3, 'placeholder': 'Operational purpose and ownership context'},
    )
    endpoint = StringField(
        'S3 API Endpoint',
        validators=[DataRequired(), Length(max=500)],
        render_kw={'placeholder': 'https://minio.example.internal'},
    )
    access_key = StringField(
        'Access Key',
        validators=[DataRequired(), Length(max=255)],
        render_kw={'placeholder': 'minio-reader'},
    )
    secret_key = PasswordField(
        'Secret Key',
        validators=[Length(max=4096)],
        render_kw={'placeholder': 'Enter secret key'},
    )
    region = StringField(
        'S3 Region',
        validators=[DataRequired(), Length(max=80)],
        default='us-east-1',
        render_kw={'placeholder': 'us-east-1'},
    )
    addressing_style = SelectField(
        'S3 Addressing Style',
        choices=[('path', 'Path Style — Recommended for MinIO'), ('auto', 'Automatic')],
        default='path',
        validators=[DataRequired()],
    )
    timeout = IntegerField(
        'Request Timeout',
        validators=[DataRequired(), NumberRange(min=1, max=30)],
        default=5,
    )
    verify_ssl = BooleanField('Verify TLS Certificate', default=True)
    declared_release = StringField(
        'MinIO Server Release',
        validators=[DataRequired(), Length(max=96)],
        default=SUPPORTED_RELEASE,
        render_kw={'readonly': True},
    )
    enabled = BooleanField('Allow KAORI to Use This Connection', default=True)
    ca_trust_mode = RadioField(
        'TLS Trust',
        choices=[('system', 'System CA Trust'), ('custom', 'Custom CA Trust')],
        default='system',
    )
    ca_file = FileField('Custom CA Certificate File')

    def validate_endpoint(self, field: StringField) -> None:
        endpoint = str(field.data or '').strip().rstrip('/')
        parsed = urlsplit(endpoint)
        if parsed.scheme != 'https' or not parsed.hostname:
            raise ValidationError('Endpoint must be a valid HTTPS URL.')
        if parsed.username or parsed.password:
            raise ValidationError('Do not embed credentials in the MinIO endpoint URL.')
        if parsed.query or parsed.fragment:
            raise ValidationError('Endpoint must not include query parameters or a fragment.')
        field.data = endpoint

    def validate_verify_ssl(self, field: BooleanField) -> None:
        if not field.data:
            raise ValidationError('MinIO TLS verification cannot be disabled for UI configuration.')

    def validate_secret_key(self, field: PasswordField) -> None:
        if self.existing_instance is None and not str(field.data or '').strip():
            raise ValidationError('Secret Key is required for a new MinIO connection.')

    def validate_declared_release(self, field: StringField) -> None:
        compatibility = evaluate_minio_release(str(field.data or '').strip(), product='minio')
        if compatibility.readiness != 'ready':
            raise ValidationError(compatibility.message)

    def validate_ca_trust_mode(self, field: RadioField) -> None:
        self._qualified_ca_pem = None
        current = self.existing_instance
        upload = self.ca_file.data
        endpoint = str(self.endpoint.data or '').rstrip('/')
        try:
            if len(request.files.getlist('ca_file')) > 1 or field.data not in {'system', 'custom'}:
                raise ValueError('Invalid CA selection.')
            if upload:
                if not isinstance(upload, FileStorage) or not upload.filename or field.data != 'custom':
                    raise ValueError('Invalid CA upload.')
                material = upload.stream.read(_CA_LIMIT + 1)
                if len(material) > _CA_LIMIT:
                    raise ValueError('CA exceeds form limit.')
                validate_public_ca(material)
                self._qualified_ca_pem = material.decode('ascii')
            elif field.data == 'custom':
                if current is None or current.endpoint != endpoint or not current.tls_ca_pem:
                    raise ValueError('Upload the public CA for this exact endpoint.')
                validate_public_ca(current.tls_ca_pem.encode('ascii'))
                self._qualified_ca_pem = current.tls_ca_pem
        except (OSError, UnicodeError, ValueError) as exc:
            self._qualified_ca_pem = None
            raise ValidationError(
                'Choose System CA or upload valid public PEM CA certificates (up to 128 KiB).'
            ) from exc
        if (
            current is not None
            and (current.endpoint != endpoint or current.tls_ca_pem != self._qualified_ca_pem)
            and not self.secret_key.data
        ):
            raise ValidationError('Re-enter the secret key when changing the endpoint or TLS trust.')

    def to_input(self, *, existing_instance: MinioInstance | None = None) -> MinioRegistrationInput:
        current = existing_instance or getattr(self, 'existing_instance', None)
        submitted_secret = str(self.secret_key.data or '')
        secret_key = submitted_secret or (str(current.secret_key) if current is not None else '')
        return MinioRegistrationInput(
            name=str(self.name.data or '').strip(),
            environment=str(self.environment.data or '').strip(),
            description=str(self.description.data or '').strip() or None,
            endpoint=str(self.endpoint.data or '').strip().rstrip('/'),
            access_key=str(self.access_key.data or '').strip(),
            secret_key=secret_key,
            region=str(self.region.data or 'us-east-1').strip(),
            addressing_style=str(self.addressing_style.data or 'path').strip(),
            timeout=int(self.timeout.data or 5),
            verify_ssl=bool(self.verify_ssl.data),
            declared_release=str(self.declared_release.data or '').strip(),
            enabled=bool(self.enabled.data),
            tls_ca_pem=self._qualified_ca_pem,
        )
