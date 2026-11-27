output "namespace" {
  value = kubernetes_namespace_v1.pulse.metadata[0].name
}

output "open_dashboard" {
  description = "Run this, then open http://localhost:8080"
  value       = "kubectl -n ${kubernetes_namespace_v1.pulse.metadata[0].name} port-forward svc/${kubernetes_service_v1.web.metadata[0].name} 8080:80"
}
