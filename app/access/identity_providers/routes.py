from __future__ import annotations

from typing import cast

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.access.authentication.identity_provider.adapters.ldap.client import ExternalProviderError
from app.access.authentication.identity_provider.browser import SsoProviderError
from app.access.authentication.identity_provider.catalog import (
    AuthProviderFamily,
    configurable_provider_definitions,
    provider_definition,
)
from app.access.authentication.identity_provider.configuration import (
    apply_identity_provider_configuration,
    validate_identity_provider,
)
from app.access.authentication.identity_provider.credential_source import credential_source
from app.access.authentication.identity_provider.directory import DirectoryProviderError, ExternalIdentity
from app.access.authentication.identity_provider.registry import get_directory_provider_adapter
from app.access.authentication.sso import SsoAdmissionError
from app.access.identity_providers.forms import (
    ExternalIdentityProvisionForm,
    ExternalIdentitySearchForm,
    IdentityProviderForm,
    configuration_from_form,
    populate_form,
)
from app.access.identity_providers.notifications import IdentityProviderFeedbackSource, identity_provider_feedback
from app.access.identity_providers.provisioning import (
    IdentityProjectionError,
    assign_projection_role_choices,
    assign_provider_choices,
    provision_external_identity,
)
from app.access.identity_providers.provisioning_proof import (
    ProjectionProofError,
    issue_projection_proof,
    verify_projection_proof,
)
from app.access.identity_providers.registration_proof import issue_registration_proof, verify_registration_proof
from app.access.identity_providers.repository import get_identity_provider
from app.access.identity_providers.service import (
    IdentityProviderCredentialError,
    ProviderIdentityRebindError,
    assign_provider_role_choices,
    build_identity_provider_payload,
    commit_identity_projection,
    create_identity_provider,
    database_credential_candidate,
    normalize_provider_filters,
    provider_default_role_assignment_error,
    rollback_identity_provider_transaction,
    update_identity_provider,
)
from app.access.rbac.decorators import permission_required
from app.common.admin_audit import record_admin_event
from app.models import IdentityProvider, User
from app.platform_operations.notifications.feedback import OperationalDeliveryPolicy

bp = Blueprint('identity_providers', __name__, url_prefix='/access/identity-providers')


def _form_context(form: IdentityProviderForm, provider: IdentityProvider | None, **extra):
    selected_key = str(form.provider_key.data or (provider.provider_key if provider else '') or '').strip().lower()
    selected_definition = provider_definition(selected_key) if selected_key else None
    return {
        'form': form,
        'provider': provider,
        'provider_options': configurable_provider_definitions(),
        'legacy_credential': provider is not None and credential_source(provider) == 'env',
        'selected_definition': selected_definition,
        **extra,
    }


@bp.get('/')
@permission_required('identity_providers.view')
def index():
    filters = normalize_provider_filters(request.args.to_dict())
    payload = build_identity_provider_payload(filters)
    # Overview is always visible. The tab selects only the records workspace.
    # Legacy ?tab=overview links continue to resolve to the default registry.
    payload['active_tab'] = 'directory' if request.args.get('tab') == 'directory' else 'providers'
    if request.headers.get('HX-Request') == 'true' and request.headers.get('HX-History-Restore-Request') != 'true':
        # Workspace navigation and registry filters have distinct HTMX targets.
        # Returning the registry for a tab swap would discard its wrapper/tabs.
        if request.headers.get('HX-Target') == 'identity-provider-workspace':
            return render_template('access/identity_providers/partials/_workspace.html', **payload)
        # Filter/Rows/pagination replace only the embedded registry. The
        # surrounding workspace owns the outer border, radius and shadow.
        return render_template('access/identity_providers/partials/_registry.html', embedded=True, **payload)
    return render_template('access/identity_providers/index.html', **payload)


