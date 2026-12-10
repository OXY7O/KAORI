"""Inspect the GitHub-side legacy dispatch fence without changing workflow state."""

import json
import subprocess

REPOSITORY = 'OXY7O/KAORI'
WORKFLOWS = (
    'publish-staging-image.yml',
    'deploy-staging-host.yml',
    'reconcile-staging-publication.yml',
    'release-image.yml',
)
ACTIVE_STATES = ('queued', 'in_progress', 'waiting', 'requested', 'pending')
ACTIVATION_ENDPOINT = 'environments/staging/variables/KAORI_APP_AUTO_STAGING_ENABLED'


def github_get(endpoint):
    """Read only; suppress raw diagnostics and never expose credentials."""
    result = subprocess.run(
        ['gh', 'api', '--hostname', 'github.com', '--method', 'GET', f'repos/{REPOSITORY}/{endpoint}'],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(result.stdout)


def assess_dispatch_fence(read=github_get):
    """Check known workflow states and all active-run categories twice."""
    blockers = set()
    root = 'actions/workflows'
    for _ in range(2):
        variable = read(ACTIVATION_ENDPOINT)
        if variable.get('name') != 'KAORI_APP_AUTO_STAGING_ENABLED' or variable.get('value') != 'false':
            blockers.add('staging-environment-auto-staging-not-explicitly-disabled')
        for workflow in WORKFLOWS:
            metadata = read(f'{root}/{workflow}')
            if metadata.get('path') != f'.github/workflows/{workflow}':
                blockers.add(f'{workflow}:identity-mismatch')
            if metadata.get('state') != 'disabled_manually':
                blockers.add(f'{workflow}:not-manually-disabled')
            for state in ACTIVE_STATES:
                runs = read(f'{root}/{workflow}/runs?status={state}&per_page=1')
                count = runs.get('total_count')
                rows = runs.get('workflow_runs')
                if type(count) is not int or count < 0 or not isinstance(rows, list):
                    blockers.add(f'{workflow}:invalid-run-inventory')
                elif count != 0 or rows:
                    blockers.add(f'{workflow}:active-{state}')
    return {
        'repository': REPOSITORY,
        'mode': 'read-only',
        'known_workflows_checked': len(WORKFLOWS),
        'blockers': sorted(blockers),
        'github_dispatch_snapshot': 'BLOCKED' if blockers else 'PASS',
        'host_writer_fence_verified': False,
        'cleanup_authorized': False,
    }


def main():
    try:
        report = assess_dispatch_fence()
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, TypeError):
        print('BLOCKED: GitHub fence evidence unavailable or invalid.')
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report['blockers'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
