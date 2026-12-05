"""OpenBao local connection form; no stored credential is hydrated."""

from flask import request
from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from werkzeug.datastructures import FileStorage
from wtforms import PasswordField, RadioField, StringField
from wtforms.validators import DataRequired, Length, ValidationError

from app.integrations.secrets_management.secrets_pki.providers.openbao.service import OpenBaoConnectionInput
from app.security.public_ca import validate_public_ca

_CA_LIMIT = 128 * 1024


class OpenBaoConnectionForm(FlaskForm):
    name = StringField('Connection Name', validators=[DataRequired(), Length(min=2, max=160)])
    endpoint = StringField('HTTPS Endpoint', validators=[DataRequired(), Length(max=500)])
    cluster_id = StringField('Expected Cluster UUID', validators=[DataRequired(), Length(min=36, max=36)])
    auth_mount = StringField('AppRole Mount', validators=[DataRequired(), Length(max=160)], default='approle')
    role_id = StringField('AppRole RoleID', validators=[DataRequired(), Length(max=255)])
    secret_id = PasswordField('AppRole SecretID', validators=[DataRequired(), Length(max=4096)])

    ca_trust_mode = RadioField(
        'TLS Trust',
        choices=[('system', 'System CA Trust'), ('custom', 'Custom CA Trust')],
        default='system',
    )
    ca_file = FileField('Custom CA Certificate File')

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._qualified_ca_pem: str | None = None

    def validate_ca_trust_mode(self, field: RadioField) -> None:
        self._qualified_ca_pem = None
        upload = self.ca_file.data
        try:
            if len(request.files.getlist('ca_file')) > 1 or field.data not in {'system', 'custom'}:
                raise ValueError('Invalid CA selection.')
            if field.data == 'custom':
                if not isinstance(upload, FileStorage) or not upload.filename:
                    raise ValueError('Upload the public CA certificate.')
                material = upload.stream.read(_CA_LIMIT + 1)
                if len(material) > _CA_LIMIT:
                    raise ValueError('CA exceeds form limit.')
                validate_public_ca(material)
                self._qualified_ca_pem = material.decode('ascii')
            elif upload:
                raise ValueError('System CA does not accept a custom file.')
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValidationError(
                'Choose System CA or upload valid public PEM CA certificates (up to 128 KiB).'
            ) from exc

    def to_input(self) -> OpenBaoConnectionInput:
        return OpenBaoConnectionInput(
            str(self.name.data or '').strip(),
            'external',
            str(self.endpoint.data or '').strip(),
            str(self.cluster_id.data or '').strip(),
            str(self.auth_mount.data or '').strip(),
            str(self.role_id.data or '').strip(),
            str(self.secret_id.data or ''),
            self._qualified_ca_pem,
        )
