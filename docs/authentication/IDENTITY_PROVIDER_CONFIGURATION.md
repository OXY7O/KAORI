# Identity Provider Configuration Runbook

## Purpose

This runbook is the canonical administrator guide for configuring the external identity providers currently implemented by KAORI:

- LDAP / Active Directory
- Google OpenID Connect
- GitHub OAuth

Local Database authentication remains enabled as the independent break-glass recovery path. External providers verify identity; KAORI remains authoritative for local account lifecycle and RBAC authorization.

## Shared KAORI workflow

Use the same activation sequence for every provider:

1. Begin Add Provider with **Enabled** off.
2. Complete only the fields displayed for the selected provider type.
3. Provide the referenced secret environment variable to every KAORI web application instance.
4. Run **Test Connection** against the unsaved form. **Save Provider** remains disabled until it passes.
5. A successful test produces an actor-bound, signed, short-lived proof for that exact configuration. Changing any form field revokes the local proof and disables Save; re-test before saving.
6. Save the provider while disabled, then run **Validate** from **Identity Providers** when additional validation is required. Test Connection is reachability/adapter evidence, **not** committed operational readiness.
7. Resolve connection, callback, secret, or admission-policy errors.
8. Enable the provider after the expected authentication flow is confirmed.
9. Test with a non-administrative identity; confirm login/logout events in **Activity Audit Log**.
10. To **disable** a provider, retain Local Database break-glass access, then toggle off **Enable provider authentication** and save. KAORI invalidates session generations for externally owned accounts linked to that provider in the same database transaction. Previously signed-in browsers are denied on their **next** request; in-flight responses cannot be recalled. Disabling the provider does not change external directory users.
11. In **Access → Activity Audit**, review the provider update outcome and **linked-account revocation count**. The count is distinct KAORI user projections, not the number of open sessions. Re-enabling permits a **fresh** login but does not resurrect any old browser/remember cookie. Other provider users and Local Database recovery accounts must remain unaffected.

The 10-minute connection proof is verified again server-side on Create; missing, changed, expired or cross-user proof is rejected without saving. Edit Provider intentionally remains saveable without a fresh registration proof so an administrator can disable or repair a broken integration, matching the canonical Integrations edit exception.

Provider records store secret **environment-variable names**, never secret values.

## Shared fields

| KAORI field   | Purpose                                                                  | Example                                             |
| ------------- | ------------------------------------------------------------------------ | --------------------------------------------------- |
| Provider Key  | Stable URL-safe key. For SSO it becomes part of the callback URL.        | `corp-ldap`, `google-workspace`, `github-corporate` |
| Display Name  | Administrator and user-facing provider name.                             | `Corporate Active Directory`                        |
| Provider Type | Selects the provider-specific configuration and runtime adapter.         | `LDAP / Active Directory`                           |
| Enabled       | Allows authentication only after configuration and validation are ready. | Off during initial setup                            |

---

# LDAP / Active Directory

## KAORI authentication model

LDAP uses administrative provisioning:

1. KAORI binds with a read-only service account.
2. An administrator searches the directory from **LDAP Directory Provisioning**.
3. The administrator selects the identity, assigns a KAORI role, and creates the local projection.
4. The user signs in through the normal username/password form.
5. KAORI resolves the provisioned identity link and performs a bind using the user's distinguished name and submitted password.

KAORI does not store the LDAP user's password.

## Network and TLS prerequisites

- Allow KAORI to reach the LDAP server.
- Use TCP 636 for LDAPS or TCP 389 for StartTLS.
- Install the issuing CA certificate in the KAORI container trust store when the LDAP certificate is private or internally issued.
- The certificate hostname must match the hostname configured in **LDAP Server URI**.
- The administrative UI offers encrypted LDAPS and StartTLS only. Plain LDAP is not selectable or accepted by the Identity Provider form, including in development.

KAORI validates server certificates for LDAPS and StartTLS. StartTLS is negotiated before the bind credentials are sent.

### Persistent internal LDAP CA for DevContainer

Use KAORI's **existing** ignored root `secrets/` directory and worktree
bind mount. Do not manually install a CA under an ephemeral container `/etc`
path; recreation would discard it. The LDAP issuing CA is separate from
Vault's CA unless the same authority actually signed both server certificates.

