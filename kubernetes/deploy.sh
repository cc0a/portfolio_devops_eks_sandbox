
#!/usr/bin/env bash

# Stop immediately if a command fails, an unset variable is used,
# or any command in a pipeline fails.
set -Eeuo pipefail

# Define the deployment configuration in one place.
REGION="us-east-1"
CLUSTER="cloud-incident-manager-eks"
NAMESPACE="cloud-incident-manager"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Print a clear heading before each deployment stage.
log() {
    echo
    echo "=================================================="
    echo "$1"
    echo "=================================================="
}

# Verify that the required local command-line tools exist.
for tool in aws kubectl openssl curl; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: Required command not found: $tool"
        exit 1
    fi
done

# Confirm that Terraform has already created the EKS cluster.
log "STEP 1: VERIFY AWS IDENTITY AND EKS CLUSTER"

aws sts get-caller-identity

aws eks describe-cluster \
    --name "$CLUSTER" \
    --region "$REGION" \
    --query 'cluster.status' \
    --output text

# Configure kubectl to communicate with this EKS cluster.
aws eks update-kubeconfig \
    --region "$REGION" \
    --name "$CLUSTER"

# Confirm that the Kubernetes API is reachable.
kubectl cluster-info

# Confirm that at least one worker node is Ready.
kubectl wait \
    --for=condition=Ready \
    nodes \
    --all \
    --timeout=5m

# Verify that the EBS CSI driver is installed and registered.
log "STEP 2: VERIFY EBS CSI DRIVER"

kubectl get csidriver ebs.csi.aws.com

# Wait for the EBS CSI controller to become available.
kubectl wait \
    --for=condition=Available \
    deployment/ebs-csi-controller \
    -n kube-system \
    --timeout=5m

# Create the application namespace if it does not exist.
log "STEP 3: CREATE APPLICATION NAMESPACE"

kubectl create namespace "$NAMESPACE" \
    --dry-run=client \
    -o yaml | kubectl apply -f -

# Label the namespace so the break-fix tool recognizes it
# as an explicitly opted-in lab environment.
kubectl label namespace "$NAMESPACE" \
    breakfix-enabled=true \
    --overwrite

# Create database credentials only if they do not already exist.
# This prevents an ordinary redeployment from changing the password
# underneath an already initialized PostgreSQL database.
log "STEP 4: CREATE DATABASE SECRET"

if ! kubectl get secret postgres-credentials \
    -n "$NAMESPACE" >/dev/null 2>&1; then

    # Generate a cryptographically random password.
    DB_PASSWORD="$(openssl rand -hex 32)"

    # Create the Secret without writing the password to a repository file.
    kubectl create secret generic postgres-credentials \
        -n "$NAMESPACE" \
        --from-literal=POSTGRES_USER=incidentuser \
        --from-literal=POSTGRES_PASSWORD="$DB_PASSWORD" \
        --from-literal=POSTGRES_DB=incidentdb

    unset DB_PASSWORD

    echo "Created new PostgreSQL credentials."
else
    echo "Existing PostgreSQL credentials found. Keeping them unchanged."
fi

# Create the gp3 StorageClass.
log "STEP 5: APPLY STORAGECLASS"

kubectl apply \
    -f "$SCRIPT_DIR/storage/gp3-storageclass.yaml"

# Create the PostgreSQL persistent volume claim.
log "STEP 6: CREATE POSTGRESQL PVC"

kubectl apply \
    -f "$SCRIPT_DIR/app/postgres-pvc.yaml"

# Wait for AWS EBS to provision the volume and Kubernetes
# to transition the PVC into the Bound state.
kubectl wait \
    --for=jsonpath='{.status.phase}'=Bound \
    pvc/postgres-pvc \
    -n "$NAMESPACE" \
    --timeout=10m

# Show the resulting storage assignment.
kubectl get pvc \
    -n "$NAMESPACE"

kubectl get pv

# Deploy PostgreSQL only after the PVC is Bound.
log "STEP 7: DEPLOY POSTGRESQL"

kubectl apply \
    -f "$SCRIPT_DIR/app/postgres.yaml"

# Wait for the PostgreSQL pod to become Ready.
kubectl rollout status \
    deployment/postgres \
    -n "$NAMESPACE" \
    --timeout=10m

# Verify that PostgreSQL is accepting connections.
kubectl exec \
    deployment/postgres \
    -n "$NAMESPACE" \
    -- pg_isready -U incidentuser -d incidentdb

# Deploy the application after its database is available.
log "STEP 8: DEPLOY APPLICATION"

kubectl apply \
    -f "$SCRIPT_DIR/app/app.yaml"

# Wait for the application rollout.
kubectl rollout status \
    deployment/cloud-incident-manager \
    -n "$NAMESPACE" \
    --timeout=10m

# Display the final workload and storage state.
log "STEP 9: VERIFY DEPLOYMENT"

kubectl get pods \
    -n "$NAMESPACE" \
    -o wide

kubectl get services \
    -n "$NAMESPACE"

kubectl get pvc \
    -n "$NAMESPACE"

# Verify the application health endpoint through port forwarding.
log "STEP 10: TEST APPLICATION HEALTH"

PORT_FORWARD_LOG="/tmp/cloud-incident-manager-port-forward.log"

kubectl port-forward \
    -n "$NAMESPACE" \
    service/cloud-incident-manager \
    18000:8000 \
    >"$PORT_FORWARD_LOG" 2>&1 &

PORT_FORWARD_PID=$!

# Always stop the temporary port-forward process when this script exits.
cleanup() {
    kill "$PORT_FORWARD_PID" >/dev/null 2>&1 || true
}

trap cleanup EXIT

# Give kubectl a moment to establish the local forwarding connection.
HEALTHY=false

for attempt in $(seq 1 30); do
    if curl --silent --fail \
        http://127.0.0.1:18000/api/health/database; then
        HEALTHY=true
        break
    fi

    sleep 2
done

if [ "$HEALTHY" != "true" ]; then
    echo "ERROR: Application database health check failed."
    cat "$PORT_FORWARD_LOG"
    kubectl logs deployment/cloud-incident-manager \
        -n "$NAMESPACE" \
        --tail=100
    exit 1
fi

log "DEPLOYMENT COMPLETED SUCCESSFULLY"

echo "EKS cluster: $CLUSTER"
echo "Namespace:   $NAMESPACE"
echo "Storage:     postgres-pvc"
echo "Database:    PostgreSQL"
echo "Application: Cloud Incident Manager"
