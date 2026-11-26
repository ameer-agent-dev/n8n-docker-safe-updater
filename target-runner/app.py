import copy
import datetime as dt
import hashlib
import os
import threading
import uuid
from collections import deque
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

PORT = int(os.environ.get("PORT", "8101"))

app = FastAPI(
    title="Safe Docker Target Fleet Runner & Healthcheck Simulator",
    version="1.0.0",
)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


INITIAL_SERVICES: dict[str, dict[str, Any]] = {
    "redis-cache": {
        "service_name": "redis-cache",
        "image_repo": "acme/redis-cache",
        "running_tag": "7.2.4",
        "running_digest": "sha256:1111111111111111111111111111111111111111111111111111111111117240",
        "healthy": True,
        "fail_on_next_deploy": False,
        "failure_reason": "",
        "snapshots": {},
        "deploy_history": [],
    },
    "billing-api": {
        "service_name": "billing-api",
        "image_repo": "acme/billing-api",
        "running_tag": "1.4.2",
        "running_digest": "sha256:2222222222222222222222222222222222222222222222222222222222221420",
        "healthy": True,
        "fail_on_next_deploy": False,
        "failure_reason": "",
        "snapshots": {},
        "deploy_history": [],
    },
    "payments-gateway": {
        "service_name": "payments-gateway",
        "image_repo": "acme/payments-gateway",
        "running_tag": "1.9.0",
        "running_digest": "sha256:3333333333333333333333333333333333333333333333333333333333331900",
        "healthy": True,
        "fail_on_next_deploy": False,
        "failure_reason": "",
        "snapshots": {},
        "deploy_history": [],
    },
    "edge-proxy": {
        "service_name": "edge-proxy",
        "image_repo": "acme/edge-proxy",
        "running_tag": "3.1.0",
        "running_digest": "sha256:4444444444444444444444444444444444444444444444444444444444443100",
        "healthy": True,
        "fail_on_next_deploy": False,
        "failure_reason": "",
        "snapshots": {},
        "deploy_history": [],
    },
}

REGISTRY_MANIFESTS: dict[tuple[str, str], dict[str, Any]] = {
    ("acme/redis-cache", "7.2.4"): {
        "digest": "sha256:1111111111111111111111111111111111111111111111111111111111117240",
        "size": 41287680,
    },
    ("acme/redis-cache", "7.3.0"): {
        "digest": "sha256:1111111111111111111111111111111111111111111111111111111111117300",
        "size": 42104832,
    },
    ("acme/billing-api", "1.4.2"): {
        "digest": "sha256:2222222222222222222222222222222222222222222222222222222222221420",
        "size": 84120576,
    },
    ("acme/billing-api", "1.4.3"): {
        "digest": "sha256:2222222222222222222222222222222222222222222222222222222222221430",
        "size": 84129120,
    },
    ("acme/payments-gateway", "1.9.0"): {
        "digest": "sha256:3333333333333333333333333333333333333333333333333333333333331900",
        "size": 109451264,
    },
    ("acme/payments-gateway", "2.0.0"): {
        "digest": "sha256:3333333333333333333333333333333333333333333333333333333333332000",
        "size": 118902784,
    },
    ("acme/edge-proxy", "3.1.0"): {
        "digest": "sha256:4444444444444444444444444444444444444444444444444444444444443100",
        "size": 31802368,
    },
    ("acme/edge-proxy", "3.1.1"): {
        "digest": "sha256:4444444444444444444444444444444444444444444444444444444444443110",
        "size": 31814656,
    },
}