On the **host checkout** (WSL or Windows; not inside the container), copy only
the approved public issuing CA/full trust chain, never its private key:

```bash
cd /path/to/KAORI
mkdir -p secrets/trust/ldaps
install -m 0644 /path/to/approved-ad-issuing-ca.pem secrets/trust/ldaps/ca.pem
git check-ignore -v secrets/trust/ldaps/ca.pem
openssl x509 -in secrets/trust/ldaps/ca.pem -noout -subject -issuer -dates
```

Set the ignored **local** `.env` value used by KAORI web processes (the
tracked `.env.example` stays blank by default):

```dotenv
KAORI_LDAP_CA_BUNDLE=/workspace/kaori/secrets/trust/ldaps/ca.pem
```

The existing DevContainer Compose worktree mount already makes this path
available to `workspace` and workers. The LDAP adapter passes the optional
PEM bundle to `ldap3.Tls` for **both** LDAPS and StartTLS with
`ssl.CERT_REQUIRED`; if the variable is empty, normal system CA trust remains.
If configured with a missing, relative, or unreadable file, the adapter fails
closed instead of silently trusting a different CA or disabling verification.

Before entering credentials in the UI, verify the AD server hostname and
chain **from the environment that can reach it**:

```bash
openssl s_client -connect adds.kaori.cloud:636 \
  -servername adds.kaori.cloud \
  -CAfile secrets/trust/ldaps/ca.pem \
  -verify_hostname adds.kaori.cloud \
  -verify_return_error </dev/null
```

For StartTLS, use `openssl s_client -starttls ldap` with the actual LDAP
hostname/port, `-CAfile`, `-verify_hostname` and
`-verify_return_error`. Do not use `-k`, `CERT_NONE`, or LDAP plaintext.
`KAORI_LDAP_BIND_PASSWORD` remains separately provisioned into the runtime;
the CA file is **not** an authentication secret.

The Flask F5 debugger reads `.env` on **process start**: restart F5 after
changing this value. Compose-launched web processes require a controlled
service recreate to refresh process environment. An edited CA file on the
host is visible via the bind mount, but validate the new chain before reusing
an existing connection; refresh the relevant LDAP process if required. Do not
rebuild the whole DevContainer, delete data volumes, or manually modify
container trust files merely to add this CA. A valid certificate alone does
not prove the LDAP bind/password, directory permissions, or user login works.

### Persistent LDAP hostname resolution in Docker Desktop DevContainer

An approved CA bundle is necessary but **not sufficient**: the actual Flask
container must resolve the certificate's hostname. If
`getent hosts adds.kaori.cloud` returns nothing and OpenSSL fails with
`BIO_lookup_ex: Name or service not known`, DNS fails **before** any TCP,
TLS or service-account bind attempt. Do not diagnose that error as bad
certificates or credentials. A manual `/etc/hosts` change inside the
container is ephemeral and is not the KAORI operating procedure.

Prefer a **proper AD DNS record**, with Docker Desktop forwarding queries to
the approved corporate/lab resolver. When a lab AD hostname is intentionally
not served by Docker's resolver, KAORI has an opt-in ignored local Compose
override. The existing DevContainer host initializer creates:

```text
secrets/devcontainer/compose.host-overrides.yml
```

with `services: {}` by default (no new mapping). It is the **last** file in
`.devcontainer/devcontainer.json`'s `dockerComposeFile` list. The default
does not affect any provider DNS, production deployment, or other workers.
The operator-owned file is never overwritten on subsequent starts.

1. Discover the verified **AD server IP** from Windows DNS or the previously
   approved Windows/WSL host mapping; do **not** guess or use Vault's address.
   On Windows PowerShell: `Resolve-DnsName adds.kaori.cloud`; also inspect
   `C:\Windows\System32\drivers\etc\hosts` if resolution was
   previously handled by a local static record. Avoid printing unrelated
   host mappings or credentials.
2. From the **host checkout**, create the ignored overlay if it does not
   yet exist (the next initializer run also creates a harmless empty one).
   Do this before any DevContainer rebuild so Compose has a file to load.
   Then edit it with your verified lab IP:

