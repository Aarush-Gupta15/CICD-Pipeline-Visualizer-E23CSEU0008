# Deploys the CI/CD Pipeline Visualizer to Kubernetes (built for minikube):
#   pulse-web (Nginx, serves the React app) --/api--> backend (Django + gunicorn) --> SQLite on a volume
# The frontend's Nginx config proxies /api/ to http://backend:8000, so the API Service must be named "backend".

locals {
  labels = { "app.kubernetes.io/part-of" = "cicd-pipeline-visualizer" }
  # Matches the non-root users baked into the images (see docker/*.Dockerfile).
  api_uid = 10001
  web_uid = 101
}

resource "kubernetes_namespace_v1" "pulse" {
  metadata {
    name   = var.namespace
    labels = local.labels
  }
}

resource "random_password" "django_secret_key" {
  length  = 50
  special = false
}

resource "kubernetes_secret_v1" "api" {
  metadata {
    name      = "pulse-api"
    namespace = kubernetes_namespace_v1.pulse.metadata[0].name
    labels    = local.labels
  }
  data = {
    DJANGO_SECRET_KEY = random_password.django_secret_key.result
    GITHUB_TOKEN      = var.github_token
  }
}

resource "kubernetes_persistent_volume_claim_v1" "api_data" {
  metadata {
    name      = "pulse-api-data"
    namespace = kubernetes_namespace_v1.pulse.metadata[0].name
    labels    = local.labels
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources {
      requests = { storage = var.storage_size }
    }
  }
  wait_until_bound = false # minikube binds the volume when the pod first uses it
}

resource "kubernetes_deployment_v1" "api" {
  metadata {
    name      = "pulse-api"
    namespace = kubernetes_namespace_v1.pulse.metadata[0].name
    labels    = merge(local.labels, { "app.kubernetes.io/name" = "pulse-api" })
  }
  spec {
    replicas = 1 # SQLite: one writer only
    strategy {
      type = "Recreate" # the volume is ReadWriteOnce, so the old pod must stop first
    }
    selector {
      match_labels = { "app.kubernetes.io/name" = "pulse-api" }
    }
    template {
      metadata {
        labels = merge(local.labels, { "app.kubernetes.io/name" = "pulse-api" })
      }
      spec {
        automount_service_account_token = false
        security_context {
          run_as_non_root        = true
          run_as_user            = local.api_uid
          run_as_group           = local.api_uid
          fs_group               = local.api_uid
          fs_group_change_policy = "OnRootMismatch"
          seccomp_profile {
            type = "RuntimeDefault"
          }
        }
        container {
          name              = "api"
          image             = var.api_image
          image_pull_policy = var.image_pull_policy
          port {
            container_port = 8000
          }
          env {
            name  = "DJANGO_DEBUG"
            value = "false"
          }
          env {
            # "backend" is how Nginx reaches the API; localhost covers kubectl port-forward.
            name  = "DJANGO_ALLOWED_HOSTS"
            value = "backend,localhost,127.0.0.1"
          }
          env {
            name  = "DJANGO_CSRF_TRUSTED_ORIGINS"
            value = "http://localhost:8080,http://127.0.0.1:8080"
          }
          env {
            name  = "DJANGO_DB_PATH"
            value = "/data/db.sqlite3"
          }
          env_from {
            secret_ref {
              name = kubernetes_secret_v1.api.metadata[0].name
            }
          }
          volume_mount {
            name       = "data"
            mount_path = "/data"
          }
          volume_mount {
            name       = "tmp"
            mount_path = "/tmp"
          }
          readiness_probe {
            http_get {
              path = "/api/health/"
              port = 8000
              http_header {
                name  = "Host"
                value = "localhost"
              }
            }
            initial_delay_seconds = 5
            period_seconds        = 10
          }
          liveness_probe {
            http_get {
              path = "/api/health/"
              port = 8000
              http_header {
                name  = "Host"
                value = "localhost"
              }
            }
            initial_delay_seconds = 20
            period_seconds        = 20
          }
          resources {
            requests = { cpu = "100m", memory = "192Mi" }
            limits   = { cpu = "500m", memory = "512Mi" }
          }
          security_context {
            allow_privilege_escalation = false
            read_only_root_filesystem  = true
            capabilities {
              drop = ["ALL"]
            }
          }
        }
        volume {
          name = "data"
          persistent_volume_claim {
            claim_name = kubernetes_persistent_volume_claim_v1.api_data.metadata[0].name
          }
        }
        volume {
          name = "tmp"
          empty_dir {}
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "backend" {
  metadata {
    name      = "backend"
    namespace = kubernetes_namespace_v1.pulse.metadata[0].name
    labels    = local.labels
  }
  spec {
    selector = { "app.kubernetes.io/name" = "pulse-api" }
    port {
      port        = 8000
      target_port = 8000
    }
  }
}

resource "kubernetes_deployment_v1" "web" {
  metadata {
    name      = "pulse-web"
    namespace = kubernetes_namespace_v1.pulse.metadata[0].name
    labels    = merge(local.labels, { "app.kubernetes.io/name" = "pulse-web" })
  }
  spec {
    replicas = var.web_replicas
    selector {
      match_labels = { "app.kubernetes.io/name" = "pulse-web" }
    }
    template {
      metadata {
        labels = merge(local.labels, { "app.kubernetes.io/name" = "pulse-web" })
      }
      spec {
        automount_service_account_token = false
        security_context {
          run_as_non_root = true
          run_as_user     = local.web_uid
          run_as_group    = local.web_uid
          seccomp_profile {
            type = "RuntimeDefault"
          }
        }
        container {
          name              = "web"
          image             = var.web_image
          image_pull_policy = var.image_pull_policy
          port {
            container_port = 8080
          }
          readiness_probe {
            http_get {
              path = "/"
              port = 8080
            }
            initial_delay_seconds = 3
            period_seconds        = 10
          }
          liveness_probe {
            http_get {
              path = "/"
              port = 8080
            }
            initial_delay_seconds = 10
            period_seconds        = 20
          }
          resources {
            requests = { cpu = "50m", memory = "32Mi" }
            limits   = { cpu = "250m", memory = "128Mi" }
          }
          security_context {
            allow_privilege_escalation = false
            capabilities {
              drop = ["ALL"]
            }
          }
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "web" {
  metadata {
    name      = "pulse-web"
    namespace = kubernetes_namespace_v1.pulse.metadata[0].name
    labels    = local.labels
  }
  spec {
    selector = { "app.kubernetes.io/name" = "pulse-web" }
    port {
      port        = 80
      target_port = 8080
    }
  }
}
