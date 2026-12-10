# Optimization loop

Read after gate R. Every change is measured against the reproduced run. Without it, a speedup has
no denominator and a quality drop has no reference.

## Before the first experiment

1. **Measure noise.**
   - Inside the work copy, create every file that will carry a setting an experiment may change
     (flags, environment, configs, patched sources), holding the reproduced values. A file added
     after the baseline makes `propose` refuse.
   - Rerun the reproduced configuration until the baseline has the number of repeats in
     `requirements.md` (default 3). Check each repeat against the `Completion evidence` row.
   - Record the baseline:

     ```bash
     python scripts/experiment_log.py baseline --log <run>/experiments.jsonl --workdir <src> \
       --track . --exclude <data> <outputs> <env> ... --launcher <file> ... --completion pass \
       --completion-evidence <signals read, where> --quality-direction higher|lower \
       --quality-margin R
     ```

     Pass `--quality-absolute-margin A` instead of `--quality-margin R` when the gate is in
     absolute units or the reference is 0.
   - A recorded baseline is immutable, and a failed call writes nothing. A different baseline needs
     a new log.
   - The relative range of these repeats is the smallest gain the loop will believe.
   - `--track` takes directories, usually `.`. An experiment can create or rename files anywhere in
     them, and only tracked directories can be restored. Changes outside them are not restored, so
     make every change there.
   - `--exclude` everything large or produced by runs (data, checkpoints, outputs and logs, caches,
     environments). This also keeps run logs through a revert. Keep `<run>` outside `--workdir` or
     under an excluded path.
   - For a generative workload, also pass the performance run's mean output tokens per sample
     (`--output-length`) and the band from `requirements.md` (`--output-length-band` or
     `--output-length-tolerance`).
2. **Keep per-sample outputs** from the reproduced run (predictions, generated tokens, logits
   where cheap). Tier 0 acceptance compares against them; aggregate accuracy alone cannot.
3. **Profile the reproduced run** under the benchmark's harness and rank kernels with
   `scripts/rank_bottlenecks.py <trace> --wall-time <s>`; keep the trace. This picks the layers
   below and is the before-profile for any kernel experiment.
4. **Write the search space** in `optimization.md` under `Optimization`: every knob you intend to
   touch, its layer and range, and its tier from [acceptance tiers](acceptance-tiers.md). Include the knobs
   you will not touch and why. Agents tend to converge on the first working configuration (median
   InferenceBench run: one non-default vLLM argument set in two hours); a written space makes the
   unexplored part visible.
5. **Plan the equal-budget search arm** unless the user declined it. Run a conventional tuner over
   the tier 0 knobs of the same space with the same budget: SMAC3 (`smac`, used by InferenceBench)
   or Optuna (`optuna`). In InferenceBench this arm beat every agent (11.53x vs 8.08x aggregate), so
   an agent result reported without it cannot be attributed to the agent.

## Choose the layer from the profile

Optimization happens at four layers. Which ones enter the search space depends on what the profile
shows, not on a fixed order, but the cheaper layers are searched first because they are cheaper to
accept and a tuner covers them well.

| Layer | Examples | Usual tier | Enter it when |
|---|---|---|---|
| Configuration | batch size, concurrency, scheduler limits, KV-cache and memory settings, threads, CUDA graphs | 0 | always; the equal-budget search arm covers this layer |
| Engine, compiler, precision | engine swap (TensorRT(-LLM), vLLM, SGLang), `torch.compile`, ONNX Runtime execution provider, Neuron or XLA compile options; BF16/FP8/INT8/FP4 | 0 (compiler without dtype change) or 1 | the device supports it per `accelerator_matrix.py`; the engine's kernels for this model and device are mature |
| Kernel | replace or write the kernel of a dominant operator (Triton, CUDA/CUTLASS, HIP/CK, NKI, Pallas) | 2 unless per-sample equivalence holds | one operator holds a large wall-time share, its Amdahl ceiling exceeds what the layers above still offer, and it is far from the device's peak; see [kernel optimization](kernel-optimization.md) |
| System | tensor/expert parallelism, prefill/decode disaggregation, speculative decoding or MTP, request routing | by effect on outputs | the device count or serving pattern is the bottleneck (communication, idle time between phases) rather than one kernel |

The profile also shows when to leave a layer: repeat it after each `keep`, because the ranking
changes. Where the device has no mature engine path for the model (a new architecture, device, or
precision), the kernel layer may be where the reproduction itself has to start; say so to the user
at gate R rather than discovering it in the loop.

## One experiment

1. **Propose** one change and state the expected effect and why, before editing anything:
   `experiment_log.py propose --id eN --tier T --change ... --hypothesis ...`.
2. **Change one thing** relative to the current best (`experiment_log.py best`). A change that
   needs coupled edits (a quantization flag and its matching KV-cache dtype) is one change; say so.
3. **Measure** with the same harness, inputs, and repeat count as the baseline. Use the quick mode
   for probing and the full measurement for the decision.
   - Before the number goes to the script, read the `Completion evidence` signals for every
     repeat. A run that did not do all its work is `--completion fail`, and its throughput says
     nothing.
   - For tier 0, apply the `Tier 0 equivalence` predicate and tolerance from `requirements.md` to
     per-sample outputs against the reproduced run. For tier 1 and 2, run the quality evaluator.
4. **Decide** with `experiment_log.py measure --id eN --samples ... --completion pass|fail
   --completion-evidence ... [--quality q] [--equivalence pass|fail] [--output-length L]`, with
   `L` from the same performance run as the samples. The script's decision stands.
   - On `revert` or any `reject_*`, the script has already restored the tracked paths to the
     current best, including removing files the candidate added. Check that its output shows
     `restored_to` before the next step.
   - A `needs_*` decision leaves the candidate in place. Supply what it asks for and run `measure`
     again with the same id.
   - If a candidate crashes before it can be measured, run `experiment_log.py restore --reason ...`,
     then diagnose from the restored state, not by patching the broken one.
   - `propose` refuses to start while the tracked paths differ from the current best or an
     experiment is still open.
5. Log the result in one line under `Optimization` in `optimization.md` with the job id and the
   raw log path.

A path that fails once is not a dead path. Before abandoning it, isolate the failure (the flag,
the version, the hardware limit) and record which one it was; InferenceBench agents lost gains by
dropping promising paths after one local failure.

## Budget

Track spend against the floor, target, and ceiling in `requirements.md`:

| Spent | Mode |
|---|---|
| below floor | get the baseline and noise right; fix environment issues |
| floor to half of target | broad exploration across the written space |
| half to all of target | refine the best candidates only |
| target to ceiling | no new directions; finalize |

Reserve enough of the ceiling for one clean rerun of the best configuration from a fresh
environment plus its full quality evaluation. InferenceBench scored runs by relaunching the
submitted launcher in a fresh container; a configuration that only worked in the agent's live
session was a failed run. Preserve the best working state at every keep, not only at the end.

## Integrity

Every change must keep the benchmark measuring the same thing. The disallowed classes and their
signatures are in [acceptance tiers](acceptance-tiers.md#integrity-checks). Check them before
proposing a change, not only at acceptance.
