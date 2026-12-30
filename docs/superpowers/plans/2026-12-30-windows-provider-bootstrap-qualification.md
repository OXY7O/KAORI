# Windows Workstation Provider Bootstrap Qualification

Scope: Development X300, #5185/#6477/#5172, draft #6714. This is a temporary, read-only management-plane capability probe, not a provider installation or guest enrollment.

## Actual qualification

- Current interactive Windows process is non-elevated; no pre-existing managed provider service or dedicated provider identity.
- Windows 64-bit .NET Framework C# build and PowerShell parse PASS; installed VMware VIX 64-bit library load with all 12 expected symbols PASS.
- Interactive Workstation native inventory: 3 running VMX configurations, all 3 readable; direct VIX open and exact path readback 3/3. Strict power/Tools readiness 1/3. Two workers reported a reserved power bit not named by the installed VIX header, and one worker reported Tools unknown. The installed/vendor header describes power state as a bitmask with additional reserved values; this probe does not relax the existing strict guard or infer Tools readiness.
- Temporary virtual service identity was created under Windows elevation for qualification only, verified to be the exact service SID and non-administrator. Exact SDK load PASS. Session-local Workstation running inventory did not match the desktop inventory. The first probe's sanitized parser rejected the schema token; the parser was fixed and verified against actual interactive output before the second run.
- Distinct direct-asset service probe using a private, hash-pinned manifest of the three existing VMX files: readable 3/3, native management handle opened 3/3, strict runtime readiness 0/3. Service identity and SDK PASS. This is not a qualified independent running-guest read path; access to a VMX configuration handle is not proof of access to the powered-on guest.
- Every temporary service was stopped/deleted (cleanup PASS). No service retained, guest login, guest public/private file transfer, SSH, guest state or VM ACL change, snapshot, key, credential, trust, worker or execution operation took place.

## Decision

Hold Workstation native provider enrollment and activation: the isolated service did not independently qualify the running guest runtime. Do not give the provider broad VM ACL permission, Administrator/System authority, or silently substitute the maker's desktop session/SSH/retained fingerprint. Do not mutate guest VMware Tools or VM power state without a separately scoped decision. The actual qualification scripts are recorded for reproducibility, not added to the customer-facing release path.

For the lab, consider a bounded Development operator-assisted independent console review through the existing KAORI review flow to keep Kubespray UAT moving; never claim full zero-CLI release qualification from this path. For general managed renewal, use an independently supported management plane or a separately enrolled independent attestation source. Either option retains the existing expected-key comparison, separate Checker decision, exact-source and immutable-publication gates. Real provider onboarding and Full Preflight remain HOLD until qualified.
