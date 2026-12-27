"""Synchronous Phase 7 evaluation pipeline coordinator."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from forgemesh.application.errors import (
    ConflictError,
    CorruptedPersistenceError,
    DurableNonRetryableError,
    EvaluationAlreadyFinishedError,
    InfrastructureRetryableError,
    InvalidEvaluationStateError,
    NotFoundError,
    PersistenceError,
)
from forgemesh.application.execution import ExecutionRunner, Workspace, WorkspaceManager
from forgemesh.application.protocols import UnitOfWork
from forgemesh.application.repository import (
    CandidatePatchError,
    CandidatePatchSource,
    PatchApplicationResult,
    PatchApplicator,
    RepositoryPreparationError,
    RepositoryPreparationResult,
    RepositoryPreparer,
)
from forgemesh.application.telemetry import (
    BestEffortEvaluationTelemetry,
    EvaluationTelemetry,
    NoOpEvaluationTelemetry,
)
from forgemesh.domain.command_results import (
    CommandOutcome,
    CommandResult,
    ExecutionStage,
)
from forgemesh.domain.commands import CommandSpecification
from forgemesh.domain.errors import DomainError, DomainValidationError
from forgemesh.domain.evaluations import Evaluation
from forgemesh.domain.failures import FailureCategory, FailureDetails
from forgemesh.domain.identifiers import EvaluationId, TestCaseId
from forgemesh.domain.pipeline import (
    MANIFEST_SCHEMA_VERSION,
    REPORT_SCHEMA_VERSION,
    CommandManifestEntry,
    EvaluationReport,
    ReproducibilityManifest,
    TestClassification,
    aggregate_candidate_verdict,
    classify_test,
)
from forgemesh.domain.states import (
    INTERRUPTIBLE_STATES,
    EvaluationState,
    can_transition_to,
    is_terminal,
)
from forgemesh.domain.time import utc_now
from forgemesh.shared.logging import bind_evaluation_id, get_logger, reset_evaluation_id

logger = get_logger(__name__)

UnitOfWorkFactory = Callable[[], UnitOfWork]
HeartbeatCallback = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class EvaluationRunResult:
    """Outcome of a synchronous local evaluation run."""

    evaluation: Evaluation
    command_results: tuple[CommandResult, ...]
    report: EvaluationReport | None = None


class EvaluationCoordinator:
    """Drive reduced and full evaluation paths with short transactions.

    Database transactions are never held open during Git preparation, patch
    application, or command execution. ``COMPLETED`` is persisted only after
    workspace cleanup succeeds.
    """

    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        workspace_manager: WorkspaceManager,
        runner: ExecutionRunner,
        repository_preparer: RepositoryPreparer,
        patch_applicator: PatchApplicator | None = None,
        patch_source: CandidatePatchSource | None = None,
        telemetry: EvaluationTelemetry | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._workspace_manager = workspace_manager
        self._runner = runner
        self._repository_preparer = repository_preparer
        self._patch_applicator = patch_applicator
        self._patch_source = patch_source
        self._telemetry = BestEffortEvaluationTelemetry(
            telemetry or NoOpEvaluationTelemetry()
        )

    async def run_evaluation(
        self,
        evaluation_id: EvaluationId,
        *,
        durable: bool = False,
        attempt: int = 1,
        max_attempts: int = 5,
        heartbeat: HeartbeatCallback | None = None,
    ) -> EvaluationRunResult:
        token = bind_evaluation_id(str(evaluation_id))
        started = time.monotonic()
        self._telemetry.evaluation_started(evaluation_id=str(evaluation_id))
        try:
            result = await self._run_evaluation(
                evaluation_id,
                durable=durable,
                attempt=attempt,
                max_attempts=max_attempts,
                heartbeat=heartbeat,
            )
        except asyncio.CancelledError:
            self._telemetry.evaluation_finished(
                outcome="cancelled",
                duration_seconds=time.monotonic() - started,
                failure_category="CANCELLATION",
            )
            raise
        except Exception:
            self._telemetry.evaluation_finished(
                outcome="error",
                duration_seconds=time.monotonic() - started,
                failure_category="INTERNAL",
            )
            raise
        else:
            self._telemetry.evaluation_finished(
                outcome=result.evaluation.state.value.lower(),
                duration_seconds=time.monotonic() - started,
                failure_category=(
                    result.evaluation.failure.category.value
                    if result.evaluation.failure is not None
                    else None
                ),
            )
            return result
        finally:
            reset_evaluation_id(token)

    async def _run_evaluation(
        self,
        evaluation_id: EvaluationId,
        *,
        durable: bool,
        attempt: int,
        max_attempts: int,
        heartbeat: HeartbeatCallback | None,
    ) -> EvaluationRunResult:
        evaluation = await self._load(evaluation_id)
        evaluation = await self._prepare_run(
            evaluation,
            durable=durable,
        )
        if is_terminal(evaluation.state):
            return await self._terminal_result(evaluation)

        results: list[CommandResult] = []
        workspace: Workspace | None = None
        cleanup_attempted = False

        def pulse(detail: str) -> None:
            if heartbeat is not None:
                heartbeat(detail)

        async def cleanup_workspace() -> None:
            nonlocal evaluation, cleanup_attempted
            if cleanup_attempted:
                return
            cleanup_attempted = True
            try:
                if workspace is not None:
                    await self._workspace_manager.cleanup(workspace)
                else:
                    await self._workspace_manager.cleanup_for_evaluation(evaluation_id)
            except Exception as cleanup_error:
                logger.error(
                    "Workspace cleanup failed evaluation_id=%s error_type=%s",
                    evaluation_id,
                    type(cleanup_error).__name__,
                )
                if can_transition_to(evaluation.state, EvaluationState.FAILED):
                    try:
                        evaluation = await self._fail_with(
                            evaluation,
                            FailureDetails(
                                category=FailureCategory.INFRASTRUCTURE,
                                code="infrastructure.workspace_cleanup",
                                message=(
                                    "Workspace cleanup failed after evaluation "
                                    "execution."
                                ),
                                retryable=False,
                                occurred_at=utc_now(),
                            ),
                        )
                    except Exception:
                        logger.error(
                            "Failed to persist cleanup failure evaluation_id=%s",
                            evaluation_id,
                            exc_info=True,
                        )
                raise

        async def cleanup_after_error() -> None:
            if cleanup_attempted:
                return
            try:
                await cleanup_workspace()
            except Exception:
                logger.error(
                    "Cleanup after error failed evaluation_id=%s",
                    evaluation_id,
                    exc_info=True,
                )

        async def handle_cancellation() -> None:
            nonlocal evaluation
            try:
                await cleanup_workspace()
            except Exception:
                logger.error(
                    "Cleanup during cancellation failed evaluation_id=%s",
                    evaluation_id,
                    exc_info=True,
                )
            try:
                evaluation = await self._finalize_cancellation(evaluation_id)
            except Exception:
                logger.error(
                    "Failed to persist cancellation evaluation_id=%s",
                    evaluation_id,
                    exc_info=True,
                )

        try:
            pulse("queue")
            evaluation = await self._transition(
                evaluation, lambda current, at: current.queue(at=at)
            )
            pulse("prepare")
            evaluation = await self._transition(
                evaluation, lambda current, at: current.begin_preparation(at=at)
            )
            active_workspace = await self._workspace_manager.create(evaluation.id)
            workspace = active_workspace

            async def execute_and_persist(
                command: CommandSpecification,
                *,
                stage: ExecutionStage,
                test_case_id: TestCaseId | None = None,
            ) -> CommandResult:
                return await self._execute_and_persist(
                    command,
                    workspace=active_workspace,
                    evaluation=evaluation,
                    stage=stage,
                    test_case_id=test_case_id,
                    attempt=attempt,
                    heartbeat=heartbeat,
                )

            try:
                preparation = await self._repository_preparer.prepare(
                    workspace=workspace,
                    revision=evaluation.specification.repository_revision,
                )
            except RepositoryPreparationError as exc:
                evaluation = await self._fail_with(
                    evaluation,
                    FailureDetails(
                        category=FailureCategory.REPOSITORY,
                        code=exc.code
                        if exc.code.startswith("repository.")
                        else f"repository.{exc.code}",
                        message=exc.message,
                        retryable=exc.retryable,
                        occurred_at=utc_now(),
                    ),
                )
                await cleanup_workspace()
                return EvaluationRunResult(
                    evaluation=evaluation,
                    command_results=tuple(results),
                )

            logger.info(
                "Prepared repository evaluation_id=%s head=%s identity=%s "
                "duration_ms=%s",
                evaluation_id,
                preparation.verified_head_sha[:12],
                preparation.repository_identity,
                preparation.duration_ms,
            )

            patch_meta = evaluation.specification.candidate_patch
            applied = None
            if patch_meta is not None:
                if self._patch_applicator is None or self._patch_source is None:
                    evaluation = await self._fail_with(
                        evaluation,
                        FailureDetails(
                            category=FailureCategory.INTERNAL,
                            code="internal.patch_source_missing",
                            message=(
                                "Evaluation declares a candidate patch but no "
                                "patch source is configured."
                            ),
                            retryable=False,
                            occurred_at=utc_now(),
                        ),
                    )
                    await cleanup_workspace()
                    return EvaluationRunResult(
                        evaluation=evaluation,
                        command_results=tuple(results),
                    )
                evaluation = await self._transition(
                    evaluation, lambda current, at: current.begin_baseline(at=at)
                )
                baseline_by_test: dict[TestCaseId, CommandResult] = {}
                for command in evaluation.specification.baseline_commands:
                    result = await execute_and_persist(
                        command,
                        stage=ExecutionStage.BASELINE_COMMAND,
                    )
                    results.append(result)
                    if result.outcome is not CommandOutcome.SUCCEEDED:
                        evaluation = await self._fail_from_command(evaluation, result)
                        await cleanup_workspace()
                        return EvaluationRunResult(evaluation, tuple(results))
                for test_case in evaluation.specification.test_cases:
                    result = await execute_and_persist(
                        test_case.command,
                        stage=ExecutionStage.BASELINE_TEST,
                        test_case_id=test_case.id,
                    )
                    results.append(result)
                    if not _is_test_evidence(result):
                        evaluation = await self._fail_from_command(evaluation, result)
                        await cleanup_workspace()
                        return EvaluationRunResult(evaluation, tuple(results))
                    baseline_by_test[test_case.id] = result
                # Baseline commands are allowed to mutate the checkout. Re-prepare
                # the exact revision so the candidate is always applied to a clean,
                # verified tree rather than baseline residue.
                try:
                    preparation = await self._repository_preparer.prepare(
                        workspace=workspace,
                        revision=evaluation.specification.repository_revision,
                    )
                except RepositoryPreparationError as exc:
                    evaluation = await self._fail_with(
                        evaluation,
                        FailureDetails(
                            category=FailureCategory.REPOSITORY,
                            code=(
                                exc.code
                                if exc.code.startswith("repository.")
                                else f"repository.{exc.code}"
                            ),
                            message=exc.message,
                            retryable=exc.retryable,
                            occurred_at=utc_now(),
                        ),
                    )
                    await cleanup_workspace()
                    return EvaluationRunResult(evaluation, tuple(results))
                evaluation = await self._transition(
                    evaluation,
                    lambda current, at: current.begin_patch_application(at=at),
                )
                try:
                    applied = await self._patch_applicator.apply(
                        workspace=workspace,
                        metadata=patch_meta,
                        source=self._patch_source,
                    )
                except CandidatePatchError as exc:
                    evaluation = await self._fail_with(
                        evaluation,
                        FailureDetails(
                            category=FailureCategory.CANDIDATE,
                            code=exc.code
                            if exc.code.startswith("candidate.")
                            else f"candidate.{exc.code}",
                            message=exc.message,
                            retryable=False,
                            occurred_at=utc_now(),
                        ),
                    )
                    await cleanup_workspace()
                    return EvaluationRunResult(
                        evaluation=evaluation,
                        command_results=tuple(results),
                    )
                logger.info(
                    "Applied candidate patch evaluation_id=%s sha256=%s "
                    "status_digest=%s",
                    evaluation_id,
                    applied.patch_sha256[:12],
                    applied.worktree_status_digest[:12],
                )

            classifications: list[TestClassification] = []
            evaluation = await self._transition(
                evaluation, lambda current, at: current.begin_target_tests(at=at)
            )
            if patch_meta is None:
                no_patch_work: list[
                    tuple[CommandSpecification, ExecutionStage, TestCaseId | None]
                ] = []
                if evaluation.specification.test_cases:
                    no_patch_work.extend(
                        (case.command, ExecutionStage.TARGET_TEST, case.id)
                        for case in evaluation.specification.test_cases
                    )
                else:
                    no_patch_work.extend(
                        (command, ExecutionStage.BASELINE_COMMAND, None)
                        for command in evaluation.specification.baseline_commands
                    )
                for command, stage, test_case_id in no_patch_work:
                    result = await execute_and_persist(
                        command,
                        stage=stage,
                        test_case_id=test_case_id,
                    )
                    results.append(result)
                    if result.outcome is not CommandOutcome.SUCCEEDED:
                        evaluation = await self._fail_from_command(evaluation, result)
                        await cleanup_workspace()
                        return EvaluationRunResult(evaluation, tuple(results))
            else:
                target_by_test: dict[TestCaseId, CommandResult] = {}
                fail_to_pass = [
                    case
                    for case in evaluation.specification.test_cases
                    if case.suite_type.value == "FAIL_TO_PASS"
                ]
                pass_to_pass = [
                    case
                    for case in evaluation.specification.test_cases
                    if case.suite_type.value == "PASS_TO_PASS"
                ]
                for test_case in fail_to_pass:
                    result = await execute_and_persist(
                        test_case.command,
                        stage=ExecutionStage.TARGET_TEST,
                        test_case_id=test_case.id,
                    )
                    results.append(result)
                    if not _is_test_evidence(result):
                        evaluation = await self._fail_from_command(evaluation, result)
                        await cleanup_workspace()
                        return EvaluationRunResult(evaluation, tuple(results))
                    target_by_test[test_case.id] = result
                if pass_to_pass:
                    evaluation = await self._transition(
                        evaluation,
                        lambda current, at: current.begin_regression_tests(at=at),
                    )
                    for test_case in pass_to_pass:
                        result = await execute_and_persist(
                            test_case.command,
                            stage=ExecutionStage.REGRESSION_TEST,
                            test_case_id=test_case.id,
                        )
                        results.append(result)
                        if not _is_test_evidence(result):
                            evaluation = await self._fail_from_command(
                                evaluation, result
                            )
                            await cleanup_workspace()
                            return EvaluationRunResult(evaluation, tuple(results))
                        target_by_test[test_case.id] = result
                for test_case in evaluation.specification.test_cases:
                    baseline = baseline_by_test[test_case.id]
                    target = target_by_test[test_case.id]
                    classifications.append(
                        TestClassification(
                            test_case_id=test_case.id,
                            name=test_case.name,
                            suite_type=test_case.suite_type,
                            baseline_result_id=baseline.id,
                            target_result_id=target.id,
                            baseline_outcome=baseline.outcome,
                            target_outcome=target.outcome,
                            verdict=classify_test(
                                test_case.suite_type, baseline.outcome, target.outcome
                            ),
                        )
                    )

            pulse("report")
            evaluation = await self._transition(
                evaluation,
                lambda current, at: current.begin_report_generation(at=at),
            )
            await cleanup_workspace()
            # Cancellation may have won the race while cleanup ran.
            latest = await self._load(evaluation_id)
            if latest.state is EvaluationState.CANCELLING:
                evaluation = await self._finalize_cancellation(evaluation_id)
                return EvaluationRunResult(evaluation=evaluation, command_results=())
            if latest.state is EvaluationState.CANCELLED:
                return EvaluationRunResult(evaluation=latest, command_results=())
            if latest.state is EvaluationState.COMPLETED:
                return await self._terminal_result(latest)
            if latest.version != evaluation.version:
                evaluation = latest
            completed = evaluation.complete(at=utc_now())
            report = _build_report(
                evaluation=completed,
                results=tuple(results),
                classifications=tuple(classifications),
                preparation=preparation,
                patch_result=applied,
            )
            try:
                evaluation = await self._complete_with_report(
                    current=evaluation, completed=completed, report=report
                )
            except ConflictError:
                latest = await self._load(evaluation_id)
                if is_terminal(latest.state):
                    return await self._terminal_result(latest)
                raise
            logger.info(
                "Completed evaluation_id=%s command_count=%s",
                evaluation.id,
                len(results),
            )
            return EvaluationRunResult(
                evaluation=evaluation,
                command_results=tuple(results),
                report=report,
            )
        except asyncio.CancelledError:
            await asyncio.shield(handle_cancellation())
            raise
        except (
            ConflictError,
            InvalidEvaluationStateError,
            NotFoundError,
            EvaluationAlreadyFinishedError,
            DurableNonRetryableError,
        ):
            await cleanup_after_error()
            raise
        except Exception as exc:
            await cleanup_after_error()
            if durable:
                await self._handle_durable_exception(
                    evaluation_id,
                    exc,
                    attempt=attempt,
                    max_attempts=max_attempts,
                )
            if not is_terminal(evaluation.state):
                try:
                    evaluation = await self._fail_internal(evaluation)
                except Exception:
                    logger.error(
                        "Failed to persist internal failure for evaluation_id=%s",
                        evaluation_id,
                        exc_info=True,
                    )
            raise

    async def _handle_durable_exception(
        self,
        evaluation_id: EvaluationId,
        exc: BaseException,
        *,
        attempt: int,
        max_attempts: int,
    ) -> None:
        """Classify durable failures into retryable infra vs non-retryable."""
        evaluation = await self._load(evaluation_id)
        if is_terminal(evaluation.state):
            raise DurableNonRetryableError(
                "Evaluation already reached a terminal state during failure handling."
            ) from exc

        if _is_transient_infrastructure_failure(exc):
            if attempt >= max_attempts:
                try:
                    await self._fail_with(
                        evaluation,
                        FailureDetails(
                            category=FailureCategory.INFRASTRUCTURE,
                            code="infrastructure.retries_exhausted",
                            message=(
                                "Evaluation failed after exhausting durable "
                                "infrastructure retries."
                            ),
                            retryable=False,
                            occurred_at=utc_now(),
                        ),
                    )
                except Exception:
                    logger.error(
                        "Failed to persist exhausted retries evaluation_id=%s",
                        evaluation_id,
                        exc_info=True,
                    )
                raise DurableNonRetryableError(
                    "Durable infrastructure retries were exhausted."
                ) from exc
            raise InfrastructureRetryableError(
                "Retryable infrastructure failure interrupted the evaluation."
            ) from exc

        failure = _failure_for_non_retryable_exception(exc)
        try:
            await self._fail_with(evaluation, failure)
        except Exception:
            logger.error(
                "Failed to persist non-retryable failure evaluation_id=%s",
                evaluation_id,
                exc_info=True,
            )
        raise DurableNonRetryableError(failure.message) from exc

    async def _prepare_run(
        self,
        evaluation: Evaluation,
        *,
        durable: bool,
    ) -> Evaluation:
        if evaluation.state is EvaluationState.COMPLETED:
            return evaluation
        if evaluation.state is EvaluationState.CANCELLED:
            return evaluation
        if evaluation.state is EvaluationState.FAILED:
            raise EvaluationAlreadyFinishedError(
                "Evaluation has already failed and cannot be restarted."
            )
        if evaluation.state is EvaluationState.CANCELLING:
            await self._workspace_manager.cleanup_for_evaluation(evaluation.id)
            return await self._finalize_cancellation(evaluation.id)
        if evaluation.state is EvaluationState.CREATED:
            return evaluation
        if evaluation.state in INTERRUPTIBLE_STATES:
            if not durable:
                raise InvalidEvaluationStateError(
                    "Only evaluations in CREATED state can be run."
                )
            logger.warning(
                "Safe-restarting interrupted evaluation_id=%s state=%s",
                evaluation.id,
                evaluation.state.value,
            )
            await self._wipe_run_artifacts(evaluation.id)
            await self._workspace_manager.cleanup_for_evaluation(evaluation.id)
            return await self._transition(
                evaluation, lambda current, at: current.reset_for_retry(at=at)
            )
        raise InvalidEvaluationStateError(
            f"Evaluation cannot be run from state {evaluation.state.value}."
        )

    async def _terminal_result(self, evaluation: Evaluation) -> EvaluationRunResult:
        if evaluation.state is EvaluationState.COMPLETED:
            async with self._uow_factory() as uow:
                results = await uow.command_results.list_for_evaluation(evaluation.id)
                report = await uow.reports.get(evaluation.id)
            return EvaluationRunResult(
                evaluation=evaluation,
                command_results=tuple(results),
                report=report,
            )
        return EvaluationRunResult(evaluation=evaluation, command_results=())

    async def _wipe_run_artifacts(self, evaluation_id: EvaluationId) -> None:
        async with self._uow_factory() as uow:
            await uow.command_results.delete_for_evaluation(evaluation_id)
            await uow.reports.delete_for_evaluation(evaluation_id)
            await uow.commit()

    async def _finalize_cancellation(self, evaluation_id: EvaluationId) -> Evaluation:
        evaluation = await self._load(evaluation_id)
        if evaluation.state is EvaluationState.CANCELLED:
            return evaluation
        if is_terminal(evaluation.state):
            return evaluation
        if evaluation.state is not EvaluationState.CANCELLING:
            if not can_transition_to(evaluation.state, EvaluationState.CANCELLING):
                return evaluation
            evaluation = await self._transition(
                evaluation,
                lambda current, at: current.request_cancellation(at=at),
            )
        if evaluation.state is EvaluationState.CANCELLING:
            evaluation = await self._transition(
                evaluation, lambda current, at: current.cancel(at=at)
            )
        return evaluation

    async def _load(self, evaluation_id: EvaluationId) -> Evaluation:
        async with self._uow_factory() as uow:
            evaluation = await uow.evaluations.get(evaluation_id)
            if evaluation is None:
                raise NotFoundError("Evaluation not found.")
            return evaluation

    async def _transition(
        self,
        evaluation: Evaluation,
        transition: Callable[[Evaluation, datetime], Evaluation],
    ) -> Evaluation:
        expected_version = evaluation.version
        at = utc_now()
        updated = transition(evaluation, at)
        async with self._uow_factory() as uow:
            await uow.evaluations.update(updated, expected_version=expected_version)
            await uow.commit()
        logger.info(
            "Transitioned evaluation_id=%s state=%s version=%s",
            updated.id,
            updated.state.value,
            updated.version,
        )
        self._telemetry.state_transitioned(state=updated.state.value)
        return updated

    async def _persist_command_result(self, result: CommandResult) -> None:
        async with self._uow_factory() as uow:
            await uow.command_results.add(result)
            await uow.commit()

    async def _execute_and_persist(
        self,
        command: CommandSpecification,
        *,
        workspace: Workspace,
        evaluation: Evaluation,
        stage: ExecutionStage,
        test_case_id: TestCaseId | None = None,
        attempt: int = 1,
        heartbeat: HeartbeatCallback | None = None,
    ) -> CommandResult:
        async def _run() -> CommandResult:
            return await self._runner.run(
                command, workspace=workspace, evaluation_id=evaluation.id
            )

        if heartbeat is None:
            raw = await _run()
        else:
            heartbeat(f"command:{stage.value}")
            raw = await _run_with_heartbeats(_run, heartbeat)
        result = replace(
            raw,
            working_directory=command.working_directory or ".",
            execution_stage=stage,
            test_case_id=test_case_id,
            attempt=attempt,
        )
        await self._persist_command_result(result)
        self._telemetry.command_completed(
            stage=result.execution_stage.value,
            outcome=result.outcome.value,
            runner=result.runner.runner_type.value,
            duration_seconds=result.duration_ms / 1000,
        )
        return result

    async def _complete_with_report(
        self,
        *,
        current: Evaluation,
        completed: Evaluation,
        report: EvaluationReport,
    ) -> Evaluation:
        async with self._uow_factory() as uow:
            await uow.reports.add(report)
            await uow.evaluations.update(completed, expected_version=current.version)
            await uow.commit()
        return completed

    async def _fail_from_command(
        self, evaluation: Evaluation, result: CommandResult
    ) -> Evaluation:
        return await self._fail_with(evaluation, _failure_for_command_result(result))

    async def _fail_internal(self, evaluation: Evaluation) -> Evaluation:
        return await self._fail_with(
            evaluation,
            FailureDetails(
                category=FailureCategory.INTERNAL,
                code="internal.coordinator_error",
                message="Evaluation failed due to an unexpected coordinator error.",
                retryable=False,
                occurred_at=utc_now(),
            ),
        )

    async def _fail_with(
        self, evaluation: Evaluation, failure: FailureDetails
    ) -> Evaluation:
        if not can_transition_to(evaluation.state, EvaluationState.FAILED):
            return evaluation
        expected_version = evaluation.version
        updated = evaluation.fail(failure, at=utc_now())
        async with self._uow_factory() as uow:
            await uow.evaluations.update(updated, expected_version=expected_version)
            await uow.commit()
        logger.info(
            "Failed evaluation_id=%s category=%s code=%s",
            updated.id,
            failure.category.value,
            failure.code,
        )
        return updated


def _is_transient_infrastructure_failure(exc: BaseException) -> bool:
    """Return whether ``exc`` is a known transient infrastructure failure."""
    if isinstance(exc, InfrastructureRetryableError):
        return True
    if isinstance(exc, TimeoutError):
        return True
    if not isinstance(exc, OSError):
        return False
    return exc.errno in {
        errno.EAGAIN,
        errno.EINTR,
        errno.ECONNABORTED,
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.EHOSTUNREACH,
        errno.ENETDOWN,
        errno.ENETUNREACH,
        errno.ETIMEDOUT,
    }


def _failure_for_non_retryable_exception(exc: BaseException) -> FailureDetails:
    occurred_at = utc_now()
    if isinstance(exc, CorruptedPersistenceError):
        return FailureDetails(
            category=FailureCategory.INTERNAL,
            code="internal.corrupted_persistence",
            message=exc.message,
            retryable=False,
            occurred_at=occurred_at,
        )
    if isinstance(exc, PersistenceError):
        return FailureDetails(
            category=FailureCategory.INFRASTRUCTURE,
            code="infrastructure.persistence",
            message=exc.message,
            retryable=False,
            occurred_at=occurred_at,
        )
    if isinstance(exc, DomainValidationError):
        return FailureDetails(
            category=FailureCategory.VALIDATION,
            code="validation.domain",
            message=str(exc),
            retryable=False,
            occurred_at=occurred_at,
        )
    if isinstance(exc, DomainError):
        return FailureDetails(
            category=FailureCategory.INTERNAL,
            code="internal.domain_error",
            message=str(exc),
            retryable=False,
            occurred_at=occurred_at,
        )
    if isinstance(exc, (TypeError, AttributeError, AssertionError, NameError)):
        return FailureDetails(
            category=FailureCategory.INTERNAL,
            code="internal.programming_error",
            message="Evaluation failed due to an unexpected programming error.",
            retryable=False,
            occurred_at=occurred_at,
        )
    return FailureDetails(
        category=FailureCategory.INTERNAL,
        code="internal.coordinator_error",
        message="Evaluation failed due to an unexpected coordinator error.",
        retryable=False,
        occurred_at=occurred_at,
    )


async def _run_with_heartbeats(
    operation: Callable[[], object],
    heartbeat: HeartbeatCallback,
    *,
    interval_seconds: float = 15.0,
) -> CommandResult:
    """Keep Temporal activity heartbeats alive during long-running work."""
    from collections.abc import Coroutine
    from typing import Any, cast

    coro = cast(Coroutine[Any, Any, CommandResult], operation())
    task: asyncio.Task[CommandResult] = asyncio.create_task(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=interval_seconds)
            if done:
                return await task
            heartbeat("running")
    except BaseException:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        raise


def _commands_for_reduced_lifecycle(
    evaluation: Evaluation,
) -> Sequence[CommandSpecification]:
    """Return commands executed on the reduced Phase 4-6 path.

    Baseline state is skipped. When test cases exist, their commands are run.
    Otherwise baseline commands are treated as the sample workload.
    """
    specification = evaluation.specification
    if specification.test_cases:
        return tuple(case.command for case in specification.test_cases)
    return specification.baseline_commands


def _failure_for_command_result(result: CommandResult) -> FailureDetails:
    occurred_at = result.finished_at
    if result.outcome is CommandOutcome.TIMED_OUT:
        return FailureDetails(
            category=FailureCategory.TIMEOUT,
            code="timeout.command",
            message="Command execution exceeded its configured timeout.",
            retryable=True,
            occurred_at=occurred_at,
            command_id=result.command_id,
        )
    if result.outcome is CommandOutcome.CANCELLED:
        return FailureDetails(
            category=FailureCategory.CANCELLATION,
            code="cancellation.command",
            message="Command execution was cancelled.",
            retryable=False,
            occurred_at=occurred_at,
            command_id=result.command_id,
        )
    if result.outcome is CommandOutcome.LAUNCH_ERROR:
        return FailureDetails(
            category=FailureCategory.INFRASTRUCTURE,
            code="infrastructure.command_launch",
            message="Command could not be launched in the local runner.",
            retryable=True,
            occurred_at=occurred_at,
            command_id=result.command_id,
        )
    return FailureDetails(
        category=FailureCategory.EXECUTION,
        code="execution.nonzero_exit",
        message="Command exited with a non-zero status.",
        retryable=False,
        occurred_at=occurred_at,
        command_id=result.command_id,
    )


def _is_test_evidence(result: CommandResult) -> bool:
    return result.outcome in {CommandOutcome.SUCCEEDED, CommandOutcome.FAILED}


def _build_report(
    *,
    evaluation: Evaluation,
    results: tuple[CommandResult, ...],
    classifications: tuple[TestClassification, ...],
    preparation: RepositoryPreparationResult,
    patch_result: PatchApplicationResult | None,
) -> EvaluationReport:
    command_specs = {
        command.id: command for command in evaluation.specification.baseline_commands
    }
    command_specs.update(
        {case.command.id: case.command for case in evaluation.specification.test_cases}
    )
    entries: list[CommandManifestEntry] = []
    for result in results:
        specification = command_specs[result.command_id]
        entries.append(
            CommandManifestEntry(
                command_id=result.command_id,
                stage=result.execution_stage,
                test_case_id=result.test_case_id,
                argv=result.argv,
                working_directory=specification.working_directory or ".",
                environment_keys=tuple(
                    key for key, _value in specification.environment
                ),
                timeout_seconds=specification.timeout_seconds,
                runner=result.runner,
            )
        )
    manifest = ReproducibilityManifest(
        schema_version=MANIFEST_SCHEMA_VERSION,
        requested_commit_sha=preparation.requested_sha,
        verified_commit_sha=preparation.verified_head_sha,
        repository_identity=preparation.repository_identity,
        repository_policy_version=preparation.policy_version,
        patch_sha256=None if patch_result is None else patch_result.patch_sha256,
        patch_size_bytes=(
            None if patch_result is None else patch_result.patch_size_bytes
        ),
        patch_policy_version=None
        if patch_result is None
        else patch_result.policy_version,
        commands=tuple(entries),
    )
    return EvaluationReport(
        schema_version=REPORT_SCHEMA_VERSION,
        evaluation_id=evaluation.id,
        project_id=evaluation.project_id,
        candidate_verdict=aggregate_candidate_verdict(classifications),
        classifications=classifications,
        command_result_ids=tuple(result.id for result in results),
        manifest=manifest,
        created_at=utc_now(),
        final_state=evaluation.state.value,
        completed_at=evaluation.completed_at or utc_now(),
    )
