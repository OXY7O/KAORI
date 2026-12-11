# Disposable restore-side fixture only (#6295). Never a host deployment config.
ui = false
disable_mlock = true
api_addr = "http://checkpoint-openbao-restore:8200"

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
