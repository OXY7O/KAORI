# Candidate only: run in the same private network namespace as the checkpoint
# consumer. No host publication, token sink, cache or direct-login fallback.
vault {
  address = "https://secret-store:8200"
  ca_cert = "/run/kaori/checkpoint-proxy/ca.crt"
  retry { num_retries = -1 }
}
auto_auth {
  method "cert" {
    mount_path = "auth/kaori-checkpoint-cert"
    config = {
      name = "checkpoint"
      ca_cert = "/run/kaori/checkpoint-proxy/ca.crt"
      client_cert = "/run/kaori/checkpoint-proxy/client.crt"
      client_key = "/run/kaori/checkpoint-proxy/client.key"
      reload = true
    }
  }
}
api_proxy {
  use_auto_auth_token = "force"
}
listener "tcp" {
  address = "127.0.0.1:8101"
  tls_disable = true
  require_request_header = true
}
