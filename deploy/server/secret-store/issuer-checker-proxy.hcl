# Installer-managed private purpose identity. No token sink or host listener.
vault {
  address = "https://secret-store:8200"
  ca_cert = "/run/kaori/issuer-checker-proxy/ca.crt"
  retry { num_retries = -1 }
}
auto_auth {
  method "cert" {
    mount_path = "auth/kaori-issuer-checker-cert"
    config = {
      name = "checker"
      ca_cert = "/run/kaori/issuer-checker-proxy/ca.crt"
      client_cert = "/run/kaori/issuer-checker-proxy/client.crt"
      client_key = "/run/kaori/issuer-checker-proxy/client.key"
      reload = true
    }
  }
}
api_proxy {
  use_auto_auth_token = "force"
}
listener "tcp" {
  address = "127.0.0.1:8103"
  tls_disable = true
  require_request_header = true
}
