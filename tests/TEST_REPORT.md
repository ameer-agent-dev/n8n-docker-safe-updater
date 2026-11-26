# End-to-End Test Report: Post-Watchtower Safe Docker Fleet Upgrade & Automated Rollback Orchestrator

**Test Run Status:** `PASS (7 / 7 scenarios: 100%)`  
**Executed At (UTC):** `2026-11-26T06:59:18Z` → `2026-11-26T06:59:32Z` (14.0 seconds total)  
**Test Runner:** `python tests/run_tests.py`  
**Live Stack Under Test:**
- **n8n CE (`2.49.6`):** `http://localhost:5678` (`/webhook/p01/run`, `/webhook/p01/approve`)
- **PostgreSQL (`16.8-alpine`):** `n8n_portfolio`, isolated schema `proj01_docker` (`services_inventory`, `container_deployments`, `rollback_incidents`)
- **Isolated Target Fleet Runner (`proj01-target-runner:1.0.0`, `python:3.12.9-slim-bookworm`):** `http://localhost:8101` (`http://proj01-target-runner:8101` inside `n8n_shared_infra`)
- **Local Notification Sink (`n8n-mock-sink:1.0.0`):** `http://localhost:8091/messages?channel=p01`
- **Live Public Vulnerability API:** `https://api.osv.dev/v1/query` (real outbound HTTPS requests from Sub-WF 1)

---

## Live Published Workflows Verified

| Export File | Workflow Name | Live n8n Workflow ID | Active | Error Workflow |
| :--- | :--- | :---: | :---: | :---: |
| `workflows/00_parent_fleet_upgrade_coordinator.json` | Fleet Upgrade Coordinator | `[local-workflow-id]` | `true` | `[local-workflow-id]` |
| `workflows/01_sub_digest_changelog_osv_diff.json` | Digest Changelog OSV Diff | `[local-workflow-id]` | `true` | `[local-workflow-id]` |
| `workflows/02_sub_snapshot_deploy_verify.json` | Snapshot Deploy Verify | `[local-workflow-id]` | `true` | `[local-workflow-id]` |
| `workflows/03_sub_auto_rollback_incident_collector.json` | Auto Rollback Incident Collector | `[local-workflow-id]` | `true` | *(Error Trigger)* |

---

## Executive Summary Matrix

| # | Mandatory / Bonus | Scenario | Target Service | HTTP Status | Live n8n Execution IDs | Final Postgres State (`proj01_docker`) | Result |
| :---: | :---: | :--- | :--- | :---: | :--- | :--- | :---: |
| **1** | Mandatory #1 | Safe patch deploy + healthcheck pass (live OSV.dev query) | `billing-api` (`1.4.2` → `1.4.3`) | `200` | Parent `78`, Sub-WF 1 `79`, Sub-WF 2 `80` | `container_deployments.id=1`: `status='deployed'`, `risk_tier='SAFE_PATCH'`, `cve_count=0`, `healthcheck_attempts=1` | **PASS** |
| **2** | Mandatory #2 | Major/breaking changelog + live OSV.dev CVEs triggers HITL Wait pause | `payments-gateway` (`1.9.0` → `2.0.0`) | `202` | Parent `81` (`waiting`), Sub-WF 1 `82` | `container_deployments.id=2`: `status='awaiting_approval'`, `risk_tier='BREAKING_OR_CVE'`, `breaking_detected=true`, `cve_count=10`, `hitl_resume_url` stored | **PASS** |
| **3** | Mandatory #3 | HITL reject via `/webhook/p01/approve` cancels cleanly (zero mutation) | `payments-gateway` | `200` | Approve `83`, Resumed Parent `81` (`success`) | `container_deployments.id=2`: `status='rejected'`, `hitl_decision='reject'`, `active_digest=pinned_digest` | **PASS** |
| **4** | Mandatory #4 | Simulated failing `/health` triggers Sub-WF 3 auto-rollback + logs | `edge-proxy` (`3.1.0` → `3.1.1`) | `502` | Parent `84`, Sub-WF 1 `85`, Sub-WF 2 `86`, Sub-WF 3 `87` | `container_deployments.id=3`: `status='rolled_back'`; `rollback_incidents.id=1`: `snapshot_restored=true`, `log_line_count=13`, `alert_dispatched=true` | **PASS** |
| **5** | Mandatory #5 | Duplicate trigger run (`idempotency_key`) idempotently ignored | `billing-api` | `200` | Parent `88` | `status='duplicate_ignored'`, `COUNT(*)` for `p01-e2e-safe-patch-001` = `1` (`ON CONFLICT DO NOTHING`) | **PASS** |
| **6** | Bonus (Validation) | Malformed `service_name` (`400`) & unknown service (`404`) | Invalid / `nonexistent-service` | `400`, `404` | `89` (`400`), `90` (`404`) | Zero rows inserted; structured JSON errors returned | **PASS** |
| **7** | Bonus (HITL Approve) | `MINOR_REVIEW` pauses at Wait → approved via `/webhook/p01/approve` → deployed | `redis-cache` (`7.2.4` → `7.3.0`) | `202`, `200` | Parent `91`, Approve `93` | `container_deployments.id=5`: `risk_tier='MINOR_REVIEW'`, `hitl_decision='approve'`, `status='deployed'` | **PASS** |

