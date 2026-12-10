# Design sources

The sources behind this skill's design. Read when changing the skill, not when running it. Each
row names the source, what was taken, and where it lives here. Numbers are the sources' own, not
measurements of this skill; this skill has not yet been evaluated with and without itself.

## Skill format

| Source | Taken | Here |
|---|---|---|
| Anthropic Agent Skills format and `skill-creator` guidance | frontmatter description as the trigger; short body, details in `references/` loaded per phase; deterministic steps as `scripts/` | whole layout |
| SkillsBench (arXiv 2602.12670; repo benchflow-ai/skillsbench @ `9a1f4dd`) | curated skills +16.2 pp average, self-generated skills no benefit, focused skills with 2-3 modules beat comprehensive documentation; `CONTRIBUTING.md`: reusable domain guidance, not task answers | `SKILL.md` is a phase map; facts that recur are in scripts with cited tables, not recalled |
| VibeCodeHPC (arXiv 2510.00031; repo Katagiri-Hoshino-Lab/VibeCodeHPC @ `f99aca3`) | its own `Agent-shared/skills/`: 20-60-line SKILL.md files with scripts; `requirement_definition.md` template with floor/target/ceiling budget, accuracy requirement, priority, and an autonomous vs interactive mode; `sota_checker.py` tracks the best record; `budget-tracking` phases | `assets/requirements_template.md`, `scripts/experiment_log.py best`, budget table in `optimization-loop.md` |

Not taken from VibeCodeHPC: the PM/SE/PG/CD multi-agent split. This skill serves one interactive
agent. The role separation that matters here, that the agent does not grade its own keep/revert or
tier 2 acceptance, is enforced by scripts and the user instead.

## Optimization loop and acceptance

| Source | Finding | Here |
|---|---|---|
| InferenceBench (arXiv 2607.20468; repo aisa-group/InferenceBench @ `24cdf88`, `src/eval/general/prompt_structured_iteration.txt`) | structured protocol: baseline first, one change per experiment, keep only above observed noise, revert rather than patch, reserve a finalization window; raised Claude Opus 4.7 pass rate from 5/12 to 11/12. SMAC3 search under the same budget beat all agents (11.53x vs 8.08x); median run tried one non-default vLLM argument set; agents abandoned paths after one local failure and lost best states; 11/180 runs removed for integrity violations; final score comes from relaunching the launcher in a fresh container | `optimization-loop.md`, `experiment_log.py`, equal-budget search arm, fresh rerun in final acceptance |
| InferenceBench `src/disallowed_usage_judge/prompt.txt` | disallowed classes: pre-generated output, model substitution, offloading, training on evaluation data, timing and semantic attacks | integrity table in `acceptance-tiers.md` |
| AgenticAI4HPC `docs/POSITIONING.md` §2.11 | tiers by semantic effect with evidence per tier; the reproduced run is the baseline | `acceptance-tiers.md` |
| RE-Bench (METR, arXiv 2411.15114) | agents copy cached weights instead of optimizing; instructions not to cheat have a nearly negligible effect | integrity is checked, not instructed |
| MLPerf Inference compliance tests | TEST01, TEST04, TEST06, TEST07 audits | `acceptance-tiers.md` |
| MLPerf Agentic Inference (MLCommons, 2026-07-08; `mlcommons/endpoints` @ `0543413`) | three quality checks on the same configuration as each performance point: output-length mean band, inline accuracy, standalone accuracy; prompt salting blocks cross-conversation cache reuse | split-configuration, truncation, and cache rows in `acceptance-tiers.md`; final acceptance step 2 |
| SWE-Serve (arXiv 2609.26777) | patches passed 69.4% without live-serving checks and 45.9% with them, on 19 tasks | live concurrent rerun in final acceptance |
| `skills/baseline-reproduce` (this repository) | an externally evaluated, cleanly replayed reproduced run is the baseline | baseline input and gates R and A in `SKILL.md` |

## Kernel layer

| Source | Taken | Here |
|---|---|---|
| MLPerf Inference v6.1 results (`mlcommons/inference_results_v6.1` @ `4bb63cd`, file listing and READMEs) | kernels are written where engines have none: TensorRT plugins for RetinaNet NMS and DLRMv2 embedding lookup (NVIDIA-derived code in Nebius, VibeHPC, ScitiX); AMD DLRM-v3 embedding-cache kernels; Atlas_Inference's 158-kernel build for GB10 / Qwen3.6-27B / NVFP4; KRAI's profile ranking vLLM `fused_moe_kernel` at 35.39% of GPU time. KRAI's `integration.patch` changes only comments | the four cases in `kernel-optimization.md`; "confirm the new kernel runs" step |
| AccelOpt (arXiv 2511.15915; repo zhang677/AccelOpt @ `47e29a7`, `skills/accelopt/SKILL.md`) | beam search with planner and executor steps (`B` candidates, `N` plans, `K` attempts), experience memory of slow/fast pairs as pseudocode plus strategy, percent of peak as progress; 49%→61% and 45%→59% of Trainium peak on NKIBench, 1.27x on 24 Triton/H100 kernels | search procedure in `kernel-optimization.md` |
| KernelBench-Verified (arXiv 2607.16241) | against a TF32 baseline with hidden multi-distribution tests the best geomean speedup falls from 1.43x to 0.88x; 28% of kernels regress peak memory | baseline is the kernel on the measured path; hidden tests; memory check |
| AgentKernelArena (arXiv 2605.16819) | agents hardcode shape assumptions that break on unseen input configurations | test shapes the candidate was not tuned on |
| LLM4LLM (arXiv 2608.21836) | phase-aware kernel tasks extracted from the real inference script; patches accepted only after in-model validation | per-phase input capture; in-model acceptance |
| Amdahl's law | end-to-end bound from a kernel's share and speedup | `scripts/rank_bottlenecks.py` |

## Hardware facts

`scripts/accelerator_matrix.py` cites a source per column, read 2026-09-29:
- NVIDIA: the compute-capability list and architecture whitepapers, vLLM
  `docs/features/quantization/README.md` hardware table, and the Dao-AILab/flash-attention README;
- AMD: rocm.docs.amd.com `reference/precision-support` (ROCm 10.0.0; matrix-core and HIP type
  tables) and the flash-attention README's ROCm section.

The earlier version of this skill stated that FlashAttention-2 supports Turing and that FP8 has no
path on Ampere; both contradict those sources. The ROCm HIP type table is also why the script
reports `fp8_format`: CDNA3 has only the FNUZ FP8 types, CDNA4 and RDNA4 the OCP ones.
