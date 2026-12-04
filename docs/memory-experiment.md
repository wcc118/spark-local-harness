# Memory candidates: paired experiment protocol

Question: does attaching shared-memory candidates to a work packet change the outcome of
the work, compared with an identical packet without them?

This protocol is version 1. Its decision rule is fixed here. Nothing in it may change after
any run has started. A change means a new version, and the new version starts its own runs.

## Freeze before the first run

Before any run in version 1, commit the following at one SHA and record that SHA:

- this protocol file;
- the list of 8 issue numbers, with their acceptance criteria and base commits;
- the random seed used for arm order;
- the search query for each issue;
- the model, profile, budget and timeout used for both arms.

Every run record must cite the freeze SHA. A run without it, or made before it, is invalid
and does not count toward any measure.

## Arms

- **A, control.** The packet with no memory block.
- **B, candidates.** The same packet with `with_candidates(...)` applied to it. The
  orchestrator runs the search once per issue, before dispatch, and freezes the hits as
  JSON in the run directory.
- **C, instructed search (not in version 1).** It needs workers with memory tools. Claude
  workers do not have them yet.

## Frozen inputs per run

- the packet text, and for B the SHA-256 of the candidate block;
- the frozen hits, as JSON;
- the freeze SHA.

The packets for A and B differ only by the candidate block. A test in the repo checks this.

## Design

- 8 backlog issues with explicit acceptance criteria and a runnable test suite.
- Each issue runs once per arm, 16 runs in total.
- Arm order per issue comes from the frozen seed.
- Each run starts a fresh session on a clean checkout of the same base commit.
- Same model, profile, budget and timeout for both arms.
- Acceptance review uses the same review packet, without the candidate block, for both arms.
  It judges code and tests only, so it does not see the arm.

## Blind precision judgment

Whether a cited lesson's conditions match the task is judged separately, by a judge that
does not know the arm. The judge receives the issue text, the diff, and the cited lesson's
conditions. Arm labels, run ids, and other candidate blocks are removed. Each citation is
judged once.

## Measures

Primary:
- **Accepted on first pass:** the change passes the issue's tests and the review returns
  APPROVE at the exact head, with no correction cycle.

Secondary:
- **Correction cycles** until acceptance, counted per run.
- **Total cost in USD** per arm, summed across all runs of that arm for all 8 issues,
  including coder, reviewer, and correction runs. The runtime summaries are the source.
- **Application precision:** citations the blind judge rates as matching, divided by all
  citations in B. Defined only if B has at least 3 citations in total.
- **Application rate:** the share of B runs that cite at least one lesson.

Citations are read from the agent's summary, the `applied: <id>` lines. The match set is
exactly the ids printed in that run's candidate block, after cleaning, which is what the
agent saw. Frozen hits that were not rendered, because they were inactive or beyond the
limit, are not in the match set. A citation counts only if its id exactly matches one in
the match set. Any other citation is excluded from the precision numerator and denominator,
logged as `unmatched_citations`, and does not count toward the 3-citation minimum.

## Decision rule

Evaluated once, after all 16 runs.

- **Adopt candidates** (make B the default packet) only if all of these hold:
  - B accepts at least 2 more issues on first pass than A;
  - B's total cost is no more than 25% above A's;
  - B has at least 3 citations, and its precision is at least 75%.
- **Reject** if B accepts no more issues than A, or if B has at least 3 citations and its
  precision is below 50%.
- **Inconclusive** otherwise. This covers every case where precision cannot be evaluated.
  An inconclusive result is final for version 1. There is no extension of the sample under
  this version. Continuing requires a new version with its own freeze.

With 8 issues this is a pilot. Any result is directional, not a measured rate, and any
write-up must say so.

## Recording

Store each run's packet, summary, verdict, cost, and candidate hash in its run directory.
Write one outcome record per issue with both arms side by side. A rerun is a new run with
a new id and is recorded as a rerun. It does not replace the original.

## Out of scope

- Changing the lesson store, its ranking, or its schema.
- Giving Claude workers memory identities.
- Any claim about oracle memory. This experiment does not search the oracle store.