---

## Detailed Scenario Evidence

### Scenario 1: Safe Patch Update End-to-End Deploy & Healthcheck Pass (Live OSV.dev)
- **Request:** `POST http://localhost:5678/webhook/p01/run` with `{"service_name": "billing-api", "idempotency_key": "p01-e2e-safe-patch-001", "run_id": "e2e-run-01"}`
- **HTTP Response:** `200 OK`
- **Live n8n Executions:** Parent `78` → Sub-WF 1 `79` → Sub-WF 2 `80`
- **Live OSV.dev Query:** `PyPI / click@8.1.8` → `0` vulnerabilities (`osv_queried: true`)
- **Postgres State Transition (`proj01_docker.container_deployments.id = 1`):**
  - `queued` → `analyzing` (`SAFE_PATCH`, `semver_bump='patch'`, `cve_count=0`) → `deploying` (snapshot `snap-billing-api-20261126065920-8bc111`, `pinned_digest = sha256:2222...1420`) → `verifying` → `deployed` (`active_digest = sha256:2222...1430`, `healthcheck_attempts = 1`, `healthcheck_status = 'healthy'`)
  - `proj01_docker.services_inventory` atomically updated `billing-api` to `current_tag = '1.4.3'` and `current_digest = sha256:2222...1430`.
- **Target Runner Verification (`GET /services/billing-api/status`):** `running_tag = "1.4.3"`, `running_digest = "sha256:2222...1430"`, `healthy = true`.
- **Notification Sink (`mock-sink` channel `p01`):** Captured `event = "deployment_verified"` for `p01-e2e-safe-patch-001`.

### Scenario 2: Major/Breaking Changelog + Live OSV.dev CVEs Triggers HITL Pause
- **Request:** `POST http://localhost:5678/webhook/p01/run` with `{"service_name": "payments-gateway", "idempotency_key": "p01-e2e-hitl-breaking-002", "run_id": "e2e-run-02"}`
- **HTTP Response:** `202 Accepted`
- **Live n8n Executions:** Parent `81` (verified `status = 'waiting'` in `n8n execution log`) → Sub-WF 1 `82`
- **Live OSV.dev Query:** `PyPI / requests@2.19.1` returned **10 real vulnerabilities** including `CVE-2024-47081`, `CVE-2024-35195`, `CVE-2026-25645`, `CVE-2023-32681`, `CVE-2018-18074`.
- **Deterministic Changelog Scan:** Detected `BREAKING CHANGE` & `MIGRATION REQUIRED` (`semver_bump = 'major'`, `breaking_detected = true`, `risk_tier = 'BREAKING_OR_CVE'`).
- **Postgres State (`proj01_docker.container_deployments.id = 2`):**
  - `status = 'awaiting_approval'`
  - `hitl_resume_url = 'http://localhost:5678/webhook-waiting/81?signature=46f02e9c412e7d9fa1870da8ba330b2c1e74d817e7011ae1037583f48ff2f88a'`
  - `active_digest = NULL` (no deployment executed)
