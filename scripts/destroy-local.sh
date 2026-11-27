#!/usr/bin/env bash
# Remove everything deploy-local.sh created in the cluster (including the database volume).
set -euo pipefail
cd "$(dirname "$0")/../infra/terraform"
terraform destroy -input=false -auto-approve
