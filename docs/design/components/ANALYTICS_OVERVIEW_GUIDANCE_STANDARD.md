# KAORI Analytics Guidance Standard

This standard applies to Analytics Overview and to every reusable
interpretation region across Kubernetes Analytics.

Covered labels include:

- How To Read
- What To Do
- What To Watch
- Operational Reading
- Recommended Action
- Recommended Review Path
- Operational Triage
- Forecast Decision
- Measurement Standard
- Methodology

The complete color-role contract is defined in:

```text
docs/design/components/ANALYTICS_VISUAL_ROLE_SYSTEM.md
```

## Shared ownership

Every guidance region uses `interpretation_callout()` or
`interpretation_content()` from:

```text
app/templates/analytics/components/_analysis_surfaces.html
```

Canonical composition:

```jinja
<div class="{{ analysis_surface.interpretation_grid_classes() }}">
    {{ analysis_surface.interpretation_callout(
        'How To Read',
        headline,
        description,
        icon='chart-column',
        role='insight'
    ) }}
    {{ analysis_surface.interpretation_callout(
        'What To Do',
        action_headline,
        action_description,
        icon='scan-search',
        role='brand'
    ) }}
</div>
```

## Cross-domain Access Denied recovery surface

The **Access Denied (403)** screen reuses Analytics' **presentation primitives** but is **not** an Analytics interpretation table. The final recovery composition under issue #2962 is an intentional exception to the generic `interpretation_grid_classes()` pattern.

- Use **one** `guidance_card_classes()` outer surface, without nested cards or a separate header/footer strip.
- Inside, compose two **unequal** responsive areas with a subtle single divider: reason and active role on the left; administrator escalation and next steps on the right. Use `bg-surface-hover` (neutral) for the reason area and `bg-surface-card` for the help area. The responsive split stacks naturally on phones.
- Use the existing `role_icon_classes(..., size='large')` for visual anchors. Denial headline is `text-xl` / `sm:text-2xl`, and explanation / steps are `text-sm leading-6`, not compressed `text-xs` interpretation copy. Do not present denial as a Critical infrastructure incident or tint the entire outer surface.
- The reason must distinguish an **absent/inactive role** from a **general permission denial**, using server-provided `role_unavailable` and `role_label`. Do not guess the specific missing permission, resource policy, or whether the directory is unavailable.
- The escalation destination is **KAORI Access Administrator** or internal IT helpdesk; administrators review roles and permissions in **Access → Users**. The denied Viewer should not receive an action link to restricted administration pages.
- Ask the user to share only KAORI username, page URL and required action. Explicitly warn never to share a password or bind credential.
- The optional `View My Account` action goes to `settings.account` and **does not submit a request**. Do not invent a mailto, helpdesk ticket form, email address or configured support URL unless it exists in KAORI and is verified.

The screen owns its human-readable cause, call to action and permissions context. The Analytics macros own only shared surface and icon appearance; **server-side RBAC and Activity Audit stay authoritative**. Keep one semantic `h2` for the reason and an `h3` for the help destination. Use the existing `action_button.classes('secondary')` for non-mutating account navigation.

Do not introduce a new generic guidance component for this 403-specific recovery layout. If the same pattern becomes a recurring family, first inspect approved shared design examples and extract a component through normal KAORI governance.

## Role selection

### Insight

Use `role='insight'` for explanation and methodology:

- How To Read;
- Measurement Standard;
- Methodology;
- Decision Thresholds.

This role uses the KAORI information/cyan family as a compact visual cue.

### Brand

Use `role='brand'` for navigation and recommended action:

- What To Do;
- Recommended Action;
- Recommended Review Path;
- Forecast Decision;
- Operational Triage.

This role uses KAORI Bright Violet as the product/action cue.

### Evidence

Use `role='evidence'` for passive scope or contextual guidance that is neither
an action nor a health state.

### Status

Use `role='status'` only when the guidance itself communicates the current
operational state. Supply the resolved semantic `tone`.

Example:

```jinja
{{ analysis_surface.interpretation_callout(
    'Operational Reading',
    reading.headline,
    reading.description,
    icon='triangle-alert',
    role='status',
    tone=reading.tone
) }}
```

## Surface and typography

Guidance uses a neutral surface to protect readability. Color is concentrated
in the compact icon tile and eyebrow label.

Canonical hierarchy:

```text
Icon tile    visual role color
Label        role-aware eyebrow color
Headline     text-content-primary
Body         text-content-secondary
Container    bg-surface-card
Divider      outline-subtle
```

Do not apply a full Violet, cyan, green, amber, red, or slate fill to an
ordinary guidance row. Do not color the headline semantically. Do not add a
local accent bar.

Recommended spacing:

```text
Icon to content       12px
Label to headline      6px
Headline to body       6px
Horizontal padding    16–20px
Vertical padding      16px
```

## Responsive layout

On desktop, paired guidance uses two columns separated by a subtle neutral gap.
On mobile, it becomes a vertical stack with the same separator treatment.

The shared grid must own this behavior; domain templates must not recreate the
divider geometry.

## Status bars

Guidance containers remain neutral. Quantitative status bars still follow
semantic meaning:

- Normal → green;
- Warning → amber;
- Critical → red;
- Unknown → slate;
- Info → blue.

Composition-only bars remain KAORI Violet.

## Attention and unavailable states

Dataset Attention uses a neutral surface with:

- a semantic warning glyph;
- a compact Warning/Refresh Required badge;
- primary title text;
- secondary explanatory text.

Unavailable states use neutral dashed surfaces and explicit Unknown/N/A text.
They must not imply Normal health.

## DRY enforcement

Every Analytics interpretation invocation must declare `role=` explicitly.
Do not add `semantic=true`, domain-local icon color maps, or duplicated raw
brand icon geometry. Shared-role regression tests enforce this contract.

## Kubernetes Analytics title accessories (#5845)

Every eligible analysis title with contextual guidance across Overview and
all seven focused Kubernetes Analytics menus renders a meaningful compact
label followed by the canonical interactive Guide. Prefer existing semantic
status or a grounded result count; otherwise use a concise evidence/scope
metadata label. Resource counts describe rendered resource types, not the
availability or health of their measurements.

Reuse `table_label.status_label` or `table_label.metadata_label` and
`info_tip.render(..., variant='guide')`. The Guide is always last in the
same wrapping title group. Shared overview/readiness callers combine both
safe macro results through the existing title accessory. All eight workspace headers and Operational Health Summary pair their
existing count with a contextual Guide. Primary filtered-record headers use
the filtered pagination total when defined; otherwise use neutral record
evidence metadata. Ranking panels count displayed ranked rows. Nested metric
labels, form fields, modal subheadings, and loading skeletons are not primary
section headers and retain their own presentation contracts. Unavailable snapshots use the existing Unknown status before Guide,
never an inferred healthy state. Preserve detached scope/actions, timestamps,
body interpretation, source semantics and lazy loading. This scoped parity
rule supersedes the earlier metadata-only or Guide-only substitutions.

Structured Metrics Source warnings display only the operator-facing description
(or a neutral fallback), never a serialized mapping or permission metadata.