RELEASE_NOTES: dict[tuple[str, str], dict[str, Any]] = {
    ("acme/redis-cache", "7.3.0"): {
        "tag_name": "v7.3.0",
        "name": "Redis Cache 7.3.0 Minor Release",
        "body": (
            "## What's Changed\n"
            "- Added active memory defragmentation metrics endpoint.\n"
            "- Improved eviction latency under burst load.\n"
            "- Fully backward compatible with 7.2.x RDB/AOF snapshots."
        ),
    },
    ("acme/billing-api", "1.4.3"): {
        "tag_name": "v1.4.3",
        "name": "Billing API 1.4.3 Patch Release",
        "body": (
            "## Bug Fixes\n"
            "- Fixed pagination offset edge case on monthly invoice export.\n"
            "- Improved PostgreSQL connection pool idle timeout handling.\n"
            "- Zero schema changes or configuration changes required."
        ),
    },
    ("acme/payments-gateway", "2.0.0"): {
        "tag_name": "v2.0.0",
        "name": "Payments Gateway 2.0.0 Major Release",
        "body": (
            "## BREAKING CHANGE & MIGRATION NOTICE\n"
            "- BREAKING CHANGE: Removes legacy HMAC-SHA1 webhook header parser.\n"
            "- MIGRATION REQUIRED: Run `payments-ctl migrate --ledger-v2` before boot.\n"
            "- Drops deprecated `/v1/charge` endpoint; clients must target `/v2/intents`."
        ),
    },
    ("acme/edge-proxy", "3.1.1"): {
        "tag_name": "v3.1.1",
        "name": "Edge Proxy 3.1.1 Patch Release",
        "body": (
            "## Maintenance Patch\n"
            "- Tightened upstream keepalive timeout and TLS 1.3 session ticket rotation.\n"
            "- Reduced idle worker memory footprint by 8%."
        ),
    },
}

STATE_LOCK = threading.RLock()
SERVICES: dict[str, dict[str, Any]] = {}
SERVICE_LOGS: dict[str, deque[str]] = {}


def _append_log(service_name: str, level: str, message: str) -> None:
    with STATE_LOCK:
        buf = SERVICE_LOGS.setdefault(service_name, deque(maxlen=500))
        buf.append(f"{_now_iso()} [{level}] [{service_name}] {message}")


def _reset_state() -> None:
    with STATE_LOCK:
        SERVICES.clear()
        SERVICE_LOGS.clear()
        for name, cfg in INITIAL_SERVICES.items():
            SERVICES[name] = copy.deepcopy(cfg)
            SERVICE_LOGS[name] = deque(maxlen=500)
            _append_log(
                name,
                "INFO",
                f"Container booted image={cfg['image_repo']}:{cfg['running_tag']} digest={cfg['running_digest']}",
            )
            _append_log(name, "INFO", "Healthcheck listener bound on /health (status=healthy)")


_reset_state()


class ToggleHealthRequest(BaseModel):
    healthy: bool | None = None
    fail_on_next_deploy: bool | None = None
    failure_reason: str = Field(default="Simulated CrashLoopBackOff: /health probe failed")


class SnapshotRequest(BaseModel):
    pinned_digest: str | None = None
    from_tag: str | None = None
    deployment_id: int | None = None


class DeployRequest(BaseModel):
    target_digest: str
    target_tag: str
    deployment_id: int | None = None


class RollbackRequest(BaseModel):
    pinned_digest: str
    from_tag: str
    snapshot_id: str | None = None
    reason: str = Field(default="Automated rollback triggered after healthcheck failure")


def _get_service_or_404(service_name: str) -> dict[str, Any]:
    svc = SERVICES.get(service_name)
    if not svc:
        raise HTTPException(status_code=404, detail=f"Unknown service: {service_name}")
    return svc


@app.get("/health")
def runner_health() -> dict[str, Any]:
    with STATE_LOCK:
        managed = list(SERVICES.keys())
    return {
        "status": "ok",
        "service": "proj01-target-runner",
        "port": PORT,
        "managed_services": managed,
        "timestamp": _now_iso(),
    }


@app.get("/services")
def list_services() -> dict[str, Any]:
    with STATE_LOCK:
        return {
            "count": len(SERVICES),
            "services": [
                {
                    "service_name": s["service_name"],
                    "image_repo": s["image_repo"],
                    "running_tag": s["running_tag"],
                    "running_digest": s["running_digest"],
                    "healthy": s["healthy"],
                    "fail_on_next_deploy": s["fail_on_next_deploy"],
                    "snapshot_count": len(s["snapshots"]),
                    "log_count": len(SERVICE_LOGS.get(s["service_name"], [])),
                }
                for s in SERVICES.values()
            ],
        }


@app.get("/services/{service_name}/status")
def service_status(service_name: str) -> dict[str, Any]:
    with STATE_LOCK:
        svc = _get_service_or_404(service_name)
        return {
            "service_name": svc["service_name"],
            "image_repo": svc["image_repo"],
            "running_tag": svc["running_tag"],
            "running_digest": svc["running_digest"],
            "healthy": svc["healthy"],
            "fail_on_next_deploy": svc["fail_on_next_deploy"],
            "failure_reason": svc["failure_reason"],
            "snapshots": copy.deepcopy(list(svc["snapshots"].values())),
            "deploy_history": copy.deepcopy(svc["deploy_history"][-10:]),
        }


