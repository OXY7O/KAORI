# Candidate only: independent bounded inspection; never attach to runtime roles.
# Explicitly review existing local policy before applying. No issuance or retirement.
path "auth/token/lookup-self" {
  capabilities = ["read"]
}

path "auth/kaori-automation-approle/role/kaori-registration/secret-id/lookup" {
  capabilities = ["update"]
}

path "auth/kaori-report-approle/role/kaori-report-runtime/secret-id/lookup" {
  capabilities = ["update"]
}

path "auth/kaori-archive-approle/role/kaori-archive-runtime/secret-id/lookup" {
  capabilities = ["update"]
}

path "auth/kaori-identity-approle/role/kaori-identity-ldap-1/secret-id/lookup" {
  capabilities = ["update"]
}
