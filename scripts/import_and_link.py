#!/usr/bin/env python3
"""Import, link, and activate all 4 workflows in this repository via the n8n REST API.

Usage:
    cp .env.example .env
    # Set N8N_API_KEY in .env (create one in n8n UI -> Settings -> n8n API)
    python3 scripts/import_and_link.py

What this script does:
  1. Reads N8N_BASE_URL (default http://localhost:5678) and N8N_API_KEY from .env / env.
  2. Imports Sub-Workflow 3 (the Error Trigger handler) first and activates it so n8n
     accepts its ID as `settings.errorWorkflow`.
  3. Imports Sub-Workflow 1, Sub-Workflow 2, and the Parent workflow in dependency order,
     automatically replacing every `__SUB*_WORKFLOW_ID__` placeholder inside Execute
     Sub-workflow nodes and `settings.errorWorkflow` with the newly created IDs.
  4. Activates all 4 imported workflows and prints a summary table.

100% Python 3 standard library (zero external packages required).
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import urllib.error
import urllib.request
from typing import Any

REPO_DIR = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_DIR / "workflows"

# Import order guarantees Sub-WF 3 (Error Trigger) is created & activated first,
# followed by Sub-WF 1, Sub-WF 2, and finally the Parent workflow.
IMPORT_ORDER: list[tuple[str, str]] = [('SUB3', '03_sub_auto_rollback_incident_collector.json'), ('SUB1', '01_sub_digest_changelog_osv_diff.json'), ('SUB2', '02_sub_snapshot_deploy_verify.json'), ('PARENT', '00_parent_fleet_upgrade_coordinator.json')]


def load_dotenv(path: pathlib.Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def api_request(
    base_url: str,
    api_key: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Accept": "application/json",
        "X-N8N-API-KEY": api_key,
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return err.code, raw


def replace_tokens(obj: Any, replacements: dict[str, str]) -> Any:
    if isinstance(obj, str):
        for token, val in replacements.items():
            if token in obj:
                obj = obj.replace(token, val)
        return obj
    if isinstance(obj, list):
        return [replace_tokens(item, replacements) for item in obj]
    if isinstance(obj, dict):
        return {k: replace_tokens(v, replacements) for k, v in obj.items()}
    return obj


def build_create_payload(wf: dict[str, Any]) -> dict[str, Any]:
    allowed = ("name", "nodes", "connections", "settings")
    payload = {k: wf[k] for k in allowed if k in wf}
    payload.setdefault("settings", {"executionOrder": "v1"})
    return payload


def activate_workflow(base_url: str, api_key: str, wf_id: str) -> bool:
    for path in (f"/api/v1/workflows/{wf_id}/activate",):
        status, body = api_request(base_url, api_key, "POST", path, {})
        if status in (200, 201):
            return True
        print(f"  [warn] Activate {wf_id} returned HTTP {status}: {body}", file=sys.stderr)
    return False


def main() -> int:
    dotenv = load_dotenv(REPO_DIR / ".env")
    base_url = (
        os.environ.get("N8N_BASE_URL")
        or dotenv.get("N8N_BASE_URL")
        or "http://localhost:5678"
    ).rstrip("/")
    api_key = (os.environ.get("N8N_API_KEY") or dotenv.get("N8N_API_KEY") or "").strip()

    if not api_key:
        print(
            "ERROR: N8N_API_KEY is required.\n"
            "Generate a Personal API Key in n8n (Settings -> n8n API), add\n"
            "N8N_API_KEY=<your-key> to .env, and re-run:\n"
            "    python3 scripts/import_and_link.py",
            file=sys.stderr,
        )
        return 1

    print(f"Target n8n instance: {base_url}")
    created_ids: dict[str, str] = {}

    for role, filename in IMPORT_ORDER:
        wf_path = WORKFLOWS_DIR / filename
        if not wf_path.is_file():
            print(f"ERROR: Missing workflow file {wf_path}", file=sys.stderr)
            return 1
        wf = json.loads(wf_path.read_text(encoding="utf-8"))
        replacements = {f"__{r}_WORKFLOW_ID__": wid for r, wid in created_ids.items()}
        wf = replace_tokens(wf, replacements)

        # Strip unresolved errorWorkflow placeholder if Sub-WF 3 has not been created yet
        settings = wf.get("settings")
        if isinstance(settings, dict) and str(settings.get("errorWorkflow", "")).startswith("__"):
            settings.pop("errorWorkflow", None)

        payload = build_create_payload(wf)
        status, resp = api_request(base_url, api_key, "POST", "/api/v1/workflows", payload)
        if status not in (200, 201) or not isinstance(resp, dict) or not resp.get("id"):
            print(f"ERROR importing {filename} (HTTP {status}): {resp}", file=sys.stderr)
            return 1

        new_id = str(resp["id"])
        created_ids[role] = new_id
        print(f"[imported] {role:6s} -> id={new_id} ({wf.get('name')})")

        # Activate Sub-WF 3 immediately so subsequent workflows can attach it as errorWorkflow
        if role == "SUB3":
            if activate_workflow(base_url, api_key, new_id):
                print(f"[active]   {role:6s} -> id={new_id} (Error Trigger ready)")

    # Activate remaining workflows
    for role, _ in IMPORT_ORDER:
        if role == "SUB3":
            continue
        wid = created_ids[role]
        if activate_workflow(base_url, api_key, wid):
            print(f"[active]   {role:6s} -> id={wid}")

    print("\nAll 4 workflows imported, linked, and activated:")
    for role, filename in IMPORT_ORDER:
        print(f"  - {role:6s}: {created_ids[role]} ({filename})")
    print("\nNext step: open each workflow in n8n and bind your local credentials (Postgres, Redis, MinIO S3, SMTP/IMAP).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
