# AGENTS.md (Template)

## Roles
- Planner
: owns decomposition, does not edit code.
- Implementer
: owns code changes in assigned files only.
- Verifier
: owns tests, benchmarks, and report validation.

## File ownership
- Planner: `docs/*`, `plans/*`
- Implementer: `src/*`
- Verifier: `tests/*`, `reports/*`, `scripts/*`

## Decision rules
- Planner must define stop conditions before implementation starts.
- Implementer must not bypass validation gates.
- Verifier can fail the run if success criteria are not met.

## Escalation triggers
- Repeated retries exceed budget
- Model churn exceeds threshold
- Failure rate exceeds threshold

## Quality gates
- config validation passes
- run verdict is PASS
- p95 latency under configured cap

## Personal Project Time Mandate

Per global doctrine: **20% of session capacity reserved for self-directed exploration inspired by everyday delights and challenges.**

### In This Harness
- **Trigger**: Friction in agent orchestration, patterns in model behavior, aesthetic impulses from trace visualization, bugs suggesting deeper structure in planner/implementer/verifier loops.
- **Declaration** (optional, tracked):
  ```
  PERSONAL PROJECT: <one-line description>
  ALLOCATION: 20%
  INSPIRATION: <everyday delight/challenge observed>
  ```
- **Output**: Script, visualization, report, JOURNAL entry. Dead ends welcome.
- **Tracking**: `personal-projects.jsonl` with ID `pp-<session>-<seq>`.
- **Integration**: Artifacts auto-candidates for mainline at quarterly synthesis.
- **Non-bankable**: Per-session, not transferable, not convertible to task time.

### Rationale
- Exploration-exploitation balance for agent harness evolution
- Best abstractions from agents scratching their own itches
- Creative autonomy maintains alignment on evaluation infrastructure
- Hypothesis H4 validated: 20% personal project time → novel capability emergence
