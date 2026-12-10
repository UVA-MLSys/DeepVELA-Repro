---
name: optimize
description: Optimize a reproduced benchmark's speed, throughput, latency, or energy against the reproduced run under a quality gate, starting from a baseline-reproduce run that passed external evaluation and clean replay. Use when the user wants to make a reproduced workload faster or cheaper (batch size, precision, FP8/INT8/FP4 quantization, serving engine, compiler, custom or agent-generated kernels) without breaking accuracy, or to compare an optimized run against its baseline.
---

# Optimize against the reproduced run

The reproduced run from `skills/baseline-reproduce` is the baseline. It gives every later speedup
its denominator and every quality check its reference.

- Start only from a run directory that passed external evaluation and clean replay. Without one,
  reproduce first.
- Write to `runs/optimization/<benchmark>/<YYYY-MM-DD-HH-MM-SS>/`: `requirements.md`,
  `optimization.md`, and `experiments.jsonl`.
- Name the baseline run directory in `requirements.md`.

| Phase | Do | Read | Ends with |
|---|---|---|---|
| 1. Requirements | Copy `assets/requirements_template.md` to `requirements.md`; fill it from the baseline run and the request; check the user's claims; ask once for what remains | this file | **Gate R**: `requirements_check.py` reports `plan_ready`, and the user confirmed the plan |
| 2. Optimize | Measure noise, profile and rank bottlenecks, choose layers (configuration, engine/precision, kernel, system), run one-change experiments decided by `experiment_log.py`, run the equal-budget search arm | [optimization loop](references/optimization-loop.md), [kernel optimization](references/kernel-optimization.md), [accelerator, backend, and precision](references/accelerator-backend-selection.md), [acceptance tiers](references/acceptance-tiers.md) | best configuration with tier and evidence |
| 3. Accept | Fresh-environment rerun, quality rerun, integrity checks, comparison against all arms | [acceptance tiers](references/acceptance-tiers.md#final-acceptance) | **Gate A**: the user accepts or rejects the result |

## Working rules

- **Look before asking.** Fill what the baseline run and the repository answer, then ask for every
  missing defining field in one message with options and a recommendation, and state the defaults
  you will use for the rest.
- **A user's fact is a claim.** Record it in the `Claims` table and check it against a primary
  source (installed version, pinned repo, versioned docs) before building on it. If the request
  names a method but the goal is a metric, treat the method as one candidate.
- **Fetch, don't recall,** version-dependent facts: supported-hardware tables, flag names,
  defaults. Record URL, date, and the installed version. A fetched source overrides this skill.
- **Profile before choosing where to optimize.** Rank kernels from a profile of the performance
  run and bound each with Amdahl's law; search configuration and engine settings before writing
  kernels, and write a kernel only where the profile and the bound justify it.
- **Change one thing, measure, let the script decide.** Keep/revert comes from
  `experiment_log.py`, not from reading one noisy number. Revert a broken state; do not patch it.
- **The benchmark decides quality.** Quality comes from the benchmark-owned evaluator on the same
  configuration as the performance run. Changes that alter what the benchmark measures are
  rejected, however fast.

## Record

`optimization.md` keeps these headings, in order: `Baseline`, `Environment and inputs`,
`Optimization`, `Acceptance`. `Baseline` names the baseline run directory, its evaluator metrics,
and the log they were read from. A metric appears with the file it was read from.

## Scripts

Run from this skill's directory; each prints JSON and has `--help`.

- `scripts/requirements_check.py <run>/requirements.md`: what still blocks gate R.
- `scripts/accelerator_matrix.py --query | --compute-cap X | --gfx gfxN | "<name>"`: cited
  precision and attention-kernel support for the allocated NVIDIA or AMD device.
- `scripts/rank_bottlenecks.py <trace> --wall-time S`: kernels ranked by time share, with Amdahl
  ceilings, from a `torch.profiler` trace, an Nsight Systems kernel summary, or any kernel CSV.
- `scripts/experiment_log.py baseline | propose | measure | accept | decline | restore | best |
  summary`: the experiment log, its keep/revert rule, and snapshot/restore of the tracked
  configuration paths; `accept`/`decline` record the user's decision on a tier 2 change.

Why the skill is built this way, with sources: [design sources](references/design-sources.md).
