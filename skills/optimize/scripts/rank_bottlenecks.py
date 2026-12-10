#!/usr/bin/env python3
"""Rank device kernels by time share and bound what optimizing each one can buy end to end.

Reads a profile of the performance run and prints, per kernel (or per kernel family):
    share        kernel time / denominator
    ceiling      1 / (1 - share): end-to-end speedup if this kernel took zero time
    at_speedup   1 / ((1 - share) + share / s) for each --speedup s: the Amdahl estimate if the
                 kernel alone became s times faster

The denominator is total device-kernel time unless --wall-time gives the measured region's wall
time. Kernel-time share overstates the end-to-end share whenever the device idles (host overhead,
input stalls, inter-turn gaps), so pass --wall-time when the claim is about end-to-end speed; the
output says which denominator was used. These are upper bounds from Amdahl's law, not
predictions: overlap, launch overhead, and batching changes are not modeled.

Amdahl bounds need each share to be a fraction of one serial critical path. When summed kernel time
exceeds --wall-time (overlapping streams or devices), a Chrome trace holds kernels from several
devices, or any share exceeds 1, the output sets `amdahl_valid: false`, reports shares only, and
says why. Rank one device's profile, or reduce durations to critical-path time, to get bounds.

Input formats (auto-detected by extension, override with --format):
    chrome   torch.profiler `export_chrome_trace` JSON (events with cat "kernel"); the same format
             on CUDA and ROCm
    nsys     `nsys stats --report cuda_gpu_kern_sum --format csv` output ("Total Time (ns)", "Name")
    csv      any CSV; name the columns with --name-col and --time-col (e.g. a rocprofv3 kernel
             stats file); time unit given by --time-unit

Usage:
    python rank_bottlenecks.py trace.json --top 10 --speedup 1.27 2
    python rank_bottlenecks.py kern_sum.csv --wall-time 5236.46 --group-templates
    python rank_bottlenecks.py stats.csv --format csv --name-col Name --time-col TotalDurationNs --time-unit ns
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

_UNIT_SECONDS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}


def _strip_balanced(text: str, open_char: str, close_char: str) -> str:
    out, depth = [], 0
    for char in text:
        if char == open_char:
            depth += 1
        elif char == close_char and depth:
            depth -= 1
        elif depth == 0:
            out.append(char)
    return "".join(out)


def _family(name: str) -> str:
    """Strip template arguments and the trailing call signature so instantiations of one kernel
    group, while keeping namespace qualifiers such as `(anonymous namespace)` that distinguish
    different kernels (PyTorch's softmax and layer-norm kernels share a namespace prefix)."""
    stripped = name.replace("(anonymous namespace)", "anon").replace("<unnamed>", "anon")  # torch trace / nsys
    stripped = _strip_balanced(stripped, "<", ">")
    stripped = re.sub(r"\([^()]*\)\s*$", "", stripped.strip())  # trailing parameter list only
    stripped = re.sub(r"^void\s+", "", stripped).strip()
    return stripped or name


def _from_chrome(path: Path) -> tuple[dict[str, tuple[float, int]], dict]:
    data = json.loads(path.read_text())
    events = data["traceEvents"] if isinstance(data, dict) else data
    totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0])
    devices, streams = set(), set()
    for event in events:
        if event.get("ph") == "X" and event.get("cat") == "kernel":
            totals[event["name"]][0] += float(event.get("dur", 0.0)) * 1e-6  # chrome trace dur is in us
            totals[event["name"]][1] += 1
            args = event.get("args", {})
            devices.add(args.get("device", event.get("pid")))
            streams.add((args.get("device", event.get("pid")), args.get("stream", event.get("tid"))))
    meta = {"devices_seen": len(devices), "streams_seen": len(streams)}
    return {name: (seconds, count) for name, (seconds, count) in totals.items()}, meta


def _from_csv(path: Path, name_col: str, time_col: str, unit: str, count_col: str | None) -> dict[str, tuple[float, int]]:
    rows = list(csv.DictReader(path.read_text(errors="replace").splitlines()))
    if not rows:
        return {}
    missing = [c for c in (name_col, time_col) if c not in rows[0]]
    if missing:
        raise KeyError(f"columns {missing} not in {list(rows[0])}")
    totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0])
    for row in rows:
        value = row[time_col].replace(",", "").strip()
        if not value:
            continue
        totals[row[name_col]][0] += float(value) * _UNIT_SECONDS[unit]
        totals[row[name_col]][1] += int(float(row[count_col].replace(",", ""))) if count_col and row.get(count_col) else 1
    return {name: (seconds, int(count)) for name, (seconds, count) in totals.items()}


