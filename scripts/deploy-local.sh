#!/usr/bin/env bash
# Build the images inside minikube and deploy the app with Terraform.
# Usage: ./scripts/deploy-local.sh            (optionally: GITHUB_TOKEN=... ./scripts/deploy-local.sh)
set -euo pipefail

cd "$(dirname "$0")/.."
for tool in docker minikube kubectl terraform; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Missing '$tool'. On a Mac: brew install $tool" >&2
    exit 1
  fi
done

if ! minikube status >/dev/null 2>&1; then
  echo "==> Starting minikube"
  minikube start
fi

# Tag images with the commit so every deploy after a code change rolls out new pods.
tag="$(git rev-parse --short HEAD 2>/dev/null || date +%s)"
echo "==> Building images inside minikube (tag $tag)"
# Point the docker CLI at minikube's Docker so the images land where the cluster can use them.
# (More reliable than `minikube image build`, which misread backend.Dockerfile on macOS.)
eval "$(minikube docker-env)"
docker build -t "pulse-api:$tag" -f docker/backend.Dockerfile .
docker build -t "pulse-web:$tag" -f docker/frontend.Dockerfile .
eval "$(minikube docker-env --unset)"

echo "==> Applying Terraform"
cd infra/terraform
terraform init -input=false >/dev/null
TF_VAR_github_token="${GITHUB_TOKEN:-}" terraform apply -input=false -auto-approve \
  -var "api_image=pulse-api:$tag" -var "web_image=pulse-web:$tag"

echo "==> Waiting for pods"
kubectl -n pulse rollout status deployment/pulse-api --timeout=180s
kubectl -n pulse rollout status deployment/pulse-web --timeout=180s
kubectl -n pulse get pods

echo
echo "Dashboard: http://localhost:8080   (Ctrl+C stops the port-forward; the app keeps running)"
kubectl -n pulse port-forward svc/pulse-web 8080:80
