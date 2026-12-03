# Native registration Proxy candidate (#5959)

This is the first consumer slice of the fresh-only replacement selected in
#5723, #5756 and #5959. The pinned disposable qualification is not deployment
admission. Existing JWT registration remains unchanged until the installer,
canonical DB representation, root-retirement and restart paths converge.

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

The HCL and policy are review candidates, not an installed service.
Remaining: provision and qualify actual identity custody, mount and policy;
wire both fresh installers, credential-free canonical identity persistence,
restart verification and exact root retirement; remove custom JWT from the
fresh path. Do not activate this candidate or promote before admission.
