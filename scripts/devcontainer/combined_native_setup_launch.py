"""Stock installer host's exact phase mount plan for managed native source setup.

No provider tokens, private key files, Docker socket, worker access, generic
command or service installation. The native phase consumer independently
requalifies every protected mount and the same approved scope.
"""

from __future__ import annotations

import re
from hashlib import sha256

from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_docker import VOLUME, private_subpath
from scripts.devcontainer.portable_worker_custody_setup import _binding

PURPOSES = ('dns_resolution', 'independent_clock_reference', 'network_path_policy', 'privileged_identity')
ENROLLMENT_PHASES = frozenset({'prepare-enrollment', 'read-enrollment'})
RENEWAL_PHASES = frozenset({'prepare-renewal', 'read-renewal'})
SOURCE_PHASES = ENROLLMENT_PHASES | RENEWAL_PHASES | {'publish-source-identity'}
CATALOG_PHASES = SOURCE_PHASES | {'prepare-package'}
FULL_SELECTION_PHASES = frozenset(
    {'prepare-full-selection', 'publish-full-selection', 'read-full-selection', 'read-full-attachment'}
)
PHASES = (
    SOURCE_PHASES
    | FULL_SELECTION_PHASES
    | frozenset(
        {
            'prepare-package',
            'publish-package',
            'read-package',
            'publish-status',
            'activate-package',
            'select-package',
            'read-installed-package',
        }
    )
)


def _deny():
    return ValueError('Protected native setup launch scope or phase refused')


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def native_setup_phase_mounts(
    *, scope, catalog_fingerprint, intent_fingerprint, predecessor_fingerprint, phase, source_purpose=None
):
    """Return only the canonical mount declarations needed for one phase."""
    if (
        type(scope) is not dict
        or set(scope)
        != {'project', 'cluster', 'source', 'image', 'connection_id', 'source_review_fingerprint', 'ee_digest'}
        or type(phase) is not str
        or phase not in PHASES
        or not _digest(catalog_fingerprint)
        or (source_purpose not in PURPOSES if phase == 'publish-source-identity' else source_purpose is not None)
        or (
            predecessor_fingerprint is not None
            and (not _digest(predecessor_fingerprint) or predecessor_fingerprint == catalog_fingerprint)
        )
        or (phase in ENROLLMENT_PHASES and predecessor_fingerprint is not None)
        or (phase in RENEWAL_PHASES and predecessor_fingerprint is None)
        or (intent_fingerprint is None if phase not in CATALOG_PHASES else intent_fingerprint is not None)
        or (intent_fingerprint is not None and not _digest(intent_fingerprint))
        or type(scope['connection_id']) is not int
        or scope['connection_id'] <= 0
        or not _digest(scope['source_review_fingerprint'])
        or type(scope['ee_digest']) is not str
        or re.fullmatch(r'sha256:[a-f0-9]{64}', scope['ee_digest']) is None
    ):
        raise _deny()
    _binding(scope['project'], scope['cluster'], scope['source'], scope['image'])
    project = scope['project']
    ref = sha256(canonical(scope)).hexdigest()
    prefix = 'combined-independent-witness/'
    initial = sha256(
        canonical(
            {
                'schema': 'kaori.automation.native_source_owner_renewal_job.v1',
                'operation': 'initial_enrollment',
                'scope': scope,
                'catalog_fingerprint': catalog_fingerprint,
            }
        )
    ).hexdigest()
    key = predecessor_fingerprint or initial

    def mount(relative, target, *, readonly=True):
        return (
            f'type=volume,source={VOLUME},volume-subpath={private_subpath(project, prefix + relative)},'
            f'volume-nocopy,target={target}' + (',readonly' if readonly else '')
        )

    if phase == 'publish-source-identity':
        return (
            mount(
                f'source-identity/{ref}/{catalog_fingerprint}/{source_purpose}',
                '/run/kaori/combined-native-source-identity-writer',
                readonly=False,
            ),
        )
    source_catalog = predecessor_fingerprint if phase in RENEWAL_PHASES else catalog_fingerprint
    result = tuple(
        mount(f'source-identity/{ref}/{source_catalog}/{p}', '/run/kaori/combined-native-source-identity/' + p)
        for p in PURPOSES
    )
    if phase in ENROLLMENT_PHASES | RENEWAL_PHASES:
        writer = phase in ('prepare-enrollment', 'prepare-renewal')
        return result + (
            mount(
                f'source-owner-job/{ref}/{key}',
                '/run/kaori/native-source-owner-job' + ('-writer' if writer else ''),
                readonly=not writer,
            ),
            mount(f'source-active-selection/{ref}', '/run/kaori/native-source-active'),
        )
    if phase == 'prepare-package':
        return result
    writer = phase == 'publish-package'
    result += (
        mount(
            'installation/' + intent_fingerprint,
            '/run/kaori/combined-native-installation-package' + ('-writer' if writer else ''),
            readonly=not writer,
        ),
    )
    if phase in ('publish-package', 'read-package'):
        return result
    writer = phase == 'publish-status'
    result += (
        mount(
            'setup-status/' + intent_fingerprint,
            '/run/kaori/combined-native-setup-status' + ('-writer' if writer else ''),
            readonly=not writer,
        ),
    )
    if phase == 'publish-status':
        return result
    writer = phase == 'activate-package'
    result += (
        mount(
            f'source-owner-job/{ref}/{key}',
            '/run/kaori/native-source-owner-job' + ('-writer' if writer else ''),
            readonly=not writer,
        ),
    )
    writer = phase == 'select-package'
    result += (
        mount(
            f'source-active-selection/{ref}',
            '/run/kaori/native-source-active' + ('-writer' if writer else ''),
            readonly=not writer,
        ),
    )
    if phase in ('publish-full-selection', 'read-full-selection', 'read-full-attachment'):
        writer = phase == 'publish-full-selection'
        result += (
            mount(
                'full-selection/' + intent_fingerprint,
                '/run/kaori/combined-native-full-selection' + ('-writer' if writer else ''),
                readonly=not writer,
            ),
        )
    return result