@app.get("/services/{service_name}/health")
def service_health(service_name: str) -> JSONResponse:
    with STATE_LOCK:
        svc = _get_service_or_404(service_name)
        if svc["healthy"]:
            _append_log(
                service_name,
                "INFO",
                f"GET /health -> 200 OK (tag={svc['running_tag']}, digest={svc['running_digest'][:19]}...)",
            )
            return JSONResponse(
                status_code=200,
                content={
                    "status": "healthy",
                    "service_name": service_name,
                    "running_tag": svc["running_tag"],
                    "running_digest": svc["running_digest"],
                    "checked_at": _now_iso(),
                },
            )

        reason = svc["failure_reason"] or "CrashLoopBackOff: worker process exited with code 139"
        _append_log(service_name, "ERROR", f"GET /health -> 503 UNHEALTHY: {reason}")
        _append_log(
            service_name,
            "ERROR",
            f"CrashLoopBackOff detected on {svc['image_repo']}@{svc['running_digest']} (exit_code=139)",
        )
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "crash_loop": True,
                "service_name": service_name,
                "running_tag": svc["running_tag"],
                "running_digest": svc["running_digest"],
                "error": reason,
                "checked_at": _now_iso(),
            },
        )


@app.post("/services/{service_name}/toggle-health")
def toggle_health(service_name: str, req: ToggleHealthRequest) -> dict[str, Any]:
    with STATE_LOCK:
        svc = _get_service_or_404(service_name)
        if req.healthy is not None:
            svc["healthy"] = req.healthy
        if req.fail_on_next_deploy is not None:
            svc["fail_on_next_deploy"] = req.fail_on_next_deploy
        svc["failure_reason"] = req.failure_reason
        _append_log(
            service_name,
            "WARN",
            f"Health simulation updated: healthy={svc['healthy']} fail_on_next_deploy={svc['fail_on_next_deploy']}",
        )
        return {
            "ok": True,
            "service_name": service_name,
            "healthy": svc["healthy"],
            "fail_on_next_deploy": svc["fail_on_next_deploy"],
            "failure_reason": svc["failure_reason"],
        }


@app.get("/registry/{repo:path}/manifests/{tag}")
def registry_manifest(repo: str, tag: str) -> dict[str, Any]:
    known = REGISTRY_MANIFESTS.get((repo, tag))
    if known:
        digest = known["digest"]
        size = known["size"]
    else:
        digest = "sha256:" + hashlib.sha256(f"{repo}:{tag}".encode("utf-8")).hexdigest()
        size = 52428800
    return {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "repo": repo,
        "tag": tag,
        "digest": digest,
        "size": size,
        "fetched_at": _now_iso(),
    }


@app.get("/releases/{repo:path}")
def release_notes(
    repo: str,
    from_tag: str = Query(default=""),
    to_tag: str = Query(default=""),
) -> dict[str, Any]:
    entry = RELEASE_NOTES.get((repo, to_tag))
    if not entry:
        entry = {
            "tag_name": f"v{to_tag}" if to_tag else "v0.0.0",
            "name": f"{repo} {to_tag} Release",
            "body": f"Maintenance update from {from_tag} to {to_tag}. No breaking changes listed.",
        }
    return {
        "repo": repo,
        "from_tag": from_tag,
        "to_tag": to_tag,
        "tag_name": entry["tag_name"],
        "name": entry["name"],
        "body": entry["body"],
        "published_at": _now_iso(),
    }


@app.post("/services/{service_name}/snapshot")
def create_snapshot(service_name: str, req: SnapshotRequest) -> dict[str, Any]:
    with STATE_LOCK:
        svc = _get_service_or_404(service_name)
        snap_id = f"snap-{service_name}-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        pinned = req.pinned_digest or svc["running_digest"]
        tag = req.from_tag or svc["running_tag"]
        volume_sha = hashlib.sha256(f"{snap_id}:{pinned}".encode("utf-8")).hexdigest()
        snap = {
            "snapshot_id": snap_id,
            "service_name": service_name,
            "pinned_digest": pinned,
            "pinned_tag": tag,
            "volume_checksum": f"sha256:{volume_sha}",
            "deployment_id": req.deployment_id,
            "created_at": _now_iso(),
        }
        svc["snapshots"][snap_id] = snap
        _append_log(
            service_name,
            "INFO",
            f"Pre-update snapshot created: {snap_id} pinned_digest={pinned} volume_checksum={snap['volume_checksum'][:22]}...",
        )
        return {"ok": True, **snap}


