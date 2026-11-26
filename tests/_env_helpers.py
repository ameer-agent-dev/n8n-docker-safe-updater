"""Cross-platform Docker, PostgreSQL, Redis, and S3 (SigV4) helpers for local E2E tests.

Uses native `docker` on PATH (Linux, macOS, Windows Docker Desktop), falling back to default
WSL only on Windows if `docker` is absent from PATH. Never hardcodes any WSL distribution
name or workstation-specific `external env` path.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

REPO_DIR = pathlib.Path(__file__).resolve().parent.parent


def load_dotenv(path: pathlib.Path | None = None) -> dict[str, str]:
    target = path or (REPO_DIR / ".env")
    values: dict[str, str] = {}
    if not target.is_file():
        return values
    for raw in target.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def get_env(name: str, default: str = "") -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    return load_dotenv().get(name, default).strip() or default


def docker_prefix() -> list[str]:
    if shutil.which("docker"):
        return ["docker"]
    if sys.platform == "win32" and shutil.which("wsl"):
        distro = get_env("WSL_DISTRO")
        return (["wsl", "-d", distro, "--", "docker"] if distro else ["wsl", "--", "docker"])
    raise RuntimeError("Docker CLI not found on PATH. Install Docker Engine or Docker Desktop.")


def run_docker(
    args: list[str],
    *,
    stdin_text: str | None = None,
    stdin_bytes: bytes | None = None,
) -> subprocess.CompletedProcess:
    cmd = docker_prefix() + args
    if stdin_bytes is not None:
        return subprocess.run(cmd, input=stdin_bytes, capture_output=True, check=False)
    return subprocess.run(cmd, input=stdin_text, text=True, capture_output=True, check=False)


def postgres_container(default: str) -> str:
    return get_env("POSTGRES_CONTAINER", default)


def redis_container(default: str) -> str:
    return get_env("REDIS_CONTAINER", default)


def psql_exec(
    sql: str,
    *,
    default_container: str,
    db: str | None = None,
    tuples_only: bool = True,
) -> str:
    container = postgres_container(default_container)
    user = get_env("POSTGRES_USER", "n8n_admin")
    target_db = db or get_env("POSTGRES_DB", "n8n_portfolio")
    if target_db == "n8n_app":
        target_db = get_env("N8N_DB_NAME", get_env("POSTGRES_DB", "n8n_portfolio"))
    flags = ["-U", user, "-d", target_db, "-v", "ON_ERROR_STOP=1"]
    if tuples_only:
        flags.extend(["-t", "-A"])
    proc = run_docker(["exec", "-i", container, "psql", *flags], stdin_text=sql)
    if proc.returncode != 0:
        raise RuntimeError(f"psql failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()}")
    return (proc.stdout or "").strip()


def psql_json(sql: str, *, default_container: str, db: str | None = None) -> list[dict[str, Any]]:
    wrapped = f"SELECT COALESCE(json_agg(t), '[]'::json)::text FROM ({sql.strip().rstrip(';')}) t;"
    out = psql_exec(wrapped, default_container=default_container, db=db, tuples_only=True)
    return json.loads(out) if out else []


def redis_cli(*args: str, default_container: str) -> str:
    container = redis_container(default_container)
    pw = get_env("REDIS_PASSWORD")
    exec_args = ["exec"]
    if pw:
        exec_args.extend(["-e", f"REDISCLI_AUTH={pw}"])
    exec_args.extend([container, "redis-cli", "--no-auth-warning", *args])
    proc = run_docker(exec_args)
    if proc.returncode != 0:
        raise RuntimeError(f"redis-cli failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()}")
    return (proc.stdout or "").strip()


def _sigv4_sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def s3_head_object(bucket: str, key: str) -> tuple[bool, int]:
    """Perform an authenticated AWS SigV4 HTTP HEAD check against MinIO / S3."""
    endpoint = get_env("MINIO_API_URL", "http://localhost:9000").rstrip("/")
    access_key = get_env("MINIO_ROOT_USER", "minioadmin")
    secret_key = get_env("MINIO_ROOT_PASSWORD", "change-me-local-minio-password")
    region = get_env("S3_REGION", "us-east-1")

    parsed = urllib.parse.urlparse(endpoint)
    host = parsed.netloc
    encoded_key = "/".join(urllib.parse.quote(seg, safe="-_.~") for seg in key.lstrip("/").split("/"))
    canonical_uri = f"/{bucket}/{encoded_key}"
    url = f"{endpoint}{canonical_uri}"

    now = dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(b"").hexdigest()

    canonical_headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join([
        "HEAD",
        canonical_uri,
        "",
        canonical_headers,
        signed_headers,
        payload_hash,
    ])
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        credential_scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    k_date = _sigv4_sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _sigv4_sign(k_date, region)
    k_service = _sigv4_sign(k_region, "s3")
    k_signing = _sigv4_sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    req = urllib.request.Request(
        url,
        method="HEAD",
        headers={
            "Host": host,
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
            "Authorization": auth_header,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            size = int(resp.headers.get("Content-Length", "0") or "0")
            return resp.status == 200, size
    except urllib.error.HTTPError:
        return False, 0