@bp.route('/new', methods=['GET', 'POST'])
@permission_required('identity_providers.manage')
def create():
    actor = cast(User, current_user)
    form = IdentityProviderForm()
    assign_provider_role_choices(form, actor=actor)
    if form.validate_on_submit():
        role_error = provider_default_role_assignment_error(
            actor, form.default_role_id.data, jit_enabled=bool(form.jit_enabled.data)
        )
        if role_error:
            form.default_role_id.errors = [*form.default_role_id.errors, role_error]
            return render_template('access/identity_providers/form.html', **_form_context(form, None))
        verified, verification_message = verify_registration_proof(
            token=request.form.get('connection_test_proof'), form=form, user_id=actor.id
        )
        if not verified:
            identity_provider_feedback(
                actor=actor,
                event_type='identity_provider_registration_blocked',
                status='error',
                title='Connection Test Required',
                message=verification_message,
                source=IdentityProviderFeedbackSource(
                    provider_key=str(form.provider_key.data or ''),
                ),
                delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
            )
            return render_template('access/identity_providers/form.html', **_form_context(form, None))
        try:
            provider = create_identity_provider(
                configuration_from_form(form), service_secret=form.submitted_service_credential()
            )
        except (IdentityProviderCredentialError, ExternalProviderError, SsoProviderError, SsoAdmissionError):
            form.key.errors = [*form.key.errors, 'Credential validation failed. Re-enter the credential and test again.']
        except IntegrityError:
            form.key.errors = [*form.key.errors, 'Provider key already exists.']
        except SQLAlchemyError:
            rollback_identity_provider_transaction()
            current_app.logger.error('Failed to create identity provider configuration.')
            form.key.errors = [*form.key.errors, 'The provider could not be saved. Please retry.']
            identity_provider_feedback(
                actor=actor,
                event_type='identity_provider_create_failed',
                status='error',
                title='Provider creation failed',
                message='No provider configuration was saved.',
            )
        else:
            identity_provider_feedback(
                actor=actor,
                event_type='identity_provider_created',
                status='success',
                title='Identity provider created',
                message=f'{provider.display_name} configuration was created.',
                source=IdentityProviderFeedbackSource(
                    provider_id=provider.id,
                    provider_key=provider.provider_key,
                ),
            )
            return redirect(url_for('identity_providers.index'))
    return render_template('access/identity_providers/form.html', **_form_context(form, None))


@bp.route('/<int:provider_id>/edit', methods=['GET', 'POST'])
@permission_required('identity_providers.manage')
def edit(provider_id: int):
    provider = get_identity_provider(provider_id)
    if provider is None:
        abort(404)
    actor = cast(User, current_user)
    form = IdentityProviderForm()
    assign_provider_role_choices(form, actor=actor)
    form.existing_credential = credential_source(provider) in {'database', 'openbao'}
    if request.method == 'GET':
        populate_form(form, provider)
    if form.validate_on_submit():
        role_error = provider_default_role_assignment_error(
            actor, form.default_role_id.data, jit_enabled=bool(form.jit_enabled.data)
        )
        if role_error:
            form.default_role_id.errors = [*form.default_role_id.errors, role_error]
            return render_template('access/identity_providers/form.html', **_form_context(form, provider))
        revoked_identity_count = 0
        try:
            _, revoked_identity_count = update_identity_provider(
                provider, configuration_from_form(form), service_secret=form.submitted_service_credential()
            )
        except (IdentityProviderCredentialError, ExternalProviderError, SsoProviderError, SsoAdmissionError):
            form.key.errors = [*form.key.errors, 'Credential validation failed. Re-enter the credential and test again.']
        except ProviderIdentityRebindError as exc:
            if form.provider_key.data != provider.provider_key:
                form.provider_key.errors = [*form.provider_key.errors, str(exc)]
            else:
                form.key.errors = [*form.key.errors, str(exc)]
        except IntegrityError:
            form.key.errors = [*form.key.errors, 'Provider key already exists.']
        except SQLAlchemyError:
            rollback_identity_provider_transaction()
            current_app.logger.error('Failed to update identity provider id %s.', provider.id)
            form.key.errors = [*form.key.errors, 'The provider changes could not be saved. Please retry.']
            identity_provider_feedback(
                actor=actor,
                event_type='identity_provider_update_failed',
                status='error',
                title='Provider update failed',
                message='No provider configuration changes were saved.',
                source=IdentityProviderFeedbackSource(
                    provider_id=provider.id,
                    provider_key=provider.provider_key,
                ),
            )
        else:
            identity_provider_feedback(
                actor=actor,
                event_type='identity_provider_updated',
                status='success',
                title='Identity provider updated',
                message=(
                    f'{provider.display_name} authentication is disabled. '
                    f'{revoked_identity_count} linked account session generation(s) invalidated.'
                    if not provider.enabled
                    else f'{provider.display_name} configuration was updated.'
                ),
                source=IdentityProviderFeedbackSource(
                    provider_id=provider.id,
                    provider_key=provider.provider_key,
                ),
            )
            return redirect(url_for('identity_providers.index'))
    return render_template('access/identity_providers/form.html', **_form_context(form, provider))


