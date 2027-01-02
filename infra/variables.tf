variable "email" {
  description = "Gets the budget and failure alerts. Put it in terraform.tfvars, which Git ignores."
  type        = string
  sensitive   = true
}

variable "image_tag" {
  description = "The version of the loader to run"
  type        = string
  default     = "1"
}

variable "name" {
  type    = string
  default = "groceryassist"
}

variable "region" {
  description = "Free accounts can only use the one that AWS chose for them"
  type        = string
  default     = "ap-southeast-2" # Sydney
}