```bash
mkdir -p secrets/devcontainer
if [ ! -e secrets/devcontainer/compose.host-overrides.yml ]; then
  cp .devcontainer/examples/compose.host-overrides.yml.example \
    secrets/devcontainer/compose.host-overrides.yml
fi
git check-ignore -v secrets/devcontainer/compose.host-overrides.yml
```

   Use the following exact YAML structure, replacing the reserved
   documentation IP with the real approved address:

```yaml
services:
  workspace:
    extra_hosts:
      - "adds.kaori.cloud=192.0.2.10"
```

The tracked safe sample is
`.devcontainer/examples/compose.host-overrides.yml.example`.
`workspace` is the only service requiring LDAP hostname resolution for
**Access → Identity Providers** Test Connection, directory search and user
login. If a separate approved process later needs the same endpoint, update
that process's explicit Compose service independently rather than blindly
applying this mapping to all workers.

3. From the **host terminal** with Docker Compose, inspect the resolved
   configuration before creating/recreating any service:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml \
  -f secrets/devcontainer/compose.host-overrides.yml config --format json \
  | jq '.services.workspace.extra_hosts'
```

This prints **only** the workspace host aliases, not the full Compose
configuration that can include environment credentials. Requires `jq`.
Confirm the `workspace.extra_hosts` entry is the intended
`adds.kaori.cloud` hostname and actual AD address, without changes to DB or
Redis services. `dockerComposeFile` paths are loaded by VS Code DevContainer
in the same order. **One controlled container recreate is necessary** for a
new or changed `extra_hosts` entry; merely restarting Flask F5 is not
enough. After updating this devcontainer configuration, use VS Code
**Dev Containers → Rebuild and Reopen in Container** once, or an approved
Compose-only `workspace` recreate; **do not** run `down --volumes`,
reset credentials, or mutate the production environment. The ignored
override survives further restarts/rebuilds at the same checkout.

4. From the newly created workspace container:

```bash
getent ahostsv4 adds.kaori.cloud
openssl s_client -connect adds.kaori.cloud:636 \
  -servername adds.kaori.cloud \
  -CAfile /workspace/kaori/secrets/trust/ldaps/ca.pem \
  -verify_hostname adds.kaori.cloud -verify_return_error </dev/null
