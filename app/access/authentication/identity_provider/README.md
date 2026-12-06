# Identity Provider Kernel

`app/access/authentication/identity_provider` is the provider-neutral authentication kernel for external identity authorities.

```text
identity_provider/
├── catalog.py                 # source-controlled provider definitions
├── configuration.py           # canonical provider/adapter configuration projection
├── credential.py              # credential adapter contract
├── directory.py               # directory adapter + external identity contracts
├── browser.py                 # browser SSO contract
├── registry.py                # adapter registries
├── adapters/
│   └── ldap/                  # reusable LDAP transport/directory/credential adapter
└── providers/
    ├── google/                # Google-specific browser implementation
    └── github/                # GitHub-specific browser implementation
```

Core code depends on `provider_key`, `adapter_key`, provider family/flow, and adapter capabilities. Product names are valid only in provider definitions or provider-specific implementation packages. Adding a provider that reuses an existing adapter must not require schema, route, user-lifecycle, or core authentication refactoring.

## Static service credentials (#5611)

Use the existing EncryptedText keyring for ordinary service credentials.
The selected database source never falls back to ENV/OpenBao.
Database ownership requires an explicit `credential_source: database` on the
committed provider configuration. A missing declaration preserves only legacy
ENV/OpenBao selection; a malformed declaration or deployment-only database
selector fails closed. Retain legacy
sources only until explicit migration acceptance. LDAP end-user bind,
provider OAuth exchange and MFA remain unchanged. Never include credentials
in configuration JSON, registration proof, logs or audit.

### Structural OpenBao configuration presence

The structural metadata check rejects non-object configuration and returns
unavailable for expected credential scope/selector, LDAP transport, catalog
or URL qualification and SQLAlchemy dependency failures. Unexpected defects
reach the normal request failure owner; a structural check never reads native
credential material or proves provider readiness. Actual secret resolution
retains its existing sanitized fail-closed boundary and never falls back.
