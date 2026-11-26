<div align="center">

# n8n Docker Safe Updater

**Safe, gated Docker Compose updates with OSV.dev CVE screening, pre-deploy snapshots, health probes, and automatic rollback.**

[![n8n](https://img.shields.io/badge/n8n-2.49.6-EA4B71?style=for-the-badge&logo=n8n&logoColor=white)](https://n8n.io/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://www.docker.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16.8-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Self-Hosted](https://img.shields.io/badge/$0%2Fmo-Self--Hosted-16A34A?style=for-the-badge)](docker-compose.yml)
[![MIT License](https://img.shields.io/badge/License-MIT-0F172A?style=for-the-badge)](LICENSE)

</div>

## The Problem It Solves

Blind auto-updaters pull new container tags overnight and restart services without checking release notes, breaking migrations, or whether the new image actually starts cleanly. That risk got much louder after the original Watchtower repository was archived, leaving self-hosters looking for a safer replacement in threads like [r/selfhosted: Goodbye containrrr/watchtower](https://www.reddit.com/r/selfhosted/comments/1ppegjw/goodbye_containrrrwatchtower_2135/) and [Watchtower is no longer maintained: alternatives?](https://www.reddit.com/r/selfhosted/comments/1r3rswo/watchtower_is_no_longer_maintained_alternatives/).

This n8n workflow suite updates Docker services in dependency order instead of restarting everything at once. Safe patch updates snapshot and roll forward automatically, risky major releases or breaking changelogs pause for a human approval click, and any failed post-deploy health check triggers an instant rollback to the last pinned image digest.

## How It Works

```mermaid
flowchart TD
    A["Maintenance Schedule or Webhook"] --> B["Load Fleet in Dependency Order"]
    B --> C["Compare Image Digests, Release Notes, and OSV.dev CVEs"]
    C --> D{"Risk Classification"}
    D -->|"Low Risk Patch"| E["Snapshot State and Deploy Pinned Digest"]
    D -->|"Major Version or Breaking Notes"| F["Pause for Human Approval"]
    F -->|"Approved"| E
    F -->|"Rejected"| G["Record Aborted Update"]
    E --> H{"Post-Deploy Health Probes"}
    H -->|"Healthy"| I["Mark Deployment Succeeded"]
    H -->|"Failed or Crash Loop"| J["Roll Back to Pinned Digest and Collect Logs"]
```

- **Digest and CVE screening:** Checks each service for a new OCI digest, parses release notes for breaking-change keywords, and queries OSV.dev for known vulnerabilities before pulling anything.
- **Human gate for risky changes:** Major semver bumps, high-severity CVEs, or migration warnings pause in an n8n Wait state until an operator approves or rejects via webhook.
- **Snapshot before deploy:** Captures the currently running image digest and volume/database checksum before applying the new pinned image.
- **Automatic rollback on failure:** Runs post-deploy health probes and automatically reverts to the prior pinned digest while saving container logs to PostgreSQL if the new release crashes.

## Zero-Cost Stack ($0/month)

| Component | Tool / Image | Role |
| :--- | :--- | :--- |
| Workflow Engine | `docker.n8n.io/n8nio/n8n:2.49.6` | Orchestrates checks, approval gates, deploys, and rollbacks |
| State Ledger | `postgres:16.8-alpine` | Tracks fleet order, deployments, snapshots, and rollback incidents |
| Vulnerability Feed | Public OSV.dev REST API | Screens candidate images for known CVEs at zero cost |
| Notification Sink | Local `./mock-sink` (or Telegram/Discord) | Receives approval requests and rollback alerts |
| Local Test Fleet | `./target-runner` (`python:3.12.9-slim-bookworm`) | Simulates healthy upgrades, breaking releases, and crash-loop rollbacks |

## Quickstart (5 Minutes on Localhost)

```bash
git clone https://github.com/ameer-agent-dev/n8n-docker-safe-updater.git
cd n8n-docker-safe-updater
cp .env.example .env
docker compose up -d --build
```

Open `http://localhost:5678`, complete initial owner setup, create a Personal API Key (`Settings -> n8n API`), add `N8N_API_KEY` to `.env`, and import all four linked workflows in one command:

```bash
python3 scripts/import_and_link.py
```

Bind your local `Postgres` credential (`host=postgres`, `port=5432`, `database=n8n_portfolio`) in n8n and trigger a dry run against `POST http://localhost:5678/webhook/p01/run`.

## Included Workflows & Client Deployment

| Workflow File | Display Name | Trigger | Purpose |
| :--- | :--- | :--- | :--- |
| [`00_parent_fleet_upgrade_coordinator.json`](workflows/00_parent_fleet_upgrade_coordinator.json) | `[Docker Safe Updater] 1. Fleet Coordinator` | Schedule / `POST /webhook/p01/run` & `/approve` | Coordinates ordered service updates and approval resumes |
| [`01_sub_digest_changelog_osv_diff.json`](workflows/01_sub_digest_changelog_osv_diff.json) | `[Docker Safe Updater] 2. Digest & CVE Checker` | Sub-workflow | Compares image digests, release notes, and OSV.dev CVEs |
| [`02_sub_snapshot_deploy_verify.json`](workflows/02_sub_snapshot_deploy_verify.json) | `[Docker Safe Updater] 3. Snapshot & Deploy` | Sub-workflow | Snapshots state, deploys pinned digest, and verifies health |
| [`03_sub_auto_rollback_incident_collector.json`](workflows/03_sub_auto_rollback_incident_collector.json) | `[Docker Safe Updater] 4. Auto-Rollback Handler` | Sub-workflow / Error Trigger | Reverts unhealthy releases and records failure logs |

To deploy for a client on a VPS or n8n Cloud, point `PROJ01_TARGET_RUNNER_URL` at your host deployment agent or Portainer/Docker Socket Proxy endpoint and swap the notification URL in `.env` for Telegram, Discord, or Slack. All database credentials and webhook base URLs are read from environment variables with zero hardcoded secrets.

## Testing & License

End-to-end automated tests live in [`tests/run_tests.py`](tests/run_tests.py), with verified scenario results recorded in [`tests/TEST_REPORT.md`](tests/TEST_REPORT.md). Released under the [MIT License](LICENSE).
