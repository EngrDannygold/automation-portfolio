# ForgeMesh

**Did the patch fix the bug, and did it break anything else?** ForgeMesh checks both on a pinned Git revision. It runs the same tests before and after applying a patch, then records each result alongside the exact revision and patch digest.

A completed evaluation can still reject a patch. If a fix repairs the failing test but breaks a previously passing one, the report shows `REPAIRED` and `REGRESSION`. The candidate verdict is `FAILED`.

**[Download the complete ForgeMesh project](https://github.com/EngrDannygold/automation-portfolio/raw/refs/heads/main/forgemesh/forgemesh.zip)** · [Read the verdict logic](pipeline.py#L69-L105) · [Both projects](../README.md)

The files shown here are selected source files for review. The ZIP preserves the working package layout, tests, migrations, dependency lockfile and documentation.

```mermaid
flowchart TD
    API[FastAPI] -->|In process| C[Evaluation coordinator]
    API -->|Optional| T[Temporal worker]
    T --> C
    C --> G[Verify revision and run baseline]
    G --> P[Apply patch and rerun tests]
    P --> V[Classify each result]
    V --> D[(PostgreSQL reports)]
    API -->|Record access| A[(Audit events)]
```

## Try the two-test demo

Extract the source ZIP. On Linux or macOS, install Git, Make, uv and Python 3.12 and start Docker. Run the [demo](portfolio_demo.py) from the directory containing the extracted folder.

```bash
cd forgemesh
uv sync --frozen --all-groups
make demo
```

The demo creates a temporary Git repository and PostgreSQL database. It uses the local runner for trusted fixture code. No external repository credentials or Temporal server are required.

| Check | Before patch | After patch | Expected result |
| --- | --- | --- | --- |
| Does `result.txt` contain `fixed`? | `broken` | `fixed` | `REPAIRED` |
| Does the file exist? | Yes | Yes | `PRESERVED` |

Look for `final_state = COMPLETED`, `candidate_verdict = PASSED` and a positive `audit_event_count` in the JSON output. The script removes its temporary resources on exit.

### Inspect the implementation

- [Evaluation coordinator](coordinator.py) and [verdict rules](pipeline.py) show how the two runs become one report.
- [Concurrent request tests](test_idempotency_concurrency.py) verify that identical retries share one record and conflicting requests fail.
- [Temporal workflow](workflows.py) handles retries and cancellation when durable execution is enabled.
- [Audit test](test_security_audit.py) checks what the system records when someone accesses an evaluation.
- [API routes](evaluations.py) and [end-to-end tests](test_local_evaluation.py) trace a request from submission through report retrieval.

## Results and scope

| Local run | Result |
| --- | --- |
| Two demo runs with a temporary PostgreSQL 16.6 database | Each recorded one repair, one preserved behavior and three audit events |
| Tests with a local PostgreSQL fixture replacing the database container | 372 passed and 27 Docker-specific tests skipped |
| Static checks | Ruff and mypy passed |

The local demo runs used the same migration and evaluation functions as the script. Only the database startup differed from `make demo`. Use the local runner with trusted fixture code. The sample evaluates submitted code changes and does not call an AI model.

Source is available for review. No open-source license is granted.
