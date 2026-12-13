# StackSense Diagram & Delivery Environments Guide

This guide covers configuring and validating StackSense's automatic 4-diagram generation and immutable artifact persistence across all four supported environments.

## Configuration Overview

| Setting | Purpose | Portable (`local_dev` / `ci_protected`) | Hardened (`single_server_prod`) |
|---|---|---|---|
| `DIAGRAM_RUNTIME_MODE` | Selects artifact/layout runtime | `portable` | `hardened` |
| `STACKSENSE_DIAGRAM_ARTIFACT_ROOT` | Durable root directory (`staging/`, `sealed/`, `locks/`) | `./data/diagrams` (or `C:\ProgramData\StackSense\Diagrams`) | `/var/lib/stacksense/diagrams` |
| `DIAGRAM_ENABLED` / `DIAGRAM_OPERATIONAL_APPROVAL` | Enables M4 diagram handlers | `true` / `true` | `false` until admin provisioning & approval |
| `DELIVERY_DISPATCH_ENABLED` / `DELIVERY_OPERATIONAL_APPROVAL` | Enables M1 Beat discovery & Celery dispatch | `true` / `true` | `false` until admin provisioning & approval |

Generate validated environment variables for any profile with:

```bash
venv/bin/python scripts/configure_delivery_profile.py --profile local_dev --artifact-root ./data/diagrams
```

---

## 1. Developer Workstation — Fedora / Linux (including Btrfs)

On developer machines using Btrfs (where `/var/lib/stacksense/diagrams` is not an `ext4`/`XFS` mount and root-owned `/opt/stacksense/diagram-artifacts` is not provisioned), use **portable mode** with a persistent local directory:

1. Ensure Node.js and `backend/platform/diagrams/layout_runtime/node_modules/elkjs` are installed:
   ```bash
   npm --prefix backend/platform/diagrams/layout_runtime ci
   ```
2. Generate and apply the `local_dev` profile in `.env`:
   ```bash
   venv/bin/python scripts/configure_delivery_profile.py \
     --profile local_dev \
     --artifact-root ./data/diagrams \
     --worker-id stacksense-worker@$(hostname -s)
   ```
   Set a real 64-hex `cursor_secret` inside `DIAGRAM_DEPLOYMENT_JSON` (do not commit `.env`).
3. Run preflight:
   ```bash
   venv/bin/python -m backend.platform.diagrams.deployment.preflight --mode portable
   ```
4. Start PostgreSQL, RabbitMQ, FastAPI (`uvicorn`), Celery worker + Beat (`stacksense.reconcile_delivery`), Express, and Vite.

*(Optional ext4 proof store on Btrfs)*: An administrator can mount a non-destructive 4 GiB ext4 loopback proof store at `/var/lib/stacksense/diagrams` via:
```bash
sudo backend/platform/diagrams/deployment/prepare_b1_store.sh --approved-new-4gib-proof-store
```

---

## 2. Developer Workstation — Windows

StackSense supports two Windows workflows:

### Option A: Native Portable Mode (Recommended for local dev)
1. Install Python 3.14 and Node.js 24.x on Windows, and install layout dependencies:
   ```powershell
   npm --prefix backend\platform\diagrams\layout_runtime ci
   ```
2. Use a persistent NTFS directory (never `%TEMP%`):
   ```powershell
   $env:DIAGRAM_RUNTIME_MODE = "portable"
   $env:STACKSENSE_DIAGRAM_ARTIFACT_ROOT = "C:\ProgramData\StackSense\Diagrams"
   ```
3. Generate the remaining `local_dev` profile variables with `python scripts\configure_delivery_profile.py --profile local_dev --artifact-root C:\ProgramData\StackSense\Diagrams`.
4. Validate with `python -m backend.platform.diagrams.deployment.preflight --mode portable`.

### Option B: WSL2 / Docker Desktop (For Linux Hardened Parity)
Run PostgreSQL, RabbitMQ, FastAPI, and the Celery worker inside WSL2/Docker with a persistent Linux volume mounted at `/var/lib/stacksense/diagrams`. Never claim native Windows sandboxing (`bwrap`/POSIX cgroups) when running inside WSL2.

---

## 3. Single-Machine Linux CI

`.github/workflows/ci.yml` separates:
- **Ordinary PR checks (`backend`)**: Runs `black --check .`, `ruff check .`, `mypy backend`, Alembic migrations, and `pytest` without requiring `sudo` or sealer privileges.
- **Persistent Delivery Integration (`protected-diagram-integration`)**: Runs against Postgres 16 + Node 24 + `elkjs` (`P5_TEST_DATABASE_URL`, `DIAGRAM_RUNTIME_MODE=portable`), verifying M1 overview priority, 3-sibling concurrency, physical artifact sealing, API/worker restart persistence, and strict 4-diagram report barrier.
- **Windows Portable Checks (`windows-portable-diagrams`)**: Runs `tests/p5/diagrams/test_portable_artifact_store.py` on `windows-latest`.

---

## 4. Single-Server Linux Deployment (Hardened Mode)

Production single-server deployments must use `DIAGRAM_RUNTIME_MODE=hardened`:

1. **Filesystem & Accounts**: Mount an `ext4` or `XFS` volume at `/var/lib/stacksense/diagrams`.
2. **Pinned Runtime Provisioning (Administrator)**:
   - Install verified `node` `v24.22.3` and `bubblewrap` `0.12.0` (with SHA-256 checksums) and a root-owned Python 3.14 venv at `/opt/stacksense/diagram-artifacts/venv`.
   - Run `sudo backend/platform/diagrams/deployment/install_diagram_runtime.sh <REPO> <NODE> <BWRAP> <NODE_SHA256> <BWRAP_SHA256>`.
   - Apply `backend/platform/diagrams/deployment/stacksense-worker-diagrams.conf` for cgroup v2 delegation (`Delegate=cpu memory pids`, `DelegateSubgroup=worker`).
3. **Database Migrations**: Run `alembic upgrade head` (head `f4c6b8d2a901` includes `diagram_resource`, `diagram_generation`, `diagram_read_pin`).
4. **Configuration & Approval**:
   - Generate the `single_server_prod` template (`scripts/configure_delivery_profile.py --profile single_server_prod`), supply a production `cursor_secret` and `DELIVERY_POLICY_JSON`, set `STACKSENSE_LOCAL_DIAGRAMS=false`, and explicitly enable `DIAGRAM_ENABLED=true`, `DIAGRAM_OPERATIONAL_APPROVAL=true`, `DELIVERY_DISPATCH_ENABLED=true`, `DELIVERY_OPERATIONAL_APPROVAL=true` only after preflight passes.
5. **Preflight & Health Checks**:
   - Run `venv/bin/python -m backend.platform.diagrams.deployment.preflight --mode hardened` as the `stacksense-worker` user (expect `ready: true`).
   - Verify Celery worker (`stacksense.delivery_runtime_heartbeat`), Celery Beat (`stacksense.reconcile_delivery`), FastAPI `/health`, and Express `/api/health`.
6. **Backup & Recovery**:
   - Back up PostgreSQL (`diagram_resource`, `diagram_generation`, `delivery_*`) together with `/var/lib/stacksense/diagrams/sealed/` consistently. Staging directories (`staging/`) are transient and safely cleaned by `OperatorArtifactGC` / `cleanup_abandoned_staging`.
