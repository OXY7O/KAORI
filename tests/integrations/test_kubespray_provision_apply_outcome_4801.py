"""Contract tests for shaped, credential-free Kubespray Runner output (#4801)."""

import unittest

from app.infrastructure_automation.kubernetes.provision_apply_outcome import ProvisionApplyOutcomeStream

HOSTS = ('lab-1', 'lab-2', 'lab-3')


def final_stats():
    return {
        'event': 'playbook_on_stats',
        'stdout': 'not for persistence',
        'event_data': {
            'processed': dict.fromkeys(HOSTS, 1),
            'ok': dict.fromkeys(HOSTS, 6),
            'changed': {'lab-1': 2},
            'failures': {},
            'dark': {},
            'artifact_data': {'secret': 'not for persistence'},
        },
    }


class ProvisionApplyOutcomeTest(unittest.TestCase):
    def test_healthy_exact_host_recap_returns_only_application_summary(self):
        stream = ProvisionApplyOutcomeStream(HOSTS)
        self.assertFalse(stream.event_handler({'event': 'runner_on_ok', 'event_data': {'secret': 'discard'}}))
        self.assertFalse(stream.event_handler(final_stats()))
        summary = stream.finish(status='successful', rc=0)
        self.assertIsNotNone(summary)
        self.assertEqual(summary.completed_hosts, 3)
        self.assertIs(summary.cluster_verified, False)
        self.assertIs(summary.remote_cessation_verified, False)
        self.assertNotIn('lab-', repr(summary))
        self.assertNotIn('persistence', repr(summary))
        self.assertIsNone(stream.finish(status='successful', rc=0))

    def test_missing_duplicate_or_corrupt_recap_is_not_success(self):
        mutations = (
            lambda s: s['event_data']['processed'].pop('lab-2'),
            lambda s: s['event_data']['ok'].update({'lab-2': True}),
            lambda s: s['event_data']['ok'].update({'lab-2': 0}),
            lambda s: s['event_data']['ok'].update({'unexpected': 1}),
            lambda s: s['event_data']['changed'].update({'lab-3': 7}),
            lambda s: s['event_data']['failures'].update({'lab-1': 1}),
            lambda s: s['event_data']['dark'].update({'lab-3': 1}),
            lambda s: s['event_data'].update({'processed': []}),
            lambda s: s['event_data'].update({'failures': None}),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                stream = ProvisionApplyOutcomeStream(HOSTS)
                event = final_stats()
                mutate(event)
                self.assertFalse(stream.event_handler(event))
                self.assertIsNone(stream.finish(status='successful', rc=0))
        for events in ([], [final_stats(), final_stats()]):
            stream = ProvisionApplyOutcomeStream(HOSTS)
            for event in events:
                stream.event_handler(event)
            self.assertIsNone(stream.finish(status='successful', rc=0))

    def test_runner_cancellation_or_exit_failure_is_never_success(self):
        for status, rc in (('failed', 2), ('timeout', 0), ('canceled', 0), ('successful', 2), ('successful', False)):
            with self.subTest(status=status, rc=rc):
                stream = ProvisionApplyOutcomeStream(HOSTS)
                stream.event_handler(final_stats())
                self.assertIsNone(stream.finish(status=status, rc=rc))

    def test_requested_hosts_must_be_three_unique_canonical_names(self):
        for hosts in (
            ('lab-1', 'lab-1', 'lab-3'),
            ('lab-1', 'lab-2', 'a b'),
            ('lab-1', 'lab-2'),
            ('lab-1', 'lab-2', 3),
        ):
            with self.subTest(hosts=hosts), self.assertRaises(ValueError):
                ProvisionApplyOutcomeStream(hosts)