MAX_FRAME = 131072
REQUEST_FIELDS = {
    'scope',
    'phase',
    'catalog_fingerprint',
    'predecessor_fingerprint',
    'catalog_wire',
    'predecessor_wire',
    'issued_at',
    'expires_at',
    'intent_fingerprint',
    'package_fingerprint',
    'package_wire',
}


def _public_bytes(value, *, maximum):
    if (
        type(value) is not str
        or not 0 < len(value) <= maximum * 2
        or len(value) % 2
        or re.fullmatch(r'[a-f0-9]+', value) is None
    ):
        raise _deny()
    return bytes.fromhex(value)


def validate_native_setup_request(request):
    """Exact bounded public phase data; approval remains a separate live port."""
    from scripts.devcontainer.fresh_native_custody_exchange import _time

    if type(request) is not dict or len(canonical(request)) > MAX_FRAME:
        raise _deny()
    source_receipt = request.get('phase') == 'publish-source-identity'
    full_selection = request.get('phase') in FULL_SELECTION_PHASES
    extra = {'source_purpose', 'source_receipt_wire'} if source_receipt else set()
    if full_selection:
        extra.add('deployment_fingerprint')
        if request['phase'] == 'read-full-attachment':
            extra.add('policy_generation')
            if not _digest(request.get('policy_generation')):
                raise _deny()
        if not _digest(request.get('deployment_fingerprint')):
            raise _deny()
    if set(request) != REQUEST_FIELDS | extra:
        raise _deny()
    if source_receipt:
        _public_bytes(request['source_receipt_wire'], maximum=16384)
    result = native_setup_phase_mounts(
        **{
            k: request[k]
            for k in ('scope', 'phase', 'catalog_fingerprint', 'predecessor_fingerprint', 'intent_fingerprint')
        },
        source_purpose=request.get('source_purpose'),
    )
    if sha256(_public_bytes(request['catalog_wire'], maximum=4096)).hexdigest() != request['catalog_fingerprint']:
        raise _deny()
    if request['predecessor_fingerprint'] is None:
        if request['predecessor_wire'] is not None:
            raise _deny()
    elif (
        sha256(_public_bytes(request['predecessor_wire'], maximum=4096)).hexdigest()
        != request['predecessor_fingerprint']
    ):
        raise _deny()
    if not _time(request['issued_at']) < _time(request['expires_at']):
        raise _deny()
    phase = request['phase']
    if phase in CATALOG_PHASES:
        if request['package_fingerprint'] is not None or request['package_wire'] is not None:
            raise _deny()
    elif not _digest(request['package_fingerprint']):
        raise _deny()
    elif phase == 'publish-package':
        if sha256(_public_bytes(request['package_wire'], maximum=16384)).hexdigest() != request['package_fingerprint']:
            raise _deny()
    elif request['package_wire'] is not None:
        raise _deny()
    if phase == 'read-full-attachment':
        result += (
            f'type=volume,source={VOLUME},volume-subpath='
            f'{private_subpath(request["scope"]["project"], "combined-independent-witness/policy/" + request["policy_generation"])},'
            'volume-nocopy,target=/run/kaori/combined-provider-dns-policy,readonly',
        )
    return result


