# Promptset Guidelines (Tested Shape)

## Principles
- Keep each promptset homogeneous in intent.
- Separate retrieval-heavy prompts from computation-heavy prompts.
- Isolate tool-loop prompts; do not mix them with plain QA in same set.
- Use short prompts for velocity testing, long prompts for latency profiling.

## Recommended set taxonomy
- `smoke`: auth + basic completion
- `tool_use`: explicit function-calling and argument shape
- `quota`: high-rate short prompts to trigger 429 edges
- `outage`: periodic health checks with consistent prompt
- `fidelity`: deterministic correctness assertions

## Prompt quality checklist
- Includes clear output format
- Includes explicit tool expectation when needed
- Includes bounded scope and no ambiguous side effects
- Includes one measurable success condition

## Anti-patterns
- Multi-objective prompt in one line
- Mixed natural-language and schema instructions with no delimiter
- Implicit hidden state assumptions across prompts
