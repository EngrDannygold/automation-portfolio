"""Concurrent idempotency integration tests against real PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from tests.integration.conftest import requires_postgres

from forgemesh.application.errors import IdempotencyConflictError
from forgemesh.application.evaluations import (
    CommandInput,
    CreateEvaluationCommand,
    EvaluationService,
)
from forgemesh.application.evaluations import (
    TestCaseInput as CaseInput,
)
from forgemesh.application.projects import CreateProjectCommand, ProjectService
from forgemesh.application.protocols import UnitOfWork
from forgemesh.domain.projects import Project
from forgemesh.domain.tests import TestSuiteType as SuiteType
from forgemesh.infrastructure.persistence.database import Database
from forgemesh.infrastructure.persistence.models import (
    EvaluationModel,
    IdempotencyKeyModel,
    ProjectModel,
)
from forgemesh.infrastructure.persistence.transactions import SqlAlchemyUnitOfWork

pytestmark = [pytest.mark.integration, requires_postgres]


def _uow_factory(database: Database) -> Callable[[], UnitOfWork]:
    def factory() -> UnitOfWork:
        return cast(UnitOfWork, SqlAlchemyUnitOfWork(database.session_factory))

    return factory


async def _counts(database: Database) -> tuple[int, int, int]:
    async with database.session() as session:
        projects = await session.scalar(select(func.count()).select_from(ProjectModel))
        evaluations = await session.scalar(
            select(func.count()).select_from(EvaluationModel)
        )
        keys = await session.scalar(
            select(func.count()).select_from(IdempotencyKeyModel)
        )
    return int(projects or 0), int(evaluations or 0), int(keys or 0)


async def test_concurrent_identical_project_creates_share_one_resource(
    database: Database,
) -> None:
    service = ProjectService(_uow_factory(database))
    key = f"proj-concurrent-{uuid4()}"

    async def create() -> Project:
        return await service.create_project(
            CreateProjectCommand(
                name="Concurrent Project",
                description="same body",
                idempotency_key=key,
            )
        )

    first, second = await asyncio.gather(create(), create())
    assert first.id == second.id

    project_count, _evaluation_count, key_count = await _counts(database)
    assert project_count == 1
    assert key_count == 1


async def test_concurrent_project_creates_same_key_different_body_conflict(
    database: Database,
) -> None:
    service = ProjectService(_uow_factory(database))
    key = f"proj-conflict-{uuid4()}"

    async def create(name: str) -> Project:
        return await service.create_project(
            CreateProjectCommand(name=name, idempotency_key=key)
        )

    results = await asyncio.gather(
        create("Conflict Alpha"),
        create("Conflict Beta"),
        return_exceptions=True,
    )

    successes = [item for item in results if isinstance(item, Project)]
    conflicts = [item for item in results if isinstance(item, IdempotencyConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1

    project_count, _evaluation_count, key_count = await _counts(database)
    assert project_count == 1
    assert key_count == 1


async def test_concurrent_identical_evaluation_creates_share_one_resource(
    database: Database,
) -> None:
    projects = ProjectService(_uow_factory(database))
    evaluations = EvaluationService(_uow_factory(database))
    project = await projects.create_project(
        CreateProjectCommand(name=f"Eval Owner {uuid4()}")
    )
    key = f"eval-concurrent-{uuid4()}"

    def command() -> CreateEvaluationCommand:
        return CreateEvaluationCommand(
            project_id=project.id.value,
            repository_url="https://example.com/org/repo.git",
            commit_sha="a" * 40,
            baseline_commands=(
                CommandInput(argv=("pytest", "-q"), timeout_seconds=30),
            ),
            test_cases=(
                CaseInput(
                    name="case",
                    suite_type=SuiteType.PASS_TO_PASS,
                    command=CommandInput(argv=("pytest", "tests"), timeout_seconds=60),
                ),
            ),
            idempotency_key=key,
        )

    first, second = await asyncio.gather(
        evaluations.create_evaluation(command()),
        evaluations.create_evaluation(command()),
    )
    assert first.id == second.id

    project_count, evaluation_count, key_count = await _counts(database)
    assert project_count == 1
    assert evaluation_count == 1
    assert key_count == 1


async def test_concurrent_evaluation_creates_same_key_different_body_conflict(
    database: Database,
) -> None:
    projects = ProjectService(_uow_factory(database))
    evaluations = EvaluationService(_uow_factory(database))
    project = await projects.create_project(
        CreateProjectCommand(name=f"Eval Conflict Owner {uuid4()}")
    )
    key = f"eval-conflict-{uuid4()}"

    def command(*, case_name: str) -> CreateEvaluationCommand:
        return CreateEvaluationCommand(
            project_id=project.id.value,
            repository_url="https://example.com/org/repo.git",
            commit_sha="b" * 40,
            baseline_commands=(
                CommandInput(argv=("pytest", "-q"), timeout_seconds=30),
            ),
            test_cases=(
                CaseInput(
                    name=case_name,
                    suite_type=SuiteType.PASS_TO_PASS,
                    command=CommandInput(argv=("pytest", "tests"), timeout_seconds=60),
                ),
            ),
            idempotency_key=key,
        )

    results = await asyncio.gather(
        evaluations.create_evaluation(command(case_name="one")),
        evaluations.create_evaluation(command(case_name="two")),
        return_exceptions=True,
    )

    from forgemesh.domain.evaluations import Evaluation

    successes = [item for item in results if isinstance(item, Evaluation)]
    conflicts = [item for item in results if isinstance(item, IdempotencyConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1

    project_count, evaluation_count, key_count = await _counts(database)
    assert project_count == 1
    assert evaluation_count == 1
    assert key_count == 1
