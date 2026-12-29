# Installer-managed private purpose identity. No token sink or host listener.
vault {
  address = "https://secret-store:8200"
  ca_cert = "/run/kaori/issuer-owner-proxy/ca.crt"
  retry { num_retries = -1 }
}
auto_auth {
  method "cert" {
    mount_path = "auth/kaori-issuer-owner-cert"
    config = {
      name = "owner"
      ca_cert = "/run/kaori/issuer-owner-proxy/ca.crt"
      client_cert = "/run/kaori/issuer-owner-proxy/client.crt"
      client_key = "/run/kaori/issuer-owner-proxy/client.key"
      reload = true
    }
  }
}
api_proxy {
  use_auto_auth_token = "force"
}
listener "tcp" {
  address = "127.0.0.1:8102"
  tls_disable = true
  require_request_header = true
}
