<div align="center">

# Post-Watchtower Safe Docker Fleet Upgrade & Automated Rollback Orchestrator

**A $0/month, production-hardened nested n8n automation replacing archived `containrrr/watchtower` with dependency-ordered rollouts, live OSV.dev CVE gating, HITL Wait approvals, pre-update snapshots, and automated pinned-`sha256` crash-loop rollback.**

<p>
  <img src="https://img.shields.io/badge/n8n-2.49.6-EA4B71?style=for-the-badge&logo=n8n&logoColor=white" alt="n8n" />
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker" />
  <img src="https://img.shields.io/badge/PostgreSQL-16.8-4169E1?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL" />
  <img src="https://img.shields.io/badge/GitHub-Releases_API-181717?style=for-the-badge&logo=github&logoColor=white" alt="GitHub" />
  <img src="https://img.shields.io/badge/OSV.dev-Live_CVE_API-00B4AB?style=for-the-badge&logo=googlecloud&logoColor=white" alt="OSV.dev" />
  <img src="https://img.shields.io/badge/Telegram-HITL_%2F_Mock_Sink-26A5E4?style=for-the-badge&logo=telegram&logoColor=white" alt="Telegram" />
  <img src="https://img.shields.io/badge/Stack_Cost-$0%2Fmonth-2EA44F?style=for-the-badge" alt="$0/month" />
</p>

</div>

---

## 1. Real-World Problem & 2025–2026 Evidence

Self-hosted operators and SRE teams relied on `containrrr/watchtower` for years to keep Docker Compose fleets updated—until two major operational shocks made blind auto-updaters unsafe:

- **Official archival of `containrrr/watchtower`:**
  - [r/selfhosted: Goodbye containrrr/watchtower (2.13.5)](https://www.reddit.com/r/selfhosted/comments/1ppegjw/goodbye_containrrrwatchtower_2135/)
  - [r/selfhosted: Watchtower is no longer maintained — alternatives?](https://www.reddit.com/r/selfhosted/comments/1r3rswo/watchtower_is_no_longer_maintained_alternatives/)
- **Docker 29.1.1 API version bumps breaking legacy updaters:**
  - [r/selfhosted: Watchtower will stop working with the latest Docker update](https://www.reddit.com/r/selfhosted/comments/1ovcmmf/watchtower_will_stop_working_with_the_latest/)

Blindly pulling `:latest` without dependency ordering, pre-update snapshots, CVE checks, or pinned `sha256` rollback causes silent crash-loops and irreversible schema corruption at 3 AM.

### Novelty Gap vs. Existing `n8n.io/workflows` Templates

| Capability | Existing n8n Templates (`#5198`, `#3386`, `#10471`) | This System (`n8n-01-post-watchtower-docker-updater`) |
| :--- | :--- | :--- |
| **Target Scope** | Single hardcoded container (`docker compose pull && up -d`) | Dependency-ordered fleet stored in `proj01_docker.services_inventory` |
| **CVE & Breaking-Change Gating** | None (pulls blindly) | Sub-WF 1 queries **live `https://api.osv.dev/v1/query`** + deterministic semver & `BREAKING`/`MIGRATION` scan |
| **Human-in-the-Loop (HITL)** | None | Native n8n `Wait` gate persisting `$execution.resumeUrl`, alerting Mock Sink/Telegram, resumable via `/webhook/p01/approve` |
| **Pre-Update Recovery Safety** | None | Sub-WF 2 snapshots volume/DB state and pins current `sha256` digest in Postgres before mutating target |
| **Healthcheck & Auto-Rollback** | None | Two-stage `/health` verification; failures invoke Sub-WF 3 to capture last 200 log lines, restore pinned `sha256` + snapshot, and log `rollback_incidents` |
| **Idempotency & Error Handling** | None | `UNIQUE(idempotency_key)` + `ON CONFLICT DO NOTHING` + dedicated workflow-level `Error Trigger` (`Sub-WF 3`) |

---

## 2. System Architecture

### 2.1 Nested 4-Workflow Architecture (`flowchart TD`)

```mermaid
flowchart TD
    TRIG1["POST /webhook/p01/run"] --> VAL["Validate Run Request (400 on bad input)"]
    TRIG2["Daily Schedule (03:00 UTC)"] --> SCHED["Scheduled Fleet Maintenance Path"]
    TRIG3["POST /webhook/p01/approve"] --> APP["Validate & Lookup Pending Wait URL (400/404/409)"]

    VAL --> INV["Load Dependency-Ordered Services (proj01_docker.services_inventory)"]
    INV --> IDEM["Reserve Idempotent Deployment (ON CONFLICT DO NOTHING)"]
    IDEM -->|Duplicate Key| DUP["Return HTTP 200 duplicate_ignored"]
    IDEM -->|New Row| SUB1["Sub-WF 1: Digest_Changelog_OSV_Diff"]

    subgraph S1["Sub-WF 1: Digest Changelog OSV Diff"]
        SUB1 --> REG["Fetch Remote Registry v2 Manifest (sha256)"]
        REG --> REL["Fetch GitHub / Runner Release Notes"]
        REL --> OSV["POST https://api.osv.dev/v1/query (Live CVEs)"]
        OSV --> RISK["Deterministic Risk Classifier (SKIP_OLLAMA)"]
    end

    RISK --> ROUTE{"Route by Risk Tier"}
    ROUTE -->|UP_TO_DATE| UTD["Mark up_to_date -> HTTP 200"]
    ROUTE -->|SAFE_PATCH| SUB2["Sub-WF 2: Snapshot_Deploy_Verify"]
    ROUTE -->|BREAKING_OR_CVE or MINOR_REVIEW| HITL_SAVE["Save awaiting_approval + $execution.resumeUrl"]

    HITL_SAVE --> HITL_NOTIF["Notify Mock Sink / Telegram Inline Buttons"]
    HITL_NOTIF --> R202["Respond HTTP 202 Accepted"]
    R202 --> WAIT["Wait for HITL Approval (Webhook Resume)"]
    APP -->|POST resume_url| WAIT
    WAIT -->|decision == approve| SUB2
    WAIT -->|decision == reject| REJ["Mark rejected (Zero Container Mutation) + Alert"]

    subgraph S2["Sub-WF 2: Snapshot Deploy Verify"]
        SUB2 --> SNAP["Create Pre-Update Snapshot + Pin sha256 in Postgres"]
        SNAP --> DEP["Deploy Target Image Digest"]
        DEP --> P1["Healthcheck Probe 1 (/health)"]
        P1 -->|200 healthy| OK["Atomic CTE: deployed + Update Inventory -> HTTP 200"]
        P1 -->|Unhealthy| W2["Wait 2s -> Healthcheck Probe 2"]
        W2 -->|200 healthy| OK
        W2 -->|Still Unhealthy| SUB3["Sub-WF 3: Auto_Rollback_Incident_Collector"]
    end

    subgraph S3["Sub-WF 3: Auto Rollback & Error Trigger"]
        SUB3 --> LOGS["Capture Last 200 Container Log Lines"]
        LOGS --> REST["Restore Pinned sha256 Digest + Pre-Update Snapshot"]
        REST --> INC["Update rolled_back + Insert proj01_docker.rollback_incidents"]
        INC --> ALERT["Dispatch Critical Rollback Alert -> HTTP 502"]
        ERR["n8n Error Trigger (Workflow-Level)"] --> INC
    end
```

### 2.2 Deployment Lifecycle State Machine (`stateDiagram-v2`)

```mermaid
stateDiagram-v2
    [*] --> queued: POST /webhook/p01/run (ON CONFLICT DO NOTHING)
    queued --> analyzing: Invoke Sub-WF 1
    analyzing --> up_to_date: Digest unchanged
    analyzing --> awaiting_approval: BREAKING_OR_CVE or MINOR_REVIEW
    analyzing --> deploying: SAFE_PATCH (Snapshot + Pin sha256)

    awaiting_approval --> rejected: /webhook/p01/approve (reject)
    awaiting_approval --> approved: /webhook/p01/approve (approve)
    approved --> deploying: Invoke Sub-WF 2 (Snapshot + Pin sha256)

    deploying --> verifying: Target sha256 deployed
    verifying --> deployed: /health HTTP 200 (Probe 1 or 2)
    verifying --> rolling_back: /health HTTP 503 after retries
    rolling_back --> rolled_back: Sub-WF 3 restores pinned sha256 + snapshot + 200 log lines

    up_to_date --> [*]
    rejected --> [*]
    deployed --> [*]
    rolled_back --> [*]
```

---

## 3. $0/Month Bill of Materials

| Component | Implementation / Pinned Image | Purpose | Monthly Cost |
| :--- | :--- | :--- | :--- |
| **Workflow Engine** | `docker.n8n.io/n8nio/n8n:2.49.6` (Community Edition) | Parent coordinator + 3 nested sub-workflows + Wait HITL | `$0.00` |
| **State & Audit Ledger** | `postgres:16.8-alpine` (isolated schema `proj01_docker`) | Fleet inventory, deployment state machine, idempotency, rollback incidents | `$0.00` |
| **Safe Target Fleet Runner** | `proj01-target-runner:1.0.0` (`python:3.12.9-slim-bookworm`) | Isolated sandboxed Docker target, snapshot/deploy/rollback, toggleable `/health`, 200-line logs (`:8101`) | `$0.00` |
| **CVE Intelligence** | Public `https://api.osv.dev/v1/query` | Real-time open-source vulnerability lookups (no API key required) | `$0.00` |
| **Changelog / Registry Diff** | Docker Registry v2 / GitHub Releases API / Runner mirror | Digest comparison & deterministic `BREAKING`/`MIGRATION` scan (LLM omitted: `SKIP_OLLAMA`) | `$0.00` |
| **Operator Alerts & HITL** | Local Mock Webhook Sink (`:8091/webhook/p01`) or Telegram Bot API | HITL approval payloads with inline-button schema & rollback incident alerts | `$0.00` |
| **Total Recurring Cost** | **100% Open-Source Self-Hosted** | **Zero paid SaaS, zero paid API keys, zero LLM tokens** | **`$0.00/mo`** |

---

## 4. Workflow Inventory & Live Links

| Exported Workflow File | Role | Live n8n Workflow ID | Active | Error Workflow |
| :--- | :--- | :---: | :---: | :---: |
| [`workflows/00_parent_fleet_upgrade_coordinator.json`](workflows/00_parent_fleet_upgrade_coordinator.json) | Parent Orchestrator (`/webhook/p01/run`, `/webhook/p01/approve`, Schedule) | `6wb9kfekXT1FQu4r` | `true` | `FCnF9eODxRJ1g3W8` |
| [`workflows/01_sub_digest_changelog_osv_diff.json`](workflows/01_sub_digest_changelog_osv_diff.json) | Sub-WF 1: Registry Digest, Release Notes & Live OSV.dev Diff | `4ZysJtA2yzZ6dmu8` | `true` | `FCnF9eODxRJ1g3W8` |
| [`workflows/02_sub_snapshot_deploy_verify.json`](workflows/02_sub_snapshot_deploy_verify.json) | Sub-WF 2: Pre-Update Snapshot, Digest Pin, Deploy & `/health` Polling | `xLRCgjFjLOl22oB6` | `true` | `FCnF9eODxRJ1g3W8` |
| [`workflows/03_sub_auto_rollback_incident_collector.json`](workflows/03_sub_auto_rollback_incident_collector.json) | Sub-WF 3: 200-Line Log Capture, Pinned `sha256` Rollback & Error Trigger | `FCnF9eODxRJ1g3W8` | `true` | *(Error Trigger)* |

---

## 5. 5-Minute Localhost Quickstart

1. **Clone & configure environment (never commit `.env`):**
   ```bash
   git clone https://github.com/ameer-agent-dev/n8n-01-post-watchtower-docker-updater.git
   cd n8n-01-post-watchtower-docker-updater
   cp .env.example .env
   ```
2. **Ensure shared Docker network exists and start the isolated target runner (`:8101`):**
   ```bash
   docker network create n8n_shared_infra 2>/dev/null || true
   docker compose up -d --build
   curl -s http://localhost:8101/health
   ```
3. **Initialize isolated Postgres schema `proj01_docker` & seed fleet services:**
   ```bash
   docker exec -i shared-postgres psql -U n8n_admin -d n8n_portfolio < sql/schema.sql
   docker exec -i shared-postgres psql -U n8n_admin -d n8n_portfolio < sql/seed_test_data.sql
   ```
4. **Import & activate the 4 workflows in order** (`03` -> `01` -> `02` -> `00`) into n8n (`http://localhost:5678`), bind the Postgres credential (`n8n_portfolio`), and verify `errorWorkflow` points to Sub-WF 3.
5. **Run the automated end-to-end test suite:**
   ```bash
   python tests/run_tests.py
   ```

---

## 6. Verified End-to-End Test Matrix (7 / 7 Passing Live)

Full live execution proof (real HTTP codes, real n8n execution IDs, real OSV.dev CVE payloads, real container log excerpts, and real PostgreSQL row transitions) is recorded in **[`tests/TEST_REPORT.md`](tests/TEST_REPORT.md)**.

| # | Scenario | Target Service | Verified Live Outcome & Execution IDs | Status |
| :---: | :--- | :--- | :--- | :---: |
| 1 | Safe patch update end-to-end deploy + healthcheck pass (live OSV.dev query) | `billing-api` (`1.4.2` → `1.4.3`) | HTTP `200`, `SAFE_PATCH`, `0` live CVEs (`click@8.1.8`), snapshot pinned, `deployed` (Execs `78` / `79` / `80`) | **PASS** |
| 2 | Major/breaking changelog + live OSV.dev CVEs triggers HITL pause & Wait gate | `payments-gateway` (`1.9.0` → `2.0.0`) | HTTP `202`, `BREAKING_OR_CVE`, `10` live CVEs (`requests@2.19.1`), n8n `waiting`, `resume_url` stored (Execs `81` / `82`) | **PASS** |
| 3 | HITL reject via `/webhook/p01/approve` cancels deploy without mutating container | `payments-gateway` | HTTP `200`, resumed Exec `81` → `rejected`, container digest unchanged (`mutated=false`, Exec `83`) | **PASS** |
| 4 | Simulated failing `/health` triggers Sub-WF 3 auto-rollback + 200-line logs | `edge-proxy` (`3.1.0` → `3.1.1`) | HTTP `502`, Sub-WF 3 restored pinned `sha256` + snapshot (`snapshot_restored=true`), `13` log lines in `rollback_incidents.id=1` (Execs `84`–`87`) | **PASS** |
| 5 | Duplicate trigger run (same `idempotency_key`) is idempotently ignored | `billing-api` | HTTP `200` `duplicate_ignored`, Postgres row count remains `1` via `ON CONFLICT DO NOTHING` (Exec `88`) | **PASS** |
| 6 | API validation guards (malformed input & unknown service) | Invalid / unknown | HTTP `400 validation_error` (Exec `89`) & HTTP `404 not_found` (Exec `90`) | **PASS** |
| 7 | HITL approve path (`MINOR_REVIEW` → Wait → Approve → Deployed) | `redis-cache` (`7.2.4` → `7.3.0`) | HTTP `202` → Approve `200` → `deployed` + `healthy` (Execs `91` / `93`) | **PASS** |

---

## 7. Future-Proofing & Security Checklist

- [x] **Zero `:latest` Docker tags** — Pinned `python:3.12.9-slim-bookworm`, `postgres:16.8-alpine`, `docker.n8n.io/n8nio/n8n:2.49.6`, and pinned `requirements.txt` versions.
- [x] **100% Parameterized SQL (`$1, $2, ...`)** — Zero string interpolation in any Postgres node; `NUMERIC(12,2)` used for monetary downtime columns (`estimated_downtime_cost_usd`).
- [x] **Strict Credential Hygiene** — Zero hardcoded tokens or secrets in workflows, code, or git history; `.gitignore` excludes `.env`, `.shared.env`, `*.key`, `*.pem`, `*.sig`.
- [x] **Idempotency Enforced at DB Layer** — `UNIQUE(idempotency_key)` with `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING` prevents duplicate container upgrades across retries.
- [x] **Retry & Fail-Closed Error Routing** — Exponential/bounded `retryOnFail` on external HTTP nodes, structured 4xx/5xx `Respond to Webhook` branches, and workflow-level `Error Trigger` (`Sub-WF 3`).
- [x] **Isolated Sandbox Testing** — All deploy, crash-loop, and rollback tests execute strictly against isolated `proj01-target-runner:8101` and schema `proj01_docker`, never touching host production containers.
