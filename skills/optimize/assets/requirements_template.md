# Requirements

Copy to the run directory as `requirements.md`. Fill `Value` and `Source` from the repository and
the user's request first; ask only for what stays `unresolved`. `scripts/requirements_check.py`
reads the two tables below, so keep their column order.

`Defining` is `yes` (always asked if unresolved) or `no` (defaulted and shown to the user).

Source is one of: `user` (quote or paraphrase in Value), `repo:<path>[:line]`, `doc:<url> (<date>)`,
`default` (the skill's default, to be confirmed), or `unresolved`.

## Requirements

| Field | Defining | Value | Source |
|---|---|---|---|
| Baseline run (`baseline-reproduce` run directory, externally evaluated and cleanly replayed) | yes | | unresolved |
| Optimization objective (metric, unit, direction, scenario) | yes | | unresolved |
| Quality gate (metric, direction, reference, allowed worsening: relative, or absolute in the metric's units if the reference can be 0) | yes | | unresolved |
| Allowed change tiers and rules (tier 0/1/2; legality rules) | yes | | unresolved |
| Hardware target (accelerator vendor and model, count, node type) | yes | | unresolved |
| Stop predicate (target, or budget ceiling) | no | budget ceiling reached, or two consecutive experiments below noise | default |
| Budget floor / target / ceiling (GPU-hours or wall-clock) | no | | unresolved |
| Scheduler facts (account, partition, reservation, QoS) | no | same as the baseline run | default |
| Environment policy (container, uv, conda; network access) | no | the baseline run's environment | default |
| Measurement repeats per configuration | yes | 3 | default |
| Tier 0 equivalence (per-sample predicate and tolerance, with the outputs it compares against) | yes | | unresolved |
| Completion evidence (the benchmark's own signals that a timed run did all the work it was issued: output counts against issued work, harness error markers, early-stop flags) | yes | | unresolved |
| Output-length band (generative: benchmark's band or relative tolerance; `n/a` otherwise) | yes | | unresolved |
| Comparison arms (reproduced baseline, equal-budget search, expert result) | yes | reproduced baseline; equal-budget search | default |
| Interaction mode (checkpoint at each gate, or only on blocks) | no | checkpoint at each gate | default |

## Claims

Every fact the user stated that the plan depends on: hardware capability, metric names and units,
reference numbers, "the paper/README says", version or flag behavior. Verdict is one of `pending`,
`verified`, `contradicted`, `unverifiable`. A `contradicted` or `unverifiable` row needs a
Resolution the user agreed to before the plan is final.

| Claim | Said by | Checked against | Verdict | Resolution |
|---|---|---|---|---|

## Suggestions raised

Things the user did not ask about but the plan should consider (a missing comparison arm, a
cheaper route, a known failure of the chosen backend on this hardware). Record the user's answer.

| Suggestion | Why | User answer |
|---|---|---|
