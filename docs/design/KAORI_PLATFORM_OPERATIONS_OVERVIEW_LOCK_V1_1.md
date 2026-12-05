# KAORI Platform Operations Overview Final Lock v1.1

v1.1 supersedes Overview v1 with a denser KAORI control-plane presentation while preserving its read-only, permission-aware, DB/lightweight composition contract. The active identity wording is reconciled with Hero v1.9 / #749: domain context stays in the eyebrow and the H1 names the current destination without repeating that context.

## Locked presentation

- Hero identity: eyebrow **Operations Center** with H1 **Overview**, following the canonical Hero v1.9 non-redundant identity rule.
- Hero boundary copy: **Read-only overview; changes stay in each workspace.**
- Main section: **Workspace Posture**, with one compact control card per permitted workspace.
- One/two/three/four permitted workspaces use adaptive 1/2/3-column layouts; four visible workspaces use a balanced 2×2 posture grid. Cards follow the compact Access Overview grammar with content-driven height, subgrid alignment, wrapping metrics and no numbered control labels.
- Each card owns one icon, one semantic status, three compact metrics, one ownership boundary label, and one navigation CTA.
- **Workspace Posture KPI label budget:** the existing Overview-only `metrics` projection carries `(icon, display_label, value, full_label)` so dense three-column cards can show concise labels without losing semantic meaning. Approved compact display/full-label pairs are `Exec / Policy` / `Execution / Policy Alerts`, `Archives / Jobs` / `Active Archives / Jobs`, and `Protected NS` / `Protected Namespaces`. All other metric display/full labels remain equal. The shared card template renders the display label visibly and the full label in both native hover title and screen-reader-only text. This is a presentation-only distinction: the alert pair still means distinct execution vs policy attention; archive vs job activity stays separate without summing or double counting; protected namespace count remains Kubernetes-domain-owned. Exactly three metric slots, permission filtering, status badges and source queries remain unchanged. Metric labels and values wrap naturally, with native full-label titles and screen-reader text.
- Secondary section: **Operational Governance** uses the existing external plain section intro above the **Operating Boundaries** card. The card has a dynamic ordinary Boundary count and one contextual Guide; Workspace Posture retains only its authoritative overall status. This supersedes #4673 Guide placement without changing domain authority.
- Operating Boundaries render icon-led compact cells, with adaptive one/two/three/four columns (four only on extra-wide viewports), natural wrapping and no numbered labels. Domain-owned descriptions and accessible native titles remain unchanged.
- The contextual Guide uses only permission-visible workspace keys, retaining the Jobs execution, Infrastructure Automation committed-evidence, Data Lifecycle archive-first, and Kubernetes Reveal execution-time boundaries. No extra status evaluation, live provider requests, action or mutation.
- **Operating Boundaries are permission-scoped** and render only the workspaces visible to the current user; inaccessible control planes must not be advertised from the Overview.
- Overall posture precedence is **critical → warning → configuration review → active → ready**. Unknown/setup states must never collapse into a false `Ready` posture.
- Kubernetes Administration mirrors its authoritative global feature gate: a disabled global reveal gate is a review state even when no namespace policy has been enabled yet.
- No mutation form, POST, background probe, or alternate source of truth may be added.
- Navigation menu label and page/domain title for the Kubernetes workspace use the full **Kubernetes Administration** wording.

## Compact Overview refinement (#5760, 2026-12-01)

The four-workspace composition now uses the established Access Overview card rhythm, source-owned status labels, ordinary boundary metadata and contextual Guide. The external section introduction and card header serve distinct grouping and evidence purposes. No read-model, permission, navigation endpoint or execution changes. Browser and executable QA remain required.
