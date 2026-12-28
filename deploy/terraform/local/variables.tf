variable "image_tag" {
  description = "Tag of the local images bap-demo and bap-ui. The Makefile takes it from their ids, so that a new build of either rolls out."
  type        = string
}

variable "otel_endpoint" {
  description = "OTEL_EXPORTER_OTLP_ENDPOINT, as http://<IPv4 address>:4317. Empty: no telemetry."
  type        = string
  default     = ""
}

variable "gateway_key_secret" {
  description = "Name of the Secret with the API key, made by hand in the namespace bap. Empty: the gateway only replays."
  type        = string
  default     = ""
}
