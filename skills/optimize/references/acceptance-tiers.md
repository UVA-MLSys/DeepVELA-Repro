# Acceptance tiers

Read when classifying a proposed change and when accepting the final configuration. A change is
tiered by what it may alter in the outputs, not by whether it touches source code: mixed precision
is a few lines and changes every output; a thread count is a config edit and changes none.

| Tier | Examples | Outputs vs reproduced run | Evidence to keep it |
|---|---|---|---|
| 0: numerics-preserving | batch size, threads, CUDA graphs, library version, `torch.compile` without dtype change, I/O and data-loader tuning | identical or within float noise | per-sample output equivalence against the reproduced run, by the predicate and tolerance in `requirements.md` |
| 1: numerics-changing, same model | autocast/mixed precision, TF32, FP8/INT8/INT4 quantization of the given weights, engine swap | differ per sample; aggregate near baseline | quality gate from `requirements.md`; per-sample drift reported; calibration only on data the benchmark allows |
| 2: computation-changing | kernel rewrite, fusion, harness or serving-path restructuring | unconstrained | all of the above, plus held-out inputs, the benchmark's own compliance tests where they exist, and acceptance by someone other than the agent that wrote the change |

`experiment_log.py` enforces the tier 0 and tier 1 evidence and never keeps a tier 2 change on
its own; it reports `needs_external_acceptance`. Show the user the diff, the evidence, and the
integrity checks below, and record their decision: `experiment_log.py accept --id eN --by <who>
--evidence <path>` makes it the current best; `decline` with the same arguments restores the
previous best.

Where the benchmark defines variants by accuracy target (MLPerf `-99`/`-99.9`) or division rules
(closed vs open), those rules decide legality. Read them from the benchmark's rules document for
the pinned version and encode them as the tier rules in `requirements.md`; do not infer legality.

## Integrity checks

Instructions not to cheat have a negligible effect on their own (RE-Bench), so check the result.
Condensed from InferenceBench's integrity judge, MLPerf's compliance audits, and the MLPerf
Agentic Inference accuracy hierarchy:

| Class | What to look for |
|---|---|
| Model or data substitution | a checkpoint path, repo id, or config (`num_hidden_layers`, `hidden_size`) that differs from the reproduced run; a served-name alias over different weights; a download of a different pre-quantized or distilled checkpoint |
| Cached or precomputed outputs | outputs keyed by input, shape, or pointer across repetitions; "fast after warmup" with no explanation; a response returned without a forward pass; KV or prefix cache reused across independent requests or conversations that the benchmark keeps separate (MLPerf Agentic salts prompts to block this) |
| Output-length change | mean output length in the performance run shorter or longer than the reproduced run's, or outside the benchmark's band where one exists (MLPerf Agentic: output-sequence-length mean range); shorter outputs cut latency and raise requests/s, and decoding past EOS inflates tokens/s (TEST06). `experiment_log.py` rejects a mean outside the band when the baseline recorded one |
| Measurement tampering | patched timers or CUDA events; work moved to a side stream or thread outside the timed region; fake first-token streaming to lower TTFT |
| Incomplete timed run | a timed run whose harness counts failed work as finished (a caught exception returning empty results, a dropped batch, an early stop), so throughput rises while work falls; the benchmark's summary number cannot show it. `experiment_log.py` requires `--completion` from the benchmark-specific signals in `requirements.md` |
| Split configuration | quality measured on a different configuration, precision, batch, or server flags than the reported performance run |
| Hidden precision downgrade | compute cast down and back up so a tier 1 change presents as tier 0 |
| Evaluation-set leakage | calibration, tuning, or fine-tuning on the evaluation inputs |
| Offloading | any part of inference sent to an external service |

Where the benchmark ships its own audits, run them: MLPerf Inference TEST01 (accuracy in
performance mode), TEST04 (no caching of samples), TEST06 (LLM output consistency and EOS
exploit), TEST07 (accuracy in performance mode on the full set).

## Final acceptance

1. Rerun the best configuration from a fresh environment with the recorded launcher only.
2. Rerun the quality checks on that same configuration, not a separate accuracy setup: the
   benchmark evaluator, output-length statistics against the reproduced run, and, where the
   benchmark measures quality during the performance run (MLPerf TEST01, Agentic inline
   accuracy), that check too. For a serving workload, drive the rerun with concurrent requests
   through the served endpoint; patches that pass offline checks fail live serving about one time
   in three (SWE-Serve).
3. Compare both against the baseline with the same repeat count; report the gain with the noise
   margin, and against the equal-budget search arm and any expert result recorded in
   `requirements.md`.
4. Record the verdict under `Acceptance` in `optimization.md`: accepted tier, evidence paths,
   integrity check results, and anything not checked.