def expected_full_attachment_layout(request, coordinator_mounts):
    from scripts.devcontainer.portable_docker import VOLUME_KEY

    if request['phase'] != 'read-full-attachment':
        raise _deny()
    mounts = validate_native_setup_request(request)
    project = request['scope']['project']

    def workspace(relative, target):
        return dict(
            type='volume',
            source=VOLUME_KEY,
            target=target,
            read_only=True,
            volume=dict(nocopy=True, subpath=private_subpath(project, 'combined-independent-witness/' + relative)),
        )

    fragment = dict(
        services={
            'workspace': {
                'volumes': [
                    workspace(
                        'setup-status/' + request['intent_fingerprint'], '/run/kaori/combined-native-setup-status'
                    ),
                    workspace('policy/' + request['policy_generation'], '/run/kaori/combined-provider-dns-policy'),
                ]
            }
        },
        volumes={VOLUME_KEY: {'external': True, 'name': VOLUME}},
    )
    # Source readers, journal and active marker are private controller mounts;
    # no status writer, key, credential or broad directory is carried over.
    controller = [mounts[4], mounts[-2], *coordinator_mounts, mounts[-3], mounts[-4], *mounts[:4]]
    return dict(
        mode='full_preparation',
        workspace_fragment=fragment,
        controller_public_mounts=controller,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )


def public_custody_readback(value):
    """Encode only canonical host public custody snapshot, never role key material."""
    from scripts.devcontainer.portable_technical_witness_install import (
        CompletedTechnicalCustody,
        PriorCustody,
        TechnicalCustodyPreflight,
    )

    if (
        type(value) is not TechnicalCustodyPreflight
        or type(value.prior) is not PriorCustody
        or any(
            v is not False
            for v in (value.execution_authorized, value.enrollment_authorized, value.provider_registration_authorized)
        )
    ):
        raise _deny()
    prior = {'workloads': list(value.prior.workloads), 'roots': list(value.prior.roots)}
    completed = None
    if value.state == 'qualified':
        item = value.completed
        if type(item) is not CompletedTechnicalCustody or item.prior != value.prior:
            raise _deny()
        completed = dict(
            origin=item.origin, intake=item.intake.hex(), proof=item.proof.hex(), pins=[list(row) for row in item.pins]
        )
    elif value.state != 'custody_required' or value.completed is not None:
        raise _deny()
    row = {'state': value.state, 'prior': prior, 'completed': completed}
    if len(canonical(row)) > MAX_FRAME:
        raise _deny()
    return row
