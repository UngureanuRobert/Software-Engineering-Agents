# Offline apply with mocked providers: every expression is evaluated, the security settings are asserted.
#   terraform init -backend=false && terraform test
mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000001"
      object_id = "00000000-0000-0000-0000-000000000002"
    }
  }
  # realistic Azure resource IDs: the provider validates them
  mock_resource "azurerm_resource_group" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg"
    }
  }
  mock_resource "azurerm_log_analytics_workspace" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.OperationalInsights/workspaces/engineering-agents-logs"
    }
  }
  mock_resource "azurerm_virtual_network" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.Network/virtualNetworks/engineering-agents-vnet"
    }
  }
  mock_resource "azurerm_subnet" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.Network/virtualNetworks/engineering-agents-vnet/subnets/aks"
    }
  }
  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/engineering-agents-identity"
      principal_id = "00000000-0000-0000-0000-00000000000a"
      client_id    = "00000000-0000-0000-0000-00000000000b"
      tenant_id    = "00000000-0000-0000-0000-000000000001"
    }
  }
  mock_resource "azurerm_container_registry" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.ContainerRegistry/registries/seagentsacr"
      login_server = "seagentsacr.azurecr.io"
    }
  }
  mock_resource "azurerm_kubernetes_cluster" {
    defaults = {
      id              = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.ContainerService/managedClusters/engineering-agents-aks"
      oidc_issuer_url = "https://oidc.example/engineering-agents/"
    }
  }
  mock_resource "azurerm_private_dns_zone" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.Network/privateDnsZones/engineering_agents.postgres.database.azure.com"
    }
  }
  mock_resource "azurerm_postgresql_flexible_server" {
    defaults = {
      id   = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.DBforPostgreSQL/flexibleServers/seagents-pg"
      fqdn = "seagents-pg.postgres.database.azure.com"
    }
  }
  mock_resource "azurerm_key_vault" {
    defaults = {
      id        = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/seagents-rg/providers/Microsoft.KeyVault/vaults/seagents-kv"
      vault_uri = "https://seagents-kv.vault.azure.net/"
    }
  }
}

mock_provider "random" {}

variables {
  admin_ip_ranges = ["203.0.113.10/32", "198.51.100.0/24"]
}

# apply against mocked providers: nothing is created, computed attributes come from the mocks
run "secure_defaults" {
  command = apply

  assert {
    condition     = azurerm_kubernetes_cluster.main.local_account_disabled == true
    error_message = "local cluster accounts must be disabled"
  }
  assert {
    condition     = azurerm_kubernetes_cluster.main.api_server_access_profile[0].authorized_ip_ranges == toset(["203.0.113.10/32", "198.51.100.0/24"])
    error_message = "the API server must only accept the admin ranges"
  }
  assert {
    condition     = azurerm_kubernetes_cluster.main.network_profile[0].network_policy == "azure"
    error_message = "network policies must be enforced (the sandbox depends on them)"
  }
  assert {
    condition     = azurerm_kubernetes_cluster.main.azure_active_directory_role_based_access_control[0].azure_rbac_enabled == true
    error_message = "Azure RBAC must authorise cluster access"
  }
  assert {
    condition     = azurerm_key_vault.main.network_acls[0].default_action == "Deny"
    error_message = "the vault must deny by default"
  }
  assert {
    condition     = toset(azurerm_key_vault.main.network_acls[0].ip_rules) == toset(["203.0.113.10", "198.51.100.0/24"])
    error_message = "single addresses go to Key Vault without /32"
  }
  assert {
    condition     = azurerm_postgresql_flexible_server.main.public_network_access_enabled == false
    error_message = "PostgreSQL must not be public"
  }
  assert {
    condition     = azurerm_container_registry.main.admin_enabled == false
    error_message = "the registry admin user must be off"
  }
  assert {
    condition     = azurerm_role_assignment.aks_acr_pull.principal_id == azurerm_user_assigned_identity.kubelet.principal_id
    error_message = "the kubelet identity pulls the images"
  }
  assert {
    condition     = azurerm_federated_identity_credential.secrets.subject == "system:serviceaccount:engineering-agents:engineering-agents-secrets-reader"
    error_message = "the secrets identity must be bound to the External Secrets service account"
  }
}

run "admin_ranges_are_required" {
  command = plan

  variables {
    admin_ip_ranges = []
  }

  expect_failures = [var.admin_ip_ranges]
}