- **Target Runner Verification:** `payments-gateway` remained untouched at `1.9.0` (`sha256:3333...1900`).
- **Notification Sink:** Captured `event = "hitl_approval_required"` containing `resume_url`, live CVE IDs, and Telegram inline-keyboard payload.

### Scenario 3: HITL Reject via `/webhook/p01/approve` Cancels Deploy Without Mutating Container
- **Request:** `POST http://localhost:5678/webhook/p01/approve` with `{"deployment_id": 2, "decision": "reject", "decided_by": "principal-sre", "reason": "Blocking v2.0.0 due to ledger migration and live OSV.dev CVEs"}`
- **HTTP Response:** `200 OK` (`{"ok": true, "resumed": true, "decision": "reject"}`)
- **Live n8n Executions:** Approve webhook `83` resumed paused Parent execution `81`, which transitioned from `waiting` → `success`.
- **Postgres State Transition (`proj01_docker.container_deployments.id = 2`):**
  - `awaiting_approval` → `rejected` (`hitl_decision = 'reject'`, `hitl_decided_by = 'principal-sre'`, `active_digest = pinned_digest = sha256:3333...1900`).
- **Target Runner Verification:** `running_tag = "1.9.0"`, `running_digest = "sha256:3333...1900"`, **`mutated = false`**.
- **Notification Sink:** Captured `event = "hitl_rejected"` with `container_mutated: false`.

### Scenario 4: Simulated Failing `/health` Triggers Sub-WF 3 Auto-Rollback & 200-Line Log Capture
- **Pre-Condition:** Toggled `POST http://localhost:8101/services/edge-proxy/toggle-health` with `{"fail_on_next_deploy": true, "failure_reason": "CrashLoopBackOff: TLS 1.3 session directive segfault on 3.1.1"}`.
- **Request:** `POST http://localhost:5678/webhook/p01/run` with `{"service_name": "edge-proxy", "idempotency_key": "p01-e2e-auto-rollback-004", "run_id": "e2e-run-04"}`
- **HTTP Response:** `502 Bad Gateway` (`{"ok": false, "status": "rolled_back", "rolled_back": true, "snapshot_restored": true, "incident_id": 1, "log_line_count": 13}`)
- **Live n8n Executions:** Parent `84` → Sub-WF 1 `85` → Sub-WF 2 `86` (Probe 1 `503` → Wait 2s → Probe 2 `503`) → Sub-WF 3 `87`
- **Postgres State Transition (`proj01_docker.container_deployments.id = 3`):**
  - `queued` → `analyzing` → `deploying` (`snapshot_id = 'snap-edge-proxy-20261126065926-935102'`) → `verifying` → `rolling_back` (`healthcheck_attempts = 2`) → `rolled_back` (`active_digest = sha256:4444...3100`, `healthcheck_status = 'failed_rolled_back'`).
