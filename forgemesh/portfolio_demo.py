"""Run the ForgeMesh portfolio evaluation against ephemeral infrastructure."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final, cast
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer

from forgemesh.domain.tests import CandidatePatchMetadata
from forgemesh.infrastructure.repository.patch_store import LocalCandidatePatchStore
from forgemesh.interfaces.api.app import create_app
from forgemesh.shared.config import (
    AuthenticationMode,
    Environment,
    ForgeMeshSettings,
    clear_settings_cache,
)

REPOSITORY_ROOT: Final[Path] = Path(__file__).resolve().parents[1]


def _run_git(arguments: list[str], *, directory: Path) -> str:
    environment = os.environ.copy()
    environment.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    completed = subprocess.run(
        ["git", *arguments],
        cwd=directory,
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    return completed.stdout.strip()


def _create_fixture_repository(path: Path) -> str:
    path.mkdir(parents=True)
    _run_git(["init", "--quiet"], directory=path)
    _run_git(["config", "user.email", "portfolio@forgemesh.test"], directory=path)
    _run_git(["config", "user.name", "ForgeMesh Portfolio"], directory=path)
    (path / "result.txt").write_text("broken\n", encoding="utf-8")
    _run_git(["add", "result.txt"], directory=path)
    _run_git(["commit", "--quiet", "-m", "portfolio fixture"], directory=path)
    return _run_git(["rev-parse", "HEAD"], directory=path)


def _asyncpg_url(container_url: str) -> str:
    for prefix in (
        "postgresql+psycopg2://",
        "postgresql+psycopg://",
        "postgresql://",
    ):
        if container_url.startswith(prefix):
            return "postgresql+asyncpg://" + container_url.removeprefix(prefix)
    msg = "PostgreSQL container returned an unsupported connection URL"
    raise RuntimeError(msg)


def _migrate(database_url: str) -> None:
    configuration = Config(str(REPOSITORY_ROOT / "alembic.ini"))
    previous = os.environ.get("FORGEMESH_DATABASE_URL")
    os.environ["FORGEMESH_DATABASE_URL"] = database_url
    clear_settings_cache()
    try:
        command.upgrade(configuration, "head")
    finally:
        if previous is None:
            os.environ.pop("FORGEMESH_DATABASE_URL", None)
        else:
            os.environ["FORGEMESH_DATABASE_URL"] = previous
        clear_settings_cache()


def _expect(response: Any, status_code: int) -> dict[str, Any]:
    if response.status_code != status_code:
        msg = f"API returned HTTP {response.status_code}: {response.text}"
        raise RuntimeError(msg)
    return cast(dict[str, Any], response.json())


async def _audit_event_count(database_url: str) -> int:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            value = await connection.scalar(text("SELECT count(*) FROM audit_events"))
            return int(value or 0)
    finally:
        await engine.dispose()


def _run_demo(database_url: str, demo_root: Path) -> dict[str, Any]:
    repository = demo_root / "repository"
    commit_sha = _create_fixture_repository(repository)
    patch = (
        b"diff --git a/result.txt b/result.txt\n"
        b"--- a/result.txt\n"
        b"+++ b/result.txt\n"
        b"@@ -1 +1 @@\n"
        b"-broken\n"
        b"+fixed\n"
    )
    patch_metadata = CandidatePatchMetadata(
        sha256=hashlib.sha256(patch).hexdigest(),
        size_bytes=len(patch),
        media_type="text/x-diff",
    )
    token = secrets.token_urlsafe(32)
    settings = ForgeMeshSettings(
        environment=Environment.TEST,
        database_url=database_url,
        application_name="ForgeMesh Portfolio Demo",
        authentication_mode=AuthenticationMode.STATIC_BEARER,
        authentication_credentials=SecretStr(f"portfolio:operator:{token}"),
        workspace_root=demo_root / "workspaces",
        candidate_patch_store_root=demo_root / "patches",
        git_local_fixtures_enabled=True,
        git_fixture_root=demo_root,
    )
    store = LocalCandidatePatchStore(
        settings.candidate_patch_store_root,
        max_bytes=settings.git_patch_max_bytes,
    )
    asyncio.run(store.put_bytes(patch_metadata, patch))
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(create_app(settings)) as client:
        project = _expect(
            client.post(
                "/api/v1/projects",
                headers={**headers, "Idempotency-Key": f"demo-project-{uuid4()}"},
                json={
                    "name": "ForgeMesh Portfolio Demo",
                    "description": "Ephemeral end-to-end candidate evaluation",
                },
            ),
            201,
        )
        evaluation = _expect(
            client.post(
                "/api/v1/evaluations",
                headers={**headers, "Idempotency-Key": f"demo-evaluation-{uuid4()}"},
                json={
                    "project_id": project["id"],
                    "repository_url": "fixture://repository",
                    "commit_sha": commit_sha,
                    "baseline_commands": [],
                    "candidate_patch": {
                        "sha256": patch_metadata.sha256,
                        "size_bytes": patch_metadata.size_bytes,
                        "media_type": patch_metadata.media_type,
                    },
                    "test_cases": [
                        {
                            "name": "candidate repairs result",
                            "suite_type": "FAIL_TO_PASS",
                            "command": {
                                "argv": [
                                    sys.executable,
                                    "-c",
                                    "from pathlib import Path; raise SystemExit(Path('result.txt').read_text().strip() != 'fixed')",
                                ],
                                "timeout_seconds": 10,
                            },
                        },
                        {
                            "name": "repository remains readable",
                            "suite_type": "PASS_TO_PASS",
                            "command": {
                                "argv": [
                                    sys.executable,
                                    "-c",
                                    "from pathlib import Path; raise SystemExit(not Path('result.txt').is_file())",
                                ],
                                "timeout_seconds": 10,
                            },
                        },
                    ],
                },
            ),
            201,
        )
        completed = _expect(
            client.post(
                f"/api/v1/evaluations/{evaluation['id']}/run",
                headers=headers,
            ),
            200,
        )
        report = _expect(
            client.get(
                f"/api/v1/evaluations/{evaluation['id']}/report",
                headers=headers,
            ),
            200,
        )

    return {
        "project_id": project["id"],
        "evaluation_id": evaluation["id"],
        "final_state": completed["state"],
        "candidate_verdict": report["candidate_verdict"],
        "classifications": [
            {
                "name": item["name"],
                "verdict": item["verdict"],
            }
            for item in report["classifications"]
        ],
        "verified_commit_sha": report["manifest"]["verified_commit_sha"],
        "patch_sha256": report["manifest"]["patch_sha256"],
        "audit_event_count": asyncio.run(_audit_event_count(database_url)),
    }


def main() -> None:
    print("Starting ephemeral PostgreSQL and ForgeMesh portfolio demo...")
    with (
        TemporaryDirectory(prefix="forgemesh-portfolio-") as temporary,
        PostgresContainer("postgres:16.6-alpine") as postgres,
    ):
        database_url = _asyncpg_url(postgres.get_connection_url())
        _migrate(database_url)
        result = _run_demo(database_url, Path(temporary))
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["final_state"] != "COMPLETED":
        raise RuntimeError("Portfolio evaluation did not complete")
    if result["candidate_verdict"] != "PASSED":
        raise RuntimeError("Portfolio candidate did not pass")
    print("ForgeMesh portfolio demo completed successfully.")


if __name__ == "__main__":
    main()
