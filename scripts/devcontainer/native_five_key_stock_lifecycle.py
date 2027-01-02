"""Stock outer portable lifecycle binding for the private five-key ceremony.

This code runs only inside the source-bound outer operator, under its existing
global and project locks. It owns no recovery credential and does not launch
or authorize a key. A session ref cannot be reused after its operator exits.
"""

from __future__ import annotations

import json
import secrets
import subprocess
from datetime import timedelta
from hashlib import sha256

from scripts.devcontainer import combined_native_setup_host_job as host_job
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.managed_workspace_rebind import public_pin
from scripts.devcontainer.portable_native_setup_display import _scope, _utc

SCHEMA = 'kaori.automation.native_five_key_stock_begin.v1'


def _deny():
    return ValueError('Protected stock five-key lifecycle refused; preserve exact attempt')


def _decode_hex(value, *, limit):
    if type(value) is not str or not 0 < len(value) <= 2 * limit:
        raise _deny()
    raw = bytes.fromhex(value)
    if raw.hex() != value:
        raise _deny()
    return raw


def qualify_begin(begin, *, now):
    try:
        if type(begin) is not dict or set(begin) not in (
            {'schema', 'scope', 'offer_fingerprint', 'permit', 'expires_at'},
            {'schema', 'scope', 'offer_fingerprint', 'permit', 'expires_at', 'offer_expires_at'},
        ):
            raise _deny()
        if begin['schema'] != SCHEMA or not offer._hex(begin['offer_fingerprint']):
            raise _deny()
        _scope(begin['scope'])
        expires = _utc(begin['expires_at'])
        timed = 'offer_expires_at' in begin
        if not now < expires <= now + timedelta(minutes=30 if timed else 15):
            raise _deny()
        if timed and not expires <= _utc(begin['offer_expires_at']) <= now + timedelta(minutes=45):
            raise _deny()
        raw = _decode_hex(begin['permit'], limit=16384)
        return json.loads(canonical(begin)), raw
    except Exception:
        raise _deny() from None


def _workspace(scope):
    ident = host_job._docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + scope['project'],
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    if (
        not host_job._hex(ident)
        or host_job._docker('inspect', '--type', 'container', '--format', '{{.Image}}', ident) != scope['image']
    ):
        raise _deny()
    return ident


def _invoke(args):
    return subprocess.check_output(['docker', *args], timeout=20, stderr=subprocess.DEVNULL)


