#!/usr/bin/env python3
"""Unit tests for check_deploy_manifests.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tools.ci import check_deploy_manifests as cdm

VALID_INIT_VOL = """
  warded-init-vol:
    image: alpine:3.20
    restart: "no"
    user: "0:0"
    volumes:
      - warded-stg-data:/app/data
    command:
      - sh
      - -c
      - mkdir -p /app/data/locks /app/data/proofs && chown -R 10001:10001 /app/data && chmod -R 775 /app/data
"""

VALID_BACKUP_SERVICE = """
  warded-backup:
    image: alpine:3.20
    container_name: warded-backup
    restart: unless-stopped
    group_add:
      - "10001"
    networks:
      - core-network
    depends_on:
      warded-init-vol:
        condition: service_completed_successfully
    volumes:
      - warded-stg-data:/app/data
      - warded-backup-staging:/backup
    environment:
      - RCLONE_CONFIG_R2_TYPE=s3
      - BACKUP_BUCKET_NAME=${BACKUP_BUCKET_NAME:-homelab-backup}
      - KEEP_DAYS=${BACKUP_KEEP_DAYS:-7}
    entrypoint: ["/bin/sh", "-c"]
    command:
      - |
        sqlite3 /app/data/camera-view.db "VACUUM INTO '/backup/camera-view.db'"
    tmpfs:
      - /tmp:rw,noexec,nosuid,size=32m,mode=1777
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL
    deploy:
      resources:
        limits:
          cpus: "0.10"
          memory: 128M
"""

VALID_CV_COMPOSE = """# Local CPU CV engine on core-network with no published host port.
services:
  warded-model:
    image: ghcr.io/529-studio/projectkv-model@sha256:c061c516eb19e78fb83e9e023a3071167afb9a6f9505a4274b191588ec36fbb4
    container_name: warded-model
    restart: unless-stopped
    networks:
      - core-network
    security_opt:
      - no-new-privileges:true
    environment:
      - CV_ONNX_MODEL=/app/models/yolov8n.onnx
      - CV_INPUT_RESOLUTION=320
      - ORT_NUM_THREADS=1
    volumes:
      - /home/dqgiang/cv-engine/models:/app/models:ro
      - /home/dqgiang/cv-engine/config:/app/config:ro
    deploy:
      resources:
        limits:
          cpus: "1.00"
          memory: 512M

networks:
  core-network:
    name: ${DOCKER_NETWORK:-core-network}
    external: true
"""


class TestCheckDeployManifests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.compose_path = self.root / "docker-compose.stg.yml"
        self.cv_compose_path = self.root / "docker-compose.cv.yml"

        # Populate valid templates
        self.compose_path.write_text(
            "services:\n"
            + VALID_INIT_VOL
            + """
  warded-backend:
    image: ghcr.io/529-studio/projectkv-backend:stg-latest
    depends_on:
      warded-init-vol:
        condition: service_completed_successfully
"""
            + VALID_BACKUP_SERVICE
        )
        self.cv_compose_path.write_text(VALID_CV_COMPOSE)

    def test_valid_manifests_produce_zero_violations(self) -> None:
        violations = cdm.check_all(self.root)
        self.assertEqual(violations, [])

    # --- Backup sidecar invariants ---------------------------------------

    def test_real_backup_sidecar_satisfies_invariants(self) -> None:
        violations = cdm.check_backup_sidecar(cdm.REPO_ROOT / "docker-compose.stg.yml")
        self.assertEqual(violations, [])

    def test_restored_litestream_service_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text()
            + """
  warded-litestream:
    image: litestream/litestream:0.3.13
    restart: unless-stopped
"""
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_legacy_replication" for v in violations))

    def test_missing_backup_service_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                VALID_BACKUP_SERVICE, "\n  unrelated-service:\n    image: alpine:3.20\n"
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_service" for v in violations))

    def test_backup_read_only_rootfs_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                "    tmpfs:\n      - /tmp:rw,noexec,nosuid,size=32m,mode=1777\n",
                "    read_only: true\n    tmpfs:\n      - /tmp:rw,noexec,nosuid,size=32m,mode=1777\n",
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_rootfs" for v in violations))

    def test_backup_missing_staging_volume_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace("      - warded-backup-staging:/backup\n", "")
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_staging_volume" for v in violations))

    def test_backup_tmpfs_snapshot_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                "    tmpfs:\n      - /tmp:rw,noexec,nosuid,size=32m,mode=1777\n",
                "    tmpfs:\n"
                "      - /tmp:rw,noexec,nosuid,size=32m,mode=1777\n"
                "      - /backup:rw,size=512m,mode=1777\n",
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_tmpfs" for v in violations))

    def test_backup_snapshot_outside_staging_volume_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                '"VACUUM INTO \'/backup/camera-view.db\'"', '"VACUUM INTO \'/tmp/camera-view.db\'"'
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_snapshot_path" for v in violations))

    def test_backup_without_limits_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                """    deploy:
      resources:
        limits:
          cpus: "0.10"
          memory: 128M
