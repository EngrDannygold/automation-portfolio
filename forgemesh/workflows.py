"""Deterministic Temporal workflow definitions."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, CancelledError

from forgemesh.infrastructure.orchestration.contracts import (
    ACTIVITY_HEARTBEAT_TIMEOUT_SECONDS,
    ACTIVITY_MAX_ATTEMPTS,
    ACTIVITY_NAME,
    ACTIVITY_START_TO_CLOSE_HOURS,
    EvaluationWorkflowInput,
    EvaluationWorkflowResult,
)


@workflow.defn(name="forgemesh.evaluation.v1")
class EvaluationWorkflow:
    """Durably supervise one evaluation activity."""

    def __init__(self) -> None:
        self._cancel_requested = False
        self._activity: workflow.ActivityHandle[EvaluationWorkflowResult] | None = None

    @workflow.run
    async def run(self, request: EvaluationWorkflowInput) -> EvaluationWorkflowResult:
        # Always schedule the activity so PostgreSQL cancellation can be finalized
        # even when the signal arrives before the first activity attempt starts.
        self._activity = workflow.start_activity(
            ACTIVITY_NAME,
            request,
            result_type=EvaluationWorkflowResult,
            start_to_close_timeout=timedelta(hours=ACTIVITY_START_TO_CLOSE_HOURS),
            heartbeat_timeout=timedelta(seconds=ACTIVITY_HEARTBEAT_TIMEOUT_SECONDS),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=30),
                maximum_attempts=ACTIVITY_MAX_ATTEMPTS,
                non_retryable_error_types=[
                    "InvalidEvaluation",
                    "EvaluationAlreadyFinished",
                    "Conflict",
                    "DurableNonRetryable",
                ],
            ),
        )
        if self._cancel_requested:
            self._activity.cancel()
        try:
            return await self._activity
        except CancelledError:
            return EvaluationWorkflowResult(
                evaluation_id=request.evaluation_id,
                final_state="CANCELLED",
            )
        except ActivityError as exc:
            if isinstance(exc.cause, CancelledError) or self._cancel_requested:
                return EvaluationWorkflowResult(
                    evaluation_id=request.evaluation_id,
                    final_state="CANCELLED",
                )
            raise

    @workflow.signal(name="cancel")
    async def cancel(self) -> None:
        self._cancel_requested = True
        if self._activity is not None:
            self._activity.cancel()
