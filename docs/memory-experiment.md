# Memory candidates: paired experiment protocol

Question: does attaching shared-memory candidates to a work packet change the outcome of
the work, compared with an identical packet without them?

This protocol is written before any run. Its decision rule is fixed here and must not be
changed after results are seen.

## Arms

- **A, control.** The packet with no memory block.
- **B, candidates.** The same packet with `with_candidates(...)` appended. The orchestrator
  runs the shared-memory search once per issue, before dispatch, and freezes the hits.
- **C, instructed search (optional).** Only where the worker has memory tools. Claude
  workers do not yet, so C is out of scope for the Claude runtime.

## Frozen inputs

For each issue, record in the run directory before dispatch:

- the issue number, acceptance criteria, and base commit;
- the search query and the raw hits returned, as a JSON file;
- the SHA-256 of the candidate block that B receives;
- the candidate block that A does not receive, to show the packets differ only by that block.

Candidates must come from the shared lesson store only. Held-out oracle material must never
appear in a candidate block, and the oracle store is not searched for this experiment.

## Design

- Issues: 8 backlog issues with explicit acceptance criteria and a runnable test suite.
  Choose them before any run, from the open backlog, and record the list.
- Each issue runs once per arm, so 16 runs in total.
- Order is randomized per issue with a fixed seed recorded in the protocol record.
- Each run starts a fresh session on a clean checkout of the same base commit.
- Same model, same profile, same budget and timeout for both arms.
- The reviewer receives the same review packet for both arms and the exact head SHA.

## Measures

Primary:
- **Accepted on first pass.** The coder's change passes the issue's tests, and the reviewer
  returns APPROVE at the exact head with no correction cycle.

Secondary:
- correction cycles until acceptance;
- cost in USD from the runtime summary, and turns;
- **application precision.** Each `applied: <id>` the agent cites, and whether the reviewer
  judges the lesson's conditions to match the task;
- **application rate.** The share of B runs that cite at least one lesson.

Measured from the run artifacts, not from agent claims. A lesson is counted as applied only
if the agent cites its id and the reviewer confirms relevance.

## Decision rule

Fixed before any run.

- **Adopt candidates** (make B the default packet) only if:
  - B accepts at least 2 more issues on first pass than A, and
  - B's cost is no more than 25% above A's, and
  - application precision in B is at least 75%.
- **Reject** if B accepts no more issues than A, or if precision is below 50%.
- **Hold** otherwise, and collect more issues before deciding.

With 8 issues this is a pilot. A result is directional, not a measured rate. Record that in
any write-up.

## Recording

Store each run's packet, summary, verdict, and candidate hash under the run directory, and
write an outcome record per issue with both arms side by side. Do not overwrite a run; a
rerun is a new run with a new id.

## Out of scope

- Changing the lesson store, its ranking, or its schema.
- Giving Claude workers memory identities.
- Any claim about oracle memory, which this experiment does not search.
