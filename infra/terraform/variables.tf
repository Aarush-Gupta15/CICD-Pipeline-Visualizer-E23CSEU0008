variable "kubeconfig_path" {
  description = "Path to the kubeconfig file."
  type        = string
  default     = "~/.kube/config"
}

variable "kube_context" {
  description = "kubectl context to deploy into (minikube creates one called \"minikube\")."
  type        = string
  default     = "minikube"
}

variable "namespace" {
  description = "Kubernetes namespace for the app."
  type        = string
  default     = "pulse"
}

variable "api_image" {
  description = "Backend (Django) image. scripts/deploy-local.sh builds one inside minikube; or use ghcr.io/aarush-gupta15/cicd-pipeline-visualizer-api:latest."
  type        = string
  default     = "pulse-api:local"
}

variable "web_image" {
  description = "Frontend (Nginx) image. Or use ghcr.io/aarush-gupta15/cicd-pipeline-visualizer-web:latest."
  type        = string
  default     = "pulse-web:local"
}

variable "image_pull_policy" {
  description = "IfNotPresent works for images built inside minikube; use Always for :latest registry images."
  type        = string
  default     = "IfNotPresent"
}

variable "web_replicas" {
  description = "Frontend replicas. The backend stays at 1 because it uses SQLite."
  type        = number
  default     = 2
}

variable "github_token" {
  description = "Optional GitHub token for the backend (raises the API limit to 5,000 requests/hour). Pass it with TF_VAR_github_token; never commit it."
  type        = string
  default     = ""
  sensitive   = true
}

variable "storage_size" {
  description = "Size of the volume that holds the SQLite database."
  type        = string
  default     = "1Gi"
}
