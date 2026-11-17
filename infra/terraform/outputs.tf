output "resource_group" {
  value = azurerm_resource_group.main.name
}

output "aks_name" {
  value = azurerm_kubernetes_cluster.main.name
}

output "acr_login_server" {
  description = "Image prefix for the kustomize overlay and ENGINEERING_AGENTS_SANDBOX_REGISTRY."
  value       = azurerm_container_registry.main.login_server
}

output "key_vault_uri" {
  value = azurerm_key_vault.main.vault_uri
}

output "secrets_identity_client_id" {
  description = "Annotation of the engineering-agents-secrets-reader service account (workload identity)."
  value       = azurerm_user_assigned_identity.secrets.client_id
}

output "postgres_fqdn" {
  value = azurerm_postgresql_flexible_server.main.fqdn
}

output "get_credentials" {
  description = "Local accounts are disabled: kubectl authenticates with Entra ID through kubelogin."
  value       = "az aks get-credentials --resource-group ${azurerm_resource_group.main.name} --name ${azurerm_kubernetes_cluster.main.name} && kubelogin convert-kubeconfig -l azurecli"
}
