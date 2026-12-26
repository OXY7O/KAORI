# Disposable gated broker and facts fixture (#5204)

This fixture is **not** a live X300 preflight, deployment approval or a
Kubespray Apply. It uses a new in-memory TLS OpenBao provider, generated
credentials, a unique internal network, three disposable SSH servers, the
exact selected EE, and a separate clean operations checkout. The fixture
authority callback is deliberately synthetic; paired real PostgreSQL commits
are qualified independently. No actual environment key or token is mounted.

The SSH fixture base used for the measured integration is the cached
`python@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254`
with Debian packages openssh-server 1:9.2p1-2+deb12u10, procps 2:4.0.2-3,
and iproute2 6.1.0-3. An example local fixture-only build is:

```dockerfile
FROM python@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254
RUN apt-get update -qq && apt-get install -y --no-install-recommends openssh-server=1:9.2p1-2+deb12u10 procps=2:4.0.2-3 iproute2=6.1.0-3 && rm -rf /var/lib/apt/lists/* && useradd -m -s /bin/sh fixture && usermod -p 'fixture-disabled-password-hash' fixture && mkdir -p /run/sshd
```

Confirm the immutable local image ID and package versions independently. The
measured local fixture ID was
`sha256:84b0f27fa2b285578490fc79cac7b6b899b10095a39a5757a5384fecee8df27e`.
The package inventory SHA256 was
`d76d2c7b0a1c08b7bb80925eac5e85e4242c1a6a660d2d143a1c006afa03b080`.
These are not production artifacts.

Use the explicit `host --tool-image ... --gate-image ... --ssh-image ...
--facts-ee ... --remote-source ...` mode with exact cached IDs and the
reviewed operations revision `db4986b20a0049c1b735669fa672c91e264b5376`.
The fixture asserts closed egress before activation, the exact TLS provider
and three SSH endpoints afterward, token retirement, strict SSH 3/3,
normalized facts 3/3, and private tmpfs cleanup.

Unmodified Docker overlay roots do not produce an Ansible root-mount record:
the pinned collector ignores pseudo-device names. The fixture therefore
explicitly represents its root as a synthetic VM-like mount-table record;
Ansible still contacts each actual fixture host and obtains its actual
statvfs and system facts. This does not establish Linux VM disk capacity,
OS support, remote cessation or X300 preflight acceptance. Production
normalization retains its exact fail-closed root requirement.


## Timed composed parent fixture

Supply the explicitly isolated test workspace container and candidate test
checkout with `--parent-workspace <exact container ID> --parent-checkout
/tmp/kaori-qa-...`. The fixture creates a new PostgreSQL database on
dedicated loopback port 55447, verifies the database name and schema, and
starts the protected-parent test. The gate remains closed until the actual
disposable PostgreSQL start and material-use marker are committed and the
synthetic worker has verified its independently signed material proof.
Then the actual native broker reads its exact synthetic provider version
using a root-owned, independently signed, read-only issuer receipt (no
deployment resolver patch), contacts all three disposable SSH servers,
and collects actual normalized facts via the pinned playbook. Only the
sanitized fixture facts are bridged back to the source worker's ephemeral
result key; actual DB result intake commits under the same result deadline.
The source parent rechecks the exact DB current context before and after
the bridge. The test asserts partial result, disabled integration, no
execution authority, and exact cleanup.

Measured evidence: the composed result attempt took 15.347 seconds from
queued worker protocol to committed result; actual three-host facts portion
took 8.895 seconds. This is **not** a live deployment or a positive coupled
measurement-producer-to-result timing claim. The authorization, initial
measurement, DB credential selector/receipt authority and worker process
transport are test fixtures; the native broker uses its own generated exact
provider version and verified synthetic issuer. Real PostgreSQL transaction,
TLS native broker, SSH, pinned facts collection and source result signature
are exercised within the same result attempt deadline, but the bridge is
not an application endpoint or a production material-selection transport.