@bp.post('/test')
@bp.post('/<int:provider_id>/test')
@permission_required('identity_providers.manage')
def test_configuration(provider_id: int | None = None):
    provider = get_identity_provider(provider_id) if provider_id is not None else None
    if provider_id is not None and provider is None:
        abort(404)
    actor = cast(User, current_user)
    form = IdentityProviderForm()
    assign_provider_role_choices(form, actor=actor)
    form.existing_credential = provider is not None and credential_source(provider) in {'database', 'openbao'}
    status = 'error'
    title = 'Connection Test Blocked'
    message = 'Complete the required provider fields before testing the current configuration.'
    registration_proof = ''
    if form.validate_on_submit():
        role_error = provider_default_role_assignment_error(
            actor, form.default_role_id.data, jit_enabled=bool(form.jit_enabled.data)
        )
        if role_error:
            form.default_role_id.errors = [*form.default_role_id.errors, role_error]
        else:
            try:
                configuration = configuration_from_form(form)
                secret = form.submitted_service_credential()
                if provider is None or secret is not None or credential_source(provider) == 'database':
                    database_credential_candidate(configuration, secret, provider)
                    message = 'Provider configuration validated. Re-enter new credentials before saving.'
                else:
                    if credential_source(provider) != 'env':
                        raise ExternalProviderError('Validate the committed provider or enter a replacement credential.')
                    candidate = IdentityProvider()
                    apply_identity_provider_configuration(candidate, configuration)
                    message = validate_identity_provider(candidate)
            except (IdentityProviderCredentialError, ExternalProviderError, SsoProviderError, SsoAdmissionError):
                title, message = 'Connection Test Failed', 'Provider configuration or credential validation failed.'
            else:
                status, title = 'success', 'Connection Test Passed'
                if provider is None:
                    registration_proof = issue_registration_proof(form=form, user_id=actor.id)

    # Connection tests use canonical feedback while preserving unsaved form values.
    # Only failures enter the Notification Deck; both outcomes retain Activity Audit.
    identity_provider_feedback(
        actor=actor,
        event_type='identity_provider_connection_tested',
        status=status,
        title=title,
        message=message,
        source=IdentityProviderFeedbackSource(
            provider_id=provider.id if provider else None,
            provider_key=str(form.provider_key.data or ''),
        ),
        delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
    )
    # PasswordField renders empty; also drop the submitted value from form state.
    form.bind_password.data = None
    form.client_secret.data = None
    return render_template(
        'access/identity_providers/form.html',
        **_form_context(form, provider, registration_proof=registration_proof),
    )


@bp.post('/<int:provider_id>/validate')
@permission_required('identity_providers.manage')
def validate(provider_id: int):
    actor = cast(User, current_user)
    provider = get_identity_provider(provider_id)
    if provider is None:
        abort(404)
    status, title = 'success', 'Provider validation passed'
    try:
        message = validate_identity_provider(provider)
    except (ExternalProviderError, SsoProviderError, SsoAdmissionError) as exc:
        status, title, message = 'error', 'Provider validation failed', str(exc)
    identity_provider_feedback(
        actor=actor,
        event_type='identity_provider_validated',
        status=status,
        title=title,
        message=message,
        source=IdentityProviderFeedbackSource(
            provider_id=provider.id,
            provider_key=provider.provider_key,
        ),
    )
    return redirect(url_for('identity_providers.index'))


