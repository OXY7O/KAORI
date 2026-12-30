"""CSRF-protected, credential-free host identity form (#5168)."""

from __future__ import annotations

from flask_wtf import FlaskForm
from wtforms import HiddenField, IntegerField, SelectField, StringField
from wtforms.validators import AnyOf, DataRequired, InputRequired, Length, NumberRange, Regexp


class AutomationHostEnrollmentForm(FlaskForm):
    name = StringField(
        'Host Name',
        validators=[DataRequired(), Length(min=2, max=96)],
        render_kw={'placeholder': 'control-01'},
    )
    address = StringField(
        'Private IPv4 Address',
        validators=[DataRequired(), Length(max=45)],
        render_kw={'placeholder': '10.10.10.11'},
    )
    ssh_port = IntegerField(
        'SSH Port',
        default=22,
        validators=[InputRequired(), NumberRange(min=1, max=65535)],
    )
    role = SelectField(
        'Kubernetes Role',
        choices=[('control_plane', 'Control Plane'), ('worker', 'Worker')],
        validators=[DataRequired()],
    )


class AutomationHostEditForm(AutomationHostEnrollmentForm):
    expected_revision = HiddenField(validators=[DataRequired()])


class AutomationHostRetirementForm(FlaskForm):
    expected_revision = HiddenField(validators=[DataRequired()])
    confirm_name = StringField('Confirm Host Name', validators=[DataRequired()])


class AutomationCredentialDraftForm(FlaskForm):
    operation = HiddenField(validators=[DataRequired(), AnyOf(('local', 'remote'))])
    guard = HiddenField(validators=[DataRequired(), Regexp(r'[a-f0-9]{64}\Z')])
    validity_minutes = SelectField(
        'Draft Validity', coerce=int, choices=[(15, '15 Minutes'), (30, '30 Minutes'), (60, '60 Minutes')], default=60
    )


class AutomationCombinedCredentialBatchForm(FlaskForm):
    guard = HiddenField(validators=[DataRequired(), Regexp(r'[a-f0-9]{64}\Z')])
    validity_minutes = SelectField(
        'Draft Validity', coerce=int, choices=[(15, '15 Minutes'), (30, '30 Minutes'), (60, '60 Minutes')], default=60
    )


class AutomationCredentialCheckerForm(FlaskForm):
    operation = HiddenField(validators=[DataRequired(), AnyOf(('approve', 'trust'))])
    policy_id = HiddenField(validators=[DataRequired(), Regexp(r'[a-f0-9-]{36}\Z')])
    revision = IntegerField(validators=[InputRequired(), NumberRange(min=1)])
    trust_revision = IntegerField(validators=[InputRequired(), NumberRange(min=0)])


class AutomationRuntimePreparationForm(FlaskForm):
    operation = HiddenField(validators=[DataRequired(), AnyOf(('request', 'acknowledge', 'withdraw'))])
    guard = HiddenField(validators=[DataRequired(), Regexp(r'[a-f0-9]{64}\Z')])


class AutomationExpiredConsoleRenewalForm(FlaskForm):
    assignment_id = IntegerField(validators=[InputRequired(), NumberRange(min=1)])
    expected_revision = IntegerField(validators=[InputRequired(), NumberRange(min=1)])
    confirm_renewal = HiddenField(validators=[DataRequired(), AnyOf(('yes',))])
