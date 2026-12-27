# Automation engineering · Tochukwu Ndumnwere

What happens when a delivery arrives at a full gate? What if a code change fixes one test but breaks another? These two projects turn those decisions into repeatable checks.

| Project | Question to try | Implementation |
| --- | --- | --- |
| **[YardLedger](yardledger/)** | Can a marshal undo a booking after a second vehicle is refused? | React, TypeScript, Vitest |
| **[ForgeMesh](forgemesh/)** | Can a reviewer distinguish a repair from a regression? | Python, FastAPI, PostgreSQL, optional Temporal |

**[Download both working projects](https://github.com/EngrDannygold/automation-portfolio/raw/refs/heads/main/portfolio-source.zip)** · The folders below contain walkthroughs and selected source files. Each ZIP includes the complete project structure and dependencies are pinned in lockfiles.

## YardLedger · The fifth vehicle

Three vehicles already occupy the materials gate. Accepting a fourth fills it. When the next marshal submits a fifth, the update must fail without losing the draft note or overwriting the undo history.

[Follow the walkthrough](yardledger/README.md#try-a-full-gate) · [Read the interface test](yardledger/GateCapacityDemo.test.tsx) · [Inspect the gate rules](yardledger/gateCapacity.ts)

## ForgeMesh · A fix with evidence

The demo starts with a broken file and applies a candidate patch. Two checks establish whether the content changed as intended and whether the file remained readable. The evaluation report ties both outcomes to the Git revision and patch digest.

[Run the demo](forgemesh/README.md#try-the-two-test-demo) · [Read the coordinator](forgemesh/coordinator.py) · [Inspect concurrent requests](forgemesh/test_idempotency_concurrency.py)

## Verification

| Project | Local result | Scope |
| --- | --- | --- |
| YardLedger | 62 tests passed in 21 files | Node 20.19.0, TypeScript checks, lint and Vite production build |
| ForgeMesh | 372 passed, 27 Docker cases skipped | Python 3.12 and temporary PostgreSQL 16.6. The test setup used local PostgreSQL in place of a database container. Ruff and mypy passed. |

The ForgeMesh demo ran against a fresh local PostgreSQL database. The candidate passed, the failing check was repaired, the existing behavior was preserved and the service recorded three audit events. The documented `make demo` command provisions its database with Docker.

Both examples use generated or sample records. These are source snapshots for review. YardLedger was developed with AI assistance. AI tools also helped prepare the walkthroughs and verification material. No open-source license is granted.
