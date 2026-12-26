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
