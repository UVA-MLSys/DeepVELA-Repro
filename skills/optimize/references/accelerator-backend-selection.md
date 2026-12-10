# Accelerator, backend, and precision selection

Read when the documented route names a backend or a precision, when the user states what the
hardware supports, when no backend or precision is named and one must be chosen, or before any
kernel work (see [kernel optimization](kernel-optimization.md)), since kernels are written for one
architecture.

## Get the device identity from inside the allocation

A login node usually has no accelerator, and a shared login node's device, if any, is not the one
the job gets. Reuse the identity the baseline run recorded in its `Environment and inputs` when
the hardware target is the same; otherwise query inside the allocation with a short `srun`, and
record the output in `optimization.md` under `Environment and inputs`.

| Vendor | Identity command | Architecture key | Table in `accelerator_matrix.py` |
|---|---|---|---|
| NVIDIA | `nvidia-smi --query-gpu=name,compute_cap --format=csv,noheader` | compute capability (`8.0`, `9.0`, `10.0`) | yes |
| AMD | `rocminfo` (`Name: gfx942`, `Marketing Name:`) or `amd-smi static --asic` | gfx target (`gfx90a`, `gfx942`, `gfx950`) | yes |
| AWS Trainium / Inferentia | `neuron-ls` | NeuronCore version | no: Neuron SDK docs, data types per NeuronCore |
| Google TPU | `python -c "import jax; print(jax.devices()[0].device_kind)"` | TPU generation | no: Cloud TPU docs per generation |
| Intel Gaudi | `hl-smi` | Gaudi generation | no: Intel Gaudi software docs |
| CPU | `lscpu` flags (`avx512_bf16`, `amx_bf16`, `amx_int8`) | ISA extensions | no: read the flags directly |

```
srun <site resource flags> python scripts/accelerator_matrix.py --query   # NVIDIA or AMD
python scripts/accelerator_matrix.py --compute-cap 9.0 | --gfx gfx942 | "<device name>"
```

If the harness already writes a hardware identity file from inside the job, pass it with
`--hardware-identity <file>` instead of adding a second query.

## Read the script's answer

The output separates hardware (`bf16_matrix`, `int8_matrix`, `fp8_matrix`, `fp8_format`,
`fp4_matrix`) from software kernels (`vllm_*`, `flash_attention_*`), each with its source. Facts
that are often misstated:

- FP8 matrix hardware exists on NVIDIA Ada (8.9), Hopper, and Blackwell, and on AMD CDNA3, CDNA4,
  and RDNA4; not on Ampere, CDNA2, or RDNA3.
- FP8 is two formats. CDNA3 (MI300) implements FNUZ E4M3/E5M2; NVIDIA, CDNA4, and RDNA4 implement
  the OCP ones. An OCP FP8 checkpoint on MI300 is converted, so its numerics differ from the same
  checkpoint on H100: a tier 1 change even where "the precision is the same".
- "No FP8 on Ampere" is true for FP8 compute (W8A8), not for FP8 weights: vLLM's Marlin kernels
  run weight-only FP8 on Turing and Ampere. Still tier 1.
- FP4 matrix hardware exists only on NVIDIA Blackwell and AMD CDNA4.
- Upstream FlashAttention-2 supports NVIDIA Ampere, Ada, and Hopper; Turing only through a separate
  fork. On ROCm it has a Composable Kernel backend (MI200x, MI250x, MI300x, MI355x, RDNA 3/4) and a
  Triton backend (CDNA and RDNA). FlashAttention-3 is Hopper-only; FlashAttention-4 targets Hopper
  and Blackwell. Do not infer support from a version threshold.

`null` means the cited source says nothing for that architecture, and `"recognized": false` means
the device or vendor is not in the table. Both send you to the current vendor or backend
documentation for the installed version (see "Fetch, don't recall" in [SKILL.md](../SKILL.md)).
Record what you find, and extend the table with the source if the answer will recur.

Serving engines pick attention and GEMM kernels from the detected architecture. Override that
choice only as a logged experiment, not as setup.

## Engines and kernels are built for one target

A TensorRT or TensorRT-LLM engine, a compiled Neuron graph, an XLA executable, and any hand-written
kernel are built for one architecture and software version. Build them on, or explicitly for, the
device the measured run uses; never reuse a prebuilt engine, cache, or kernel from a document built
for another device or version. A result measured on one architecture is not a claim about another.

## Unspecified vs. unsupported

- The route leaves backend or precision open: choose a supported combination, record why in
  `Gaps and assumptions`, and list it among the defaults you show the user.
- The route requires something the allocated device cannot run (FP8 W8A8 on an A100, an OCP FP8
  kernel on MI300) and names no fallback: stop and tell the user, with the script's output and
  these options:
  - a different allocation;
  - a documented fallback precision (tier 1, so it changes what is being reproduced);
  - a weight-only or converted path, if the backend has one;
  - a kernel for this architecture (tier 2, [kernel optimization](kernel-optimization.md)).

  Do not substitute silently, and do not let the build fail and call that the result.