```

First confirm the **expected IP**; next confirm TCP 636 and
`Verify return code: 0 (ok)`. The LDAP test CA currently displayed by the
operator has `subject=issuer=CN=adds.kaori.cloud`, so examine
`openssl x509 -text` to verify that the stored PEM is the appropriate
approved trust anchor before relying on it. A successful certificate
verification still does not prove that the configured bind DN/password works.

Only then restart the Flask F5 process if the ignored `.env` changed,
leave **Enable provider authentication** disabled, run **Test Connection**,
and proceed to service-bind, scoped directory-provisioning and separate login
UAT. No `ssl.CERT_NONE`, raw LDAP transport, or TLS trust bypass.

### DNS resolution for production KAORI deployments

The ignored `secrets/devcontainer/compose.host-overrides.yml` extension is
**development-only** and is not a production service-discovery source.
A successful LDAPS handshake in Docker Desktop does not prove hostname
resolution from a production application or worker.

**Preferred:** The operator of the external identity directory maintains the
authoritative AD DNS A/AAAA record for its approved stable FQDN. Infrastructure
DNS forwarding/resolver configuration makes this record resolvable from the
networks running KAORI. Confirm network/firewall access to TCP 636, certificate
hostname match, and the independently managed issuing CA trust bundle.
The external DNS/AD systems remain authoritative; do not duplicate their
record inventory or configuration into the KAORI application.

**If KAORI runs on Kubernetes:** Confirm resolution in the actual KAORI web
and any consumer worker pods. When a private AD zone is not known to cluster
DNS, an infrastructure-owned CoreDNS **conditional forward/stub domain**
can direct that approved zone to the organization's authoritative internal
resolver, using its already-adopted GitOps/cluster change workflow. Do not
replace the cluster's general DNS resolver or forward all traffic to AD
without an approved network design. Changes to CoreDNS may affect unrelated
workloads and require cluster-level validation and rollback evidence.
For a tightly scoped exception where DNS cannot be provided, Kubernetes
`spec.hostAliases` on **only the necessary Pod templates** can supply a
fixed FQDN-to-IP mapping. Declare it in managed Deployment/Helm/GitOps
configuration and roll out the affected pods; never patch a running pod's
`/etc/hosts` by hand. Changes to directory IPs then require deployment
updates and may cause stale mappings.

**If KAORI runs in production Docker Compose:** The production host/container
resolver should use the approved internal DNS service. As a temporary,
documented exception for a stable private endpoint, put `extra_hosts` on
the **relevant production service** in its deployment-managed Compose
configuration, not in the ignored DevContainer extension. Recreate only
affected services to apply updates; retain data volumes and verify all
application instances that use the directory.

For **either** runtime, verify the complete chain from each relevant
application instance: expected FQDN → approved resolver/IP → TCP reachability
→ LDAPS certificate path and SAN → service bind → scoped directory search
→ KAORI provider validation and authentication UAT. Prefer the hostname,
not a direct IP URI, so TLS hostname verification remains meaningful.
Record changes, approvals, rollback plan and operational evidence under the
existing deployment/change procedure. Never disable TLS verification to
work around DNS or trust failures.

**Governed production implementation:** Use the existing server adapter's
`/etc/kaori/trust` → `/run/kaori/trust` read-only mount, not the
DevContainer's local host override. The complete deployment, conditional
forwarding reference, CA validation, access scoping, rotation and rollback
procedure is in
[Production internal DNS and provider CA trust](../operations/production-provider-dns-trust.md).
The currently observed lab LDAP certificate appears to be a directly
trusted **self-signed server leaf**, not an issuing CA: its Key Usage
contains `Digital Signature, Key Encipherment` but not `keyCertSign`,
and no `Basic Constraints: CA:TRUE` was shown. Do not promote it as an
enterprise CA without a separate approved PKI exception.

## Service account requirements

Create a dedicated read-only directory account. It needs only:

- bind permission;
- subtree search permission under the configured Base DN;
- read access to the configured username, email, display-name, and stable-ID attributes.

It does not need account creation, password reset, group modification, or directory write permissions.

## LDAP fields

| KAORI field                        | Required value                                            | Active Directory example                             | Generic LDAP example                         |
| ---------------------------------- | --------------------------------------------------------- | ---------------------------------------------------- | -------------------------------------------- |
| LDAP Server URI                    | LDAP endpoint and optional port                           | `ldaps://dc01.example.com:636`                       | `ldaps://ldap.example.com:636`               |
| TLS Mode                           | `LDAPS` or `StartTLS`            | `LDAPS`                                              | `StartTLS`                                   |
| Base DN                            | Root of the searchable user subtree                       | `OU=Users,DC=example,DC=com`                         | `ou=people,dc=example,dc=com`                |
| Bind DN                            | Read-only service account identity                        | `CN=svc-kaori,OU=Service Accounts,DC=example,DC=com` | `uid=svc-kaori,ou=service,dc=example,dc=com` |
| Bind Password Environment Variable | Environment-variable name containing the service password | `KAORI_LDAP_BIND_PASSWORD`                           | `KAORI_LDAP_BIND_PASSWORD`                   |
| User Search Filter                 | LDAP filter containing `{query}`                          | See examples below                                   | See examples below                           |
| Username Attribute                 | Login name copied into KAORI                              | `sAMAccountName` or `userPrincipalName`              | `uid`                                        |
| Email Attribute                    | Primary email                                             | `mail`                                               | `mail`                                       |
| Display Name Attribute             | Human-readable name                                       | `displayName`                                        | `cn`                                         |
| Stable ID Attribute                | Immutable identity subject                                | `objectGUID`                                         | `entryUUID`                                  |

For Active Directory, `objectGUID` is preferred over distinguished name because the GUID survives object rename and move operations.

## Search filter examples

### Active Directory users

```ldap
(&(objectCategory=person)(objectClass=user)(|(sAMAccountName=*{query}*)(userPrincipalName=*{query}*)(mail=*{query}*)(displayName=*{query}*)))
```