@app.post("/services/{service_name}/deploy")
def deploy_service(service_name: str, req: DeployRequest) -> dict[str, Any]:
    with STATE_LOCK:
        svc = _get_service_or_404(service_name)
        prev_digest = svc["running_digest"]
        prev_tag = svc["running_tag"]

        svc["running_digest"] = req.target_digest
        svc["running_tag"] = req.target_tag
        _append_log(
            service_name,
            "INFO",
            f"Deploying pinned image {svc['image_repo']}:{req.target_tag}@{req.target_digest} (prev={prev_tag}@{prev_digest[:19]}...)",
        )

        if svc["fail_on_next_deploy"]:
            svc["healthy"] = False
            svc["fail_on_next_deploy"] = False
            reason = svc["failure_reason"] or "CrashLoopBackOff: failed TLS config reload after upgrade"
            _append_log(service_name, "ERROR", f"Startup initialization failed: {reason}")
            _append_log(service_name, "ERROR", "Traceback (most recent call last): worker.py line 142 in bootstrap_tls()")
            _append_log(service_name, "ERROR", "RuntimeError: Incompatible upstream config directive on new image")
            _append_log(service_name, "ERROR", "Container entered CrashLoopBackOff (restart_count=3)")
        else:
            _append_log(
                service_name,
                "INFO",
                f"Container started cleanly on {svc['image_repo']}:{req.target_tag} (healthy={svc['healthy']})",
            )

        event = {
            "action": "deploy",
            "deployment_id": req.deployment_id,
            "previous_digest": prev_digest,
            "active_digest": svc["running_digest"],
            "active_tag": svc["running_tag"],
            "healthy": svc["healthy"],
            "timestamp": _now_iso(),
        }
        svc["deploy_history"].append(event)
        return {"ok": True, "service_name": service_name, **event}


@app.get("/services/{service_name}/logs")
def get_service_logs(service_name: str, tail: int = Query(default=200, ge=1, le=500)) -> dict[str, Any]:
    with STATE_LOCK:
        _get_service_or_404(service_name)
        lines = list(SERVICE_LOGS.get(service_name, []))[-tail:]
    return {
        "service_name": service_name,
        "tail": tail,
        "line_count": len(lines),
        "logs": "\n".join(lines),
        "captured_at": _now_iso(),
    }


@app.post("/services/{service_name}/rollback")
def rollback_service(service_name: str, req: RollbackRequest) -> dict[str, Any]:
    with STATE_LOCK:
        svc = _get_service_or_404(service_name)
        failed_digest = svc["running_digest"]
        snap_restored = bool(req.snapshot_id and req.snapshot_id in svc["snapshots"])

        svc["running_digest"] = req.pinned_digest
        svc["running_tag"] = req.from_tag
        svc["healthy"] = True
        svc["fail_on_next_deploy"] = False
        svc["failure_reason"] = ""

        _append_log(
            service_name,
            "WARN",
            f"ROLLBACK EXECUTED: reason='{req.reason}' failed_digest={failed_digest[:19]}... -> restored={req.pinned_digest[:19]}...",
        )
        if snap_restored:
            _append_log(service_name, "INFO", f"Volume/DB snapshot restored successfully: {req.snapshot_id}")
        _append_log(service_name, "INFO", f"Container recovered on {svc['image_repo']}:{req.from_tag} (status=healthy)")

        event = {
            "action": "rollback",
            "failed_digest": failed_digest,
            "restored_digest": svc["running_digest"],
            "restored_tag": svc["running_tag"],
            "snapshot_id": req.snapshot_id,
            "snapshot_restored": snap_restored,
            "healthy": svc["healthy"],
            "timestamp": _now_iso(),
        }
        svc["deploy_history"].append(event)
        return {"ok": True, "service_name": service_name, **event}


@app.post("/admin/reset")
def admin_reset() -> dict[str, Any]:
    with STATE_LOCK:
        _reset_state()
        names = list(SERVICES.keys())
    return {
        "ok": True,
        "reset_services": names,
        "timestamp": _now_iso(),
    }
