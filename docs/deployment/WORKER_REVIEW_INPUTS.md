# Worker review input comparison (#6460)

The deployment tooling compares independently supplied, already qualified
observations and registry provenance against the current committed source and
target reviews. The caller must resolve the current deployment revision and
runtime instance independently from the supplied observation. Registry evidence
must cover the exact OCI index and selected platform manifest when an index
exists. For a directly published single-platform manifest, supply an explicit
absent index (`None`) and the verified image config digest alongside the exact
manifest and platform. Do not substitute the manifest digest for an index.
All three independently qualified inputs must agree on the complete artifact
identity, including the config digest when supplied. The committed
target execution-environment digest remains a separate field in the canonical
worker selector. The comparison fails closed on missing or duplicate evidence,
role overlap, drift, and expiry.

The comparison checks consistency and freshness, not authenticity. A reviewer,
runtime observer, and registry verifier are separately identified inputs; numeric
IDs are not proof of custody. No existing workflow calls this module. Trusted
observer/identity, provenance verification and signing custody require separate
owner decisions and live qualification. The result is intentionally not an
authority payload and cannot authorize execution.
