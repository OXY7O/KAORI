# Native registration Proxy candidate (#5959)

This is the first consumer slice of the fresh-only replacement selected in
#5723, #5756 and #5959. The pinned disposable qualification is not deployment
admission. The fresh Development and server lifecycle candidates now select native
Proxy registration and startup checkpoint comparison; runtime qualification of
these source changes remains pending.

- Use native OpenBao 2.7.3 Proxy with certificate Auto-Auth, forced token
  forwarding, no sink and private loopback. The registration process and Proxy
  must share a dedicated network namespace with no published listener and no
  unrelated workload. Do not use the local HTTP listener over a container
  bridge or host network. TLS verification to the internal provider is required.
- The independent workload issuer and deployment operator own certificate/key
  custody and renewal. Only the Proxy receives the private key; no key or
  token is stored in KAORI's database or shared application ENV in this
  proposed path. Do not use the disposable fixture issuer.
- The dedicated cert mount is `kaori-registration-cert`, role
  `registration`, and policy `kaori-registration-native`. Enroll only the
  independently authorized workload certificate, with service token,
  no default or identity policies, 300-second issuance TTL, 900-second
  explicit maximum TTL and native renewal. No material or management access.
- The candidate observer sends only health and self-lookup requests to the
  fixed loopback Proxy; requires exact active cluster, version, native mount,
  policy and lifetime; fails closed with redacted errors. It never returns a
  token or attempts JWT/AppRole fallback. A matching observation is not proof
  of independent certificate custody, listener isolation, force-token behavior
  or exact enrolled ACL; those remain separately required.
- With an independently provisioned isolated candidate, the existing
  `flask verify-secret-store --registration-proxy-cluster-id UUID` command
  reports observation only. It does not register a provider or retire root.

The bootstrap service now has a source-only explicit native Proxy branch.
It compares the pre-enrolled native cert mount, exact policy and role limits,
observes the Proxy before writes and before persistence, and records the
canonical internal row with an empty credential (the existing EncryptedText
no-credential representation). Generic registration and direct-token login
reject this mount. Restart verification and initial-root retirement dispatch
to the native observation; existing JWT/AppRole rows are not reinterpreted.
The installer CLI now exposes explicit, mutually exclusive enrollment and
registration phases. The independently delivered public leaf is fixed at
`/run/kaori/registration-public/client.crt` (read-only operator mount). The
first phase is create-only, compares exact certificate fingerprint and role
list, and retains root. Start the private Proxy, then use the native registration
phase with the same independently held bootstrap authority via stdin; only
then retire root. No JWT reader manifest is accepted by the native phase.
Certificate issuer provenance, independent rotation, namespace isolation and actual
execution of both lifecycle adapters remain deployment admission requirements.

The HCL and policy are review candidates, not an installed service.
Remaining: independently qualify certificate provenance, role enrollment and
renewal/revocation, exercise both fresh installers, database invariants, root
retirement and restart in the real isolated runtime, and confirm no custom JWT
fresh path remains. The fresh CLI no longer accepts optional reader enrollment:
static Report/Archive credentials are configured through committed UI ownership.
Both lifecycle adapters stop their operator-only Proxy after success and attempt
the same scoped cleanup on failure; a cleanup failure remains an operational
blocker and must not be reported as successful admission. Do not activate this
candidate or promote before admission.

Candidate invocation uses the existing operator job, not the application web UI:

- `bootstrap-secret-store --apply --cluster-id UUID --installer-stdin --enroll-native-proxy`
- Start the dedicated qualified private native Proxy with only its certificate/key custody.
- `bootstrap-secret-store --apply --cluster-id UUID --installer-stdin --native-proxy`

Do not activate in a shared namespace; never put bootstrap authority in ENV or
pass it to Proxy. These are source-level phases, not a completed deployment.
