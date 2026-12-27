variable "image_tag" {
  description = "Tag of the local bap-demo image (and of bap-ui with the interface). The Makefile takes it from the image id, so that a new build rolls out."
  type        = string
}

variable "ui_enabled" {
  description = "Run the interface beside the API. Needs a local image bap-ui with the same tag."
  type        = bool
  default     = false
}

variable "gateway_key_secret" {
  description = "Name of the Secret with the API key, made by hand in the namespace bap. Empty: the gateway only replays."
  type        = string
  default     = ""
}
