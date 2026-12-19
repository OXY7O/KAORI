# Native inventory publisher enrollment

Status: deployment-side adapter implemented; release entry point and provider
admission are still required. This is not a live OpenBao maintenance command,
and the adapter is not reachable from Flask routes, F5, or the automation worker.

## Deployment sequence

1. Start from the signed, verified native bundle and confirm the installed
   provider/cluster and pinned worker. Keep inventory publication, SSH, and
   Apply as separate approvals. The lab review does not authorize production.
2. A deployment operator under the installation lock verifies the canonical
   connection and inventory fingerprint, and derives the public enrollment.
   The private signing key remains in isolated deployment custody, not in
   OpenBao config, Git, the Flask web process, or the automation worker.
3. An independently authenticated native operator uses a dedicated
   enrollment policy for the exact JWT mount, role, and publisher policy.
   The adapter rejects root, broad, renewable or overlong authority.
   It requires the configured audit boundary, private TLS origin, same
   cluster and exact KV v2 mount before writing. An exact enrollment is
   compared and reread; a conflict or partial state is not overwritten,
   replayed, or cleaned up automatically.
4. The deployment job must leave a sanitized result and verify expiry or
   retirement of its administrative session. Enrollment does not publish
   or write inventory KV data. Do not repurpose native recovery or reuse the
   initial installer root on an existing system.

## Before enabling Publish in the normal UI

Wire the adapter to a verified native operator entry point with exclusive lock,
canonical-reference proof, and operator credential retirement. Qualify the
exact release and live OpenBao readback, then use the separate publisher
for a fresh, independently approved snapshot. Recheck its role, same cluster,
expiry and exact ACL immediately before CAS-zero publication; compare the
immutable version and verify the Ansible parser separately. The browser
passes only the approved operation reference, not a secret, token, or generic
provider command. No use of the Development review flag can satisfy this gate.

Never publish, reset an existing installation, or enable Apply as a side
effect of enrolling the publisher.