def rank(kernels: dict[str, tuple[float, int]], wall_time: float | None, speedups: list[float],
         top: int, group: bool, meta: dict | None = None) -> dict:
    meta = meta or {}
    if group:
        grouped: dict[str, list[float]] = defaultdict(lambda: [0.0, 0])
        for name, (seconds, count) in kernels.items():
            grouped[_family(name)][0] += seconds
            grouped[_family(name)][1] += count
        kernels = {name: (seconds, int(count)) for name, (seconds, count) in grouped.items()}
    kernel_total = sum(seconds for seconds, _ in kernels.values())
    if kernel_total <= 0:
        return {"error": "no kernel time found in the profile; a torch.profiler trace captured while another "
                         "CUPTI profiler (nsys, ncu) was attached has CPU ops but no device kernels"}
    denominator = wall_time if wall_time else kernel_total
    ordered = sorted(kernels.items(), key=lambda item: item[1][0], reverse=True)[:top]

    # Amdahl's law needs each share to be a fraction of one serial critical path. Summed kernel
    # time over wall time says kernels overlapped (streams, devices) or the profile covers more
    # than the timed region; several devices in one trace sum their time. In those cases a share is
    # not that fraction, and 1/((1-p)+p/s) is meaningless or divides by zero, so no bound is given.
    reasons = []
    if wall_time and kernel_total > wall_time:
        reasons.append("summed kernel time exceeds wall time: kernels overlap (several streams or devices) "
                       "or the profile covers more than the timed region")
    if meta.get("devices_seen", 1) > 1:
        reasons.append(f"trace has kernels from {meta['devices_seen']} devices; rank one device's trace, or "
                       "reduce durations to a critical-path share first")
    if any(seconds / denominator > 1 for _, (seconds, _) in ordered):
        reasons.append("a share exceeds 1")
    amdahl_valid = not reasons

    rows = []
    for position, (name, (seconds, count)) in enumerate(ordered, start=1):
        share = seconds / denominator
        row = {"rank": position, "name": name, "calls": count, "seconds": round(seconds, 6),
               "share": round(share, 4), "ceiling": None, "at_speedup": None}
        if amdahl_valid:
            row["ceiling"] = round(1 / (1 - share), 4) if share < 1 else None  # None: unbounded
            row["at_speedup"] = {str(s): round(1 / ((1 - share) + share / s), 4) for s in speedups}
        rows.append(row)
    result = {"denominator": "wall_time" if wall_time else "total_kernel_time",
              "denominator_seconds": round(denominator, 6), "kernel_seconds": round(kernel_total, 6),
              "kernels_seen": len(kernels), **meta, "amdahl_valid": amdahl_valid, "rows": rows}
    if reasons:
        result["warning"] = "; ".join(reasons) + ". Shares are reported, Amdahl bounds are not."
    if not wall_time:
        result["note"] = "share of device-kernel time; pass --wall-time for end-to-end shares"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("profile", type=Path)
    parser.add_argument("--format", choices=["chrome", "nsys", "csv"])
    parser.add_argument("--name-col")
    parser.add_argument("--time-col")
    parser.add_argument("--count-col")
    parser.add_argument("--time-unit", choices=sorted(_UNIT_SECONDS), default="ns")
    parser.add_argument("--wall-time", type=float, help="wall time of the measured region, in seconds")
    parser.add_argument("--speedup", type=float, nargs="*", default=[1.25, 2.0],
                        help="per-kernel speedups to evaluate (default 1.25 2)")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--group-templates", action="store_true",
                        help="merge template instantiations and overloads of one kernel; leave off when "
                             "the identity is in the template argument (e.g. cutlass::Kernel2<...> "
                             "wraps every CUTLASS GEMM)")
    args = parser.parse_args()

    if args.wall_time is not None and args.wall_time <= 0:
        print(json.dumps({"error": "--wall-time must be positive"}))
        return 2
    if any(s <= 0 for s in args.speedup):
        print(json.dumps({"error": "--speedup values must be positive"}))
        return 2
    fmt = args.format or ("chrome" if args.profile.suffix == ".json" else "nsys")
    meta: dict = {}
    try:
        if fmt == "chrome":
            kernels, meta = _from_chrome(args.profile)
        elif fmt == "nsys":
            kernels = _from_csv(args.profile, args.name_col or "Name", args.time_col or "Total Time (ns)",
                                "ns", args.count_col or "Instances")
        else:
            if not (args.name_col and args.time_col):
                print(json.dumps({"error": "--format csv needs --name-col and --time-col"}))
                return 2
            kernels = _from_csv(args.profile, args.name_col, args.time_col, args.time_unit, args.count_col)
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"error": f"cannot read {args.profile} as {fmt}: {error}"}))
        return 2
    result = rank(kernels, args.wall_time, args.speedup, args.top, args.group_templates, meta)
    print(json.dumps(result, indent=2))
    return 0 if "error" not in result else 2


if __name__ == "__main__":
    sys.exit(main())
