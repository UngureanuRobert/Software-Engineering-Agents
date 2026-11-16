variable "name" {
  description = "Prefix for every resource (lowercase letters and digits)."
  type        = string
  default     = "seagents"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{2,11}$", var.name))
    error_message = "3-12 lowercase letters or digits, starting with a letter."
  }
}

variable "location" {
  description = "Azure region."
  type        = string
  default     = "westeurope"
}

variable "kubernetes_version" {
  description = "AKS version (null: the region default)."
  type        = string
  default     = null
}

variable "system_vm_size" {
  type    = string
  default = "Standard_D2s_v5"
}

variable "work_vm_size" {
  description = "Node size for the API, the workers and the sandbox Jobs."
  type        = string
  default     = "Standard_D4s_v5"
}

variable "work_min_nodes" {
  type    = number
  default = 2
}

variable "work_max_nodes" {
  type    = number
  default = 6
}

variable "postgres_sku" {
  type    = string
  default = "GP_Standard_D2ds_v5"
}

variable "postgres_storage_mb" {
  type    = number
  default = 65536
}

variable "admin_ip_ranges" {
  description = "CIDRs allowed to reach the AKS API server (empty: unrestricted)."
  type        = list(string)
  default     = []
}

variable "tags" {
  type    = map(string)
  default = { project = "seagents" }
}