""",
                "",
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_limits" for v in violations))

    def test_backup_missing_group_add_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace('    group_add:\n      - "10001"\n', "")
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_group_add" for v in violations))

    def test_backup_missing_data_volume_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                "      - warded-stg-data:/app/data\n",
                "      - warded-stg-data:/data\n",
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_volume" for v in violations))

    def test_backup_wrong_bucket_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace("homelab-backup", "warded-proofs")
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_bucket" for v in violations))

    def test_backup_raw_file_copy_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                'sqlite3 /app/data/camera-view.db "VACUUM INTO \'/backup/camera-view.db\'"',
                "cp /app/data/camera-view.db /backup/camera-view.db",
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_command" for v in violations))

    def test_backup_hot_backup_api_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                'sqlite3 /app/data/camera-view.db "VACUUM INTO \'/backup/camera-view.db\'"',
                'sqlite3 /app/data/camera-view.db ".backup \'/backup/camera-view.db\'"',
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_hot_snapshot" for v in violations))

    def test_backup_must_wait_for_volume_init(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                """    depends_on:
      warded-init-vol:
        condition: service_completed_successfully
    volumes:
      - warded-stg-data:/app/data
      - warded-backup-staging:/backup""",
                """    volumes:
      - warded-stg-data:/app/data
      - warded-backup-staging:/backup""",
            )
        )
        violations = cdm.check_backup_sidecar(self.compose_path)
        self.assertTrue(any(v.rule == "backup_depends_on" for v in violations))

    # --- CV compose invariants -------------------------------------------

    def test_real_cv_compose_satisfies_invariants(self) -> None:
        violations = cdm.check_cv_compose(cdm.REPO_ROOT / "docker-compose.cv.yml")
        self.assertEqual(violations, [])

    def test_cv_published_port_flagged(self) -> None:
        for binding in ("8000:8000", "0.0.0.0:8000:8000"):
            self.cv_compose_path.write_text(
                VALID_CV_COMPOSE.replace(
                    "    networks:\n      - core-network\n",
                    f'    ports:\n      - "{binding}"\n    networks:\n      - core-network\n',
                )
            )
            violations = cdm.check_cv_compose(self.cv_compose_path)
            self.assertTrue(any(v.rule == "cv_ports" for v in violations))

    def test_cv_mutable_image_tag_flagged(self) -> None:
        self.cv_compose_path.write_text(
            VALID_CV_COMPOSE.replace(
                "ghcr.io/529-studio/projectkv-model@sha256:c061c516eb19e78fb83e9e023a3071167afb9a6f9505a4274b191588ec36fbb4",
                "ghcr.io/529-studio/projectkv-model:stg-latest",
            )
        )
        violations = cdm.check_cv_compose(self.cv_compose_path)
        self.assertTrue(any(v.rule == "cv_image_digest" for v in violations))

    def test_cv_limits_and_resolution_flagged(self) -> None:
        self.cv_compose_path.write_text(
            VALID_CV_COMPOSE.replace('cpus: "1.00"', 'cpus: "2.00"').replace(
                "CV_INPUT_RESOLUTION=320", "CV_INPUT_RESOLUTION=640"
            )
        )
        violations = cdm.check_cv_compose(self.cv_compose_path)
        self.assertTrue(any(v.rule == "cv_limits" for v in violations))
        self.assertTrue(any(v.rule == "cv_environment" for v in violations))

    def test_cv_writable_model_mount_flagged(self) -> None:
        self.cv_compose_path.write_text(
            VALID_CV_COMPOSE.replace(
                "/home/dqgiang/cv-engine/models:/app/models:ro",
                "/home/dqgiang/cv-engine/models:/app/models",
            )
        )
        violations = cdm.check_cv_compose(self.cv_compose_path)
        self.assertTrue(any(v.rule == "cv_model_mount" for v in violations))

    def test_cv_missing_security_opt_flagged(self) -> None:
        self.cv_compose_path.write_text(
            VALID_CV_COMPOSE.replace("    security_opt:\n      - no-new-privileges:true\n", "")
        )
        violations = cdm.check_cv_compose(self.cv_compose_path)
        self.assertTrue(any(v.rule == "cv_security" for v in violations))

    def test_cv_without_core_network_flagged(self) -> None:
        self.cv_compose_path.write_text(
            self.cv_compose_path.read_text()
            .replace("    networks:\n      - core-network\n", "")
            .split("networks:\n  core-network:")[0]
        )
        violations = cdm.check_cv_compose(self.cv_compose_path)
        self.assertTrue(any(v.rule == "cv_network" for v in violations))

    def test_cv_compose_missing_file_flagged(self) -> None:
        violations = cdm.check_cv_compose(self.root / "docker-compose.absent.yml")
        self.assertTrue(any(v.rule == "existence" for v in violations))

    # --- Volume init invariants ------------------------------------------

    def test_backend_must_wait_for_volume_init(self) -> None:
        text = self.compose_path.read_text()
        broken = """  warded-backend:
    image: ghcr.io/529-studio/projectkv-backend:stg-latest
