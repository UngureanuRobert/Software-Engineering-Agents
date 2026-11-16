terraform {
  required_version = ">= 1.6"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.81"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Keep state remote and encrypted: it contains the database password.
  # backend "azurerm" {
  #   resource_group_name  = "engineering-agents-tfstate"
  #   storage_account_name = "seagentstfstate"
  #   container_name       = "tfstate"
  #   key                  = "engineering_agents.tfstate"
  # }
}

provider "azurerm" {
  features {
    key_vault {
      purge_soft_delete_on_destroy = false
    }
  }
}
