# Native SSH credential enrollment implementation plan

Reviewed design: [native SSH credential enrollment](../specs/2026-12-19-native-ssh-credential-enrollment.md).

1. Add deployment-only core and isolated unit cases. Reuse native cluster, audit, policy, and KV transport helpers. Split the exact writer and verifier policies and require current caller authority before opening credential custody and before writing. Confirm stable version 1 readback and retire both tokens before returning a non-authorizing receipt.
2. Verify with a disposable TLS OpenBao and synthetic credentials: create once, readback, metadata-only isolation, denied alternate paths, and no writes on conflicts. Do not contact X300 OpenBao.
3. Wire a deployment-owned launcher under the existing installer lock and reviewed authority. Keep token issue/custody and local input outside ordinary web/workers. Use the existing metadata collection and scope grant flow; verify the resulting references via UI separately.
4. Keep live identity provisioning, actual local credential import, independent SSH trust, VM access, and Apply outside isolated test authority.

## Isolated checkpoint

The deployment-only core is implemented, but no native installer command,
web endpoint, worker task, real credential import, or preflight is enabled.
The synthetic native harness runs on a disposable internal Docker network,
starts its own OpenBao 2.7.3 with TLS and declarative audit, and publishes no
host ports. It verifies exact version 1, no repeat write, exact-path access,
token retirement, and metadata-only denial of credential reads.

Run with the existing local test runner image:

```sh
KAORI_QA_WORKSPACE_IMAGE=<local-workspace-test-image> \
  bash scripts/native_ssh_enrollment_smoke.sh
```

Local verification: 52 focused tests passed across enrollment, inventory
publisher, native credential reader and metadata collector; native smoke,
Ruff and shell syntax passed. Next: installer-owned invocation, lock and
approval evidence, metadata collection and independent UI scope review.

## Installer wiring checkpoint

The native UAT CLI now invokes the signed intake through the existing
lifecycle lock and a dedicated read-only Compose job. A pending marker fences
uncertain outcomes. Qualification uses synthetic signed intake and transient
tokens on a disposable OpenBao only. The independent custody producer and
metadata collection/UI scope remain follow-on integration; no actual
credential was used. See [the installer contract](../../../deploy/server/secret-store/SSH_ENROLLMENT.md).