### Generic LDAP inetOrgPerson

```ldap
(&(objectClass=inetOrgPerson)(|(uid=*{query}*)(mail=*{query}*)(cn=*{query}*)))
```

KAORI escapes the administrator's search value before replacing `{query}`. Keep the filter template syntactically valid and restrict it to user objects where possible.

## Runtime secret

In development `.env`:

```dotenv
KAORI_LDAP_BIND_PASSWORD=replace-with-directory-service-password
```

In Docker Compose, make the variable available to the web application container. Production deployments should source it from the deployment secret mechanism rather than committing it to the repository.

For VS Code Dev Container UAT using the supported F5 Flask Debug profiles, `.vscode/launch.json` explicitly reads `${workspaceFolder}/.env`. After writing/updating the ignored `.env` file (using masked local input), stop and start the **Flask debugger process** to load the new secret. Merely editing `.env` or running a standalone `ldap3` script does **not** update an already-running application process environment. Do not rebuild the Dev Container solely for this; its temporary `/etc/hosts` and CA trust setup may be lost. For Compose-launched non-debug processes, environment is loaded at container creation and requires a separately controlled service recreate (without volume deletion) or an approved equivalent mechanism.

The value entered in the KAORI provider form is only:

```text
KAORI_LDAP_BIND_PASSWORD
```

## Validation and provisioning

1. Ensure the bind secret is present in the running KAORI web process.
2. On **Add Provider**, leave Enabled off and run **Test Connection** before Save; a successful test unlocks Save only for the tested configuration for up to 10 minutes. Failed tests and subsequent field changes keep Save disabled; server-side proof checks prevent bypass.
3. Save the LDAP provider while disabled; on an existing provider, use **Validate** to recheck service bind. The test result uses canonical Operational Toast. Failed tests appear in Notification Deck and both outcomes have audit evidence; no password values are persisted in provider fields.
4. Enable the provider after validation.
5. Open **LDAP Directory Provisioning**.
6. Search by username, email, or display name.
7. Select the identity, choose a non-administrative or explicitly approved role, and provision the user.
8. Test the standard KAORI login form with the LDAP username and password.

## LDAP troubleshooting

