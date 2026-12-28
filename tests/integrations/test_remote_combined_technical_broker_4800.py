"""New combined material read proof, never a facts broker receipt."""

from dataclasses import replace
from datetime import timedelta

from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_material_4800 import material_owner as material_owner
from test_remote_combined_technical_replacement_owner_4800 import replacement_owner as replacement_owner

from app.infrastructure_automation import remote_combined_technical_broker as service
from app.infrastructure_automation import remote_combined_technical_material as material

_PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
_PIN = 'c' * 64
_NONCE = 'b' * 64


def test_combined_broker_proof_requires_committed_new_marker_and_exact_nonce(material_owner):
    session, values, state, now, start, proof, plan = material_owner
    with session.begin():
        assert (
            service.authorize_combined_material_read(
                **values,
                start=start,
                reviewer_key=state[2],
                project=_PROJECT,
                broker_public_sha256=_PIN,
                nonce=_NONCE,
                now=now + timedelta(seconds=4),
            )
            is None
        )
        receipt = material.stage_combined_material_use(**values, start=start, now=now + timedelta(seconds=4))
        assert receipt is not None
    with session.begin():
        assert (
            service.authorize_combined_material_read(
                **values,
                start=start,
                reviewer_key=state.checker_signer,
                project=_PROJECT,
                broker_public_sha256=_PIN,
                nonce=_NONCE,
                now=now + timedelta(seconds=5),
            )
            is None
        )
        signed = service.authorize_combined_material_read(
            **values,
            start=start,
            reviewer_key=state[2],
            project=_PROJECT,
            broker_public_sha256=_PIN,
            nonce=_NONCE,
            now=now + timedelta(seconds=5),
        )
        assert signed is not None
        args = dict(
            binding=values['binding'],
            targets=values['targets'],
            plan=plan,
            receipt=receipt,
            replacement=proof,
            reviewer_key=state[0].reviewer_key,
            project=_PROJECT,
            broker_public_sha256=_PIN,
            nonce=_NONCE,
            now=now + timedelta(seconds=6),
        )
        assert service.verify_combined_material_read_proof(signed, **args)
        for change in (
            {'nonce': 'd' * 64},
            {'broker_public_sha256': 'd' * 64},
            {'project': 'kaori-dev-fresh-vscode-' + 'd' * 16},
            {'now': receipt.expires_at},
            {'reviewer_key': state[0].result_root_key},
            {'receipt': replace(receipt, fingerprint='e' * 64)},
        ):
            assert not service.verify_combined_material_read_proof(signed, **(args | change))
