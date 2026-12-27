"""Evaluation HTTP routes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from forgemesh.application.audit import AuditAction, AuditService
from forgemesh.application.coordinator import EvaluationCoordinator
from forgemesh.application.evaluations import (
    CandidatePatchInput,
    CommandInput,
    CreateEvaluationCommand,
    EvaluationService,
    TestCaseInput,
)
from forgemesh.application.pagination import PageParams
from forgemesh.domain.identifiers import EvaluationId
from forgemesh.domain.states import EvaluationState
from forgemesh.interfaces.api.dependencies import (
    get_audit_service,
    get_evaluation_coordinator,
    get_evaluation_orchestrator,
    get_evaluation_service,
    get_optional_idempotency_key,
    get_page_params,
    get_settings_dep,
)
from forgemesh.interfaces.api.schemas.common import PageMeta, PageResponse
from forgemesh.interfaces.api.schemas.evaluations import (
    CreateEvaluationRequest,
    EvaluationReportResponse,
    EvaluationResponse,
    evaluation_to_response,
    report_to_response,
)
from forgemesh.interfaces.api.security import (
    AuthenticatedPrincipal,
    require_operator,
    require_reader,
)
from forgemesh.shared.config import ForgeMeshSettings, OrchestrationMode
from forgemesh.shared.logging import get_request_id

router = APIRouter(
    prefix="/evaluations",
    tags=["evaluations"],
    dependencies=[Depends(require_reader)],
)


@router.post(
    "",
    response_model=EvaluationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_evaluation(
    body: CreateEvaluationRequest,
    request: Request,
    response: Response,
    service: Annotated[EvaluationService, Depends(get_evaluation_service)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    idempotency_key: Annotated[str | None, Depends(get_optional_idempotency_key)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_operator)],
) -> EvaluationResponse:
    await audit.record(
        actor_subject=principal.subject,
        actor_role=principal.role.value,
        action=AuditAction.EVALUATION_SUBMIT,
        resource_type="evaluation",
        resource_id=None,
        request_id=get_request_id() or "unknown",
        context={"project_id": str(body.project_id)},
    )
    evaluation = await service.create_evaluation(
        CreateEvaluationCommand(
            project_id=body.project_id,
            repository_url=body.repository_url,
            commit_sha=body.commit_sha,
            baseline_commands=tuple(
                CommandInput(
                    argv=tuple(item.argv),
                    timeout_seconds=item.timeout_seconds,
                    environment=item.environment,
                    working_directory=item.working_directory,
                    id=item.id,
                )
                for item in body.baseline_commands
            ),
            test_cases=tuple(
                TestCaseInput(
                    name=item.name,
                    suite_type=item.suite_type,
                    command=CommandInput(
                        argv=tuple(item.command.argv),
                        timeout_seconds=item.command.timeout_seconds,
                        environment=item.command.environment,
                        working_directory=item.command.working_directory,
                        id=item.command.id,
                    ),
                    id=item.id,
                )
                for item in body.test_cases
            ),
            candidate_patch=(
                None
                if body.candidate_patch is None
                else CandidatePatchInput(
                    sha256=body.candidate_patch.sha256,
                    size_bytes=body.candidate_patch.size_bytes,
                    media_type=body.candidate_patch.media_type,
                )
            ),
            idempotency_key=idempotency_key,
        )
    )
    response.status_code = status.HTTP_201_CREATED
    return evaluation_to_response(evaluation)


@router.post("/{evaluation_id}/run", response_model=EvaluationResponse)
async def run_evaluation(
    evaluation_id: UUID,
    coordinator: Annotated[EvaluationCoordinator, Depends(get_evaluation_coordinator)],
    service: Annotated[EvaluationService, Depends(get_evaluation_service)],
    settings: Annotated[ForgeMeshSettings, Depends(get_settings_dep)],
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_operator)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> EvaluationResponse:
    await audit.record(
        actor_subject=principal.subject,
        actor_role=principal.role.value,
        action=AuditAction.EVALUATION_RUN,
        resource_type="evaluation",
        resource_id=evaluation_id,
        request_id=get_request_id() or "unknown",
    )
    if settings.orchestration_mode is OrchestrationMode.TEMPORAL:
        orchestrator = get_evaluation_orchestrator(request, settings)
        await orchestrator.start(
            EvaluationId.from_uuid(evaluation_id),
            correlation_id=get_request_id(),
        )
        return evaluation_to_response(await service.get_evaluation(evaluation_id))
    result = await coordinator.run_evaluation(EvaluationId.from_uuid(evaluation_id))
    return evaluation_to_response(
        result.evaluation,
        command_results=result.command_results,
    )


@router.post("/{evaluation_id}/cancel", response_model=EvaluationResponse)
async def cancel_evaluation(
    evaluation_id: UUID,
    request: Request,
    service: Annotated[EvaluationService, Depends(get_evaluation_service)],
    settings: Annotated[ForgeMeshSettings, Depends(get_settings_dep)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_operator)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> EvaluationResponse:
    await audit.record(
        actor_subject=principal.subject,
        actor_role=principal.role.value,
        action=AuditAction.EVALUATION_CANCEL,
        resource_type="evaluation",
        resource_id=evaluation_id,
        request_id=get_request_id() or "unknown",
    )
    if settings.orchestration_mode is not OrchestrationMode.TEMPORAL:
        from forgemesh.application.errors import InvalidEvaluationStateError

        raise InvalidEvaluationStateError(
            "Cancellation signals require durable orchestration."
        )
    # PostgreSQL is authoritative: persist CANCELLING before asking Temporal to
    # deliver cancellation so a lost signal cannot leave intent only in-memory.
    evaluation = await service.request_cancellation(evaluation_id)
    if evaluation.state is EvaluationState.CANCELLING:
        orchestrator = get_evaluation_orchestrator(request, settings)
        await orchestrator.cancel(EvaluationId.from_uuid(evaluation_id))
        evaluation = await service.get_evaluation(evaluation_id)
    return evaluation_to_response(evaluation)


@router.get("/{evaluation_id}", response_model=EvaluationResponse)
async def get_evaluation(
    evaluation_id: UUID,
    service: Annotated[EvaluationService, Depends(get_evaluation_service)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_reader)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> EvaluationResponse:
    await audit.record(
        actor_subject=principal.subject,
        actor_role=principal.role.value,
        action=AuditAction.EVALUATION_RESULTS_READ,
        resource_type="evaluation",
        resource_id=evaluation_id,
        request_id=get_request_id() or "unknown",
    )
    evaluation = await service.get_evaluation(evaluation_id)
    command_results = await service.list_command_results(evaluation_id)
    return evaluation_to_response(evaluation, command_results=command_results)


@router.get("/{evaluation_id}/report", response_model=EvaluationReportResponse)
async def get_evaluation_report(
    evaluation_id: UUID,
    service: Annotated[EvaluationService, Depends(get_evaluation_service)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_reader)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> EvaluationReportResponse:
    await audit.record(
        actor_subject=principal.subject,
        actor_role=principal.role.value,
        action=AuditAction.EVALUATION_REPORT_READ,
        resource_type="evaluation",
        resource_id=evaluation_id,
        request_id=get_request_id() or "unknown",
    )
    report = await service.get_report(evaluation_id)
    return report_to_response(report)


@router.get("", response_model=PageResponse[EvaluationResponse])
async def list_evaluations(
    service: Annotated[EvaluationService, Depends(get_evaluation_service)],
    params: Annotated[PageParams, Depends(get_page_params)],
    project_id: Annotated[
        UUID | None,
        Query(description="Filter evaluations by owning project."),
    ] = None,
    state: Annotated[
        EvaluationState | None,
        Query(description="Filter evaluations by lifecycle state."),
    ] = None,
) -> PageResponse[EvaluationResponse]:
    page = await service.list_evaluations(
        params,
        project_id=project_id,
        state=state,
    )
    return PageResponse(
        items=[evaluation_to_response(item) for item in page.items],
        page=PageMeta(
            limit=page.limit,
            offset=page.offset,
            total=page.total,
            has_more=page.has_more,
            next_offset=page.next_offset,
        ),
    )
