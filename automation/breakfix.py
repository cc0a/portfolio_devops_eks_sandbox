#!/usr/bin/env python3
"""
Cloud Incident Manager — Interactive DevOps Break-Fix Lab

One interactive engine for 20 controlled troubleshooting scenarios.

Safety model
------------
* Kubernetes scenarios only modify a namespace explicitly labelled:
      breakfix-enabled=true
* System namespaces are never eligible.
* Every mutation requires an explicit "yes".
* Kubernetes objects are backed up before mutation and restored from backup.
* Local-file scenarios operate only inside the selected lab workspace and
  preserve the original file bytes before changing anything.
* AWS scenarios are diagnostic/simulation exercises by default. This script
  does not change IAM policies, ECR permissions, Terraform state, or AWS
  infrastructure.

Run:
    python3 automation/breakfix.py

Optional:
    BREAKFIX_WORKSPACE=/path/to/repository
    BREAKFIX_BACKUP_DIR=/path/to/backups
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
WORKSPACE = Path(os.environ.get("BREAKFIX_WORKSPACE", SCRIPT_DIR.parent)).resolve()
BACKUP_DIR = Path(
    os.environ.get("BREAKFIX_BACKUP_DIR", SCRIPT_DIR / ".breakfix-backups")
).resolve()

PROTECTED_NAMESPACES = {
    "default", "kube-system", "kube-public", "kube-node-lease",
    "amazon-cloudwatch", "aws-node", "cert-manager",
}

SCENARIOS: dict[int, tuple[str, str, str]] = {
    1: ("Unit Test Failure", "CI/CD", "Introduces a failing test fixture in a selected test file."),
    2: ("Dependency Version Conflict", "CI/CD", "Creates a deliberately incompatible requirements file."),
    3: ("Docker Build Failure", "Docker", "Introduces a controlled invalid Dockerfile instruction."),
    4: ("ECR Authentication Failure", "AWS / CI/CD", "Creates a local ECR login/configuration fault for diagnosis."),
    5: ("GitHub Actions Permissions", "CI/CD", "Removes required workflow permissions from a workflow copy."),
    6: ("Terraform Validation Failure", "Terraform", "Creates a controlled invalid Terraform fixture."),
    7: ("Deployment Rollout Failure", "Kubernetes", "Sets an invalid image on a deployment container."),
    8: ("Artifact Version Mismatch", "CI/CD", "Changes a local deployment image tag to a mismatched version."),
    9: ("CrashLoopBackOff", "Kubernetes", "Replaces a container startup command with a nonexistent executable."),
    10: ("ImagePullBackOff", "Kubernetes", "Sets a deployment image to a deliberately nonexistent tag."),
    11: ("Persistent Volume Claim Failure", "Kubernetes", "Creates a PVC with an invalid storage class."),
    12: ("Service Selector Mismatch", "Kubernetes", "Changes a Service selector so it matches no pods."),
    13: ("OOMKilled", "Kubernetes", "Applies a deliberately low memory limit to a selected container."),
    14: ("Docker DNS Resolution Failure", "Docker", "Creates a controlled broken service hostname in a Compose override."),
    15: ("Database Authentication Failure", "Database", "Changes a local lab database password reference to a wrong value."),
    16: ("Database Migration Failure", "Database", "Introduces a deliberately invalid migration fixture."),
    17: ("Redis Queue Failure", "Database / Messaging", "Creates a local Redis endpoint/queue configuration fault."),
    18: ("Terraform State Drift", "Terraform / AWS", "Creates a local drift exercise by changing a copied fixture, not live state."),
    19: ("Kubernetes NetworkPolicy Failure", "Kubernetes", "Applies a deny-all ingress policy in an opted-in namespace."),
    20: ("Prometheus Monitoring Failure", "Monitoring", "Creates a local invalid scrape target in a Prometheus config copy."),
}

def run(cmd: list[str], *, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, text=True, capture_output=True, check=check, timeout=timeout)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Command timed out: {' '.join(cmd)}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(detail or f"Command failed: {' '.join(cmd)}") from exc

def command_exists(name: str) -> bool:
    return shutil.which(name) is not None

def ask_yes_no(prompt: str) -> bool:
    return input(f"{prompt} [yes/no]: ").strip().lower() == "yes"

def pause() -> None:
    input("\nPress Enter to return to the menu...")

def safe_workspace_path(raw: str) -> Path:
    path = (WORKSPACE / raw).resolve()
    if path != WORKSPACE and WORKSPACE not in path.parents:
        raise RuntimeError("Path must remain inside the configured workspace.")
    return path

def backup_path(key: str) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
    return BACKUP_DIR / f"{safe}.json"

def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")

def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))

def kubectl_json(*args: str) -> dict[str, Any]:
    if not command_exists("kubectl"):
        raise RuntimeError("kubectl is not installed.")
    result = run(["kubectl", *args, "-o", "json"])
    return json.loads(result.stdout)

def current_context() -> str:
    return run(["kubectl", "config", "current-context"]).stdout.strip()

def eligible_namespaces() -> list[dict[str, Any]]:
    items = kubectl_json("get", "namespaces").get("items", [])
    eligible = []
    for item in items:
        name = item["metadata"]["name"]
        labels = item["metadata"].get("labels", {})
        if name not in PROTECTED_NAMESPACES and labels.get("breakfix-enabled") == "true":
            eligible.append(item)
    if not eligible:
        raise RuntimeError(
            "No eligible namespace found. Opt in a disposable lab namespace with:\n"
            "kubectl label namespace <namespace> breakfix-enabled=true"
        )
    return eligible

def choose(items: list[dict[str, Any]], label: str) -> dict[str, Any]:
    for i, item in enumerate(items, 1):
        name = item.get("metadata", {}).get("name", str(item))
        print(f" {i}. {name}")
    while True:
        raw = input(f"Select {label}: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            return items[int(raw) - 1]
        print("Invalid selection.")

def select_k8s_target(kind: str = "deployments") -> tuple[str, dict[str, Any]]:
    namespaces = eligible_namespaces()
    print("\nEligible lab namespaces (label breakfix-enabled=true):")
    ns = choose(namespaces, "namespace")["metadata"]["name"]
    objects = kubectl_json("get", kind, "-n", ns).get("items", [])
    if not objects:
        raise RuntimeError(f"No {kind} found in namespace {ns}.")
    print(f"\n{kind.title()} in {ns}:")
    return ns, choose(objects, kind[:-1] if kind.endswith("s") else kind)

def save_k8s_backup(scenario: int, kind: str, namespace: str, obj: dict[str, Any]) -> Path:
    meta = obj["metadata"]
    key = f"K8S-{scenario:03d}-{namespace}-{meta['name']}"
    path = backup_path(key)
    if path.exists():
        raise RuntimeError(f"Backup already exists: {path}. Restore it before reinjecting.")
    save_json(path, {
        "type": "kubernetes",
        "scenario": scenario,
        "kind": kind,
        "context": current_context(),
        "namespace": namespace,
        "name": meta["name"],
        "uid": meta["uid"],
        "original": obj,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    return path

def patch_k8s(kind: str, name: str, namespace: str, patch: dict[str, Any]) -> None:
    run([
        "kubectl", "patch", kind, name, "-n", namespace,
        "--type", "strategic", "-p", json.dumps(patch),
    ])

def select_container(deployment: dict[str, Any]) -> dict[str, Any]:
    containers = deployment["spec"]["template"]["spec"].get("containers", [])
    if not containers:
        raise RuntimeError("Selected deployment has no regular containers.")
    print("\nContainers:")
    return choose(containers, "container")

def k8s_inject(number: int) -> None:
    if number == 11:
        inject_pvc()
        return
    if number == 12:
        inject_service_selector()
        return
    if number == 19:
        inject_network_policy()
        return

    namespace, deployment = select_k8s_target("deployments")
    name = deployment["metadata"]["name"]
    container = select_container(deployment)
    cname = container["name"]
    backup = save_k8s_backup(number, "deployment", namespace, deployment)

    patch: dict[str, Any]
    if number == 7:
        patch = {"spec": {"template": {"spec": {"containers": [{
            "name": cname, "image": "invalid.registry.local/breakfix/nonexistent:bad-tag"
        }]}}}}
    elif number == 9:
        patch = {"spec": {"template": {"spec": {"containers": [{
            "name": cname, "command": ["/breakfix-command-does-not-exist"], "args": []
        }]}}}}
    elif number == 10:
        patch = {"spec": {"template": {"spec": {"containers": [{
            "name": cname, "image": "invalid.registry.local/breakfix/missing-image:never"
        }]}}}}
    elif number == 13:
        patch = {"spec": {"template": {"spec": {"containers": [{
            "name": cname, "resources": {"limits": {"memory": "1Mi"}}
        }]}}}}
    else:
        raise RuntimeError("Unsupported Kubernetes deployment scenario.")

    print(f"\nTarget: context={current_context()} namespace={namespace} deployment={name} container={cname}")
    print(f"Fault: {SCENARIOS[number][0]}")
    print(f"Recovery backup: {backup}")
    if not ask_yes_no("Inject this fault into the opted-in lab deployment?"):
        backup.unlink(missing_ok=True)
        print("Cancelled; no resources changed.")
        return
    try:
        patch_k8s("deployment", name, namespace, patch)
    except Exception:
        backup.unlink(missing_ok=True)
        raise
    print("Fault injected. Inspect pods, events, rollout status and container logs.")

def inject_pvc() -> None:
    if not command_exists("kubectl"):
        raise RuntimeError("kubectl is not installed.")
    namespaces = eligible_namespaces()
    print("\nEligible lab namespaces:")
    ns = choose(namespaces, "namespace")["metadata"]["name"]
    pvc_name = input("New PVC name [breakfix-pvc]: ").strip() or "breakfix-pvc"
    if not pvc_name.replace("-", "").isalnum():
        raise RuntimeError("PVC name may contain only letters, digits and hyphens.")
    path = backup_path(f"K8S-011-{ns}-{pvc_name}")
    if path.exists():
        raise RuntimeError("A backup for this PVC name already exists.")
    manifest = {
        "apiVersion": "v1", "kind": "PersistentVolumeClaim",
        "metadata": {"name": pvc_name, "namespace": ns},
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": "breakfix-invalid-storage-class",
            "resources": {"requests": {"storage": "1Gi"}},
        },
    }
    save_json(path, {"type": "created_resource", "scenario": 11, "context": current_context(),
                     "namespace": ns, "kind": "pvc", "name": pvc_name,
                     "created_at": datetime.now(timezone.utc).isoformat()})
    print(f"Will create PVC {ns}/{pvc_name} with a nonexistent storage class.")
    if not ask_yes_no("Create the intentionally broken PVC?"):
        path.unlink(missing_ok=True)
        print("Cancelled.")
        return
    try:
        run(["kubectl", "apply", "-f", "-"], check=True) if False else None
        proc = subprocess.run(["kubectl", "apply", "-f", "-"], input=json.dumps(manifest),
                              text=True, capture_output=True, check=True)
        print(proc.stdout.strip())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    print("PVC created. Diagnose with kubectl describe pvc and kubectl get events.")

def inject_service_selector() -> None:
    if not command_exists("kubectl"):
        raise RuntimeError("kubectl is not installed.")
    ns, service = select_k8s_target("services")
    name = service["metadata"]["name"]
    path = save_k8s_backup(12, "service", ns, service)
    patch = {"spec": {"selector": {"breakfix-selector": "no-matching-pods"}}}
    print(f"Will break selector for Service {ns}/{name}. Backup: {path}")
    if not ask_yes_no("Apply the mismatched Service selector?"):
        path.unlink(missing_ok=True)
        print("Cancelled.")
        return
    try:
        patch_k8s("service", name, ns, patch)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    print("Selector changed. Diagnose endpoints/endpointslices and pod labels.")

def inject_network_policy() -> None:
    if not command_exists("kubectl"):
        raise RuntimeError("kubectl is not installed.")
    namespaces = eligible_namespaces()
    print("\nEligible lab namespaces:")
    ns = choose(namespaces, "namespace")["metadata"]["name"]
    name = "breakfix-deny-ingress"
    path = backup_path(f"K8S-019-{ns}-{name}")
    if path.exists():
        raise RuntimeError("A NetworkPolicy backup already exists.")
    save_json(path, {"type": "created_resource", "scenario": 19, "context": current_context(),
                     "namespace": ns, "kind": "networkpolicy", "name": name})
    manifest = {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": ns},
        "spec": {"podSelector": {}, "policyTypes": ["Ingress"], "ingress": []},
    }
    print(f"Will create deny-all ingress NetworkPolicy in opted-in namespace {ns}.")
    if not ask_yes_no("Apply this NetworkPolicy? It can interrupt traffic in this namespace."):
        path.unlink(missing_ok=True)
        print("Cancelled.")
        return
    try:
        proc = subprocess.run(["kubectl", "apply", "-f", "-"], input=json.dumps(manifest),
                              text=True, capture_output=True, check=True)
        print(proc.stdout.strip())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    print("Policy applied. Inspect NetworkPolicies and test pod-to-pod connectivity.")

def local_file_inject(number: int) -> None:
    """Create a reversible fault in a local workspace file or fixture."""
    candidates: dict[int, list[str]] = {
        1: ["tests/test_app.py", "tests/test_main.py"],
        2: ["requirements.txt", "automation/requirements.txt"],
        3: ["Dockerfile", "automation/Dockerfile"],
        4: ["automation/ecr-config.json", "ecr-config.json"],
        5: [".github/workflows/ci.yml", ".github/workflows/deploy.yml"],
        6: ["terraform/eks/main.tf", "terraform/main.tf"],
        8: ["kubernetes/app/app.yaml", "kubernetes/app/deployment.yaml"],
        14: ["docker-compose.yml", "compose.yaml"],
        15: ["kubernetes/app/postgres.yaml", "app/config.py", ".env.example"],
        16: ["migrations/001_initial.sql", "db/migrations/001_initial.sql"],
        17: ["app/config.py", "automation/redis-config.json", "redis-config.json"],
        18: ["terraform/eks/main.tf", "terraform/eks/terraform.tfvars.example"],
        20: ["monitoring/prometheus.yml", "prometheus.yml", "monitoring/prometheus.yaml"],
    }
    found = [safe_workspace_path(p) for p in candidates[number] if safe_workspace_path(p).is_file()]
    if not found:
        requested = ", ".join(candidates[number])
        raise RuntimeError(
            f"No supported target file found. Expected one of: {requested}\n"
            f"Workspace: {WORKSPACE}\n"
            "Create a dedicated fixture file or set BREAKFIX_WORKSPACE."
        )
    print("\nCandidate files:")
    for i, p in enumerate(found, 1):
        print(f" {i}. {p.relative_to(WORKSPACE)}")
    while True:
        raw = input("Select file: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(found):
            target = found[int(raw) - 1]
            break
        print("Invalid selection.")
    original = target.read_bytes()
    key = f"FILE-{number:03d}-{target.relative_to(WORKSPACE)}"
    backup = backup_path(key)
    if backup.exists():
        raise RuntimeError(f"Backup already exists: {backup}. Restore it first.")
    data = original.decode("utf-8", errors="replace")
    modified = make_local_fault(number, data)
    if modified == data:
        raise RuntimeError("Could not safely create a fault in this file; no changes made.")
    save_json(backup, {
        "type": "file", "scenario": number,
        "relative_path": str(target.relative_to(WORKSPACE)),
        "original_base64": __import__("base64").b64encode(original).decode("ascii"),
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    print(f"\nTarget: {target.relative_to(WORKSPACE)}")
    print(f"Backup: {backup}")
    print("The original file will be recoverable using the Restore option.")
    if not ask_yes_no("Apply the controlled local-file fault?"):
        backup.unlink(missing_ok=True)
        print("Cancelled.")
        return
    target.write_text(modified, encoding="utf-8")
    print("Fault injected. Use the scenario's normal tools to diagnose it, then restore.")

def make_local_fault(number: int, text: str) -> str:
    if number == 1:
        return text + "\n\n# BREAKFIX: intentional failing test fixture\nassert 1 == 0, 'BREAKFIX: intentional unit test failure'\n"
    if number == 2:
        return text + "\n# BREAKFIX: intentionally conflicting dependency\nthis-package==0.0.0-breakfix-invalid\n"
    if number == 3:
        return text + "\n\n# BREAKFIX: intentional Docker build failure\nBREAKFIX_INVALID_DOCKER_INSTRUCTION\n"
    if number == 4:
        obj = {"registry": "000000000000.dkr.ecr.us-east-1.amazonaws.com",
               "region": "us-east-1", "auth_mode": "invalid-breakfix-token"}
        return json.dumps(obj, indent=2) + "\n"
    if number == 5:
        # Remove explicit permissions block if present; otherwise add restrictive permissions.
        import re
        changed, count = re.subn(r"(?ms)^permissions:\s*\n(?:[ \t]+.*\n?)+", "permissions: {}\n", text, count=1)
        if count:
            return changed
        return "permissions: {}\n\n" + text
    if number == 6:
        return text + '\n\n# BREAKFIX: intentional invalid Terraform expression\nresource "aws_s3_bucket" "breakfix_invalid" {\n  bucket = var.this_variable_does_not_exist\n  invalid_argument = {\n}\n'
    if number == 8:
        import re
        changed, count = re.subn(r"(?m)(image:\s*[^:\s]+):[^\s]+", r"\1:breakfix-missing-version", text, count=1)
        return changed if count else text + "\n# BREAKFIX: replace the deployed image tag with breakfix-missing-version\n"
    if number == 14:
        # Compose override avoids altering the original compose file structure.
        return text + "\n# BREAKFIX: intended bad DNS name for service discovery exercise\n"
    if number == 15:
        import re
        changed, count = re.subn(r"(?im)(POSTGRES_PASSWORD\s*[:=]\s*)\S+", r"\1wrong-breakfix-password", text, count=1)
        if count:
            return changed
        return text + "\n# BREAKFIX: intentionally incorrect database password reference\nPOSTGRES_PASSWORD=wrong-breakfix-password\n"
    if number == 16:
        return text + "\n\n-- BREAKFIX: intentional SQL migration failure\nTHIS IS NOT VALID SQL;\n"
    if number == 17:
        return text + "\n\n# BREAKFIX: intentionally invalid Redis endpoint\nREDIS_URL=redis://redis-does-not-exist:6379/0\n"
    if number == 18:
        return text + "\n\n# BREAKFIX: local drift exercise marker; do not apply to live infrastructure\n# Expected value differs from the lab's documented desired value.\n"
    if number == 20:
        return text + "\n\n  - job_name: 'breakfix-invalid-target'\n    static_configs:\n      - targets: ['prometheus-target-does-not-exist:9999']\n"
    return text

def restore_one() -> None:
    backups = sorted(BACKUP_DIR.glob("*.json")) if BACKUP_DIR.exists() else []
    if not backups:
        print("No recovery backups found.")
        return
    print("\nRecovery backups:")
    for i, p in enumerate(backups, 1):
        try:
            item = load_json(p)
            summary = f"scenario {item.get('scenario')} — {item.get('namespace', item.get('relative_path', item.get('name', '')))}"
        except Exception:
            summary = "unreadable backup"
        print(f" {i}. {p.name} ({summary})")
    while True:
        raw = input("Select backup to restore: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(backups):
            backup_file = backups[int(raw) - 1]
            break
        print("Invalid selection.")
    item = load_json(backup_file)
    if item.get("type") == "file":
        import base64
        target = safe_workspace_path(item["relative_path"])
        if not target.parent.exists():
            raise RuntimeError(f"Target directory no longer exists: {target.parent}")
        print(f"Will restore {target.relative_to(WORKSPACE)}")
        if not ask_yes_no("Restore original file bytes?"):
            print("Cancelled.")
            return
        target.write_bytes(base64.b64decode(item["original_base64"]))
    elif item.get("type") == "kubernetes":
        if not command_exists("kubectl"):
            raise RuntimeError("kubectl is not installed.")
        if current_context() != item["context"]:
            raise RuntimeError("Active Kubernetes context differs from backup context; refusing restore.")
        current = kubectl_json("get", item["kind"], item["name"], "-n", item["namespace"])
        if current["metadata"]["uid"] != item["uid"]:
            raise RuntimeError("Kubernetes object UID changed; refusing to restore a different object.")
        original = item["original"]
        # Restore only the mutable spec. Kubernetes server-managed metadata is left untouched.
        kind = item["kind"]
        spec = original.get("spec", {})
        if kind == "deployment":
            patch = {"spec": spec}
        elif kind == "service":
            patch = {"spec": {"selector": spec.get("selector", {})}}
        else:
            raise RuntimeError(f"Unsupported Kubernetes restore kind: {kind}")
        print(f"Will restore {kind} {item['namespace']}/{item['name']}")
        if not ask_yes_no("Restore the original Kubernetes configuration?"):
            print("Cancelled.")
            return
        patch_k8s(kind, item["name"], item["namespace"], patch)
    elif item.get("type") == "created_resource":
        if not command_exists("kubectl"):
            raise RuntimeError("kubectl is not installed.")
        if current_context() != item["context"]:
            raise RuntimeError("Active Kubernetes context differs from backup context; refusing cleanup.")
        print(f"Will delete lab-created {item['kind']} {item['namespace']}/{item['name']}.")
        if not ask_yes_no("Delete this lab-created resource?"):
            print("Cancelled.")
            return
        resource = "pvc" if item["kind"] == "pvc" else "networkpolicy"
        run(["kubectl", "delete", resource, item["name"], "-n", item["namespace"], "--ignore-not-found=true"])
    else:
        raise RuntimeError("Unknown backup type; refusing restore.")
    backup_file.unlink()
    print("Restore/cleanup completed and backup removed.")

def diagnostics(number: int) -> None:
    print(f"\nDIAGNOSTIC GUIDE — {SCENARIOS[number][0]}")
    guides = {
        1: ["Run the test suite and identify the failing test.", "Inspect assertion output and recent test changes.", "Correct the test or application behavior; rerun tests."],
        2: ["Inspect dependency constraints and resolver output.", "Check transitive dependencies and Python version compatibility.", "Pin a compatible set; rebuild in a clean virtual environment."],
        3: ["Build with plain progress output.", "Inspect the first failing Dockerfile instruction and build context.", "Correct syntax, paths, base image or build dependencies; rebuild."],
        4: ["Check AWS caller identity and selected region.", "Verify ECR registry URI and token region match.", "Use aws ecr get-login-password piped to docker login; inspect IAM ecr:GetAuthorizationToken and repository permissions."],
        5: ["Inspect workflow permissions and job-level overrides.", "Check token scopes required by checkout, packages, or OIDC.", "Grant least-privilege contents/id-token permissions; rerun workflow."],
        6: ["Run terraform fmt -check and terraform validate.", "Read the first HCL diagnostic and inspect variable/resource references.", "Correct the fixture, initialize providers if needed, validate again."],
        7: ["Run kubectl rollout status and describe deployment.", "Inspect ReplicaSets, pods, events and image references.", "Correct the image/configuration, then monitor rollout."],
        8: ["Compare the image tag in the manifest with the published artifact tag.", "Inspect ECR image tags/digests and pipeline output.", "Deploy the immutable, verified tag and confirm rollout."],
        9: ["Inspect pod status and kubectl logs --previous.", "Review command, args, environment, probes and exit code.", "Restore valid startup configuration; verify readiness."],
        10: ["Describe the pod and inspect pull events.", "Check image name/tag, registry reachability and imagePullSecrets.", "Correct the image or registry credentials; watch pod recovery."],
        11: ["Describe the PVC and inspect storage events.", "Check StorageClass existence, provisioner, access mode and quota.", "Select a valid StorageClass and confirm the claim binds."],
        12: ["Inspect Service selector and pod labels.", "Check EndpointSlices/endpoints for matching ready pods.", "Correct selector labels and verify service connectivity."],
        13: ["Inspect lastState/termination reason and container memory usage.", "Review requests, limits, workload behavior and node pressure.", "Set realistic memory requests/limits and validate under load."],
        14: ["Inspect Compose network membership and service names.", "Check container DNS with getent/nslookup from the caller.", "Use the Compose service name and shared network; recreate affected services."],
        15: ["Confirm database host, username, database and secret source.", "Test network reachability separately from authentication.", "Correct secret references and rotate credentials safely."],
        16: ["Inspect migration logs and migration history table.", "Check SQL syntax, ordering, transaction behavior and schema state.", "Fix migration in a new migration where appropriate; test on disposable data."],
        17: ["Check Redis service health, DNS, port and authentication.", "Inspect queue key/consumer group, backlog and worker logs.", "Restore connectivity and confirm workers consume messages."],
        18: ["Run terraform plan and inspect refresh/state differences.", "Distinguish out-of-band drift from provider/schema changes.", "Reconcile intentionally: update code or restore desired state; review plan before apply."],
        19: ["Inspect NetworkPolicies and pod labels in the namespace.", "Check ingress/egress policyTypes and allowed peer/port rules.", "Add the narrow required allow rule; test both directions."],
        20: ["Check Prometheus config syntax and reload logs.", "Inspect /targets for scrape errors, DNS and network reachability.", "Correct target, path, port and relabeling; confirm target is UP."],
    }
    for step in guides[number]:
        print(f" • {step}")

def execute(number: int) -> None:
    print("\n" + "=" * 68)
    print(f"SCENARIO {number:02d} — {SCENARIOS[number][0]}")
    print(f"Category: {SCENARIOS[number][1]}")
    print(SCENARIOS[number][2])
    print("=" * 68)
    if number in {7, 9, 10, 13, 11, 12, 19}:
        k8s_inject(number)
    else:
        local_file_inject(number)
    diagnostics(number)

def display_menu() -> None:
    print("\n" + "=" * 76)
    print("                  CLOUD INCIDENT MANAGER")
    print("                 DEVOPS BREAK-FIX LAB")
    print("=" * 76)
    last = None
    for number, (name, category, _) in SCENARIOS.items():
        if category != last:
            last = category
            print(f"\n--- {category.upper()} ---")
        print(f" {number:2}. {name}")
    print("\n R. Restore a previous scenario")
    print(" 0. Exit")
    print("=" * 76)

def main() -> None:
    print("\nWelcome to the Cloud Incident Manager Break-Fix Lab.")
    print(f"Workspace: {WORKSPACE}")
    print(f"Backups:   {BACKUP_DIR}")
    print("\nKubernetes mutations require an opted-in disposable namespace:")
    print("  kubectl label namespace <namespace> breakfix-enabled=true")
    print("AWS IAM/ECR and Terraform state are not modified by this tool.")
    while True:
        display_menu()
        choice = input("\nChoose a scenario (1-20), R to restore, or 0 to exit: ").strip().lower()
        if choice == "0":
            print("Exiting.")
            return
        if choice == "r":
            try:
                restore_one()
            except (RuntimeError, OSError, json.JSONDecodeError, KeyError) as exc:
                print(f"\n[ERROR] {exc}")
            pause()
            continue
        if not choice.isdigit() or int(choice) not in SCENARIOS:
            print("Please enter a valid scenario number, R, or 0.")
            continue
        number = int(choice)
        try:
            execute(number)
        except (RuntimeError, OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
            print(f"\n[ERROR] {exc}")
        pause()

if __name__ == "__main__":
    main()
