#!/usr/bin/env python3
"""Precision and attention-kernel support for an accelerator, from a fixed, cited table.

Architecture cutoffs are easy to misremember, and a user's or a document's statement about them is
a claim to check, not a fact to reuse. This script answers from a table with a source per column,
keyed by the architecture identifier the vendor tool reports: compute capability for NVIDIA,
`gfx` target for AMD.

Columns separate what the hardware has (`*_matrix`, `fp8_format`) from what one software stack has
kernels for (`vllm_*`, `flash_attention_*`). A hardware `true` does not mean the installed backend
version uses it. `fp8_format` matters for tier 1 changes: CDNA3 (MI300) implements the FNUZ FP8
variants, NVIDIA, CDNA4, and RDNA4 the OCP ones, so an OCP FP8 checkpoint on MI300 goes through a
conversion whose numerics differ.

Input, in order of preference:
    --query                 run the vendor tool here (`nvidia-smi --query-gpu=name,compute_cap`,
                            then `rocminfo`). Only meaningful inside an allocation; a login node
                            has no accelerator to query.
    --compute-cap 8.0       NVIDIA compute capability
    --gfx gfx942            AMD gfx target
    --hardware-identity F   a CSV whose first data row is "<name>[, <compute_cap or gfx>...]"
    "<device name>"         a name string, resolved by a pattern table

Feature values are true, false, or null. null means the cited source does not state support for
that architecture: check the vendor's or backend's current documentation for the installed
version, record the URL and date, and extend the table. `"recognized": false` means the device is
not in the table (including every vendor other than NVIDIA and AMD); references/
accelerator-backend-selection.md lists the identity command and documentation for those.

Exit status is 0 on any lookup, 2 when --query finds no accelerator.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

AS_OF = "2026-09-29"

SOURCES = {
    "nvidia": {
        "architecture": "https://developer.nvidia.com/cuda-gpus",
        "bf16_matrix": "NVIDIA Ampere architecture whitepaper: BF16 Tensor Cores from SM80",
        "int8_matrix": "NVIDIA Turing architecture whitepaper: INT8 Tensor Cores from SM75; Volta has DP4A only",
        "fp8_matrix": "NVIDIA Ada, Hopper, and Blackwell architecture whitepapers: FP8 Tensor Cores",
        "fp8_format": "OCP 8-bit Floating Point Specification (E4M3/E5M2), implemented by NVIDIA FP8 Tensor Cores",
        "fp4_matrix": "NVIDIA Blackwell architecture: FP4 (NVFP4) Tensor Cores; no earlier architecture",
        "vllm_fp8_w8a8": "vLLM docs/features/quantization/README.md hardware table, llm-compressor FP8 (W8A8): Ada, Hopper",
        "vllm_fp8_weight_only": "vLLM docs/features/quantization/README.md hardware table, Marlin (GPTQ/AWQ/FP8/FP4): Turing*, Ampere, Ada, Hopper",
        "flash_attention_2": "github.com/Dao-AILab/flash-attention README: Ampere, Ada, Hopper; Turing only via the separate flash-attention-turing fork",
        "flash_attention_3": "github.com/Dao-AILab/flash-attention README: Hopper (H100/H800), CUDA >= 12.3",
        "flash_attention_4": "github.com/Dao-AILab/flash-attention README: Hopper and Blackwell (e.g. H100, B200)",
    },
    "amd": {
        "architecture": "AMD LLVM AMDGPU processor table (gfx target per product)",
        "bf16_matrix": "rocm.docs.amd.com reference/precision-support, 'Matrix core support' table (ROCm 10.0.0)",
        "int8_matrix": "rocm.docs.amd.com reference/precision-support, 'Matrix core support' table (ROCm 10.0.0)",
        "fp8_matrix": "rocm.docs.amd.com reference/precision-support, 'Matrix core support' table (ROCm 10.0.0)",
        "fp8_format": "rocm.docs.amd.com reference/precision-support, 'HIP C++ type' table: __hip_fp8_*_fnuz on CDNA3; __hip_fp8_e4m3/e5m2 (OCP) on CDNA4, RDNA4",
        "fp4_matrix": "rocm.docs.amd.com reference/precision-support, 'Matrix core support' table: float4 on CDNA4 only",
        "flash_attention_2_ck": "github.com/Dao-AILab/flash-attention README, ROCm CK backend: MI200x, MI250x, MI300x, MI355x, RDNA 3/4",
        "flash_attention_2_triton": "github.com/Dao-AILab/flash-attention README, ROCm Triton backend (aiter): CDNA (MI200, MI300) and RDNA",
    },
}

_NVIDIA_NONE = {"vllm_fp8_w8a8": None, "vllm_fp8_weight_only": None, "flash_attention_2": None}


def _nv(arch, bf16, int8, fp8, fp4, w8a8, w8, fa2, fa3, fa4):
    return {"vendor": "nvidia", "architecture": arch, "bf16_matrix": bf16, "int8_matrix": int8,
            "fp8_matrix": fp8, "fp8_format": "ocp" if fp8 else None, "fp4_matrix": fp4,
            "vllm_fp8_w8a8": w8a8, "vllm_fp8_weight_only": w8, "flash_attention_2": fa2,
            "flash_attention_3": fa3, "flash_attention_4": fa4}


# NVIDIA, keyed by compute capability. Blackwell SM100 and SM120 differ in what third-party
# kernels target, so they are separate rows; null where the column's source is silent.
_NVIDIA: dict[str, dict] = {
    "7.0": _nv("Volta", False, False, False, False, False, False, False, False, False),
    "7.5": _nv("Turing", False, True, False, False, False, True, False, False, False),
    "8.0": _nv("Ampere", True, True, False, False, False, True, True, False, False),
    "8.6": _nv("Ampere", True, True, False, False, False, True, True, False, False),
    "8.9": _nv("Ada Lovelace", True, True, True, False, True, True, True, False, False),
    "9.0": _nv("Hopper", True, True, True, False, True, True, True, True, True),
    "10.0": {**_nv("Blackwell (datacenter)", True, True, True, True, None, None, None, False, True), **_NVIDIA_NONE},
    "10.3": {**_nv("Blackwell Ultra (datacenter)", True, True, True, True, None, None, None, False, None), **_NVIDIA_NONE},
    "12.0": {**_nv("Blackwell (workstation/consumer)", True, True, True, True, None, None, None, False, None), **_NVIDIA_NONE},
}


def _amd(family, bf16, int8, fp8, fp8_format, fp4, fa2_ck, fa2_triton):
    return {"vendor": "amd", "architecture": family, "bf16_matrix": bf16, "int8_matrix": int8,
            "fp8_matrix": fp8, "fp8_format": fp8_format, "fp4_matrix": fp4,
            "flash_attention_2_ck": fa2_ck, "flash_attention_2_triton": fa2_triton}


# AMD, keyed by gfx target. RDNA 3.5 (gfx115x) is not a column in the ROCm table, so null.
_AMD: dict[str, dict] = {
    "gfx908": _amd("CDNA1", True, True, False, None, False, None, None),
    "gfx90a": _amd("CDNA2", True, True, False, None, False, True, True),
    "gfx942": _amd("CDNA3", True, True, True, "fnuz", False, True, True),
    "gfx950": _amd("CDNA4", True, True, True, "ocp", True, True, True),
    "gfx1030": _amd("RDNA2", True, True, False, None, False, None, True),
    "gfx1100": _amd("RDNA3", True, True, False, None, False, True, True),
    "gfx1101": _amd("RDNA3", True, True, False, None, False, True, True),
    "gfx1102": _amd("RDNA3", True, True, False, None, False, True, True),
    "gfx1150": _amd("RDNA3.5", None, None, None, None, None, None, None),
    "gfx1151": _amd("RDNA3.5", None, None, None, None, None, None, None),
    "gfx1200": _amd("RDNA4", True, True, True, "ocp", False, True, True),
    "gfx1201": _amd("RDNA4", True, True, True, "ocp", False, True, True),
}

# Name pattern -> key. Word boundaries keep "A10" from matching "A100" and "L4" from "L40";
# more specific patterns still come first.
_NAMES: list[tuple[str, str]] = [
    (r"\bGB300\b|\bB300\b", "10.3"),
    (r"\bGB200\b|\bB200\b|\bB100\b", "10.0"),
    (r"RTX PRO \d{4}.*Blackwell|RTX 50\d0", "12.0"),
    (r"\bGH200\b|\bH200\b|\bH100\b|\bH800\b|\bH20\b", "9.0"),
    (r"RTX \d000 Ada|\bL40S?\b|\bL4\b|RTX 40\d0", "8.9"),
    (r"\bA100\b|\bA800\b|\bA30\b", "8.0"),
    (r"RTX A\d{4}|\bA40\b|\bA10G?\b|\bA16\b|RTX 30\d0", "8.6"),
    (r"\bT4\b|RTX 20\d0|Quadro RTX", "7.5"),
    (r"\bV100\b|TITAN V\b", "7.0"),
    (r"\bMI35[05]X?\b", "gfx950"),
    (r"\bMI30[08][AX]?\b|\bMI325X?\b", "gfx942"),
    (r"\bMI2[15]0X?\b", "gfx90a"),
    (r"\bMI100\b", "gfx908"),
    (r"Radeon 80[46]0S|Ryzen AI Max", "gfx1151"),
    (r"RX 9070", "gfx1201"),
    (r"RX 7900", "gfx1100"),
]


def _key_from_name(name: str) -> str | None:
    for pattern, key in _NAMES:
        if re.search(pattern, name, flags=re.IGNORECASE):
            return key
    return None


def lookup(name: str | None = None, key: str | None = None) -> dict:
    resolved = key or (_key_from_name(name) if name else None)
    table = _AMD if resolved and resolved.startswith("gfx") else _NVIDIA
    result: dict = {"device_name": name, "arch_key": resolved, "as_of": AS_OF}
    if resolved not in table:
        result.update({"recognized": False,
                       "next_step": "see references/accelerator-backend-selection.md for this vendor's identity "
                                    "command and documentation; extend the table from a cited source, do not guess"})
        return result
    features = table[resolved]
    result.update({"recognized": True, "arch_key_from": "input" if key else "name pattern", **features})
    result["null_means"] = "source silent for this architecture: check the vendor's or backend's current docs"
    result["sources"] = SOURCES[features["vendor"]]
    return result


def _run(command: list[str]) -> str | None:
    try:
        return subprocess.run(command, capture_output=True, text=True, check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _query() -> tuple[str | None, str] | None:
    output = _run(["nvidia-smi", "--query-gpu=name,compute_cap", "--format=csv,noheader"])
    if output and output.strip():
        parts = [part.strip() for part in output.strip().splitlines()[0].split(",")]
        if len(parts) >= 2:
            return parts[0], parts[1]
    output = _run(["rocminfo"])
    if output:
        gfx = re.search(r"^\s*Name:\s*(gfx\w+)", output, flags=re.MULTILINE)
        if gfx:
            marketing = re.search(r"Marketing Name:\s*(.+)", output[gfx.start():])
            return (marketing.group(1).strip() if marketing else None), gfx.group(1)
    return None


def _from_identity_csv(path: Path) -> tuple[str | None, str | None]:
    if not path.exists():
        return None, None
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or "=" in line.split(",")[0] or line.lower().startswith("name"):
            continue  # blank, key=value metadata, or a header row
        parts = [part.strip() for part in line.split(",")]
        key = next((p for p in parts[1:] if re.fullmatch(r"\d+\.\d+|gfx\w+", p)), None)
        return parts[0], key
    return None, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("device_name", nargs="?", default=None)
    source.add_argument("--query", action="store_true")
    source.add_argument("--compute-cap")
    source.add_argument("--gfx")
    source.add_argument("--hardware-identity", type=Path)
    args = parser.parse_args()

    if args.query:
        queried = _query()
        if queried is None:
            print(json.dumps({"error": "no NVIDIA or AMD accelerator answered here; run inside an allocation, "
                                       "or use the vendor command in accelerator-backend-selection.md"}, indent=2))
            return 2
        result = lookup(*queried)
    elif args.compute_cap or args.gfx:
        result = lookup(key=args.compute_cap or args.gfx)
    elif args.hardware_identity:
        name, key = _from_identity_csv(args.hardware_identity)
        result = lookup(name, key) if name else {
            "recognized": False, "error": f"no device row in {args.hardware_identity}"}
    else:
        result = lookup(args.device_name)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
