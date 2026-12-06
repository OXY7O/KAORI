# Integration Operation and Route Boundaries

## Worker Contract

Integration workers dispatch provider operations through
`execute_integration_operation()`. Workers may load shared job and binding
records, but they must not import provider service functions directly.

Metrics Source and Alertmanager publish `binding.validate` through their registered
adapter modules. The operation is assigned to the `integration-validation`
queue and uses the same registry authority as runtime validation and health
refresh.

### Validation progress and terminal ownership

Canonical progress persistence handles SQLAlchemy failures with rollback;
Celery result publication handles explicit backend, serialization and transport
failures as advisory progress unavailability. Unexpected implementation errors
enter the existing worker failure boundary. Initial progress for instance and
binding validation and runtime refresh is inside that boundary, including lock
release. Terminal completion, post-terminal metadata, failure observation and
lock release retain intentional containment so secondary faults cannot replace
a committed outcome. Progress publication does not grant provider readiness.

### Non-mutating Observability connection probes

Metrics Source and Alertmanager draft probes consume their existing typed
provider errors and publish bounded diagnostic feedback without persisting draft
state. Unexpected implementation errors reach normal request error handling.
Prometheus HTTP success responses must be JSON objects; malformed build-info
data or version identity is a typed query failure. Absent build-info fields
retain the existing unknown-version compatibility behavior. Full Validation,
worker terminal containment, and Vault telemetry exception sanitization remain
unchanged; this does not relax provider readiness or TLS/authentication rules.

## Route Contract

`app/integrations/routes.py` owns HTTP concerns only:

- request parsing;
- permission checks;
- redirect or HTMX response selection;
- operational feedback presentation.

Provider record lookup and cross-provider binding creation are delegated to:

- `app/integrations/repository.py`;
- `app/integrations/binding_service.py`.

Routes must not query Kubernetes, Metrics Source, Alertmanager, or Cluster models
directly and must not import provider binding services.


## Notification Channel delivery journal recovery

Integrations → Notification Channels is the provider-neutral outbound transport
boundary. Producers (Reports, Alert Intelligence, etc.) remain authoritative for
event meaning, source identity and policy; the committed NotificationDelivery
journal owns transport execution state and replay eligibility.

The transaction boundary is **commit queued intent and encrypted immutable
transport snapshot → call external adapter → commit provider outcome**. Recovery
uses PostgreSQL `SKIP LOCKED` claims and bounded attempt/backoff policy,
revalidating channel policy plus original destination/credentials before replay.
External providers own delivery acceptance; a remote success before an interrupted
local commit can still be redelivered. The supported contract is at-least-once
attempts with journal deduplication after committed success, **not exactly-once
remote message delivery**. Legacy journal rows without replay snapshots are
not silently reconstructed.

The background Celery recovery schedule is **disabled by default** until
authorized UAT, enabled by `NOTIFICATION_DELIVERY_RECOVERY_ENABLED=true`.
It is independent of Alert Intelligence scheduling and uses the existing
maintenance worker queue. Details, safe bounds, key rotation, and UAT are
documented in `app/integrations/README.md`.
