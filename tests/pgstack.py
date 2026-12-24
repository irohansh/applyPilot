"""Throwaway local Supabase stand-in for tests: Postgres 17 + PostgREST v13
in a podman pod, with Supabase's roles and the real migration applied.

Nothing here touches the real Supabase project."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
POD = "applypilot-test"
PG_IMAGE = "docker.io/library/postgres:17"
REST_IMAGE = "docker.io/postgrest/postgrest:v13.0.8"
REST_PORT = 55434
JWT_SECRET = "applypilot-local-test-jwt-secret-0123456789"
BASE_URL = f"http://127.0.0.1:{REST_PORT}"   # what supabase-py is pointed at

ROLES_SQL = """
do $$ begin
  if not exists (select from pg_roles where rolname = 'anon') then create role anon nologin; end if;
  if not exists (select from pg_roles where rolname = 'authenticated') then create role authenticated nologin; end if;
  if not exists (select from pg_roles where rolname = 'service_role') then create role service_role nologin bypassrls; end if;
  if not exists (select from pg_roles where rolname = 'authenticator') then
    create role authenticator login password 'test' noinherit;
  end if;
end $$;
grant anon, authenticated, service_role to authenticator;
"""


def _jwt(payload: dict) -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    sig = hmac.new(JWT_SECRET.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64(sig)}"


SERVICE_KEY = _jwt({"role": "service_role", "iss": "applypilot-test"})
ANON_KEY = _jwt({"role": "anon", "iss": "applypilot-test"})


class RestPrefixTransport(httpx.HTTPTransport):
    """Supabase serves PostgREST under /rest/v1; a bare PostgREST serves it at /."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        if path.startswith("/rest/v1"):
            request.url = request.url.copy_with(raw_path=(path[len("/rest/v1"):] or "/").encode())
        return super().handle_request(request)


def _podman(*args: str, check: bool = True, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["podman", *args], check=check, capture_output=True, text=True, **kw)


def _psql(sql: str) -> None:
    _podman("exec", "-i", f"{POD}-db", "psql", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-q",
            input=sql)


def _rest_ready() -> bool:
    try:
        return httpx.get(BASE_URL + "/", headers={"Authorization": f"Bearer {SERVICE_KEY}"},
                         timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


def available() -> bool:
    return shutil.which("podman") is not None


def start() -> None:
    if _rest_ready():
        return
    _podman("pod", "rm", "-f", POD, check=False)
    _podman("pod", "create", "--name", POD, "-p", f"127.0.0.1:{REST_PORT}:3000")
    _podman("run", "-d", "--pod", POD, "--name", f"{POD}-db", "-e", "POSTGRES_PASSWORD=test", PG_IMAGE)
    for _ in range(60):
        if _podman("exec", f"{POD}-db", "pg_isready", "-U", "postgres", "-h", "127.0.0.1",
                   check=False).returncode == 0:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("test Postgres did not start")
    _psql(ROLES_SQL)
    for sql in sorted((ROOT / "migrations").glob("*.sql")):
        _psql(sql.read_text())
        _psql(sql.read_text())      # every migration must be safe to re-run
    _podman("run", "-d", "--pod", POD, "--name", f"{POD}-rest",
            "-e", "PGRST_DB_URI=postgres://authenticator:test@127.0.0.1:5432/postgres",
            "-e", "PGRST_DB_SCHEMAS=public", "-e", "PGRST_DB_ANON_ROLE=anon",
            "-e", f"PGRST_JWT_SECRET={JWT_SECRET}", REST_IMAGE)
    for _ in range(60):
        if _rest_ready():
            return
        time.sleep(0.5)
    raise RuntimeError("test PostgREST did not start")


def stop() -> None:
    if os.getenv("APPLYPILOT_KEEP_TEST_DB") != "1":
        _podman("pod", "rm", "-f", POD, check=False)


def wipe() -> None:
    for table in ("outreach", "email_templates", "applications"):
        httpx.delete(f"{BASE_URL}/{table}", params={"id": "not.is.null"},
                     headers={"Authorization": f"Bearer {SERVICE_KEY}"}, timeout=5).raise_for_status()
