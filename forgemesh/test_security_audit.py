"""Hardened-mode authentication and durable audit integration tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from tests.integration.conftest import requires_postgres

from forgemesh.infrastructure.persistence.models import AuditEventModel
from forgemesh.interfaces.api.app import create_app
from forgemesh.shared.config import (
    AuthenticationMode,
    Environment,
    ForgeMeshSettings,
)

pytestmark = [pytest.mark.integration, requires_postgres]

READER_TOKEN = "reader-integration-token-with-32-characters"
OPERATOR_TOKEN = "operator-integration-token-with-32-characters"


@pytest.fixture
def hardened_client(migrated_database: str) -> Iterator[TestClient]:
    settings = ForgeMeshSettings(
        environment=Environment.TEST,
        database_url=migrated_database,
        authentication_mode=AuthenticationMode.STATIC_BEARER,
        authentication_credentials=SecretStr(
            f"audit-reader:reader:{READER_TOKEN},"
            f"audit-operator:operator:{OPERATOR_TOKEN}"
        ),
    )
    with TestClient(create_app(settings)) as client:
        yield client


def _authorization(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_sensitive_evaluation_access_is_durably_audited(
    hardened_client: TestClient,
    async_engine: AsyncEngine,
) -> None:
    project_response = hardened_client.post(
        "/api/v1/projects",
        headers=_authorization(OPERATOR_TOKEN),
        json={"name": "Audit Owner"},
    )
    assert project_response.status_code == 201
    project_id = project_response.json()["id"]

    denied = hardened_client.post(
        "/api/v1/evaluations",
        headers=_authorization(READER_TOKEN),
        json={
            "project_id": project_id,
            "repository_url": "https://example.com/org/repo.git",
            "commit_sha": "a" * 40,
            "baseline_commands": [{"argv": ["python", "-V"], "timeout_seconds": 10}],
            "test_cases": [],
        },
    )
    assert denied.status_code == 403

    request_id = "security-audit-submit-1"
    created = hardened_client.post(
        "/api/v1/evaluations",
        headers={
            **_authorization(OPERATOR_TOKEN),
            "X-Request-ID": request_id,
        },
        json={
            "project_id": project_id,
            "repository_url": "https://example.com/org/repo.git",
            "commit_sha": "a" * 40,
            "baseline_commands": [{"argv": ["python", "-V"], "timeout_seconds": 10}],
            "test_cases": [],
        },
    )
    assert created.status_code == 201, created.text
    evaluation_id = created.json()["id"]

    retrieved = hardened_client.get(
        f"/api/v1/evaluations/{evaluation_id}",
        headers=_authorization(READER_TOKEN),
    )
    assert retrieved.status_code == 200

    async with AsyncSession(async_engine) as session:
        result = await session.execute(
            select(AuditEventModel).order_by(AuditEventModel.occurred_at)
        )
        events = result.scalars().all()

    assert [event.action for event in events] == [
        "evaluation.submit",
        "evaluation.results.read",
    ]
    assert events[0].actor_subject == "audit-operator"
    assert events[0].request_id == request_id
    assert events[0].context_json == {"project_id": project_id}
    assert events[1].actor_subject == "audit-reader"
    assert str(events[1].resource_id) == evaluation_id
