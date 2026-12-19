#!/usr/bin/env python3
"""check_deploy_manifests.py - Static deployment manifest invariant validator.

Enforces structural and security invariants across compose manifests:
- docker-compose.stg.yml: the volume-ownership init container and its dependents,
  the daily SQLite backup sidecar, and the absence of a local model service. The
  removed streaming-replication sidecar must not come back.
- docker-compose.cv.yml: the local CPU CV engine (`warded-model`) joins
  core-network with no published host port, a digest-pinned image, 1.00 CPU /
  512M limits, 320 px static graph, read-only model/config mounts and
  no-new-privileges.
- docker-compose.stg.yml must not define `warded-model`, carry MODEL_* variables,
  or see the deploy workflow pass `--profile fallback`: CV inference runs in the
  separate local CV stack on desk-srv-02 (Portainer Stack 40), not in Stack 14.

Exit code 0 on pass, 1 on violations.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class Violation(NamedTuple):
    file_path: Path
    rule: str
    message: str


def _service_block(text: str, service: str) -> str | None:
    """Return the indented body of one compose service, or None if absent."""
    match = re.search(
        rf"^  {re.escape(service)}:\s*\n((?:[ \t]+[^\n]*\n?)+)",
        text,
        re.MULTILINE,
    )
    return match.group(1) if match else None


def _depends_on_init_volume(block: str) -> bool:
    """True when a service gates on the init container completing successfully."""
    if not re.search(r"depends_on:\s*\n", block):
        return False
    tail = block.split("depends_on:", 1)[1]
    if "warded-init-vol:" not in tail:
        return False
    init_section = tail.split("warded-init-vol:", 1)[1]
    return bool(re.search(r"condition:\s*service_completed_successfully", init_section))


def check_compose_ha_stack(compose_path: Path) -> list[Violation]:
    """Validate the volume-ownership init container and its dependents."""
    violations: list[Violation] = []
    if not compose_path.exists():
        return [Violation(compose_path, "existence", "Compose file does not exist")]

    text = compose_path.read_text(encoding="utf-8")

    # --- warded-init-vol --------------------------------------------------
    init_vol = _service_block(text, "warded-init-vol")
    if init_vol is None:
        violations.append(
            Violation(compose_path, "service", "Service 'warded-init-vol' not defined in compose")
        )
    else:
        if not re.search(r"^\s+image:\s*alpine:3\.20\s*$", init_vol, re.MULTILINE):
            violations.append(
                Violation(compose_path, "init_vol_image", "Expected image alpine:3.20")
            )
        if not re.search(r'user:\s*"0:0"', init_vol):
            violations.append(
                Violation(compose_path, "init_vol_user", 'Expected root user "0:0" for chown')
            )
        if not re.search(r'restart:\s*"?no"?', init_vol):
            violations.append(
                Violation(compose_path, "init_vol_restart", 'Expected restart: "no" (run once)')
            )
        if not re.search(r"warded-stg-data:/app/data\s*$", init_vol, re.MULTILINE):
            violations.append(
                Violation(
                    compose_path,
                    "init_vol_volume",
                    "Expected warded-stg-data mounted at /app/data",
                )
            )
        for required in (
            "/app/data/locks",
            "/app/data/proofs",
            "chown -R 10001:10001 /app/data",
            "chmod -R 775 /app/data",
        ):
            if required not in init_vol:
                violations.append(
                    Violation(
                        compose_path,
                        "init_vol_command",
                        f"Expected the init command to include: {required}",
                    )
                )

    # --- gating on the init container ------------------------------------
    for service in ("warded-backend",):
        block = _service_block(text, service)
        if block is None:
            violations.append(
                Violation(compose_path, "service", f"Service '{service}' not defined in compose")
            )
        elif not _depends_on_init_volume(block):
            violations.append(
                Violation(
                    compose_path,
                    "depends_on",
                    f"'{service}' must wait for warded-init-vol: service_completed_successfully",
                )
            )
    return violations


def check_no_local_model(
    compose_path: Path, workflow_path: Path | None = None
) -> list[Violation]:
    """Keep a local CV container out of the staging stack.

    The CV engine runs in its own local CPU stack (desk-srv-02, Portainer
    Stack 40 `warded-cv-local`) reached as `warded-model:8000` on core-network.
    This check fails the lint if anyone re-adds the service, MODEL_* variables,
    or a `--profile fallback` invocation to the app stack/CI.
    """
    violations: list[Violation] = []
    if not compose_path.exists():
        return [Violation(compose_path, "existence", "Compose file does not exist")]

    text = compose_path.read_text(encoding="utf-8")

    if _service_block(text, "warded-model") is not None:
        violations.append(
            Violation(
                compose_path,
                "model_absent",
                "Service 'warded-model' must not exist in this stack: CV inference runs in the separate local CV stack on desk-srv-02",
            )
        )

    if re.search(r"\$\{MODEL_[A-Z0-9_]+", text):
        violations.append(
            Violation(
                compose_path,
                "model_env_absent",
                "MODEL_* variables belong to the removed local engine and must not appear in this stack",
            )
        )

    backend = _service_block(text, "warded-backend")
    if backend is not None:
        depends_on = re.search(
            r"^    depends_on:\n((?:      [^\n]*\n?)+)", backend, re.MULTILINE
        )
        if depends_on and re.search(
            r"^\s+(?:-\s+)?warded-model\s*:?\s*$", depends_on.group(1), re.MULTILINE
        ):
            violations.append(
                Violation(
                    compose_path,
                    "model_dependency",
                    "warded-backend must not depend on warded-model: the service no longer exists",
                )
            )

    if workflow_path is not None and workflow_path.exists():
        workflow = workflow_path.read_text(encoding="utf-8")
        if re.search(r"--profile[\s=]+fallback\b", workflow):
            violations.append(
                Violation(
                    workflow_path,
                    "model_profile_ci",
                    "The deploy workflow must never pass --profile fallback: the fallback was removed",
                )
            )

    return violations


def check_backup_sidecar(compose_path: Path) -> list[Violation]:
    """Validate the daily SQLite backup sidecar in docker-compose.stg.yml.

    These are the invariants that decide whether tonight's backup reaches R2 at
    all: the service exists, it is resource-bounded on a Celeron-class host, it
    can read the staging volume, it stages the snapshot on a real volume rather
    than RAM, and it targets the homelab-backup bucket rather than the
    per-environment proofs bucket. The streaming-replication sidecar it replaced
    must stay gone.
    """
    violations: list[Violation] = []
    if not compose_path.exists():
        return [Violation(compose_path, "existence", "Compose file does not exist")]

    text = compose_path.read_text(encoding="utf-8")
    block = _service_block(text, "warded-backup")
    if block is None:
        return [
            Violation(compose_path, "backup_service", "Service 'warded-backup' not defined in compose")
        ]

    if _service_block(text, "warded-litestream") is not None:
        violations.append(
            Violation(
                compose_path,
                "backup_legacy_replication",
                "Service 'warded-litestream' must not exist: it was replaced by 'warded-backup'",
            )
        )

    # The package install needs root and a writable rootfs; a read_only rootfs
    # would make `apk add sqlite rclone tzdata` fail on every start.
    if re.search(r"read_only:\s*true", block):
        violations.append(
            Violation(
                compose_path,
                "backup_rootfs",
                "Prohibited read_only: true: the apk install needs a writable rootfs",
            )
        )

    if not re.search(r"limits:\s*\n\s+cpus:", block) or not re.search(r"memory:", block):
        violations.append(
            Violation(
                compose_path,
                "backup_limits",
                "Expected deploy.resources.limits with cpus and memory (cgroup limits are mandatory)",
            )
        )

    if not re.search(r"^\s+-\s+warded-stg-data:/app/data\s*$", block, re.MULTILINE):
        violations.append(
            Violation(
                compose_path,
                "backup_volume",
                "Expected warded-stg-data mounted at /app/data so the database can be snapshotted",
            )
        )

    if not re.search(r"^\s+-\s+warded-backup-staging:/backup\s*$", block, re.MULTILINE):
        violations.append(
            Violation(
                compose_path,
                "backup_staging_volume",
                "Expected warded-backup-staging mounted at /backup: the database is too large "
                "for a tmpfs and tmpfs memory counts against the container limit",
            )
        )

    tmpfs_section = re.search(r"^    tmpfs:\n((?:      -[^\n]*\n)+)", block, re.MULTILINE)
    if tmpfs_section:
        for entry in re.findall(r"^      -\s*([^\s:]+)", tmpfs_section.group(1), re.MULTILINE):
            if not entry.startswith("/tmp"):
                violations.append(
                    Violation(
                        compose_path,
                        "backup_tmpfs",
                        f"Prohibited tmpfs mount {entry}: the snapshot must live on "
                        "warded-backup-staging, not in RAM",
                    )
                )

    if not re.search(r"/backup/camera-view\.db", block):
        violations.append(
            Violation(
                compose_path,
                "backup_snapshot_path",
                "Expected the snapshot to be written to /backup/camera-view.db",
            )
        )

    if not re.search(r"homelab-backup", block):
        violations.append(
            Violation(
                compose_path,
                "backup_bucket",
                "Expected the backup target bucket to default to homelab-backup",
            )
        )

    if not re.search(r"VACUUM INTO", block):
        violations.append(
            Violation(
                compose_path,
                "backup_command",
                "Expected 'sqlite3 ... VACUUM INTO' (single consistent pass over a live "
                "database), not a raw file copy",
            )
        )

    # The online backup API restarts whenever the source is written while it
    # copies. This database is written continuously, so on 2026-11-24 a 558 MB
    # ".backup" restarted for four hours on the 5400 RPM disk and produced no
    # archive. Never reintroduce it.
    if re.search(r"\.backup\s+['\"]", block):
        violations.append(
            Violation(
                compose_path,
                "backup_hot_snapshot",
                "Prohibited 'sqlite3 .backup': it restarts on every source write and "
                "does not converge on a continuously written database; use VACUUM INTO",
            )
        )

    if not _depends_on_init_volume(block):
        violations.append(
            Violation(
                compose_path,
                "backup_depends_on",
                "Expected depends_on warded-init-vol: service_completed_successfully",
            )
        )

    if not re.search(r"cap_drop:\s*\n\s*-\s*ALL", block):
        violations.append(
            Violation(compose_path, "backup_security", "Expected capabilities drop: [ALL]")
        )
    group_add_section = re.search(r"^    group_add:\n((?:      -[^\n]*\n)+)", block, re.MULTILINE)
    if not group_add_section or not re.search(r'^      -\s*"?10001"?\s*$', group_add_section.group(1), re.MULTILINE):
        violations.append(
            Violation(
                compose_path,
                "backup_group_add",
                "Expected group_add containing 10001 so UID 0 with cap_drop: [ALL] can access 10001-owned WAL files",
            )
        )
    if not re.search(r"no-new-privileges:true", block):
        violations.append(
            Violation(compose_path, "backup_security", "Expected security_opt no-new-privileges:true")
        )
    if re.search(r"^\s+ports:\s*$", block, re.MULTILINE):
        violations.append(
            Violation(compose_path, "backup_ports", "The backup sidecar must not publish host ports")
        )
    if re.search(r"(AKIA|ASIA)[0-9A-Z]{16}", block):
        violations.append(
            Violation(compose_path, "hardcoded_secret", "AWS-style access key literal detected")
        )
    return violations


def check_cv_compose(compose_path: Path) -> list[Violation]:
    """Validate the local CPU CV engine compose (`warded-model`).

    The engine is reachable only as `warded-model:8000` on `core-network`, so
    no host port may be published. The manifest must also stay inside the
    desk-srv-02 resource envelope and pin the tested serving configuration.
    """
    violations: list[Violation] = []
    if not compose_path.exists():
        return [Violation(compose_path, "existence", "Compose file does not exist")]

    text = compose_path.read_text(encoding="utf-8")
    block = _service_block(text, "warded-model")
    if block is None:
        violations.append(
            Violation(compose_path, "cv_service", "Service 'warded-model' not defined in compose")
        )
    else:
        if re.search(r"^\s+ports:\s*$", block, re.MULTILINE):
            violations.append(
                Violation(
                    compose_path,
                    "cv_ports",
                    "The local CV engine must not publish host ports; backend reaches warded-model:8000 on core-network",
                )
            )

        if not re.search(r"@sha256:[0-9a-f]{64}", block):
            violations.append(
                Violation(
                    compose_path,
                    "cv_image_digest",
                    "Expected the CV engine image to be pinned by sha256 digest",
                )
            )

        if not re.search(r"^\s+-\s+no-new-privileges:true\s*$", block, re.MULTILINE):
            violations.append(
                Violation(
                    compose_path,
                    "cv_security",
                    "Expected security_opt no-new-privileges:true",
                )
            )

        for required in (
            "CV_ONNX_MODEL=/app/models/yolov8n.onnx",
            "CV_INPUT_RESOLUTION=320",
            "ORT_NUM_THREADS=1",
        ):
            if required not in block:
                violations.append(
                    Violation(
                        compose_path,
                        "cv_environment",
                        f"Expected {required} in the CV engine environment",
                    )
                )

        if not re.search(r'cpus:\s*"?1\.00"?\s*$', block, re.MULTILINE) or not re.search(
            r'memory:\s*"?512M"?\s*$', block, re.MULTILINE
        ):
            violations.append(
                Violation(
                    compose_path,
                    "cv_limits",
                    'Expected deploy.resources.limits with cpus "1.00" and memory 512M',
                )
            )

        if not re.search(r"^\s+-\s+\S+:/app/models:ro\s*$", block, re.MULTILINE):
            violations.append(
                Violation(
                    compose_path,
                    "cv_model_mount",
                    "Expected a read-only host mount ending :/app/models:ro",
                )
            )

        if not re.search(r"^\s+-\s+\S+:/app/config:ro\s*$", block, re.MULTILINE):
            violations.append(
                Violation(
                    compose_path,
                    "cv_config_mount",
                    "Expected a read-only host mount ending :/app/config:ro",
                )
            )

        if not re.search(r"^\s+-\s+core-network\s*$", block, re.MULTILINE):
            violations.append(
                Violation(compose_path, "cv_network", "Expected the service to join core-network")
            )

    if not re.search(
        r"^networks:\s*\n\s+core-network:\s*\n\s+name:\s*\$\{DOCKER_NETWORK:-core-network\}\s*\n\s+external:\s*true\s*$",
        text,
        re.MULTILINE,
    ):
        violations.append(
            Violation(
                compose_path,
                "cv_network",
                "Expected a file-level external core-network keyed on ${DOCKER_NETWORK:-core-network}",
            )
        )

    return violations


def check_all(repo_root: Path = REPO_ROOT) -> list[Violation]:
    """Check all deployment manifests under repo_root."""
    violations: list[Violation] = []
    compose_path = repo_root / "docker-compose.stg.yml"
    cv_compose_path = repo_root / "docker-compose.cv.yml"
    deploy_workflow_path = repo_root / ".github" / "workflows" / "docker-publish.yml"

    violations.extend(check_compose_ha_stack(compose_path))
    violations.extend(check_no_local_model(compose_path, deploy_workflow_path))
    violations.extend(check_backup_sidecar(compose_path))
    violations.extend(check_cv_compose(cv_compose_path))
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Static deployment manifest validator")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Path to repository root")
    args = parser.parse_args()

    violations = check_all(args.repo_root)
    if violations:
        print(f"DEPLOY LINT FAILED: {len(violations)} violation(s) found:\n", file=sys.stderr)
        for v in violations:
            rel = v.file_path.relative_to(args.repo_root) if v.file_path.is_relative_to(args.repo_root) else v.file_path
            print(f"  - [{v.rule}] {rel}: {v.message}", file=sys.stderr)
        return 1

    print("DEPLOY LINT PASSED: All deployment manifests satisfy security and scheduling invariants.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
