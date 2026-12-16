# KAORI App review after Kubespray

Kubespray test source is pinned separately at [d24302c](https://github.com/OXY7O/KAORI/commit/d24302c353a340ba7c29ce7164d10d50118bbe3c). This review package includes only App source and reusable tests. It does not authorize provisioning, official admission, deployment, or publication.

| Scope | What to review | Prior verification |
| --- | --- | --- |
| [#6353](https://github.com/OXY7O/KAORI/issues/6353) | OpenBao distinguishes Full Validation, Runtime Refresh, queued, already running, and failed dispatch. | 46 local tests on the OpenBao candidate. [Isolated Full Validation](https://github.com/OXY7O/KAORI/actions/runs/49788197742): 87 tests and 8 Chromium scenarios. Runner workflow stays in its isolated branch. |
| [#6387](https://github.com/OXY7O/KAORI/issues/6387) | Connection selector preserves tab context, pagination, and permission boundaries. | 52 local tests; five HTTP fixture scenarios. |
| [#6379](https://github.com/OXY7O/KAORI/issues/6379) | Audit target labels and trace references; restricted access. | 88 local tests; five HTTP fixture scenarios. |
| [#6330](https://github.com/OXY7O/KAORI/issues/6330), [#6338](https://github.com/OXY7O/KAORI/issues/6338) | Minimum-access setup dialogs. | 24 Chromium fixture scenarios; 704 baseline Integrations contracts. |
| [#4842](https://github.com/OXY7O/KAORI/issues/4842), [#6326](https://github.com/OXY7O/KAORI/issues/6326) | Review-Only Plan, host registry, Provider Workspaces search and panel replacement. | 28 Chromium fixture scenarios each; baseline already includes the product changes. |
| [#1295](https://github.com/OXY7O/KAORI/issues/1295), [#5856](https://github.com/OXY7O/KAORI/issues/5856) | Permission-matrix scrolling; managed Local versus active S3 destination. | Four and 20 Chromium fixture scenarios respectively; no product changes in these runs. |
| [#6402](https://github.com/OXY7O/KAORI/issues/6402) | Separate CI routing patch. | [Issue-owned candidate 5cbde20](https://github.com/OXY7O/KAORI/commit/5cbde20e71db4e6c7432c9b88265574a14d12ffe), 832 local tests. Not applied to this review workbench; takes the independent CI admission route. |

Prior results apply only to the original tested trees, not to a new checkout, live provider, or formal UAT.