"""
        self.compose_path.write_text(
            text.replace(
                broken
                + """    depends_on:
      warded-init-vol:
        condition: service_completed_successfully
""",
                broken,
            )
        )
        violations = cdm.check_compose_ha_stack(self.compose_path)
        self.assertTrue(any(v.rule == "depends_on" for v in violations))

    def test_init_volume_command_must_fix_ownership(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                "chown -R 10001:10001 /app/data", "chown -R 0:0 /app/data"
            )
        )
        violations = cdm.check_compose_ha_stack(self.compose_path)
        self.assertTrue(any(v.rule == "init_vol_command" for v in violations))

    # --- No-local-model invariants ----------------------------------------

    def test_real_compose_has_no_local_model(self) -> None:
        violations = cdm.check_no_local_model(
            cdm.REPO_ROOT / "docker-compose.stg.yml",
            cdm.REPO_ROOT / ".github" / "workflows" / "docker-publish.yml",
        )
        self.assertEqual(violations, [])

    def test_reintroduced_model_service_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text()
            + """
  warded-model:
    image: ghcr.io/529-studio/projectkv-model:stg-latest
    container_name: warded-model
"""
        )
        violations = cdm.check_no_local_model(self.compose_path)
        self.assertTrue(any(v.rule == "model_absent" for v in violations))

    def test_model_env_variable_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                "    image: ghcr.io/529-studio/projectkv-backend:stg-latest",
                "    image: ghcr.io/529-studio/projectkv-backend:stg-latest\n"
                "    cpus: ${MODEL_CPU_LIMIT:-1.00}",
            )
        )
        violations = cdm.check_no_local_model(self.compose_path)
        self.assertTrue(any(v.rule == "model_env_absent" for v in violations))

    def test_backend_depending_on_model_flagged(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                """  warded-backend:
    image: ghcr.io/529-studio/projectkv-backend:stg-latest
""",
                """  warded-backend:
    image: ghcr.io/529-studio/projectkv-backend:stg-latest
    depends_on:
      warded-model:
        condition: service_started
""",
            )
        )
        violations = cdm.check_no_local_model(self.compose_path)
        self.assertTrue(any(v.rule == "model_dependency" for v in violations))

    def test_deploy_workflow_enabling_fallback_profile_flagged(self) -> None:
        workflow_path = self.root / ".github" / "workflows" / "docker-publish.yml"
        workflow_path.parent.mkdir(parents=True)
        workflow_path.write_text("run: docker compose --profile fallback up -d\n")
        violations = cdm.check_no_local_model(self.compose_path, workflow_path)
        self.assertTrue(any(v.rule == "model_profile_ci" for v in violations))

    def test_init_volume_must_run_once_as_root(self) -> None:
        self.compose_path.write_text(
            self.compose_path.read_text().replace(
                '    restart: "no"\n    user: "0:0"', '    restart: unless-stopped\n    user: "0:0"'
            )
        )
        violations = cdm.check_compose_ha_stack(self.compose_path)
        self.assertTrue(any(v.rule == "init_vol_restart" for v in violations))


if __name__ == "__main__":
    unittest.main()
