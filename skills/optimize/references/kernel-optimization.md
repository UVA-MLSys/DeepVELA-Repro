# Kernel optimization

Read when the profile of the performance run points at one or a few kernels, and the configuration
and engine layers of [the optimization loop](optimization-loop.md#choose-the-layer-from-the-profile)
have stopped paying. Engines and compilers (TensorRT, vLLM/SGLang, `torch.compile`, ONNX Runtime,
the Neuron compiler, XLA) fuse known patterns and pick from kernels someone already wrote; they do
not write new ones. Where no good kernel exists, someone writes it. In MLPerf Inference v6.1 that
happens in four places:

- operators outside the engine's library (TensorRT plugins for RetinaNet NMS and DLRMv2 embedding
  lookup);
- embeddings on non-NVIDIA hardware (AMD's DLRM-v3 embedding-cache kernels);
- new architecture, hardware, and precision at once (Atlas_Inference builds 158 kernels for
  GB10 / Qwen3.6-27B / NVFP4);
- engine kernels that dominate the profile (KRAI's vLLM `fused_moe_kernel`, 35.39% of GPU time).

Every kernel change is tier 2 in [acceptance tiers](acceptance-tiers.md) unless per-sample
equivalence shows it is numerics-preserving, and `experiment_log.py` never keeps a tier 2 change
without the user's `accept`.

## 1. Decide whether a kernel is worth writing

1. Profile the performance run under the benchmark's own harness, then rank:
   `python scripts/rank_bottlenecks.py <trace> --wall-time <seconds> --group-templates --speedup 1.25 2`.
   Pass the wall time: a share of kernel time overstates the end-to-end share whenever the device
   idles. Attach one profiler per run: a `torch.profiler` trace taken under `nsys` or `ncu` has no
   device kernels.
2. Read `ceiling` and `at_speedup`. They are Amdahl bounds. A kernel with a 35% share that becomes
   1.27x faster buys at most about 1.08x end to end. Compare the bound with the budget left and the
   gains still available at the configuration and engine layers.
3. Measure how far the kernel is from the hardware: achieved FLOP/s or bytes/s against peak for its
   dominant resource (roofline). A kernel already near peak has little left regardless of share.
   AccelOpt reports progress as percent of peak for this reason.
4. **Look for an existing kernel before generating one.** A newer engine release, a vendor library
   (cuBLASLt, CUTLASS/CuTe, FlashInfer, hipBLASLt, Composable Kernel, AITER), or the engine's own
   tuned config for these shapes is cheaper to adopt and easier to accept. Fetch their current
   support for the architecture; do not recall it.

Record the ranking, bound, roofline position, and retrieval result under `Optimization` before
proposing a kernel experiment.

## 2. Extract the kernel task

- **Baseline is the kernel currently on the measured path**, at its real shapes, dtypes, layouts,
  and launch configuration, not eager PyTorch. KernelBench-Verified re-scored seven models against
  a TF32 baseline plus hidden tests and the best geomean speedup fell from 1.43x to 0.88x.
- Capture the inputs from the real model, separately per phase where behavior differs (prefill
  and decode for LLMs, as LLM4LLM does), with the shapes and their frequencies from the profile.
- Fix the target: architecture key from `accelerator_matrix.py`, language (Triton on NVIDIA and
  AMD; CUDA/CUTLASS/CuTe DSL; HIP/Composable Kernel; NKI on Trainium; Pallas on TPU), and toolchain
  version.

## 3. Correctness before speed

- Reference output is the current kernel's output on the captured inputs; tolerance follows the
  dtype and is written down before the first candidate.
- Test more than the captured shapes: several input distributions and shapes the candidate was not
  tuned on. Agents hardcode shape assumptions that break on unseen configurations
  (AgentKernelArena), and hidden multi-distribution tests are what removed KernelBench's inflated
  speedups.
- Check peak memory as well as time; KernelBench-Verified found 28% of generated kernels regress it.
- Apply the timing and semantic integrity checks in [acceptance tiers](acceptance-tiers.md#integrity-checks)
  (side streams, deferred computation, cached outputs, precision downgrade) to every candidate.

## 4. Search

Follow AccelOpt's workflow (github.com/zhang677/AccelOpt, `skills/accelopt/SKILL.md`):

- Keep a beam of `B` candidate kernels. For each, a planning step proposes `N` distinct optimization
  plans; an implementing step makes `K` attempts per plan. Multiple plans explore strategies;
  multiple attempts absorb syntax and semantic errors.
- Profile every candidate that passes correctness; keep the best `B` of the `B + B*N*K` for the next
  iteration.
- Keep an experience memory: each item is a slow/fast kernel pair reduced to pseudocode of the
  changed segment plus the generalizable strategy, capped at a fixed size with oldest items dropped.
  Feed it to the next planning step. Record items under `Optimization` so a later task on the same
  architecture can reuse them.
- Stop on the budget, or when percent of peak stops improving across an iteration.

Record `B`, `N`, `K`, the memory cap, and the stopping rule; they are part of the method.

## 5. Integrate and accept

1. Integrate the best candidate into the engine path as one `experiment_log.py` experiment
   (`--tier 2`, the patch and kernel sources inside a tracked directory).
2. **Confirm the new kernel runs.** Profile again and check the replaced kernel's name and time
   changed. A patch that compiles is not evidence it executes: KRAI's published v6.1
   `integration.patch` changes only comments in `fused_moe.py`.
3. Measure end to end with the benchmark's harness, the quality evaluator, output length, and the
   benchmark's audits on the same configuration. An isolated kernel win can vanish or reverse in the
   model (LLM4LLM validates in-model for this reason).
4. `experiment_log.py measure` reports `needs_external_acceptance` on a gain. Show the user the diff,
   the correctness report, the before/after profiles, and the end-to-end result, then record
   `accept` or `decline`.
5. Name the architecture in every claim. A kernel accepted on one architecture is not evidence for
   another.