- **Postgres Incident Record (`proj01_docker.rollback_incidents.id = 1`):**
  - `trigger_source = 'healthcheck_failure'`
  - `failed_digest = 'sha256:4444...3110'` → `restored_digest = 'sha256:4444...3100'`
  - `snapshot_id = 'snap-edge-proxy-20261126065926-935102'`, `snapshot_restored = true`
  - `alert_dispatched = true`, `n8n_workflow_id = '[local-workflow-id]'`, `n8n_execution_id = '87'`
  - `log_line_count = 13`; captured real container crash trace:
    ```text
    2026-11-26T06:59:26.668502+00:00 [ERROR] [edge-proxy] Container entered CrashLoopBackOff (restart_count=3)
    2026-11-26T06:59:26.682761+00:00 [ERROR] [edge-proxy] GET /health -> 503 UNHEALTHY: CrashLoopBackOff: TLS 1.3 session directive segfault on 3.1.1
    2026-11-26T06:59:26.682773+00:00 [ERROR] [edge-proxy] CrashLoopBackOff detected on acme/edge-proxy@sha256:4444...3110 (exit_code=139)
    2026-11-26T06:59:28.691172+00:00 [ERROR] [edge-proxy] GET /health -> 503 UNHEALTHY: CrashLoopBackOff: TLS 1.3 session directive segfault on 3.1.1
    ```
- **Target Runner Verification:** `edge-proxy` fully recovered on `3.1.0` (`sha256:4444...3100`), `healthy = true`.

### Scenario 5: Duplicate Trigger Run Idempotently Ignored (`ON CONFLICT DO NOTHING`)
- **Request:** Re-submitted Scenario 1's exact key `{"service_name": "billing-api", "idempotency_key": "p01-e2e-safe-patch-001", "run_id": "e2e-run-05-dup"}` to `POST /webhook/p01/run`.
- **HTTP Response:** `200 OK` (`{"ok": true, "status": "duplicate_ignored", "idempotent": true, "existing_deployment_id": "1", "existing_status": "deployed", "existing_risk_tier": "SAFE_PATCH", "execution_id": "88"}`)
- **Live n8n Execution:** Parent `88` (short-circuited cleanly; neither Sub-WF 1 nor Sub-WF 2 was invoked).
- **Postgres Verification:** `SELECT COUNT(*) FROM proj01_docker.container_deployments WHERE idempotency_key = 'p01-e2e-safe-patch-001'` returned **`1`**.

### Scenario 6 (Bonus): Input Validation (`400`) & Unknown Service Guard (`404`)
- **Malformed Input:** `{"service_name": "bad service; DROP TABLE--", "idempotency_key": "p01-e2e-bad-006"}` → HTTP `400 Bad Request` (`error = "validation_error"`, execution `89`) with schema hint; zero DB queries executed.
- **Unknown Service:** `{"service_name": "nonexistent-service", "idempotency_key": "p01-e2e-404-006"}` → HTTP `404 Not Found` (`error = "not_found"`, execution `90`).

### Scenario 7 (Bonus): HITL Approve Path (`MINOR_REVIEW` → Wait → Approve → Deployed)
- **Trigger:** `POST /webhook/p01/run` for `redis-cache` (`7.2.4` → `7.3.0`) → HTTP `202 Accepted` (`risk_tier = "MINOR_REVIEW"`, execution `91` paused at Wait).
- **Approval:** `POST /webhook/p01/approve` with `{"deployment_id": 5, "decision": "approve", "decided_by": "release-mgr"}` → HTTP `200 OK` (execution `93`).
- **Outcome:** Resumed execution `91` recorded `hitl_decision = 'approve'`, invoked Sub-WF 2, verified `/health`, updated `proj01_docker.container_deployments.id = 5` to `status = 'deployed'`, and updated `proj01-target-runner` `redis-cache` to `running_tag = "7.3.0"` (`sha256:1111...7300`, `healthy = true`).

---

## Self-Repair Note
During initial verification (attempt 1), Scenario 4 rolled back the container and captured logs but passed an empty `snapshot_id` across the 2-second `Wait Before Retry Probe` boundary in Sub-WF 2 (`[local-workflow-id]`). Root cause was an IIFE `try/catch` expression reading an upstream node across a `Wait` resume boundary. Fixed cleanly by returning `COALESCE(snapshot_id, '') AS snapshot_id` directly from `Mark Rolling Back in Postgres` in Sub-WF 2, re-publishing, and re-exporting `workflows/02_sub_snapshot_deploy_verify.json`-resulting in **7/7 live passes** with `snapshot_restored = true`.
