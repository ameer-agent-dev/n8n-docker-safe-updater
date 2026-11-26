#!/usr/bin/env python3
"""
End-to-End Verification Suite for Project 01:
Post-Watchtower Safe Docker Fleet Upgrade & Automated Rollback Orchestrator.

Runs against LIVE local n8n (http://localhost:5678/webhook/p01/*),
LIVE proj01-target-runner (http://localhost:8101),
LIVE shared mock-sink (http://localhost:8091),
LIVE https://api.osv.dev/v1/query (invoked by Sub-WF 1),
and LIVE PostgreSQL schema proj01_docker in shared-postgres.

Zero external pip dependencies required (Python 3 stdlib only).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

N8N_BASE = os.environ.get("N8N_BASE_URL", "http://localhost:5678").rstrip("/")
RUNNER_BASE = os.environ.get("PROJ01_RUNNER_HOST_URL", "http://localhost:8101").rstrip("/")
MOCK_SINK_BASE = os.environ.get("MOCK_SINK_HOST_URL", "http://localhost:8091").rstrip("/")
REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_JSON = Path(__file__).resolve().parent / "test_results.json"


def http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 30,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            return exc.code, raw


def psql_query(sql: str, db: str = "n8n_portfolio") -> str:
    """Execute read-only or setup SQL inside shared-postgres via WSL2 Ubuntu."""
    cmd = [
        "wsl",
        "-d",
        "Ubuntu",
        "-u",
        "root",
        "--",
        "docker",
        "exec",
        "-i",
        "shared-postgres",
        "psql",
        "-U",
        "n8n_admin",
        "-d",
        db,
        "-t",
        "-A",
        "-F",
        "\t",
    ]
    proc = subprocess.run(
        cmd,
        input=sql.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def psql_json_rows(sql: str, db: str = "n8n_portfolio") -> list[dict[str, Any]]:
    wrapped = f"SELECT COALESCE(json_agg(t), '[]'::json) FROM ({sql.rstrip(';')}) t;"
    out = psql_query(wrapped, db=db)
    return json.loads(out) if out else []


def reset_environment() -> None:
    print("[setup] Resetting target-runner and proj01_docker test tables (preserving shared mock-sink isolation)...")
    code, body = http_json("POST", f"{RUNNER_BASE}/admin/reset")
    assert code == 200 and body.get("ok") is True, f"Runner reset failed: {code} {body}"

    psql_query(
        "TRUNCATE TABLE proj01_docker.rollback_incidents, proj01_docker.container_deployments "
        "RESTART IDENTITY CASCADE;"
    )
    seed_sql = (REPO_ROOT / "sql" / "seed_test_data.sql").read_text(encoding="utf-8")
    psql_query(seed_sql)
    print("[setup] Clean baseline verified.")


def wait_for_deployment_status(
    deployment_id: int,
    expected_statuses: set[str],
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    last_row: dict[str, Any] = {}
    while time.time() < deadline:
        rows = psql_json_rows(
            f"SELECT * FROM proj01_docker.container_deployments WHERE id = {int(deployment_id)}"
        )
        if rows:
            last_row = rows[0]
            if last_row.get("status") in expected_statuses:
                return last_row
        time.sleep(0.5)
    raise AssertionError(
        f"Timed out waiting for deployment {deployment_id} to reach {expected_statuses}; "
        f"last status={last_row.get('status')}"
    )


def get_n8n_execution_status(execution_id: str) -> dict[str, Any]:
    rows = psql_json_rows(
        f"SELECT id, \"workflowId\" AS workflow_id, status, mode, finished, "
        f"\"startedAt\" AS started_at, \"stoppedAt\" AS stopped_at "
        f"FROM execution_entity WHERE id = {int(execution_id)}",
        db="n8n_app",
    )
    return rows[0] if rows else {}


def run_all_tests() -> dict[str, Any]:
    started_at = dt.datetime.now(dt.timezone.utc).isoformat()
    reset_environment()

    results: list[dict[str, Any]] = []
    ctx: dict[str, Any] = {}

    # -------------------------------------------------------------------------
    # Scenario 1: Safe patch update end-to-end deploy + healthcheck pass
    # -------------------------------------------------------------------------
    print("\n[Scenario 1] Safe patch update end-to-end deploy + healthcheck pass (billing-api)...")
    s1_key = "p01-e2e-safe-patch-001"
    s1_code, s1_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/run",
        {"service_name": "billing-api", "idempotency_key": s1_key, "run_id": "e2e-run-01"},
        timeout=45,
    )
    assert s1_code == 200, f"Expected HTTP 200, got {s1_code}: {s1_body}"
    assert s1_body.get("ok") is True, f"Expected ok=True: {s1_body}"
    assert s1_body.get("status") == "deployed", f"Expected deployed: {s1_body}"
    assert s1_body.get("risk_tier") == "SAFE_PATCH", f"Expected SAFE_PATCH: {s1_body}"
    assert s1_body.get("semver_bump") == "patch", f"Expected patch: {s1_body}"
    assert s1_body.get("osv_queried") is True, f"Expected osv_queried=True: {s1_body}"
    assert s1_body.get("cve_count") == 0, f"Expected 0 CVEs for click@8.1.8: {s1_body}"
    assert s1_body.get("rolled_back") is False, f"Expected rolled_back=False: {s1_body}"
    assert str(s1_body.get("snapshot_id", "")).startswith("snap-billing-api-"), f"Missing snapshot_id: {s1_body}"
    expected_s1_digest = "sha256:2222222222222222222222222222222222222222222222222222222222221430"
    assert s1_body.get("active_digest") == expected_s1_digest, f"Digest mismatch: {s1_body}"

    s1_dep = psql_json_rows(
        f"SELECT id, idempotency_key, service_name, risk_tier, semver_bump, cve_count, "
        f"status, pinned_digest, active_digest, snapshot_id, healthcheck_attempts, healthcheck_status, n8n_execution_id "
        f"FROM proj01_docker.container_deployments WHERE idempotency_key = '{s1_key}'"
    )[0]
    s1_inv = psql_json_rows(
        "SELECT service_name, current_tag, current_digest FROM proj01_docker.services_inventory "
        "WHERE service_name = 'billing-api'"
    )[0]
    _, s1_runner = http_json("GET", f"{RUNNER_BASE}/services/billing-api/status")
    _, s1_msgs = http_json("GET", f"{MOCK_SINK_BASE}/messages?channel=p01&limit=200")
    assert s1_dep["status"] == "deployed", f"S1 Postgres status mismatch: {s1_dep}"
    assert s1_inv["current_tag"] == "1.4.3" and s1_inv["current_digest"] == expected_s1_digest, f"S1 inventory mismatch: {s1_inv}"
    assert s1_runner["running_tag"] == "1.4.3" and s1_runner["running_digest"] == expected_s1_digest, f"S1 runner mismatch: {s1_runner}"
    assert s1_runner["healthy"] is True, f"S1 runner not healthy: {s1_runner}"
    assert any(
        m["body"].get("event") == "deployment_verified" and m["body"].get("idempotency_key") == s1_key
        for m in s1_msgs["messages"]
    ), f"S1 mock-sink missing deployment_verified for {s1_key}"

    ctx["s1_deployment_id"] = s1_dep["id"]
    results.append({
        "scenario": 1,
        "name": "Safe patch update end-to-end deploy + healthcheck pass (live OSV.dev query)",
        "passed": True,
        "http_status": s1_code,
        "execution_ids": {
            "parent": str(s1_body.get("execution_id")),
            "sub_wf_1": str(s1_body.get("diff_execution_id")),
            "sub_wf_2": str(s1_body.get("deploy_execution_id")),
        },
        "postgres_state": s1_dep,
        "runner_state": {
            "running_tag": s1_runner["running_tag"],
            "running_digest": s1_runner["running_digest"],
            "healthy": s1_runner["healthy"],
        },
    })
    print(f"  PASS -> HTTP {s1_code} | exec={s1_body.get('execution_id')} | digest={expected_s1_digest[:22]}...")

    # -------------------------------------------------------------------------
    # Scenario 2: Major/breaking changelog + live OSV CVE triggers HITL pause
    # -------------------------------------------------------------------------
    print("\n[Scenario 2] Major/breaking changelog + live OSV.dev CVEs triggers HITL Wait gate (payments-gateway)...")
    _, pre_s2_runner = http_json("GET", f"{RUNNER_BASE}/services/payments-gateway/status")
    s2_orig_digest = pre_s2_runner["running_digest"]
    s2_key = "p01-e2e-hitl-breaking-002"
    s2_code, s2_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/run",
        {"service_name": "payments-gateway", "idempotency_key": s2_key, "run_id": "e2e-run-02"},
        timeout=45,
    )
    assert s2_code == 202, f"Expected HTTP 202, got {s2_code}: {s2_body}"
    assert s2_body.get("status") == "awaiting_approval", f"Expected awaiting_approval: {s2_body}"
    assert s2_body.get("risk_tier") == "BREAKING_OR_CVE", f"Expected BREAKING_OR_CVE: {s2_body}"
    assert s2_body.get("semver_bump") == "major", f"Expected major bump: {s2_body}"
    assert s2_body.get("breaking_detected") is True, f"Expected breaking_detected=True: {s2_body}"
    assert int(s2_body.get("cve_count", 0)) >= 1, f"Expected live OSV CVEs >= 1 for requests@2.19.1: {s2_body}"
    assert "/webhook-waiting/" in str(s2_body.get("resume_url", "")), f"Missing Wait resume_url: {s2_body}"

    time.sleep(0.6)
    s2_dep = psql_json_rows(
        f"SELECT id, idempotency_key, service_name, risk_tier, semver_bump, breaking_detected, "
        f"cve_count, cve_ids, status, hitl_resume_url, pinned_digest, active_digest, n8n_execution_id "
        f"FROM proj01_docker.container_deployments WHERE idempotency_key = '{s2_key}'"
    )[0]
    s2_exec = get_n8n_execution_status(str(s2_body["execution_id"]))
    _, post_s2_runner = http_json("GET", f"{RUNNER_BASE}/services/payments-gateway/status")
    _, s2_msgs = http_json("GET", f"{MOCK_SINK_BASE}/messages?channel=p01&limit=200")

    assert s2_dep["status"] == "awaiting_approval", f"S2 Postgres status mismatch: {s2_dep}"
    assert s2_dep["hitl_resume_url"] == s2_body["resume_url"], f"S2 resume_url mismatch: {s2_dep}"
    assert s2_exec.get("status") == "waiting", f"Expected n8n execution in waiting status, got: {s2_exec}"
    assert post_s2_runner["running_digest"] == s2_orig_digest, "Container must NOT mutate during HITL wait!"
    assert any(
        m["body"].get("event") == "hitl_approval_required"
        and m["body"].get("idempotency_key") == s2_key
        and m["body"].get("resume_url") == s2_body["resume_url"]
        for m in s2_msgs["messages"]
    ), "Mock sink did not receive hitl_approval_required with resume_url!"

    ctx["s2_deployment_id"] = s2_dep["id"]
    ctx["s2_exec_id"] = str(s2_body["execution_id"])
    ctx["s2_orig_digest"] = s2_orig_digest
    results.append({
        "scenario": 2,
        "name": "Major/breaking changelog + live OSV.dev CVEs triggers HITL pause & Wait gate",
        "passed": True,
        "http_status": s2_code,
        "execution_ids": {
            "parent_waiting": str(s2_body.get("execution_id")),
            "sub_wf_1": str(s2_body.get("diff_execution_id")),
        },
        "n8n_wait_status": s2_exec.get("status"),
        "cve_count": s2_body.get("cve_count"),
        "cve_sample": (s2_body.get("cve_ids") or [])[:5],
        "resume_url": s2_body.get("resume_url"),
        "postgres_state": s2_dep,
    })
    print(
        f"  PASS -> HTTP {s2_code} | exec={s2_body.get('execution_id')} (status={s2_exec.get('status')}) "
        f"| CVEs={s2_body.get('cve_count')} | breaking=True"
    )

    # -------------------------------------------------------------------------
    # Scenario 3: HITL reject cancels deploy cleanly without mutating container
    # -------------------------------------------------------------------------
    print("\n[Scenario 3] HITL reject via /webhook/p01/approve cancels deploy cleanly (payments-gateway)...")
    s3_code, s3_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/approve",
        {
            "deployment_id": ctx["s2_deployment_id"],
            "decision": "reject",
            "decided_by": "principal-sre",
            "reason": "Blocking v2.0.0 due to ledger migration and live OSV.dev CVEs",
        },
        timeout=30,
    )
    assert s3_code == 200, f"Expected HTTP 200 from /webhook/p01/approve, got {s3_code}: {s3_body}"
    assert s3_body.get("ok") is True and s3_body.get("resumed") is True
    assert s3_body.get("decision") == "reject"

    s3_dep = wait_for_deployment_status(ctx["s2_deployment_id"], {"rejected"}, timeout_s=15.0)
    time.sleep(0.5)
    s3_resumed_exec = get_n8n_execution_status(ctx["s2_exec_id"])
    _, s3_runner = http_json("GET", f"{RUNNER_BASE}/services/payments-gateway/status")
    _, s3_msgs = http_json("GET", f"{MOCK_SINK_BASE}/messages?channel=p01&limit=200")

    assert s3_dep["status"] == "rejected", f"S3 Postgres status mismatch: {s3_dep}"
    assert s3_dep["hitl_decision"] == "reject", f"S3 hitl_decision mismatch: {s3_dep}"
    assert s3_dep["hitl_decided_by"] == "principal-sre", f"S3 decided_by mismatch: {s3_dep}"
    assert s3_runner["running_tag"] == "1.9.0", f"Tag unexpectedly mutated: {s3_runner}"
    assert s3_runner["running_digest"] == ctx["s2_orig_digest"], "Container digest mutated after reject!"
    assert s3_resumed_exec.get("status") == "success", f"Resumed execution did not succeed: {s3_resumed_exec}"
    assert any(
        m["body"].get("event") == "hitl_rejected"
        and m["body"].get("idempotency_key") == s2_key
        and m["body"].get("container_mutated") is False
        for m in s3_msgs["messages"]
    ), f"S3 mock-sink missing hitl_rejected for {s2_key}"

    results.append({
        "scenario": 3,
        "name": "HITL reject via /webhook/p01/approve cancels deploy without mutating container",
        "passed": True,
        "http_status": s3_code,
        "execution_ids": {
            "approve_webhook": str(s3_body.get("execution_id")),
            "resumed_parent": ctx["s2_exec_id"],
        },
        "resumed_execution_status": s3_resumed_exec.get("status"),
        "postgres_state": {
            "id": s3_dep["id"],
            "status": s3_dep["status"],
            "hitl_decision": s3_dep["hitl_decision"],
            "hitl_decided_by": s3_dep["hitl_decided_by"],
            "pinned_digest": s3_dep["pinned_digest"],
            "active_digest": s3_dep["active_digest"],
        },
        "runner_state": {
            "running_tag": s3_runner["running_tag"],
            "running_digest": s3_runner["running_digest"],
            "mutated": s3_runner["running_digest"] != ctx["s2_orig_digest"],
        },
    })
    print(f"  PASS -> HTTP {s3_code} | approve_exec={s3_body.get('execution_id')} | status=rejected | mutated=False")

    # -------------------------------------------------------------------------
    # Scenario 4: Simulated failing /health triggers Sub-WF 3 automatic rollback
    # -------------------------------------------------------------------------
    print("\n[Scenario 4] Simulated /health crash-loop triggers Sub-WF 3 auto-rollback + 200-line logs (edge-proxy)...")
    _, pre_s4_runner = http_json("GET", f"{RUNNER_BASE}/services/edge-proxy/status")
    s4_pinned_digest = pre_s4_runner["running_digest"]
    t_code, t_body = http_json(
        "POST",
        f"{RUNNER_BASE}/services/edge-proxy/toggle-health",
        {
            "fail_on_next_deploy": True,
            "failure_reason": "CrashLoopBackOff: TLS 1.3 session directive segfault on 3.1.1",
        },
    )
    assert t_code == 200 and t_body.get("fail_on_next_deploy") is True

    s4_key = "p01-e2e-auto-rollback-004"
    s4_code, s4_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/run",
        {"service_name": "edge-proxy", "idempotency_key": s4_key, "run_id": "e2e-run-04"},
        timeout=45,
    )
    assert s4_code == 502, f"Expected HTTP 502 on failed deploy + auto-rollback, got {s4_code}: {s4_body}"
    assert s4_body.get("status") == "rolled_back", f"Expected rolled_back: {s4_body}"
    assert s4_body.get("rolled_back") is True, f"Expected rolled_back=True: {s4_body}"
    assert str(s4_body.get("snapshot_id", "")).startswith("snap-edge-proxy-"), f"Missing snapshot_id on rollback response: {s4_body}"
    assert s4_body.get("snapshot_restored") is True, f"Expected snapshot_restored=True: {s4_body}"
    assert int(s4_body.get("incident_id") or 0) > 0, f"Missing incident_id: {s4_body}"
    assert int(s4_body.get("log_line_count") or 0) > 0, f"Missing log_line_count: {s4_body}"
    assert s4_body.get("active_digest") == s4_pinned_digest, f"Active digest not restored: {s4_body}"

    s4_dep = psql_json_rows(
        f"SELECT id, idempotency_key, service_name, status, pinned_digest, target_digest, active_digest, "
        f"snapshot_id, healthcheck_attempts, healthcheck_status "
        f"FROM proj01_docker.container_deployments WHERE idempotency_key = '{s4_key}'"
    )[0]
    s4_inc = psql_json_rows(
        f"SELECT id, deployment_id, service_name, trigger_source, failed_digest, restored_digest, "
        f"snapshot_id, snapshot_restored, failure_reason, log_line_count, alert_dispatched, "
        f"n8n_workflow_id, n8n_execution_id, right(container_logs, 800) AS logs_preview "
        f"FROM proj01_docker.rollback_incidents WHERE deployment_id = {int(s4_dep['id'])}"
    )[0]
    _, s4_runner = http_json("GET", f"{RUNNER_BASE}/services/edge-proxy/status")
    _, s4_msgs = http_json("GET", f"{MOCK_SINK_BASE}/messages?channel=p01&limit=200")

    assert s4_dep["status"] == "rolled_back", f"S4 dep status mismatch: {s4_dep}"
    assert s4_dep["active_digest"] == s4_pinned_digest, f"S4 dep active_digest mismatch: {s4_dep}"
    assert s4_inc["trigger_source"] == "healthcheck_failure", f"S4 inc trigger_source mismatch: {s4_inc}"
    assert s4_inc["restored_digest"] == s4_pinned_digest, f"S4 inc restored_digest mismatch: {s4_inc}"
    assert str(s4_inc["snapshot_id"]).startswith("snap-edge-proxy-"), f"S4 inc snapshot_id missing: {s4_inc}"
    assert s4_inc["snapshot_restored"] is True, f"S4 inc snapshot_restored=False: {s4_inc}"
    assert s4_inc["alert_dispatched"] is True, f"S4 inc alert_dispatched=False: {s4_inc}"
    assert int(s4_inc["log_line_count"]) > 0, f"S4 inc log_line_count=0: {s4_inc}"
    assert "CrashLoopBackOff" in s4_inc["logs_preview"] or "ERROR" in s4_inc["logs_preview"], f"S4 logs missing crash trace: {s4_inc}"
    assert s4_runner["running_tag"] == "3.1.0", f"S4 runner tag mismatch: {s4_runner}"
    assert s4_runner["running_digest"] == s4_pinned_digest, f"S4 runner digest mismatch: {s4_runner}"
    assert s4_runner["healthy"] is True, f"S4 runner not healthy after rollback: {s4_runner}"
    assert any(
        m["body"].get("event") == "auto_rollback_completed" and m["body"].get("idempotency_key") == s4_key
        for m in s4_msgs["messages"]
    ), f"S4 mock-sink missing auto_rollback_completed for {s4_key}"

    results.append({
        "scenario": 4,
        "name": "Simulated failing /health triggers Sub-WF 3 auto-rollback to pinned digest with logs",
        "passed": True,
        "http_status": s4_code,
        "execution_ids": {
            "parent": str(s4_body.get("execution_id")),
            "sub_wf_1": str(s4_body.get("diff_execution_id")),
            "sub_wf_2": str(s4_body.get("deploy_execution_id")),
            "sub_wf_3": str(s4_inc.get("n8n_execution_id")),
        },
        "postgres_deployment": s4_dep,
        "postgres_incident": s4_inc,
        "runner_state": {
            "running_tag": s4_runner["running_tag"],
            "running_digest": s4_runner["running_digest"],
            "healthy": s4_runner["healthy"],
        },
    })
    print(
        f"  PASS -> HTTP {s4_code} | parent={s4_body.get('execution_id')} | sub3={s4_inc.get('n8n_execution_id')} "
        f"| incident_id={s4_inc['id']} | logs={s4_inc['log_line_count']} lines | restored={s4_pinned_digest[:22]}..."
    )

    # -------------------------------------------------------------------------
    # Scenario 5: Duplicate trigger run (same idempotency key) idempotently ignored
    # -------------------------------------------------------------------------
    print("\n[Scenario 5] Duplicate trigger run (same idempotency_key) idempotently ignored...")
    s5_code, s5_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/run",
        {"service_name": "billing-api", "idempotency_key": s1_key, "run_id": "e2e-run-05-dup"},
        timeout=30,
    )
    assert s5_code == 200, f"Expected HTTP 200, got {s5_code}: {s5_body}"
    assert s5_body.get("status") == "duplicate_ignored", f"Expected duplicate_ignored: {s5_body}"
    assert s5_body.get("idempotent") is True, f"Expected idempotent=True: {s5_body}"
    assert int(s5_body.get("existing_deployment_id")) == int(ctx["s1_deployment_id"]), f"Existing deployment_id mismatch: {s5_body} vs {ctx['s1_deployment_id']}"

    dup_count = int(
        psql_query(
            f"SELECT COUNT(*) FROM proj01_docker.container_deployments WHERE idempotency_key = '{s1_key}'"
        )
    )
    assert dup_count == 1, f"Idempotency violated! Found {dup_count} rows for {s1_key}"

    results.append({
        "scenario": 5,
        "name": "Duplicate trigger run (same idempotency_key) idempotently ignored (ON CONFLICT DO NOTHING)",
        "passed": True,
        "http_status": s5_code,
        "execution_ids": {"parent": str(s5_body.get("execution_id"))},
        "response": s5_body,
        "postgres_row_count_for_key": dup_count,
    })
    print(f"  PASS -> HTTP {s5_code} | exec={s5_body.get('execution_id')} | row_count={dup_count}")

    # -------------------------------------------------------------------------
    # Scenario 6 (Bonus): Input Validation (400) & Unknown Service (404)
    # -------------------------------------------------------------------------
    print("\n[Scenario 6] Validation guard (400 malformed input & 404 unknown service)...")
    s6a_code, s6a_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/run",
        {"service_name": "bad service; DROP TABLE--", "idempotency_key": "p01-e2e-bad-006"},
        timeout=20,
    )
    assert s6a_code == 400 and s6a_body.get("error") == "validation_error", f"Expected 400: {s6a_code} {s6a_body}"

    s6b_code, s6b_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/run",
        {"service_name": "nonexistent-service", "idempotency_key": "p01-e2e-404-006"},
        timeout=20,
    )
    assert s6b_code == 404 and s6b_body.get("error") == "not_found", f"Expected 404: {s6b_code} {s6b_body}"

    results.append({
        "scenario": 6,
        "name": "API validation guards (400 malformed service_name & 404 unknown service)",
        "passed": True,
        "http_status": [s6a_code, s6b_code],
        "execution_ids": {
            "validation_400": str(s6a_body.get("execution_id")),
            "not_found_404": str(s6b_body.get("execution_id")),
        },
        "responses": {"bad_input": s6a_body, "unknown_service": s6b_body},
    })
    print(f"  PASS -> HTTP {s6a_code} (validation_error) & HTTP {s6b_code} (not_found)")

    # -------------------------------------------------------------------------
    # Scenario 7 (Bonus): HITL Approve Path (MINOR_REVIEW redis-cache -> deployed)
    # -------------------------------------------------------------------------
    print("\n[Scenario 7] HITL Approve path (redis-cache MINOR_REVIEW -> Wait -> Approve -> Deployed)...")
    s7_key = "p01-e2e-hitl-approve-007"
    s7_run_code, s7_run_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/run",
        {"service_name": "redis-cache", "idempotency_key": s7_key, "run_id": "e2e-run-07"},
        timeout=45,
    )
    assert s7_run_code == 202 and s7_run_body.get("risk_tier") == "MINOR_REVIEW", f"Expected 202 MINOR_REVIEW: {s7_run_code} {s7_run_body}"
    time.sleep(0.5)

    s7_app_code, s7_app_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p01/approve",
        {
            "deployment_id": s7_run_body["deployment_id"],
            "decision": "approve",
            "decided_by": "release-mgr",
            "reason": "Reviewed 7.3.0 minor changelog; approved for rollout",
        },
        timeout=30,
    )
    assert s7_app_code == 200 and s7_app_body.get("resumed") is True

    s7_dep = wait_for_deployment_status(int(s7_run_body["deployment_id"]), {"deployed"}, timeout_s=20.0)
    _, s7_runner = http_json("GET", f"{RUNNER_BASE}/services/redis-cache/status")
    expected_s7_digest = "sha256:1111111111111111111111111111111111111111111111111111111111117300"
    assert s7_dep["hitl_decision"] == "approve"
    assert s7_dep["active_digest"] == expected_s7_digest
    assert s7_runner["running_tag"] == "7.3.0" and s7_runner["running_digest"] == expected_s7_digest

    results.append({
        "scenario": 7,
        "name": "HITL Approve path (MINOR_REVIEW pauses at Wait -> approves -> deploys cleanly)",
        "passed": True,
        "http_status": [s7_run_code, s7_app_code],
        "execution_ids": {
            "parent_wait_and_deploy": str(s7_run_body.get("execution_id")),
            "approve_webhook": str(s7_app_body.get("execution_id")),
        },
        "postgres_state": {
            "id": s7_dep["id"],
            "risk_tier": s7_dep["risk_tier"],
            "status": s7_dep["status"],
            "hitl_decision": s7_dep["hitl_decision"],
            "active_digest": s7_dep["active_digest"],
        },
        "runner_state": {
            "running_tag": s7_runner["running_tag"],
            "running_digest": s7_runner["running_digest"],
            "healthy": s7_runner["healthy"],
        },
    })
    print(f"  PASS -> HTTP {s7_run_code} -> Approve HTTP {s7_app_code} -> deployed {expected_s7_digest[:22]}...")

    summary = {
        "started_at": started_at,
        "completed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "passed": sum(1 for r in results if r["passed"]),
        "total": len(results),
        "scenarios": results,
    }
    RESULTS_JSON.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nALL {summary['passed']}/{summary['total']} SCENARIOS PASSED! Raw results saved to {RESULTS_JSON}")
    return summary


if __name__ == "__main__":
    try:
        run_all_tests()
        sys.exit(0)
    except Exception as exc:
        print(f"\n[FAIL] Test suite failed: {exc}", file=sys.stderr)
        sys.exit(1)
