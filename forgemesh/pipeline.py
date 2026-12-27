"""Evaluation-pipeline classifications, reports, and reproducibility evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from forgemesh.domain.command_results import CommandOutcome, ExecutionStage
from forgemesh.domain.errors import DomainValidationError
from forgemesh.domain.identifiers import (
    CommandId,
    CommandResultId,
    EvaluationId,
    ProjectId,
    TestCaseId,
)
from forgemesh.domain.runner_identity import RunnerIdentity
from forgemesh.domain.tests import TestSuiteType
from forgemesh.domain.time import ensure_utc

REPORT_SCHEMA_VERSION: Final[int] = 1
MANIFEST_SCHEMA_VERSION: Final[int] = 1
MAX_REPORT_TESTS: Final[int] = 10_000
MAX_REPORT_COMMANDS: Final[int] = 50_000
MAX_REPORT_TEXT_CHARS: Final[int] = 5_000_000
MAX_REPORT_SERIALIZED_BYTES: Final[int] = 5_000_000


class TestVerdict(StrEnum):
    REPAIRED = "REPAIRED"
    STILL_FAILING = "STILL_FAILING"
    UNEXPECTED_BASELINE_PASS = "UNEXPECTED_BASELINE_PASS"
    PRESERVED = "PRESERVED"
    REGRESSION = "REGRESSION"
    INVALID_BASELINE = "INVALID_BASELINE"


class CandidateVerdict(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass(frozen=True, slots=True)
class TestClassification:
    test_case_id: TestCaseId
    name: str
    suite_type: TestSuiteType
    baseline_result_id: CommandResultId
    target_result_id: CommandResultId
    baseline_outcome: CommandOutcome
    target_outcome: CommandOutcome
    verdict: TestVerdict

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise DomainValidationError("classification test name must not be empty")
        expected = classify_test(
            self.suite_type, self.baseline_outcome, self.target_outcome
        )
        if self.verdict is not expected:
            raise DomainValidationError(
                "classification verdict does not match evidence"
            )


def classify_test(
    suite_type: TestSuiteType,
    baseline: CommandOutcome,
    target: CommandOutcome,
) -> TestVerdict:
    ordinary = {CommandOutcome.SUCCEEDED, CommandOutcome.FAILED}
    if baseline not in ordinary or target not in ordinary:
        raise DomainValidationError(
            "test classification requires ordinary succeeded/failed outcomes"
        )
    if suite_type is TestSuiteType.FAIL_TO_PASS:
        if baseline is CommandOutcome.SUCCEEDED:
            return TestVerdict.UNEXPECTED_BASELINE_PASS
        return (
            TestVerdict.REPAIRED
            if target is CommandOutcome.SUCCEEDED
            else TestVerdict.STILL_FAILING
        )
    if baseline is CommandOutcome.FAILED:
        return TestVerdict.INVALID_BASELINE
    return (
        TestVerdict.PRESERVED
        if target is CommandOutcome.SUCCEEDED
        else TestVerdict.REGRESSION
    )


def aggregate_candidate_verdict(
    classifications: tuple[TestClassification, ...],
) -> CandidateVerdict:
    if not classifications:
        return CandidateVerdict.NOT_APPLICABLE
    passing = {TestVerdict.REPAIRED, TestVerdict.PRESERVED}
    return (
        CandidateVerdict.PASSED
        if all(item.verdict in passing for item in classifications)
        else CandidateVerdict.FAILED
    )


@dataclass(frozen=True, slots=True)
class CommandManifestEntry:
    command_id: CommandId
    stage: ExecutionStage
    test_case_id: TestCaseId | None
    argv: tuple[str, ...]
    working_directory: str
    environment_keys: tuple[str, ...]
    timeout_seconds: int
    runner: RunnerIdentity

    def __post_init__(self) -> None:
        if not self.argv or not self.working_directory:
            raise DomainValidationError("manifest command identity is incomplete")
        if self.timeout_seconds < 1:
            raise DomainValidationError("manifest command timeout must be positive")
        if len(self.environment_keys) != len(set(self.environment_keys)):
            raise DomainValidationError("manifest environment keys must be unique")
        test_stages = {
            ExecutionStage.BASELINE_TEST,
            ExecutionStage.TARGET_TEST,
            ExecutionStage.REGRESSION_TEST,
        }
        if (self.stage in test_stages) != (self.test_case_id is not None):
            raise DomainValidationError("manifest test provenance is inconsistent")


@dataclass(frozen=True, slots=True)
class ReproducibilityManifest:
    schema_version: int
    requested_commit_sha: str
    verified_commit_sha: str
    repository_identity: str
    repository_policy_version: str
    patch_sha256: str | None
    patch_size_bytes: int | None
    patch_policy_version: str | None
    commands: tuple[CommandManifestEntry, ...]

    def __post_init__(self) -> None:
        if self.schema_version != MANIFEST_SCHEMA_VERSION:
            raise DomainValidationError("unsupported manifest schema version")
        if len(self.commands) > MAX_REPORT_COMMANDS:
            raise DomainValidationError("manifest contains too many commands")
        if self.requested_commit_sha != self.verified_commit_sha:
            raise DomainValidationError("manifest commit verification mismatch")
        if (self.patch_sha256 is None) != (self.patch_size_bytes is None):
            raise DomainValidationError("manifest patch evidence is incomplete")
        for digest in (self.requested_commit_sha, self.verified_commit_sha):
            if len(digest) != 40 or any(
                char not in "0123456789abcdef" for char in digest
            ):
                raise DomainValidationError(
                    "manifest commit SHA must be exact lowercase hex"
                )


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    schema_version: int
    evaluation_id: EvaluationId
    project_id: ProjectId
    candidate_verdict: CandidateVerdict
    classifications: tuple[TestClassification, ...]
    command_result_ids: tuple[CommandResultId, ...]
    final_state: str
    completed_at: datetime
    manifest: ReproducibilityManifest
    created_at: datetime

    def __post_init__(self) -> None:
        if self.schema_version != REPORT_SCHEMA_VERSION:
            raise DomainValidationError("unsupported report schema version")
        if len(self.classifications) > MAX_REPORT_TESTS:
            raise DomainValidationError("report contains too many test classifications")
        if len(self.command_result_ids) > MAX_REPORT_COMMANDS:
            raise DomainValidationError("report contains too many command references")
        ids = [item.test_case_id for item in self.classifications]
        if len(ids) != len(set(ids)):
            raise DomainValidationError(
                "report contains duplicate test classifications"
            )
        expected = aggregate_candidate_verdict(self.classifications)
        if self.candidate_verdict is not expected:
            raise DomainValidationError("report candidate verdict does not match tests")
        if self.final_state != "COMPLETED":
            raise DomainValidationError("final evaluation report must be COMPLETED")
        text_chars = len(self.manifest.repository_identity)
        text_chars += sum(len(item.name) for item in self.classifications)
        text_chars += sum(
            len(entry.working_directory)
            + sum(len(part) for part in entry.argv)
            + sum(len(key) for key in entry.environment_keys)
            for entry in self.manifest.commands
        )
        if text_chars > MAX_REPORT_TEXT_CHARS:
            raise DomainValidationError("report exceeds semantic text size limit")
        object.__setattr__(
            self, "created_at", ensure_utc(self.created_at, field_name="created_at")
        )
        object.__setattr__(
            self,
            "completed_at",
            ensure_utc(self.completed_at, field_name="completed_at"),
        )


__all__ = [
    "MANIFEST_SCHEMA_VERSION",
    "REPORT_SCHEMA_VERSION",
    "CandidateVerdict",
    "CommandManifestEntry",
    "EvaluationReport",
    "ExecutionStage",
    "ReproducibilityManifest",
    "TestClassification",
    "TestVerdict",
    "aggregate_candidate_verdict",
    "classify_test",
]