| Symptom                                    | Check                                                                                                                                                  |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Provider validation reports missing secret | Confirm the exact environment-variable name is loaded into the **running KAORI web process**. For VS Code F5, restart Flask Debug (not the Dev Container) after editing the ignored `.env` file. |
| `LDAP connection could not be opened.` | Check the current KAORI adapter version first: older builds treated the `None` return from `ldap3.Connection.open()` as a failure even when `connection.closed` was `False` (#2917). On an updated build, verify actual container routing, DNS, CA trust and server logs; do not disable TLS verification. |
| TLS validation fails                       | Confirm container CA trust, certificate chain, certificate hostname, port, and selected TLS mode.                                                      |
| Service bind fails                         | Confirm Bind DN syntax, password, account state, and directory authentication policy.                                                                  |
| Search returns no users                    | Confirm Base DN, search filter, mapped attributes, and service-account read permissions.                                                               |
| Provisioned user cannot sign in            | Confirm the stored distinguished name is current, provider remains enabled, KAORI user is active, and the directory account is not locked or disabled. |

---

# Google OpenID Connect

## Google application prerequisites

Create or select a Google Cloud project and configure the Google OAuth consent/branding settings required for the intended audience. Create an OAuth 2.0 client of type **Web application**.

KAORI uses server-side authorization-code flow and requests:

```text
openid email profile
```

The Google redirect URI must exactly match the callback generated from the KAORI external URL and Provider Key.

## Google fields

| KAORI field                        | Required value                                                | Example                                     |
| ---------------------------------- | ------------------------------------------------------------- | ------------------------------------------- |
| Provider Key                       | Stable callback segment                                       | `google-workspace`                          |
| Display Name                       | Login-button label                                            | `Google Workspace`                          |
| Google Client ID                   | OAuth client ID from Google                                   | `1234567890-abc.apps.googleusercontent.com` |
| Client Secret Environment Variable | Runtime variable containing the Google client secret          | `KAORI_GOOGLE_CLIENT_SECRET`                |
| Enable controlled JIT provisioning | Optional automatic KAORI user creation after admission checks | Off by default                              |
| JIT Default Role                   | Active non-admin KAORI role                                   | `viewer` or an approved custom role         |
| Allowed Google Domains             | Verified email domains admitted for JIT                       | `example.com`                               |

## Google callback

Format:

```text
https://<kaori-host>/auth/sso/<provider-key>/callback
```

Example:

```text
https://kaori.example.com/auth/sso/google-workspace/callback
```

Register this exact value as an authorized redirect URI for the Google Web application client. Scheme, host, case, path, and trailing slash behavior must match.

## Google runtime secret

```dotenv
KAORI_GOOGLE_CLIENT_SECRET=replace-with-google-client-secret
```

Enter only this variable name in KAORI:

```text
KAORI_GOOGLE_CLIENT_SECRET
```

## Google admission behavior

Without JIT:

- Google verifies the identity.
- KAORI permits access only when an existing `ExternalIdentityLink` already maps the Google `sub` claim to a KAORI user.

With controlled JIT:

- Google must return a verified email.
- The email domain must match **Allowed Google Domains**.
- KAORI creates a local user projection with the selected non-admin default role.
- The stable external subject is the Google `sub` claim, not the email address.

## Google activation steps

1. Create the Web application OAuth client in Google.
2. Copy the KAORI callback into the authorized redirect URI list.
3. Copy the Client ID into KAORI.
4. Place the Client Secret in the KAORI runtime environment.
5. Configure JIT and allowed domains only when automatic account creation is intended.
6. Save while disabled.
7. Run **Validate**.
8. Enable the provider.
9. Confirm the Google button appears on the login page.
10. Test sign-in and verify the authentication event in Activity Audit Log.

## Google troubleshooting

| Symptom                                            | Check                                                                                                                                  |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Google button is absent                            | Provider must be enabled, Client ID configured, secret variable name configured, and the secret variable present in the KAORI runtime. |
| `redirect_uri_mismatch`                            | Compare the Google authorized redirect URI with the exact callback displayed in KAORI.                                                 |
| Sign-in succeeds at Google but KAORI denies access | Confirm the identity is pre-provisioned or JIT is enabled with a valid role and allowed domain.                                        |
| JIT domain denied                                  | Confirm Google returned a verified email and the domain is listed without `@`.                                                         |

---

# GitHub OAuth

## GitHub application prerequisites

Create a GitHub OAuth App under an account or organization that administrators control:

1. Open GitHub **Settings**.
2. Open **Developer settings**.
3. Open **OAuth Apps**.
4. Create a new OAuth App.
5. Set the application name and homepage URL.
6. Set the **Authorization callback URL** to the exact KAORI callback.
7. Register the application and generate a client secret.

A GitHub OAuth App supports one callback URL, so use separate OAuth Apps when development, UAT, and production require different callbacks.

KAORI requests:

```text
read:user user:email
```

The numeric GitHub user ID is stored as the stable subject. The login name is profile data and may change.

## GitHub fields

| KAORI field                        | Required value                                       | Example                             |
| ---------------------------------- | ---------------------------------------------------- | ----------------------------------- |
| Provider Key                       | Stable callback segment                              | `github-corporate`                  |
| Display Name                       | Login-button label                                   | `GitHub`                            |
| GitHub Client ID                   | OAuth App client ID                                  | Provider-generated value            |
| Client Secret Environment Variable | Runtime variable containing the GitHub client secret | `KAORI_GITHUB_CLIENT_SECRET`        |
| Enable controlled JIT provisioning | Optional automatic account creation                  | Off by default                      |
| JIT Default Role                   | Active non-admin KAORI role                          | `viewer` or an approved custom role |
| Allowed GitHub Users               | Numeric GitHub IDs or login names                    | `583231`                            |

## GitHub callback

Format:

```text
https://<kaori-host>/auth/sso/<provider-key>/callback
```

Example:

```text
https://kaori.example.com/auth/sso/github-corporate/callback
```

Set this as the GitHub OAuth App **Authorization callback URL**.

## GitHub runtime secret

```dotenv
KAORI_GITHUB_CLIENT_SECRET=replace-with-github-client-secret
```

Enter only this variable name in KAORI:

```text
KAORI_GITHUB_CLIENT_SECRET
```

## GitHub admission behavior

Without JIT:

- GitHub validates the OAuth flow and returns the authenticated profile.
- KAORI permits access only when an existing identity link maps the numeric GitHub user ID to a KAORI user.

With controlled JIT:

- The numeric GitHub user ID or current login must exist in **Allowed GitHub Users**.
- KAORI creates a local user projection with the selected non-admin default role.
- Prefer numeric IDs because login names can change.

## GitHub activation steps

1. Create the GitHub OAuth App.
2. Register the exact KAORI callback URL.
3. Copy the Client ID into KAORI.
4. Generate and store the Client Secret in the KAORI runtime environment.
5. Configure controlled JIT only when automatic creation is intended.
6. Save while disabled.
7. Run **Validate**.
8. Enable the provider.
9. Confirm the GitHub button appears on the login page.
10. Test sign-in and verify Activity Audit Log.

## GitHub troubleshooting

| Symptom                                 | Check                                                                                                       |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| GitHub button is absent                 | Provider must be enabled and its Client ID, secret variable name, and runtime secret must all be available. |
| Callback returns an authorization error | Confirm OAuth App ownership, Client ID/secret pair, and callback URL.                                       |
| Email is missing                        | KAORI requests `user:email`; confirm the user granted access and has an accessible verified email.          |
| JIT admission denied                    | Add the immutable numeric user ID or exact current login name to the allow-list.                            |

---

# Security boundaries

- Keep Local Database break-glass authentication available.
- Never store LDAP passwords, OAuth client secrets, authorization codes, access tokens, ID tokens, or provider response payloads in database fields or audit metadata.
- Give LDAP service accounts read-only permissions.
- Use TLS for LDAP and HTTPS for externally reachable SSO callbacks.
- Assign non-admin roles for JIT provisioning.
- Use explicit allow-lists for Google domains and GitHub users.
- Validate before enabling and test with a non-administrative identity.
- Review login failures and provider changes in Activity Audit Log.

# Implementation references

- Google OpenID Connect: https://developers.google.com/identity/openid-connect/openid-connect
- Google OAuth 2.0 Web Server Applications: https://developers.google.com/identity/protocols/oauth2/web-server
- GitHub Creating an OAuth App: https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app
- GitHub Authorizing OAuth Apps: https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps
- GitHub OAuth App Scopes: https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps
- Microsoft Active Directory User Naming Attributes: https://learn.microsoft.com/en-us/windows/win32/ad/naming-properties
- Microsoft Active Directory Object Names and Identities: https://learn.microsoft.com/en-us/windows/win32/ad/object-names-and-identities
- ldap3 TLS documentation: https://ldap3.readthedocs.io/en/latest/ssltls.html


## Candidate OpenBao service credential relocation (#5611)

This is a source-only qualification increment under #5206. Existing provider
records and ENV references remain authoritative until a separate admitted
cutover. Do not change the form fields or login configuration yet.

| Consumer | Existing secret reference | Candidate independent payload |
| --- | --- | --- |
| LDAP service bind / validation / directory search | bind_password_env | ldap_bind_password.v1 |
| Google OIDC validation / code exchange | client_secret_env | google_oidc_client_secret.v1 |
| GitHub OAuth validation / code exchange | client_secret_env | github_oauth_client_secret.v1 |

The candidate exact paths are
`kaori-config/{data,metadata}/identity-providers/<adapter-key>/<persisted-provider-id>`.
The adapter keys are `ldap`, `google_oidc` and `github_oauth2`. Each
payload binds the instance key, provider ID, adapter, authentication
revision, canonical target and principal (LDAP endpoint/bind DN or
provider-fixed token endpoint/client ID). The scope must be independently
derived from the current committed provider and deployment, never accepted
as authority from a supplied payload. Schema qualification does not prove
native ACL, version freshness, deployment identity or a valid login.

Existing LDAP user bind and strict MFA reauthentication are independent of
the service bind secret. Browser state, nonce, callback revision fencing,
explicit identity admission and Local Database recovery stay unchanged.
Browser availability currently checks ENV presence; configuration and
presentation retain non-secret reference names. A later implementation
must reconcile these with committed source/readiness evidence, not perform
live provider lookups during normal login-page rendering.

Unsaved Test Connection has no persisted provider ID. It cannot access a
persisted provider's scope by a caller-chosen key or fall back to ENV in
provider-owned mode. Define separate governed onboarding and edit-proof
admission before enabling that mode. Because provider updates advance
authentication_revision, a revision change requires explicit requalification
of the bound material and an independently reviewed transition procedure;
do not silently accept an older revision. The candidate resolver implements explicit deployment-owned selection and
exact native reads for an enabled committed instance. LDAP service binds
and both browser client-secret loaders select it only in explicit OpenBao
mode. Publication, revision transition and native delivery/ACL admission
remain separate gates.
Retain the independent Local Database recovery path throughout qualification.

Authentication owns committed scope derivation, selector validation and the
before/after revision fence. The application factory registers the OpenBao-owned
native reader; authentication has no direct dependency on the provider package.
Missing reader registration or invalid material denies authentication without
ENV fallback. Native role, cluster, token policy and exact-version checks remain
in the provider-owned reader.

Candidate selectors (per persisted numeric provider ID, never a shared ENV
secret-name map): `KAORI_IDP_<id>_CREDENTIAL_SOURCE=openbao`,
`KAORI_IDP_<id>_OPENBAO_PROVIDER_ID`, `KAORI_IDP_<id>_OPENBAO_VERSION`,
`KAORI_IDP_<id>_OPENBAO_ROLE_ID`, `KAORI_IDP_<id>_OPENBAO_SECRET_ID_FILE`.
The last must be `/run/kaori/identity-openbao/<id>/secret-id`.
Use independent per-instance AppRoles in candidate mount
`kaori-identity-approle` with exact policy
`kaori-identity-<adapter-key>-<id>-read`, bounded nonrenewable token TTL
<=300s and only exact data/metadata read plus lookup-self. Do not provision
these native objects until actual ACL and consumer delivery are reviewed.
The resolver re-reads the enabled committed provider in an independent
non-writing database session before and after native resolution, compares
the exact revision and target, and rejects configuration/source changes.
For LDAP the target binding is the normalized TLS mode followed by a
colon and the configured trimmed server URI (for example
`ldaps:ldaps://directory.example.invalid`); the bind DN is the principal.
Browser bindings use the existing fixed token URL and configured client ID.
This is not transaction-bound operation admission: the existing final
authentication proof fence must still be enforced when wiring adapters.
No implicit ENV fallback, readiness claim, or actual activation is added.
The shared native reader is also used in Archive candidate #5610; both
draft branches carry the same helper blob to avoid a dependency on an
unmerged runtime activation. Consolidate and test the shared change before
either review merge.

### Candidate adapter wiring and lifecycle limits

Explicit per-ID OpenBao selection uses the shared resolver for LDAP service
bind, validation and directory search and Google/GitHub client-secret use.
Unknown modes deny rather than fall back. LDAP service connections in this
mode disable automatic referrals; browser token POSTs reject redirects.
SSO button availability checks structural selectors only, without a native
secret fetch. It is not evidence of native readiness. Existing ENV remains
the default; Local Database, LDAP user bind and strict MFA are unchanged.
Unsaved edit Test Connection for a selected provider is blocked; validate
the committed provider instead. New unsaved provider creation remains ENV
only. Provider edits still advance authentication revision, including
disable/re-enable; an old bound KV payload then denies. Do not activate
until an independently admitted revision transition/rollback procedure,
operator publication, protected delivery, reference presentation and
native readiness evidence exist. Legacy reference fields remain for
compatibility; do not remove ENV custody until all consumers qualify.

The sanitized `IdentityCredentialUnavailable` type is defined in the dependency-neutral `credential_errors` module and re-exported by `credential_source` for existing consumers. Credential material qualification and native resolution share this same type without depending on the source-selection dispatcher (#6025).
