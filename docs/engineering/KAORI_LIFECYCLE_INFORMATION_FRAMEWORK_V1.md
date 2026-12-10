# KAORI Software Engineering Lifecycle Information Framework v1

**Status:** Proposed — pending governed review and acceptance  
**Scope:** KAORI application engineering; public Website and Docs interfaces  
**Authority:** #6089 / #6090  
**Delivery authority:** [KAORI Application Delivery Workflow](KAORI_DELIVERY_WORKFLOW.md)

## 1. Purpose and applicability

KAORI maintains software lifecycle information as a durable engineering asset, not merely as a record of individual implementation events. This framework defines which information is needed, where it is authoritative, and when it must be reviewed. It complements the existing [Engineering Standard](../standards/KAORI_ENGINEERING_STANDARD_V1.md), which remains the implementation and final-recheck authority. It does not replace the Agile SDLC established by #6 and #7, create a second delivery process, or change any gate.

The lifecycle model is iterative and risk-tailored. Requirements, architecture, implementation, verification, operation and maintenance evolve together. The information obligations apply to new work and to existing capabilities when they are audited or materially changed. No wholesale retrospective rewrite is required.

## 2. Reference baseline

- [ISO/IEC/IEEE 12207:2026](https://www.iso.org/standard/90219.html) — software lifecycle processes.
- [ISO/IEC/IEEE 15289:2019](https://www.iso.org/standard/74909.html) — lifecycle information items and records.
- [ISO/IEC/IEEE 29148:2018](https://www.iso.org/standard/72089.html) — requirements engineering.
- [ISO/IEC/IEEE 29119-2:2021](https://www.iso.org/standard/79428.html) — test processes; coordinate with #1724.

These are alignment references, not a certification claim or a verified clause-by-clause conformity assessment. The 2019 information-item standard predates the 2026 lifecycle revision; edition-specific mappings require explicit review of the normative texts. The initial framework uses public publication descriptions and KAORI's approved practices.

## 3. Information classes and authority

- **Normative:** approved policies, standards, architecture principles and procedures define current obligations.
- **Specification:** product, capability, interface, data, design and security contracts define intended behavior and constraints.
- **Record:** approved decisions, Issues, PRs, review findings, change history and risk dispositions capture context and accountability.
- **Evidence:** tests, CI results, immutable artifact identity, UAT and operational records demonstrate a specific result at a known scope and revision.
- **Public guidance:** released installation, administration, usage, compatibility and troubleshooting information describes verified behavior at an identified release.

A dated review or UAT record does not become a normative requirement merely because it exists. Extract durable requirements into their owning canonical document through governed review, retain the historical record, and link both directions where useful. Do not copy secrets, private infrastructure details or unsanitized evidence into repository or public documentation.

Repository documents and native GitHub records may satisfy information requirements. A separate file is not mandatory when an existing owner has adequate content, durable identity and traceability. GitHub-native metadata remains authoritative under the [Project Setup](KAORI_GITHUB_PROJECT_SETUP.md).

## 4. Initial lifecycle authority map

This map is a seed for the master document register, not a completed audit. Linked repository paths were inspected or identified in staging directory inventory. Identification is not proof of completeness, approval or implementation conformity.

| Lifecycle information | Existing authority or candidate source | Initial disposition |
| --- | --- | --- |
| Product objectives and scope | [Platform Direction](../product/README.md), governed roadmap Issues | Retain authority; assess requirements coverage |
| Requirements and acceptance | Native Issues and acceptance criteria; capability contracts | Assess functional, non-functional and traceability completeness |
| Architecture and interfaces | [Architecture references](../architecture/README.md), domain contracts | Retain index; assess decision and interface coverage |
| Engineering and design | [Engineering Standard](../standards/KAORI_ENGINEERING_STANDARD_V1.md), design components, naming conventions | Retain existing owners; assess overlapping specifications |
| Development and delivery | [Delivery Workflow](KAORI_DELIVERY_WORKFLOW.md), [Development](../DEVELOPMENT.md), Issue/PR templates | Retain existing governance; no parallel branch model |
| Quality and verification | [Testing](../TESTING.md), [Quality and Architecture Gates](../architecture/quality-gates.md), tests, CI records, #1724 | Coordinate quality work; assess coverage and evidence lineage |
| Security and assurance | [Security baseline](../security/GITHUB_NATIVE_SECURITY_BASELINE.md), security policy, security contracts | Assess threat, risk and secure development coverage |
| Configuration and release | Git history, native releases, VERSION, CHANGELOG, Delivery Workflow | Assess configuration and release-information completeness |
| Deployment and operations | [Deployment](../DEPLOYMENT.md), [Running](../RUNNING.md), operational procedures and UAT records | Assess operational readiness, recovery and support coverage |
| Maintenance and retirement | Governed Bug/Technical Debt Issues, compatibility and release records | Assess deprecation, migration and retirement policy coverage |
| User information | Release-qualified Website and Docs | Separately assess public release mappings and content readiness |

## 5. Minimum information by change risk

Use the existing Definition of Ready, acceptance criteria and review process. Scale information to the nature of the work, not to the number of files.

| Change scope | Minimum information to assess |
| --- | --- |
| Documentation-only or bounded correction | Purpose, owning document, linked Issue, affected references, targeted verification and review |
| Feature or behavior change | Product intent, acceptance criteria, affected capability and contracts, relevant design decisions, verification and user/operational documentation impact |
| Security, data, provider, infrastructure or release-sensitive change | All applicable feature information plus trust and mutation boundaries, failure/recovery behavior, compatibility/migration, security and operational evidence, explicit applicable acceptance |

Record a justified not-applicable decision where a material information category is not needed. Existing security, migration, UAT and release obligations cannot be waived by documentation tailoring.

## 6. Lifecycle review and traceability

| Existing boundary | Information review |
| --- | --- |
| Intake/refinement and Ready | Establish intent, owning capability, constraints, dependencies, acceptance and information impact |
| Implementation and Draft PR | Update affected canonical contracts and link the Issue, implementation and relevant verification |
| Frozen candidate and Full Admission | Confirm documentation and tests correspond to the candidate; report missing or conflicting information |
| Staging and UAT | Review actual behavior and applicable documentation; retain evidence and explicit acceptance |
| Promotion and release | Confirm released behavior, version-specific guidance and required release/rollback records |
| Operation and maintenance | Route operational discoveries and stale/conflicting information into governed corrective work |

A reviewer must be able to follow the relevant objective or requirement through design, implementation Issue, commit/PR, verification and acceptance to release or operational evidence. Prefer existing durable identities and links over duplicating a manual matrix for every small change. Where reusable requirements or scenarios need independent identities, define them with their owning domain, coordinating with #1724 for QA scenarios.

## 7. Document maintenance and responsibility

The maintainer owns acceptance of governance changes. Capability owners maintain their specifications; engineering contributors update impacted information; reviewers evaluate applicability, correctness and evidence. A role is a responsibility, not a claim of a new assigned team.

- Keep one normative owner per concern. Resolve conflicts explicitly against approved current standards and architecture decisions.
- Use English and existing repository naming conventions. Prefer links to owning content rather than repeated policy text.
- Review affected information on changes to behavior, architecture, interfaces, security, compatibility, deployment, operations, recovery or release.
- Preserve historical records with their original scope and revision. Supersede obsolete normative guidance explicitly; retain traceable history and repair incoming references.
- Distinguish proposed material from approved authority and evidence from acceptance. Do not imply release availability or ISO conformity without verification.
- Apply existing security, publication and retention requirements. Do not invent retention periods or publish restricted evidence.
- Keep public user guidance separate from internal engineering controls; public claims require verified release identity and separate Docs acceptance.

## 8. Master register and incremental reconciliation

The next governed increment must inventory actual files and relevant non-file information items at an identified repository revision. Include scope, path or durable identifier, information class, owning concern, responsible role, authority status, applicable lifecycle category, revision/evidence reference, review disposition, and linked remediation Issue where necessary.

Assess each item using the current baseline: retain, update, consolidate, supersede/archive, missing or not assessed. These are document review dispositions, not new GitHub Project Status values. Identify duplicate/conflicting authority, stale guidance, orphaned records, missing information and unverified release claims. Prioritize by operational and engineering risk, and split remediation into bounded governed work items.

Follow-on increments cover requirements, architecture/design, security, quality, release, operations and maintenance. Reuse existing #1724 for scenario-driven QA; coordinate release-specific user documentation separately. Do not add custom verifiers or mandatory gate changes until a specific gap and the existing tooling have been evaluated.

## 9. Acceptance boundary

This first increment establishes a proposed framework and initial map only. Complete inventory, normative clause mapping, domain coverage, remediation, gate changes and public publication are not established by this document. Acceptance follows the existing Issue → work branch → Draft PR → Developer Check → Full Admission → staging → applicable human review/UAT → promotion workflow. No review or CI result is implied by the existence of this file.
