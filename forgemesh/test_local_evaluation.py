"""End-to-end local evaluation against PostgreSQL with fixture Git preparation."""

from __future__ import annotations

import asyncio
import hashlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.integration.conftest import requires_postgres
from tests.support.git_fixtures import fixture_url, init_fixture_repo

from forgemesh.domain.tests import CandidatePatchMetadata
from forgemesh.infrastructure.repository.patch_store import LocalCandidatePatchStore
from forgemesh.interfaces.api.app import create_app
from forgemesh.shared.config import Environment, ForgeMeshSettings

pytestmark = [pytest.mark.integration, requires_postgres]


@pytest.fixture
def e2e_client(migrated_database: str, tmp_path: Path) -> Iterator[TestClient]:
    settings = ForgeMeshSettings(
        environment=Environment.TEST,
        database_url=migrated_database,
        application_name="ForgeMesh E2E",
        workspace_root=tmp_path / "workspaces",
        command_output_max_bytes=4096,
        git_local_fixtures_enabled=True,
        git_remote_host_allowlist="",
        candidate_patch_store_root=tmp_path / "patches",
    )
    application = create_app(settings)
    with TestClient(application) as client:
        yield client


def _create_project(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/api/v1/projects",
        json={"name": f"e2e-{uuid4()}", "description": "local runner e2e"},
        headers={"Idempotency-Key": f"e2e-proj-{uuid4()}"},
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def test_end_to_end_local_evaluation_success(
    e2e_client: TestClient, tmp_path: Path
) -> None:
    repo = tmp_path / "fixture-origin"
    first, _ = init_fixture_repo(repo)
    project = _create_project(e2e_client)
    create_response = e2e_client.post(
        "/api/v1/evaluations",
        json={
            "project_id": project["id"],
            "repository_url": fixture_url(repo),
            "commit_sha": first,
            "baseline_commands": [
                {
                    "argv": [sys.executable, "-c", "print('baseline')"],
                    "timeout_seconds": 5,
                }
            ],
            "test_cases": [
                {
                    "name": "echo_sample",
                    "suite_type": "PASS_TO_PASS",
                    "command": {
                        "argv": [sys.executable, "-c", "print('hello-forgemesh')"],
                        "timeout_seconds": 5,
                    },
                }
            ],
        },
        headers={"Idempotency-Key": f"e2e-eval-{uuid4()}"},
    )
    assert create_response.status_code == 201, create_response.text
    evaluation_id = create_response.json()["id"]

    run_response = e2e_client.post(f"/api/v1/evaluations/{evaluation_id}/run")
    assert run_response.status_code == 200, run_response.text
    payload = run_response.json()
    assert payload["state"] == "COMPLETED"
    assert payload["command_results"]
    assert "hello-forgemesh" in payload["command_results"][0]["stdout"]["text"]


def test_end_to_end_command_failure_marks_failed(
    e2e_client: TestClient, tmp_path: Path
) -> None:
    repo = tmp_path / "fixture-origin-fail"
    first, _ = init_fixture_repo(repo)
    project = _create_project(e2e_client)
    create_response = e2e_client.post(
        "/api/v1/evaluations",
        json={
            "project_id": project["id"],
            "repository_url": fixture_url(repo),
            "commit_sha": first,
            "baseline_commands": [
                {
                    "argv": [sys.executable, "-c", "raise SystemExit(9)"],
                    "timeout_seconds": 5,
                }
            ],
            "test_cases": [],
        },
        headers={"Idempotency-Key": f"e2e-fail-{uuid4()}"},
    )
    assert create_response.status_code == 201, create_response.text
    evaluation_id = create_response.json()["id"]
    run_response = e2e_client.post(f"/api/v1/evaluations/{evaluation_id}/run")
    assert run_response.status_code == 200, run_response.text
    payload = run_response.json()
    assert payload["state"] == "FAILED"
    assert payload["failure"]["category"] == "EXECUTION"


def test_end_to_end_candidate_pipeline_and_report(
    e2e_client: TestClient, tmp_path: Path
) -> None:
    repo = tmp_path / "fixture-origin-pipeline"
    first, _ = init_fixture_repo(repo)
    patch = (
        b"diff --git a/README.md b/README.md\n"
        b"--- a/README.md\n"
        b"+++ b/README.md\n"
        b"@@ -1 +1 @@\n"
        b"-v1\n"
        b"+patched\n"
    )
    metadata = CandidatePatchMetadata(
        sha256=hashlib.sha256(patch).hexdigest(),
        size_bytes=len(patch),
        media_type="text/x-diff",
    )
    application = cast(FastAPI, e2e_client.app)
    settings = cast(ForgeMeshSettings, application.state.settings)
    store = LocalCandidatePatchStore(
        settings.candidate_patch_store_root, max_bytes=settings.git_patch_max_bytes
    )
    asyncio.run(store.put_bytes(metadata, patch))
    project = _create_project(e2e_client)
    response = e2e_client.post(
        "/api/v1/evaluations",
        json={
            "project_id": project["id"],
            "repository_url": fixture_url(repo),
            "commit_sha": first,
            "baseline_commands": [],
            "candidate_patch": {
                "sha256": metadata.sha256,
                "size_bytes": metadata.size_bytes,
                "media_type": metadata.media_type,
            },
            "test_cases": [
                {
                    "name": "becomes patched",
                    "suite_type": "FAIL_TO_PASS",
                    "command": {
                        "argv": [
                            sys.executable,
                            "-c",
                            "from pathlib import Path; raise SystemExit(Path('README.md').read_text().strip() != 'patched')",
                        ],
                        "timeout_seconds": 5,
                    },
                },
                {
                    "name": "readme exists",
                    "suite_type": "PASS_TO_PASS",
                    "command": {
                        "argv": [
                            sys.executable,
                            "-c",
                            "from pathlib import Path; raise SystemExit(not Path('README.md').is_file())",
                        ],
                        "timeout_seconds": 5,
                    },
                },
            ],
        },
    )
    assert response.status_code == 201, response.text
    evaluation_id = response.json()["id"]
    run = e2e_client.post(f"/api/v1/evaluations/{evaluation_id}/run")
    assert run.status_code == 200, run.text
    assert run.json()["state"] == "COMPLETED"
    assert all(
        item["working_directory"] == "." for item in run.json()["command_results"]
    )
    report = e2e_client.get(f"/api/v1/evaluations/{evaluation_id}/report")
    assert report.status_code == 200, report.text
    payload = report.json()
    assert payload["candidate_verdict"] == "PASSED"
    assert [item["verdict"] for item in payload["classifications"]] == [
        "REPAIRED",
        "PRESERVED",
    ]
    assert payload["manifest"]["verified_commit_sha"] == first
    assert payload["manifest"]["patch_sha256"] == metadata.sha256
    assert payload["final_state"] == "COMPLETED"
    references = payload["classifications"][0]
    assert references["baseline_result_id"] != references["target_result_id"]
    assert str(tmp_path) not in report.text
    assert not any(settings.workspace_root.iterdir())