@bp.route('/directory-provisioning', methods=['GET', 'POST'])
@permission_required('identity_providers.provision')
def directory_provisioning():
    actor = cast(User, current_user)
    search_form = ExternalIdentitySearchForm()
    provision_form = ExternalIdentityProvisionForm()
    assign_provider_choices(search_form)
    assign_projection_role_choices(provision_form, actor=actor)
    results: list[ExternalIdentity] = []
    projection_proofs: dict[str, str] = {}
    selected_provider = None
    if search_form.validate_on_submit() and search_form.submit.data:
        selected_provider = get_identity_provider(search_form.provider_id.data)
        if selected_provider is not None:
            try:
                results = get_directory_provider_adapter(selected_provider.adapter_key).search(
                    selected_provider, search_form.query.data or ''
                )
                projection_proofs = {
                    identity.subject: issue_projection_proof(
                        provider_id=selected_provider.id,
                        identity=identity,
                        user_id=int(current_user.id),
                    )
                    for identity in results
                }
            except (ExternalProviderError, DirectoryProviderError) as exc:
                identity_provider_feedback(
                    actor=actor,
                    event_type='external_identity_search_failed',
                    status='error',
                    title='Directory search failed',
                    message=str(exc),
                    source=IdentityProviderFeedbackSource(
                        provider_id=selected_provider.id,
                        provider_key=selected_provider.provider_key,
                    ),
                )
    return render_template(
        'access/identity_providers/directory_provisioning.html',
        search_form=search_form,
        provision_form=provision_form,
        results=results,
        selected_provider=selected_provider,
        projection_proofs=projection_proofs,
        active_tab='directory',
    )


@bp.post('/directory-provisioning/provision')
@permission_required('identity_providers.provision')
def provision_identity():
    actor = cast(User, current_user)
    form = ExternalIdentityProvisionForm()
    assign_projection_role_choices(form, actor=actor)
    if not form.validate_on_submit():
        identity_provider_feedback(
            actor=actor,
            event_type='external_identity_provision_failed',
            status='error',
            title='Provisioning failed',
            message='The external identity request was incomplete.',
        )
        return redirect(url_for('identity_providers.directory_provisioning'))

    provider_id_raw = (form.provider_id.data or '').strip()
    role_id = form.role_id.data
    if not provider_id_raw.isdigit() or role_id is None:
        return redirect(url_for('identity_providers.directory_provisioning'))

    provider = get_identity_provider(int(provider_id_raw))
    if (
        provider is None
        or not provider.enabled
        or provider_definition(provider.provider_key).family != AuthProviderFamily.DIRECTORY
    ):
        identity_provider_feedback(
            actor=actor,
            event_type='external_identity_provision_failed',
            status='error',
            title='Provisioning failed',
            message='The selected directory provider is unavailable.',
        )
        return redirect(url_for('identity_providers.directory_provisioning'))

    try:
        identity = verify_projection_proof(
            token=form.projection_proof.data or '',
            provider_id=provider.id,
            user_id=int(current_user.id),
        )
        user = provision_external_identity(
            actor=actor,
            provider=provider,
            identity=identity,
            role_id=role_id,
            is_active=bool(form.is_active.data),
        )
        record_admin_event(
            actor=actor,
            action='user.external_identity_provisioned',
            target=user,
            summary=f'Provisioned directory identity {user.username}.',
            metadata={'provider_key': provider.provider_key, 'provider_instance_key': provider.key},
        )
        commit_identity_projection()
    except (IdentityProjectionError, ProjectionProofError) as exc:
        rollback_identity_provider_transaction()
        identity_provider_feedback(
            actor=actor,
            event_type='external_identity_provision_failed',
            status='error',
            title='Provisioning failed',
            message=str(exc),
            source=IdentityProviderFeedbackSource(
                provider_id=provider.id,
                provider_key=provider.provider_key,
            ),
        )
    except SQLAlchemyError:
        rollback_identity_provider_transaction()
        current_app.logger.exception(
            'Directory identity projection transaction failed for provider id %s.', provider.id
        )
        identity_provider_feedback(
            actor=actor,
            event_type='external_identity_provision_failed',
            status='error',
            title='Provisioning failed',
            message='The identity could not be provisioned because the database transaction failed. Please retry.',
            source=IdentityProviderFeedbackSource(
                provider_id=provider.id,
                provider_key=provider.provider_key,
            ),
        )
    else:
        identity_provider_feedback(
            actor=actor,
            event_type='external_identity_provisioned',
            status='success',
            title='Directory user provisioned',
            message=f'{user.username} can authenticate through {provider.display_name}.',
            source=IdentityProviderFeedbackSource(
                provider_id=provider.id,
                provider_key=provider.provider_key,
            ),
        )
    return redirect(url_for('users.index'))
