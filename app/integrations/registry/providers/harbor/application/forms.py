from __future__ import annotations

from typing import TYPE_CHECKING

from flask import request
from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from werkzeug.datastructures import FileStorage
from wtforms import BooleanField, IntegerField, PasswordField, RadioField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, NumberRange, Optional, ValidationError

from app.integrations.registry.providers.harbor.application.contracts import HarborRegistrationInput
from app.integrations.registry.providers.harbor.transport_policy import validate_harbor_endpoint
from app.kubernetes.cluster.constants import ENVIRONMENTS
from app.security.public_ca import validate_public_ca

_CA_LIMIT = 128 * 1024

if TYPE_CHECKING:
    from app.models.harbor import HarborInstance


class HarborInstanceForm(FlaskForm):
    def __init__(self, *args, existing_instance: HarborInstance | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.existing_instance = existing_instance
        self._qualified_ca_pem: str | None = None
        if existing_instance is not None and not self.is_submitted():
            self.ca_trust_mode.data = 'custom' if existing_instance.tls_ca_pem else 'system'
        if existing_instance is not None:
            self.password.render_kw = {
                **(self.password.render_kw or {}),
                'placeholder': 'Leave blank to keep the current password',
            }

    name = StringField(
        'Connection Name',
        validators=[DataRequired(), Length(min=2, max=160)],
        render_kw={'placeholder': 'Harbor Production'},
    )
    environment = SelectField('Environment', choices=ENVIRONMENTS, validators=[DataRequired()])
    description = TextAreaField(
        'Description',
        validators=[Optional(), Length(max=2000)],
        render_kw={'rows': 3, 'placeholder': 'Operational purpose and ownership context'},
    )
    endpoint = StringField(
        'Harbor API Endpoint',
        validators=[DataRequired(), Length(max=500)],
        render_kw={'placeholder': 'https://harbor.example.internal'},
    )
    auth_type = SelectField(
        'Authentication',
        choices=[
            ('basic', 'Basic Authentication'),
            ('anonymous', 'Anonymous / Public Read-Only'),
        ],
        default='basic',
        validators=[DataRequired()],
    )
    username = StringField(
        'Username',
        validators=[Optional(), Length(max=255)],
        render_kw={'placeholder': 'kaori-reader'},
    )
    password = PasswordField(
        'Password',
        validators=[Length(max=4096)],
        render_kw={'placeholder': 'Enter password'},
    )
    timeout = IntegerField(
        'Request Timeout',
        validators=[DataRequired(), NumberRange(min=1, max=30)],
        default=5,
    )
    verify_ssl = BooleanField('Verify TLS Certificate', default=True)
    enabled = BooleanField('Allow KAORI to Use This Connection', default=True)
    ca_trust_mode = RadioField(
        'TLS Trust',
        choices=[('system', 'System CA Trust'), ('custom', 'Custom CA Trust')],
        default='system',
    )
    ca_file = FileField('Custom CA Certificate File')

    def validate_endpoint(self, field: StringField) -> None:
        try:
            field.data = validate_harbor_endpoint(
                str(field.data or '').strip(),
                verify_ssl=bool(self.verify_ssl.data),
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def validate_verify_ssl(self, field: BooleanField) -> None:
        if not field.data:
            raise ValidationError('Harbor TLS verification cannot be disabled.')

    def validate_username(self, field: StringField) -> None:
        if self.auth_type.data == 'basic' and not str(field.data or '').strip():
            raise ValidationError('Username is required for Basic Authentication.')

    def validate_password(self, field: PasswordField) -> None:
        if self.auth_type.data != 'basic':
            return
        submitted = str(field.data or '')
        current_password = (
            str(self.existing_instance.password)
            if self.existing_instance is not None and self.existing_instance.password is not None
            else ''
        )
        if not submitted and not current_password:
            raise ValidationError('Password is required for Basic Authentication.')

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
            and self.auth_type.data == 'basic'
            and (current.endpoint != endpoint or current.tls_ca_pem != self._qualified_ca_pem)
            and not self.password.data
        ):
            raise ValidationError('Re-enter the password when changing the endpoint or TLS trust.')

    def to_input(self, *, existing_instance: HarborInstance | None = None) -> HarborRegistrationInput:
        current = existing_instance or getattr(self, 'existing_instance', None)
        auth_type = str(self.auth_type.data or 'basic').strip().lower()
        username = str(self.username.data or '').strip() or None
        submitted_password = str(self.password.data or '')
        password = submitted_password or (
            str(current.password) if current is not None and current.password is not None else None
        )
        if auth_type == 'anonymous':
            username = None
            password = None
        return HarborRegistrationInput(
            name=str(self.name.data or '').strip(),
            environment=str(self.environment.data or '').strip(),
            description=str(self.description.data or '').strip() or None,
            endpoint=str(self.endpoint.data or '').strip().rstrip('/'),
            auth_type=auth_type,
            username=username,
            password=password,
            timeout=int(self.timeout.data or 5),
            verify_ssl=bool(self.verify_ssl.data),
            enabled=bool(self.enabled.data),
            tls_ca_pem=self._qualified_ca_pem,
        )
