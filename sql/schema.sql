-- ============================================================================
-- Project 01: Post-Watchtower Safe Docker Fleet Upgrade & Rollback Orchestrator
-- Schema: proj01_docker (strictly isolated inside shared n8n_portfolio DB)
-- Idempotent DDL: safe to run repeatedly without destroying existing data.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS proj01_docker;

-- 1. Fleet Services Inventory (dependency-ordered Docker Compose services)
CREATE TABLE IF NOT EXISTS proj01_docker.services_inventory (
    id                          BIGSERIAL PRIMARY KEY,
    service_name                TEXT NOT NULL UNIQUE,
    compose_project             TEXT NOT NULL DEFAULT 'homelab-fleet',
    dependency_order            INTEGER NOT NULL DEFAULT 10,
    registry_type               TEXT NOT NULL DEFAULT 'target_runner'
                                CHECK (registry_type IN ('target_runner', 'dockerhub', 'ghcr')),
    image_repo                  TEXT NOT NULL,
    current_tag                 TEXT NOT NULL,
    target_tag                  TEXT NOT NULL,
    current_digest              TEXT NOT NULL,
    github_repo                 TEXT,
    osv_ecosystem               TEXT NOT NULL DEFAULT 'PyPI',
    osv_package                 TEXT NOT NULL,
    osv_version                 TEXT NOT NULL,
    healthcheck_url             TEXT NOT NULL,
    runner_base_url             TEXT NOT NULL DEFAULT 'http://proj01-target-runner:8101',
    snapshot_required           BOOLEAN NOT NULL DEFAULT TRUE,
    auto_deploy_patches         BOOLEAN NOT NULL DEFAULT TRUE,
    enabled                     BOOLEAN NOT NULL DEFAULT TRUE,
    estimated_downtime_cost_usd NUMERIC(12,2) NOT NULL DEFAULT 0.00,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_proj01_services_dep_order
    ON proj01_docker.services_inventory (enabled, dependency_order ASC, id ASC);

-- 2. Container Deployments State Machine & HITL Gate Ledger
CREATE TABLE IF NOT EXISTS proj01_docker.container_deployments (
    id                      BIGSERIAL PRIMARY KEY,
    idempotency_key         TEXT NOT NULL UNIQUE,
    run_id                  TEXT NOT NULL,
    service_name            TEXT NOT NULL
                            REFERENCES proj01_docker.services_inventory(service_name)
                            ON DELETE CASCADE,
    image_repo              TEXT NOT NULL,
    from_tag                TEXT NOT NULL,
    to_tag                  TEXT NOT NULL,
    pinned_digest           TEXT NOT NULL,
    target_digest           TEXT,
    active_digest           TEXT,
    snapshot_id             TEXT,
    risk_tier               TEXT NOT NULL DEFAULT 'PENDING'
                            CHECK (risk_tier IN ('PENDING', 'UP_TO_DATE', 'SAFE_PATCH', 'MINOR_REVIEW', 'BREAKING_OR_CVE')),
    semver_bump             TEXT NOT NULL DEFAULT 'none'
                            CHECK (semver_bump IN ('none', 'patch', 'minor', 'major', 'unknown')),
    breaking_detected       BOOLEAN NOT NULL DEFAULT FALSE,
    cve_count               INTEGER NOT NULL DEFAULT 0,
    cve_ids                 JSONB NOT NULL DEFAULT '[]'::jsonb,
    release_notes_excerpt   TEXT,
    status                  TEXT NOT NULL DEFAULT 'queued'
                            CHECK (status IN (
                                'queued', 'analyzing', 'up_to_date',
                                'awaiting_approval', 'approved', 'rejected',
                                'snapshotting', 'deploying', 'verifying',
                                'deployed', 'rolling_back', 'rolled_back', 'failed'
                            )),
    hitl_resume_url         TEXT,
    hitl_decision           TEXT CHECK (hitl_decision IS NULL OR hitl_decision IN ('approve', 'reject')),
    hitl_decided_by         TEXT,
    hitl_decided_at         TIMESTAMPTZ,
    healthcheck_attempts    INTEGER NOT NULL DEFAULT 0,
    healthcheck_status      TEXT,
    n8n_execution_id        TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_proj01_deployments_service_status
    ON proj01_docker.container_deployments (service_name, status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_proj01_deployments_status
    ON proj01_docker.container_deployments (status);

-- 3. Automated Rollback & Error-Trigger Incident Ledger
CREATE TABLE IF NOT EXISTS proj01_docker.rollback_incidents (
    id                  BIGSERIAL PRIMARY KEY,
    deployment_id       BIGINT REFERENCES proj01_docker.container_deployments(id) ON DELETE SET NULL,
    idempotency_key     TEXT,
    service_name        TEXT NOT NULL,
    trigger_source      TEXT NOT NULL DEFAULT 'healthcheck_failure'
                        CHECK (trigger_source IN ('healthcheck_failure', 'deploy_failure', 'n8n_error_trigger')),
    failed_digest       TEXT,
    restored_digest     TEXT,
    snapshot_id         TEXT,
    snapshot_restored   BOOLEAN NOT NULL DEFAULT FALSE,
    failure_reason      TEXT NOT NULL,
    container_logs      TEXT NOT NULL DEFAULT '',
    log_line_count      INTEGER NOT NULL DEFAULT 0,
    alert_dispatched    BOOLEAN NOT NULL DEFAULT FALSE,
    n8n_workflow_id     TEXT,
    n8n_execution_id    TEXT,
    failed_node_name    TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_proj01_incidents_service_created
    ON proj01_docker.rollback_incidents (service_name, created_at DESC);
