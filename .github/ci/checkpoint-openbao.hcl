# Disposable synthetic CI provider only (#6295); never a deployment configuration.
ui = false
api_addr = "http://checkpoint-openbao:8200"

listener "tcp" {
  address = "0.0.0.0:8200"
  tls_disable = true
}

storage "postgresql" {
  ha_enabled = false
  skip_create_table = true
  max_parallel = 8
  max_idle_connections = 2
  max_connect_retries = 5
}
