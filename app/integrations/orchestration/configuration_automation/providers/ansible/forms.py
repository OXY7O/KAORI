"""WTForms validation for source-only Ansible Kubernetes Lifecycle registration."""

from __future__ import annotations

from typing import Any

from flask_wtf import FlaskForm
from wtforms import SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional, Regexp

from app.integrations.orchestration.configuration_automation.providers.ansible.contract import (
    _NONPRODUCTION,
    AnsibleConnectionInput,
    require_registration_policy,
)
from app.integrations.source_control.source_control.providers.github.public_automation_source import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    KUBESPRAY_RELEASE,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)
from app.kubernetes.cluster.constants import ENVIRONMENTS
from app.models.integration import IntegrationInstance


class AnsibleSourceConnectionForm(FlaskForm):
    name = StringField(
        'Connection Name',
        render_kw={'placeholder': 'Kubespray Development'},
        validators=[DataRequired(), Length(min=2, max=160)],
    )
    description = TextAreaField('Description', validators=[Optional(), Length(max=1000)])
    environment = SelectField(
        'Environment',
        choices=[row for row in ENVIRONMENTS if row[0] in _NONPRODUCTION],
        validators=[DataRequired()],
    )
    profile_key = SelectField(
        'Automation Profile',
        choices=[(PROFILE_KEY, 'Kubernetes Lifecycle · Kubespray')],
        default=PROFILE_KEY,
        validators=[DataRequired()],
    )
    repository = StringField(
        'Git Repository',
        render_kw={'placeholder': REPOSITORY},
        validators=[DataRequired(), Length(max=120)],
    )
    revision = StringField(
        'Git Commit SHA',
        render_kw={'placeholder': SOURCE_CANDIDATE_SHA},
        validators=[DataRequired(), Regexp(r'^[a-f0-9]{40}$')],
    )
    ansible_core_version = SelectField(
        'Ansible Core Version',
        choices=[(ANSIBLE_CORE_VERSION, ANSIBLE_CORE_VERSION)],
        default=ANSIBLE_CORE_VERSION,
    )
    ansible_runner_version = SelectField(
        'Ansible Runner Version',
        choices=[(ANSIBLE_RUNNER_VERSION, ANSIBLE_RUNNER_VERSION)],
        default=ANSIBLE_RUNNER_VERSION,
    )
    kubespray_release = SelectField(
        'Kubespray Release', choices=[(KUBESPRAY_RELEASE, KUBESPRAY_RELEASE)], default=KUBESPRAY_RELEASE
    )
    execution_environment_digest = StringField('Execution Environment Digest', validators=[Optional()])
    source_test_proof = StringField('Source Validation Proof', validators=[Optional()])

    def to_input(self) -> AnsibleConnectionInput:
        values = AnsibleConnectionInput(
            name=str(self.name.data or '').strip(),
            description=str(self.description.data or '').strip() or None,
            environment=str(self.environment.data or '').strip(),
            profile_key=str(self.profile_key.data or '').strip(),
            repository=str(self.repository.data or '').strip(),
            revision=str(self.revision.data or '').strip(),
            ansible_core_version=str(self.ansible_core_version.data or '').strip(),
            ansible_runner_version=str(self.ansible_runner_version.data or '').strip(),
            kubespray_release=str(self.kubespray_release.data or '').strip(),
            execution_environment_digest=str(self.execution_environment_digest.data or '').strip() or None,
        )
        require_registration_policy(values)
        return values


def _ansible_connection_form_values(connection: IntegrationInstance) -> dict[str, Any]:
    source = connection.metadata_json if isinstance(connection.metadata_json, dict) else {}
    return {
        'name': connection.name,
        'description': connection.description or '',
        'environment': connection.environment,
        'profile_key': source.get('profile_key') or '',
        'repository': source.get('source_repository') or '',
        'revision': source.get('source_sha') or '',
        'ansible_core_version': source.get('ansible_core_version') or '',
        'ansible_runner_version': source.get('ansible_runner_version') or '',
        'kubespray_release': source.get('kubespray_release') or '',
        'execution_environment_digest': source.get('execution_environment_digest') or '',
    }


def preserve_historical_source_choices(form: AnsibleSourceConnectionForm, persisted: dict[str, Any]) -> None:
    for field in (
        form.environment,
        form.profile_key,
        form.ansible_core_version,
        form.ansible_runner_version,
        form.kubespray_release,
    ):
        # Historical choice is visible, but require_registration_policy still rejects it.
        old = str(persisted.get(field.name) or '')
        choices = field.choices or []
        if not isinstance(choices, list):
            raise ValueError('Ansible registration choices are unqualified.')
        if old and old not in {choice[0] for choice in choices}:
            field.choices = [*choices, (old, old + ' (historical)')]


def _ansible_registration_validation_message(form: AnsibleSourceConnectionForm) -> str:
    """Return safe labels, never user-entered values or raw validation errors."""
    if 'csrf_token' in form.errors:
        return 'Form session expired. Reload the page and retry Validate Source.'
    labels = {
        'name': 'Connection Name',
        'environment': 'Environment',
        'description': 'Description',
        'profile_key': 'Automation Profile',
        'repository': 'Git Repository',
        'revision': 'Git Commit SHA',
        'ansible_core_version': 'Ansible Core Version',
        'ansible_runner_version': 'Ansible Runner Version',
        'kubespray_release': 'Kubespray Release',
        'execution_environment_digest': 'Execution Environment Digest',
    }
    invalid = [label for field, label in labels.items() if field in form.errors]
    if not invalid:
        return 'Review required fields before continuing.'
    visible = ', '.join(invalid[:3])
    suffix = f' (+{len(invalid) - 3} other fields)' if len(invalid) > 3 else ''
    return f'Review required fields: {visible}{suffix} before continuing.'
