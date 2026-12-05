from __future__ import annotations

from flask import request
from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from werkzeug.datastructures import FileStorage
from wtforms import BooleanField, IntegerField, PasswordField, RadioField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, NumberRange, Optional, ValidationError

from app.integrations.secrets_management.secrets_pki.providers.vault.application.types import VaultConnectionInput
from app.integrations.secrets_management.secrets_pki.providers.vault.kv2_inventory import parse_approved_kv2_mounts
from app.integrations.secrets_management.secrets_pki.providers.vault.pki_public_evidence import (
    parse_approved_pki_mounts,
)
from app.integrations.secrets_management.secrets_pki.providers.vault.transport import (
    validate_auth_mount,
    validate_vault_endpoint,
)
from app.kubernetes.cluster.constants import ENVIRONMENTS
from app.models.vault import VaultInstance
from app.security.public_ca import validate_public_ca

_CA_LIMIT = 128 * 1024


class VaultConnectionForm(FlaskForm):
    name = StringField(
        'Connection Name',
        validators=[DataRequired(), Length(min=2, max=160)],
        render_kw={'placeholder': 'e.g. Vault X300'},
    )
    environment = SelectField('Environment', choices=ENVIRONMENTS, validators=[DataRequired()])
    description = TextAreaField(
        'Description',
        validators=[Optional(), Length(max=2000)],
        render_kw={'placeholder': 'Describe the connection purpose (optional)'},
    )
    endpoint = StringField(
        'HTTPS Endpoint',
        validators=[DataRequired(), Length(max=500)],
        render_kw={'placeholder': 'https://vault.example.internal:8200'},
    )
    namespace = StringField(
        'Vault Namespace',
        validators=[Optional(), Length(max=255)],
        render_kw={'placeholder': 'e.g. team-platform (Enterprise only)'},
    )
    # The mount path is not the authentication method. Limit the normal UI
    # to the default AppRole mount; retain a controlled custom-path escape hatch.
    auth_mount_mode = SelectField(
        'AppRole Mount',
        choices=[('approle', 'Default AppRole Mount (approle)'), ('custom', 'Custom AppRole Mount')],
        default='approle',
        validators=[DataRequired()],
    )
    auth_mount = StringField('Custom AppRole Mount', default='approle')
    role_id = StringField(
        'AppRole RoleID',
        validators=[DataRequired(), Length(max=255)],
        render_kw={'placeholder': 'Paste AppRole RoleID'},
    )
    secret_id = PasswordField(
        'AppRole SecretID',
        validators=[Length(max=4096)],
        render_kw={'placeholder': 'Enter AppRole SecretID'},
    )
    timeout = IntegerField(
        'Request Timeout (seconds)', default=5, validators=[DataRequired(), NumberRange(min=1, max=30)]
    )
    enabled = BooleanField('Enable Provider Connection', default=True)
    kv2_mounts = StringField('Approved KV v2 Mounts', validators=[Optional(), Length(max=1500)])
    pki_mounts = StringField('Approved PKI Mounts', validators=[Optional(), Length(max=650)])
    pki_stored_certs_enabled = BooleanField('Enable Stored PKI Certificate Collection', default=False)
    connection_test_proof = StringField('Connection Test Proof', validators=[Optional()])
    ca_trust_mode = RadioField(
        'TLS Trust',
        choices=[('system', 'System CA Trust'), ('custom', 'Custom CA Trust')],
        default='system',
    )
    ca_file = FileField('Custom CA Certificate File')
    ca_pem = TextAreaField('Public CA material')

    def __init__(self, *args, existing: VaultInstance | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.existing = existing
        self._qualified_ca_pem: str | None = None
        # Compatibility for Vault forms opened before the selector was added:
        # retain their custom AppRole mount rather than silently using default.
        if self.is_submitted() and not self.auth_mount_mode.raw_data:
            submitted_mount = str(self.auth_mount.data or '').strip('/')
            self.auth_mount_mode.data = 'custom' if submitted_mount not in {'', 'approle'} else 'approle'
        # Never hydrate a decrypted AppRole SecretID into rendered form data.
        if not self.is_submitted():
            self.auth_mount_mode.data = (
                'custom' if existing is not None and existing.auth_mount != 'approle' else 'approle'
            )
            self.secret_id.data = ''
            self.ca_trust_mode.data = 'custom' if existing is not None and existing.tls_ca_pem else 'system'
            self.ca_pem.data = existing.tls_ca_pem if existing is not None else None
            self.kv2_mounts.data = ', '.join(existing.kv2_mounts or ()) if existing is not None else ''
            self.pki_mounts.data = ', '.join(existing.pki_mounts or ()) if existing is not None else ''
            self.pki_stored_certs_enabled.data = (
                bool(existing.pki_stored_certs_enabled) if existing is not None else False
            )

    def validate_endpoint(self, field: StringField) -> None:
        try:
            field.data = validate_vault_endpoint(str(field.data or ''))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def validate_namespace(self, field: StringField) -> None:
        value = str(field.data or '').strip('/')
        if value and (any(chr(code) in value for code in (9, 10, 13)) or value.startswith('..') or '//' in value):
            raise ValidationError('Vault namespace contains invalid characters.')

    def validate_auth_mount(self, field: StringField) -> None:
        if self.auth_mount_mode.data == 'approle':
            # Ignore stale hidden custom input when switching back to default.
            field.data = 'approle'
            return
        try:
            field.data = validate_auth_mount(str(field.data or ''))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def validate_kv2_mounts(self, field: StringField) -> None:
        try:
            field.data = ', '.join(parse_approved_kv2_mounts(str(field.data or '')))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def validate_pki_mounts(self, field: StringField) -> None:
        try:
            field.data = ', '.join(parse_approved_pki_mounts(str(field.data or '')))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def validate_secret_id(self, field: PasswordField) -> None:
        # Testing a new connection always requires plaintext SecretID from
        # the current form. A prior signed proof may only authorize Save.
        if self.existing is None and not str(field.data or ''):
            action = str(request.form.get('action') or 'test').strip().lower()
            if action == 'test' or not self.connection_test_proof.data:
                raise ValidationError('AppRole SecretID is required for Test Connection.')

    def validate_ca_trust_mode(self, field: RadioField) -> None:
        material = self.ca_pem.data
        self.ca_pem.data = None
        self._qualified_ca_pem = None
        upload = self.ca_file.data
        current = self.existing
        endpoint = str(self.endpoint.data or '')
        try:
            if len(request.files.getlist('ca_file')) > 1 or field.data not in {'system', 'custom'}:
                raise ValueError('Invalid CA selection.')
            if upload:
                if not isinstance(upload, FileStorage) or not upload.filename or field.data != 'custom':
                    raise ValueError('Invalid CA submission.')
                raw = upload.stream.read(_CA_LIMIT + 1)
                if len(raw) > _CA_LIMIT:
                    raise ValueError('CA exceeds form limit.')
                material = raw.decode('ascii')
            if field.data == 'custom':
                if not material and current is not None and current.endpoint == endpoint:
                    material = current.tls_ca_pem
                if not material or len(material) > _CA_LIMIT:
                    raise ValueError('Upload the public CA certificate.')
                validate_public_ca(material.encode('ascii'))
                self._qualified_ca_pem = material
                self.ca_pem.data = material
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValidationError(
                'Choose System CA or upload valid public PEM CA certificates (up to 128 KiB).'
            ) from exc
        action = str(request.form.get('action') or 'test').strip().lower()
        if (
            current is not None
            and (current.endpoint != endpoint or current.tls_ca_pem != self._qualified_ca_pem)
            and not self.secret_id.data
            and (action != 'save' or not self.connection_test_proof.data)
        ):
            raise ValidationError('Re-enter the SecretID before testing changed endpoint or trust settings.')

    def to_input(self) -> VaultConnectionInput:
        action = str(request.form.get('action') or 'test').strip().lower()
        # Save consumes the credential bound to the exact signed test proof.
        # A blank Save after testing a rotated credential must not substitute
        # the previous persisted credential.
        secret_id = str(self.secret_id.data or '')
        if not secret_id and self.existing is not None and action != 'save':
            secret_id = str(self.existing.secret_id)
        return VaultConnectionInput(
            name=str(self.name.data or '').strip(),
            environment=str(self.environment.data or '').strip(),
            description=str(self.description.data or '').strip() or None,
            endpoint=str(self.endpoint.data or '').strip(),
            namespace=str(self.namespace.data or '').strip('/') or None,
            auth_mount=(
                'approle' if self.auth_mount_mode.data == 'approle' else str(self.auth_mount.data or '').strip('/')
            ),
            role_id=str(self.role_id.data or '').strip(),
            secret_id=secret_id,
            timeout=int(self.timeout.data or 5),
            enabled=bool(self.enabled.data),
            kv2_mounts=parse_approved_kv2_mounts(str(self.kv2_mounts.data or '')),
            pki_mounts=parse_approved_pki_mounts(str(self.pki_mounts.data or '')),
            pki_stored_certs_enabled=bool(self.pki_stored_certs_enabled.data),
            tls_ca_pem=self._qualified_ca_pem,
        )
