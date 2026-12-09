# Candidate only: run in the same private network namespace as the registration
# consumer. No host publication, token sink, cache or direct-login fallback.
vault {
  address = "https://secret-store:8200"
  ca_cert = "/run/kaori/registration-proxy/ca.crt"
  retry { num_retries = -1 }
}
auto_auth {
  method "cert" {
    mount_path = "auth/kaori-registration-cert"
    config = {
      name = "registration"
      ca_cert = "/run/kaori/registration-proxy/ca.crt"
      client_cert = "/run/kaori/registration-proxy/client.crt"
      client_key = "/run/kaori/registration-proxy/client.key"
      reload = true
    }
  }
}
api_proxy {
  use_auto_auth_token = "force"
}
listener "tcp" {
  address = "127.0.0.1:8100"
  tls_disable = true
  require_request_header = true
}