class StockFiveKeyLifecycle:
    """Own actual portable lock/current deployment readback for one operator session."""

    def __init__(self, begin, *, checkout, clock):
        try:
            self._clock = clock
            self.begin, self._permit_wire = qualify_begin(begin, now=clock())
            self.scope = self.begin['scope']
            self._begin_wire = canonical(self.begin)
            self._checkout = checkout
            self._state = host_job._require_host_context(self.scope, checkout)
            self._workspace = _workspace(self.scope)
            self.pin = public_pin(_invoke, self._workspace)
            self.permit = issuer.verify_install_permit(
                self._permit_wire,
                self.pin,
                project=self.scope['project'],
                source=self.scope['source'],
                now=clock(),
            )
            if (self.permit.cluster_id, self.permit.workspace_image, self.permit.connection_id) != (
                self.scope['cluster'],
                self.scope['image'],
                self.scope['connection_id'],
            ) or _utc(self.begin.get('offer_expires_at', self.begin['expires_at'])) > self.permit.expires_at:
                raise _deny()
            self._nonce = secrets.token_hex(32)
            self._ref = sha256(
                canonical(
                    dict(
                        schema='kaori.automation.native_five_key_stock_lifecycle.v1',
                        scope=self.scope,
                        offer_fingerprint=self.begin['offer_fingerprint'],
                        permit_ref=self.permit.evidence_ref,
                        workspace=self._workspace,
                        nonce=self._nonce,
                        expires_at=self.begin['expires_at'],
                        **({'offer_expires_at': self.begin['offer_expires_at']} if 'offer_expires_at' in self.begin else {}),
                    )
                )
            ).hexdigest()
            self.current()
        except Exception:
            raise _deny() from None

    def local(self):
        """Cheap actual lock check, not a caller-supplied boolean."""
        try:
            if (
                canonical(self.begin) != self._begin_wire
                or not self._clock() < _utc(self.begin['expires_at']) <= self.permit.expires_at
            ):
                raise _deny()
            host_job._locks(self._state)
            return self._ref
        except Exception:
            raise _deny() from None

    def current(self):
        """Requalify actual stock deployment, source, pin and permit."""
        try:
            self.local()
            if (
                qualify_begin(self.begin, now=self._clock()) != (self.begin, self._permit_wire)
                or host_job._require_host_context(self.scope, self._checkout) != self._state
                or _workspace(self.scope) != self._workspace
                or public_pin(_invoke, self._workspace) != self.pin
                or issuer.verify_install_permit(
                    self._permit_wire,
                    self.pin,
                    project=self.scope['project'],
                    source=self.scope['source'],
                    now=self._clock(),
                )
                != self.permit
            ):
                raise _deny()
            return self.local()
        except Exception:
            raise _deny() from None

    def presentation(self):
        return dict(
            project=self.scope['project'],
            scope=dict(self.scope),
            offer_fingerprint=self.begin['offer_fingerprint'],
            lifecycle_ref=self.current(),
            owner_pin=self.pin.hex(),
            permit_ref=self.permit.evidence_ref,
            expires_at=self.begin['expires_at'],
            **{flag: False for flag in offer.FLAGS},
        )

    def qualify_packet(self, packet):
        """Stdlib-only exact public gate; typed rederivation remains host and child."""
        try:
            ref = self.current()
            if type(packet) is not bytes or not 0 < len(packet) <= 65536:
                raise _deny()
            row = json.loads(packet)
            if (
                type(row) is not dict
                or canonical(row) != packet
                or set(row)
                != {
                    'schema',
                    'lifecycle_ref',
                    'owner_pin',
                    'network_source',
                    'intent_wire',
                    'offer_wire',
                    'approval',
                    *offer.FLAGS,
                }
                or row['schema'] != 'kaori.automation.native_five_key_dispatch.v1'
                or row['lifecycle_ref'] != ref
                or row['owner_pin'] != self.pin.hex()
                or any(row[f] is not False for f in offer.FLAGS)
            ):
                raise _deny()
            raw = _decode_hex(row['offer_wire'], limit=offer.LIMIT)
            value = offer.parse_key_offer(raw, now=self._clock())
            intent = _decode_hex(row['intent_wire'], limit=16384)
            deployment = {
                k: value[k] for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
            }
            deployment.update(cluster_id=self.scope['cluster'], expires_at=value['expires_at'])
            if (
                value['scope'] != self.scope
                or sha256(raw).hexdigest() != self.begin['offer_fingerprint']
                or value['deployment_ref'] != self.permit.deployment_ref
                or (value['source_owner_id'], value['checker_id'])
                != (self.permit.source_owner_id, self.permit.checker_id)
                or value['expires_at'] != self.begin.get('offer_expires_at', self.begin['expires_at'])
                or ('approval_expires_at' in value) != ('offer_expires_at' in self.begin)
                or _utc(value['expires_at']) > self.permit.expires_at
                or offer.build_key_offer_from_intent_wire(
                    intent, deployment, now=self._clock(), legacy_binding=value.get('legacy_custody_binding')
                )
                != raw
            ):
                raise _deny()
            decision = row['approval']
            if (
                type(decision) is not dict
                or set(decision)
                != {
                    'scope',
                    'offer_fingerprint',
                    'intent_fingerprint',
                    'independent_owner_ref',
                    'owner_decision',
                    'checker_decision',
                    *offer.FLAGS,
                    *offer.decision_fields(value),
                }
                or decision['scope'] != self.scope
                or decision['offer_fingerprint'] != self.begin['offer_fingerprint']
                or decision['intent_fingerprint'] != value['intent_fingerprint']
                or decision['independent_owner_ref'] != value['independent_owner_ref']
                or not all(offer._hex(decision[k]) for k in ('owner_decision', 'checker_decision'))
                or decision['owner_decision'] == decision['checker_decision']
                or any(decision[f] is not False for f in offer.FLAGS)
            ):
                raise _deny()
            if offer.qualify_operation_window(value, decision, now=self._clock()).isoformat() != self.begin['expires_at']:
                raise _deny()
            network = row['network_source']
            if (
                type(network) is not dict
                or set(network)
                != {
                    'host_ref',
                    'source_fingerprint',
                    'evidence_ref',
                    'members',
                    'forwarding',
                    'complete_enforcement',
                }
                or network['source_fingerprint'] != value['network_source_fingerprint']
                or network['forwarding'] != 'unknown'
                or network['complete_enforcement'] is not False
                or not all(offer._hex(network[k]) for k in ('host_ref', 'evidence_ref'))
                or type(network['members']) is not list
                or len(network['members']) != 3
                or any(
                    type(m) is not dict or set(m) != {'asset_id', 'address', 'nic_sha256'} for m in network['members']
                )
                or self.current() != ref
            ):
                raise _deny()
            return row
        except Exception:
            raise _deny() from None
