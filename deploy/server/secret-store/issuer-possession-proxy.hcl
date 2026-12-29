# Installer-managed private purpose identity. No token sink or host listener.
vault {
  address = "https://secret-store:8200"
  ca_cert = "/run/kaori/issuer-possession-proxy/ca.crt"
  retry { num_retries = -1 }
}
auto_auth {
  method "cert" {
    mount_path = "auth/kaori-issuer-possession-cert"
    config = {
      name = "possession"
      ca_cert = "/run/kaori/issuer-possession-proxy/ca.crt"
      client_cert = "/run/kaori/issuer-possession-proxy/client.crt"
      client_key = "/run/kaori/issuer-possession-proxy/client.key"
      reload = true
    }
  }
}
api_proxy {
  use_auto_auth_token = "force"
}
listener "tcp" {
  address = "127.0.0.1:8104"
  tls_disable = true
  require_request_header = true
}
