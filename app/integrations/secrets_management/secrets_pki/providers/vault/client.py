"""HashiCorp Vault client with its existing provider-specific trust policy."""

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPClient, SecretProviderError

VaultProviderError = SecretProviderError


class VaultClient(KV2HTTPClient):
    provider_label = 'Vault'
    allowed_origins_env = 'INTEGRATION_VAULT_ALLOWED_ORIGINS'
    # Independent issuer enrollment still uses its explicitly pinned CA.
    # Normal provider clients never read this legacy ENV authority.
    ca_bundle_env = 'INTEGRATION_VAULT_CA_BUNDLE'
    instance_ca_owned = True
    committed_provider = 'vault'
