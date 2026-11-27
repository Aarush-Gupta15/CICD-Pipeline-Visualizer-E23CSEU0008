# Deployment: Kubernetes with Terraform

`infra/terraform` deploys the app to a Kubernetes cluster. It targets minikube on your own machine, so it needs no cloud account and costs nothing.

```
browser ── kubectl port-forward :8080 ──> Service pulse-web ──> 2× Nginx pods (React app)
                                                   │ /api/
                                                   ▼
                                         Service backend ──> 1× Django pod ──> SQLite on a PersistentVolume
```

| Resource | What it is |
| --- | --- |
| `kubernetes_namespace_v1.pulse` | Namespace `pulse` for everything below |
| `kubernetes_secret_v1.api` | Generated `DJANGO_SECRET_KEY` and the optional `GITHUB_TOKEN` |
| `kubernetes_persistent_volume_claim_v1.api_data` | 1 Gi volume for the SQLite database, so imported repos survive restarts |
| `kubernetes_deployment_v1.api` + `kubernetes_service_v1.backend` | Django/gunicorn, 1 replica (SQLite has one writer), health probes on `/api/health/` |
| `kubernetes_deployment_v1.web` + `kubernetes_service_v1.web` | Nginx serving the built frontend, 2 replicas, proxying `/api/` to `backend` |

Pods run as non-root users with every Linux capability dropped, no privilege escalation and the default seccomp profile. The API container's root filesystem is read-only, and it writes only to its volume and `/tmp`.

## Deploy

Requirements: Docker Desktop, plus `brew install minikube kubectl terraform`.

```bash
./scripts/deploy-local.sh                       # public repositories only
GITHUB_TOKEN=ghp_... ./scripts/deploy-local.sh  # optional: higher GitHub limit, private repos, log excerpts
```

The script starts minikube if needed and builds both images inside it, tagged with the current commit. It then runs `terraform apply`, waits for the pods, and port-forwards the dashboard to <http://localhost:8080>. Run it again after changing the code to roll out a new version.

To use the images CI publishes instead of local builds, apply with `-var api_image=ghcr.io/aarush-gupta15/cicd-pipeline-visualizer-api:latest -var web_image=ghcr.io/aarush-gupta15/cicd-pipeline-visualizer-web:latest -var image_pull_policy=Always`. GHCR packages start private, so make them public first (or add an image pull secret).

Useful commands:

```bash
kubectl -n pulse get pods,svc,pvc
kubectl -n pulse logs deployment/pulse-api
./scripts/destroy-local.sh      # delete everything, including the database volume
```

Terraform state stays on your machine (`infra/terraform/terraform.tfstate`, git-ignored). It contains the generated secret key and any GitHub token, so don't commit or share it.

## Limits

- This is a single-machine deployment for development and demos, not production. There's no ingress or TLS, and one API replica on SQLite.
- Moving to a cloud cluster (EKS, AKS, GKE) means pointing `kube_context` at it, using the GHCR images, and adding an ingress and a managed database. This repository doesn't include that.
