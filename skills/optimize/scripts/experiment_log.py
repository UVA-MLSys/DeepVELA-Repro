#!/usr/bin/env python3
"""Append-only experiment log with a fixed keep/revert rule and snapshot/restore for the
optimization loop.

One JSON object per line in `experiments.jsonl`. The agent proposes before it changes anything,
measures, and lets this script decide, so "keep" never depends on the agent's reading of a noisy
number. The rule follows InferenceBench's structured-iteration protocol (one change per experiment,
keep only when the gain exceeds observed noise, otherwise revert to the current best) and the
tiered acceptance contract in references/acceptance-tiers.md.

Snapshots. `baseline` names the working directory, the directories the loop may change
(`--track`, e.g. `.`), and what inside them is never snapshotted or restored (`--exclude`: data,
checkpoints, outputs and logs, caches, environments). Tracking takes directories, not single
files, because an experiment can create or rename files, and only files inside a tracked directory
can be removed by a restore. A tracked directory must be a real directory (not a symlink, nor
reached through one), and no `--exclude` may equal or contain it. A symlink inside a tracked
directory must point into a tracked, non-excluded path, or be excluded itself: git records only
the link, so changes made through it could not be restored. Everything tracked and not excluded is committed to a private git
directory next to the log (`<log>.snapshots.git`), never to the benchmark repository's own git.
Changes outside the tracked directories, and inside excluded paths, are not restored. Every `measure` commits the candidate first, so nothing is
lost, and a `revert` or `reject_*` decision restores the tracked paths to the current best's
snapshot before returning: files the candidate changed are reset, files it added are removed.
`propose` refuses to start an experiment while the tracked paths differ from the current best,
so a rejected state cannot leak into the next trial.

Subcommands:
    baseline  record the reproduced run and snapshot its tracked paths
    propose   record one candidate change before making it (id, change, tier, hypothesis)
    measure   snapshot the candidate, record samples (and quality/equivalence/output length),
              print the decision, and restore the best on revert/reject
    accept    record a person's acceptance of a `needs_external_acceptance` result, making it
              the current best; the agent that wrote the change does not run this on its own
    decline   record a person's rejection of a `needs_external_acceptance` result and restore
    restore   restore the tracked paths to the current best (e.g. after a crashed candidate)
    best      print the current best record (the baseline until something is kept)
    summary   print every experiment with its decision

Decision for `measure`, in order:
    needs_more_samples         fewer samples than the baseline had
    needs_completion_check     no --completion for the performance run
    reject_incomplete          --completion fail: the run did not do all the work it was timed for
    needs_output_length        baseline tracks output length and --output-length is missing
    reject_output_length       mean output length outside the baseline's band (any tier)
    needs_equivalence_check    tier 0 without --equivalence pass
    reject_equivalence         tier 0 with --equivalence fail
    reject_quality             tier >= 1 and quality worse than the gate allows
    revert                     gain over current best <= noise margin
    needs_external_acceptance  tier 2 with a gain: never kept by this script
    keep                       otherwise
`needs_*` decisions leave the candidate in place so it can be measured again under the same id.

Quality gate: `--quality-direction` says whether a higher or lower quality value is better. The
allowed worsening from `--quality-reference` is either `--quality-margin` (relative, e.g. 0.01) or
`--quality-absolute-margin` (in the metric's own units, e.g. 0.5 WER points). A relative margin
against a zero reference is refused, because every worsening would be infinite or undefined.

Output length (generative workloads only): pass `--output-length` to `baseline` with the mean
output tokens per sample measured in the performance run, plus either `--output-length-band LOW
HIGH` (the benchmark's own band, e.g. MLPerf Agentic's output-sequence-length range) or
`--output-length-tolerance REL` (agreed in requirements.md). Every later `measure` must then report
the performance run's mean output length. The check is two-sided: shorter outputs cut latency and
raise requests/s, and decoding past EOS inflates tokens/s (MLPerf TEST06), so either direction can
produce a gain without faster compute. It applies to every tier because per-sample equivalence and
quality checks usually run in accuracy mode, not in the performance configuration being scored.

Completion: the metric reaches this script only with `--completion pass` and `--completion-evidence`
naming the benchmark's own signals that the timed run did all the work it was issued (completed
outputs equal issued work, harness error markers absent, no early stop). The signals are listed in
requirements.md under `Completion evidence`. A harness may count a failed unit of work as finished
(a swallowed exception returning empty results), so the benchmark's summary number alone does not
show it.

Launcher files: `baseline --launcher` names the files that carry every setting an experiment may
change (flags, environment, configs, patched sources). They must exist, inside a tracked path and
outside the excludes, before the baseline is recorded, so that `propose` never starts from a state
that differs from the snapshot. A recorded baseline is immutable: a failed `baseline` call (for
example a snapshot error) writes nothing, a successful one is final, and a different baseline needs
a new log.

Noise margin = max(relative range of the current best's samples, relative range of the
candidate's samples, --min-gain from the baseline record). Relative range = (max - min) / mean.

Usage:
    python experiment_log.py baseline --log run/experiments.jsonl --workdir run/src \
        --track . --exclude data outputs .venv --metric tokens_per_s --direction higher \
        --samples 1510 1522 1498 --launcher launch.env --completion pass \
        --completion-evidence "responses == issued; no 'failed' lines in run.log" --quality 0.912 --quality-direction higher \
        --quality-reference 0.915 --quality-margin 0.01
    python experiment_log.py propose --log run/experiments.jsonl --id e1 --tier 0 \
        --change "max_num_seqs 256 -> 512" --hypothesis "decode batch is under-filled"
    python experiment_log.py measure --log run/experiments.jsonl --id e1 \
        --samples 1650 1661 1644 --completion pass --completion-evidence "responses == issued; 0 failed" \
        --equivalence pass
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

MAX_TRACKED_FILE_BYTES = 100 * 1024 * 1024
MAX_TRACKED_FILES = 20000
PENDING = {"needs_more_samples", "needs_completion_check", "needs_output_length", "needs_equivalence_check", "needs_external_acceptance"}
RESTORE_ON = {"revert", "reject_incomplete", "reject_output_length", "reject_equivalence", "reject_quality"}


class SnapshotError(RuntimeError):
    pass


def _read(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def _append(log: Path, record: dict) -> None:
    record["time"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with log.open("a") as handle:
        handle.write(json.dumps(record) + "\n")


def _baseline(records: list[dict]) -> dict | None:
    return next((r for r in records if r["type"] == "baseline"), None)


def _best(records: list[dict]) -> dict | None:
    best = _baseline(records)
    for record in records:
        if record["type"] == "measure" and record["decision"] == "keep":
            best = record
    return best


def _last_measure(records: list[dict], experiment_id: str) -> dict | None:
    return next((r for r in reversed(records) if r["type"] == "measure" and r["id"] == experiment_id), None)


def _relative_range(samples: list[float]) -> float:
    mean = statistics.fmean(samples)
    return (max(samples) - min(samples)) / abs(mean) if mean else float("inf")


# --- snapshots -------------------------------------------------------------------------------

def _git(gitdir: Path, workdir: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=experiment_log", "-c", "user.email=experiment_log@localhost",
               "-c", "core.autocrlf=false", f"--git-dir={gitdir}", f"--work-tree={workdir}", *args]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode not in (0, 1) or (result.returncode == 1 and args[0] != "diff"):
        raise SnapshotError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip() if args[0] != "diff" else str(result.returncode)


def _gitdir(log: Path) -> Path:
    return log.with_name(log.name + ".snapshots.git")


def _is_under(relative: str, roots: list[str]) -> bool:
    return any(root == "." or relative == root or relative.startswith(root + os.sep) for root in roots)


def _escapes(path: Path, workdir: Path, track: list[str], exclude: list[str]) -> bool:
    """True when a symlink resolves to somewhere a snapshot does not cover: outside the workdir,
    outside every tracked directory, or inside an excluded path."""
    target = path.resolve()
    if not target.is_relative_to(workdir):
        return True
    relative = os.path.relpath(target, workdir)
    return not _is_under(relative, track) or _is_under(relative, exclude)


def _scan(workdir: Path, track: list[str], exclude: list[str], check_links: bool = True) -> None:
    """Walk the tracked directories (minus excludes) before staging: refuse large files, a very
    large file count, nested git repositories, which git would record as an opaque gitlink so
    changes inside them could not be restored, and symlinks whose target a snapshot does not
    cover, since git records only the link and changes made through it could not be restored.
    `restore` passes check_links=False so it can still remove a link a candidate created."""
    count = 0
    for relative in track:
        root = workdir / relative
        if not root.is_dir():
            continue  # a tracked directory an experiment deleted: staged as a deletion
        if root.resolve() != root:
            if check_links:
                raise SnapshotError(f"tracked path {relative} is now a symlink or passes through one; changes "
                                    "made through it are outside the snapshot. Run `restore`, then check its target")
            continue  # restore: git replaces the link with the snapshotted directory; do not walk its target
        for current, dirs, files in os.walk(root):
            rel_dir = os.path.relpath(current, workdir)
            if rel_dir != "." and (".git" in dirs or ".git" in files):
                raise SnapshotError(f"nested git repository at {current}; add it to --exclude, or run the loop "
                                    "with --workdir set to that repository")
            dirs[:] = [d for d in dirs if d != ".git"
                       and not _is_under(os.path.normpath(os.path.join(rel_dir, d)), exclude)]
            if check_links:
                for name in dirs + files:
                    path = Path(current) / name
                    rel_path = os.path.normpath(os.path.join(rel_dir, name))
                    if path.is_symlink() and not _is_under(rel_path, exclude) \
                            and _escapes(path, workdir, track, exclude):
                        raise SnapshotError(f"symlink {rel_path} points to {path.resolve()}, which is not "
                                            "snapshotted, so changes made through it could not be restored; add the "
                                            "link to --exclude, or replace it with the file or directory it points to")
            for name in files:
                rel_file = os.path.normpath(os.path.join(rel_dir, name))
                if _is_under(rel_file, exclude) or (rel_dir == "." and name == ".git"):
                    continue
                count += 1
                if count > MAX_TRACKED_FILES:
                    raise SnapshotError(f"over {MAX_TRACKED_FILES} files under --track; add data, outputs, "
                                        "caches, and environments to --exclude")
                path = Path(current) / name
                if path.is_file() and path.stat().st_size > MAX_TRACKED_FILE_BYTES:
                    raise SnapshotError(f"{path} is over {MAX_TRACKED_FILE_BYTES >> 20} MiB; add it to "
                                        "--exclude: track configs and scripts, not data, checkpoints, or environments")


def _pathspec(baseline: dict) -> list[str]:
    return [*baseline["track"], *(f":(exclude){e}" for e in baseline.get("exclude", []))]


def _stage(log: Path, baseline: dict, check_links: bool = True) -> tuple[Path, Path, list[str]]:
    gitdir, workdir, track = _gitdir(log), Path(baseline["workdir"]), baseline["track"]
    _scan(workdir, track, baseline.get("exclude", []), check_links)
    present = [p for p in track if (workdir / p).exists()]
    missing = [p for p in track if not (workdir / p).exists()]
    excludes = [f":(exclude){e}" for e in baseline.get("exclude", [])]
    if present:
        _git(gitdir, workdir, "add", "-A", "-f", "--", *present, *excludes)
    if missing:  # git add rejects a pathspec that matches no file, so record deletions explicitly
        _git(gitdir, workdir, "rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", *missing)
    return gitdir, workdir, track


def snapshot(log: Path, baseline: dict, label: str) -> str:
    gitdir, workdir, _ = _stage(log, baseline)
    _git(gitdir, workdir, "commit", "-q", "--allow-empty", "-m", label)
    return _git(gitdir, workdir, "rev-parse", "HEAD")


def differs_from(log: Path, baseline: dict, sha: str, check_links: bool = True) -> bool:
    gitdir, workdir, _ = _stage(log, baseline, check_links)
    return _git(gitdir, workdir, "diff", "--cached", "--quiet", sha, "--", *_pathspec(baseline)) == "1"


def restore(log: Path, baseline: dict, sha: str) -> None:
    gitdir, workdir, _ = _stage(log, baseline, check_links=False)
    _git(gitdir, workdir, "read-tree", "-u", "--reset", sha)
    if differs_from(log, baseline, sha, check_links=False):
        raise SnapshotError(f"restore to {sha} left tracked paths different; inspect {workdir}")


# --- decision --------------------------------------------------------------------------------

def decide(baseline: dict, best: dict, proposal: dict, samples: list[float],
           quality: float | None, equivalence: str | None,
           output_length: float | None = None, completion: str | None = None) -> tuple[str, dict]:
    tier = proposal["tier"]
    detail: dict = {}
    if len(samples) < len(baseline["samples"]):
        return "needs_more_samples", {"required": len(baseline["samples"]), "given": len(samples)}
    if completion is None:
        return "needs_completion_check", detail
    if completion == "fail":
        return "reject_incomplete", detail
    band = baseline.get("output_length_band")
    if band is not None:
        if output_length is None:
            return "needs_output_length", {"band": band}
        detail["output_length_change_vs_reproduced"] = round(
            (output_length - baseline["output_length"]) / baseline["output_length"], 6)
        if not band[0] <= output_length <= band[1]:
            return "reject_output_length", {**detail, "band": band}
    if tier == 0 and equivalence is None:
        return "needs_equivalence_check", detail
    if tier == 0 and equivalence == "fail":
        return "reject_equivalence", detail
    if tier >= 1:
        if quality is None:
            return "reject_quality", {"reason": "tier >= 1 requires --quality"}
        reference = baseline["quality_reference"]
        quality_sign = 1.0 if baseline["quality_direction"] == "higher" else -1.0
        worsening = quality_sign * (reference - quality)  # > 0 means worse than the reference
        if baseline.get("quality_margin_kind", "relative") == "relative":
            worsening /= abs(reference)  # baseline refuses a zero reference for a relative margin
            detail["quality_relative_worsening"] = round(worsening, 6)
        else:
            detail["quality_absolute_worsening"] = round(worsening, 6)
        if baseline.get("quality") is not None:
            detail["quality_drift_vs_reproduced"] = round(quality - baseline["quality"], 6)
        if worsening > baseline["quality_margin"]:
            return "reject_quality", detail

    sign = 1.0 if baseline["direction"] == "higher" else -1.0
    best_mean, candidate_mean = statistics.fmean(best["samples"]), statistics.fmean(samples)
    gain = sign * (candidate_mean - best_mean) / abs(best_mean)
    margin = max(_relative_range(best["samples"]), _relative_range(samples), baseline.get("min_gain", 0.0))
    detail.update({"relative_gain_vs_best": round(gain, 6), "noise_margin": round(margin, 6),
                   "best_id": best["id"]})
    if gain <= margin:
        return "revert", detail
    if tier == 2:
        return "needs_external_acceptance", detail
    return "keep", detail


# --- commands --------------------------------------------------------------------------------

def _print(record: dict) -> None:
    print(json.dumps(record, indent=2))


def _error(message: str) -> int:
    print(json.dumps({"error": message}))
    return 1


def _cmd_baseline(args: argparse.Namespace, records: list[dict]) -> int:
    if _baseline(records) is not None:
        return _error("baseline already recorded; start a new log for a new baseline")
    band = None
    if args.output_length is not None:
        if args.output_length_band:
            band = sorted(args.output_length_band)
        elif args.output_length_tolerance is not None:
            band = [round(args.output_length * (1 - args.output_length_tolerance), 6),
                    round(args.output_length * (1 + args.output_length_tolerance), 6)]
        else:
            return _error("--output-length needs --output-length-band (from the benchmark) "
                          "or --output-length-tolerance (agreed in requirements.md)")
    elif args.output_length_band or args.output_length_tolerance is not None:
        return _error("an output-length band needs --output-length from the reproduced run")

    if args.quality_margin is not None:
        if args.quality_reference == 0:
            return _error("a relative --quality-margin needs a nonzero --quality-reference; use "
                          "--quality-absolute-margin (allowed worsening in the metric's units)")
        margin, margin_kind = args.quality_margin, "relative"
    else:
        margin, margin_kind = args.quality_absolute_margin, "absolute"
    if margin < 0:
        return _error("the quality margin is an allowed worsening and cannot be negative")
    if statistics.fmean(args.samples) == 0:
        return _error("the baseline metric mean is zero; relative gains are undefined")
    if args.completion != "pass":
        return _error("the baseline repeats need --completion pass with --completion-evidence: a baseline "
                      "that did not finish its work is not a denominator")
    if args.output_length is not None and args.output_length <= 0:
        return _error("--output-length must be positive")

    workdir = args.workdir.resolve()
    track = [os.path.normpath(p) for p in args.track]
    exclude = [os.path.normpath(p) for p in args.exclude]
    if any(os.path.isabs(p) or p.startswith("..") for p in track + exclude):
        return _error("--track and --exclude paths must be relative to --workdir and inside it")
    not_dirs = [p for p in track if not (workdir / p).is_dir()]
    if not_dirs:
        return _error(f"--track takes directories, not files ({', '.join(not_dirs)}): an experiment can "
                      "create or rename files, and only a tracked directory lets restore remove them. Track "
                      "the enclosing directory (or '.') and --exclude data, outputs, caches, environments")
    linked = [p for p in track if (workdir / p).resolve() != workdir / p]
    if linked:
        return _error(f"--track paths must not be or pass through symlinks ({', '.join(linked)}): git snapshots "
                      "the link, not its target, so changes made through it could not be restored. Track the "
                      "target directly, or set --workdir so the target is a real directory inside it")
    covered = [p for p in track if _is_under(p, exclude)]
    if covered:
        return _error(f"--exclude covers the tracked path(s) {', '.join(covered)}, so nothing there would be "
                      "snapshotted or restored; exclude only subdirectories of a tracked path")
    run_dir = os.path.relpath(args.log.resolve().parent, workdir)
    if not run_dir.startswith("..") and _is_under(run_dir, track) and not _is_under(run_dir, exclude):
        return _error(f"the log's directory ({run_dir}) is inside a tracked path, so a restore would roll back "
                      "the log itself; put the log outside --workdir or add its directory to --exclude")
    launcher = [os.path.normpath(p) for p in args.launcher]
    bad = [p for p in launcher if os.path.isabs(p) or p.startswith("..") or not (workdir / p).is_file()
           or not _is_under(p, track) or _is_under(p, exclude)]
    if bad:
        return _error(f"--launcher files must exist before the baseline, inside a tracked path and outside the "
                      f"excludes: {', '.join(bad)}. Create the file that carries the run's flags and settings "
                      "now; a file added after the baseline makes every `propose` refuse")
    gitdir = _gitdir(args.log)
    if not gitdir.exists():
        subprocess.run(["git", "init", "-q", "--bare", str(gitdir)], check=True)
    record = {"type": "baseline", "id": "baseline", "metric": args.metric, "direction": args.direction,
              "samples": args.samples, "quality": args.quality, "quality_direction": args.quality_direction,
              "quality_reference": args.quality_reference,
              "quality_margin": margin, "quality_margin_kind": margin_kind,
              "min_gain": args.min_gain, "config": args.config, "workdir": str(workdir), "track": track,
              "exclude": exclude, "launcher": launcher, "completion_evidence": args.completion_evidence,
              "relative_range": round(_relative_range(args.samples), 6),
              "output_length": args.output_length, "output_length_band": band}
    record["snapshot"] = snapshot(args.log, record, "baseline")
    if band is not None and not band[0] <= args.output_length <= band[1]:
        record["warning"] = "reproduced run's output length is outside the band: a reproduction gap, not a baseline"
    _append(args.log, record)
    _print(record)
    return 0


def _cmd_propose(args: argparse.Namespace, records: list[dict], baseline: dict) -> int:
    if any(r["type"] == "propose" and r["id"] == args.id for r in records):
        return _error(f"id {args.id} already proposed")
    open_ids = [r["id"] for r in records if r["type"] == "propose"
                and ((_last_measure(records, r["id"]) or {}).get("decision") in PENDING
                     or _last_measure(records, r["id"]) is None)]
    if open_ids:
        return _error(f"experiment {open_ids[-1]} is still open; measure it to a final decision, or run "
                      "`restore` to abandon it, before proposing another")
    best = _best(records)
    if differs_from(args.log, baseline, best["snapshot"]):
        return _error(f"tracked paths differ from the current best ({best['id']}); run `restore` first")
    record = {"type": "propose", "id": args.id, "tier": args.tier, "change": args.change,
              "hypothesis": args.hypothesis, "parent": best["id"], "parent_snapshot": best["snapshot"]}
    _append(args.log, record)
    _print(record)
    return 0


def _cmd_measure(args: argparse.Namespace, records: list[dict], baseline: dict) -> int:
    proposal = next((r for r in records if r["type"] == "propose" and r["id"] == args.id), None)
    if proposal is None:
        return _error(f"id {args.id} was never proposed; propose before changing anything")
    last = _last_measure(records, args.id)
    if last is not None and last["decision"] not in PENDING - {"needs_external_acceptance"}:
        return _error(f"id {args.id} already has a final decision ({last['decision']}); propose a new id")
    if statistics.fmean(args.samples) == 0:
        return _error("a zero-mean measurement is not a valid performance sample; check the run")
    if args.completion and not args.completion_evidence:
        return _error("--completion needs --completion-evidence: the signals read and where")
    best = _best(records)
    decision, detail = decide(baseline, best, proposal, args.samples, args.quality, args.equivalence,
                              args.output_length, args.completion)
    record = {"type": "measure", "id": args.id, "tier": proposal["tier"], "samples": args.samples,
              "completion": args.completion, "completion_evidence": args.completion_evidence,
              "quality": args.quality, "equivalence": args.equivalence, "config": args.config,
              "output_length": args.output_length, "decision": decision, **detail}
    record["snapshot"] = snapshot(args.log, baseline, f"{args.id}: {decision}")
    if decision in RESTORE_ON:
        restore(args.log, baseline, best["snapshot"])
        record["restored_to"] = {"id": best["id"], "snapshot": best["snapshot"]}
    _append(args.log, record)
    _print(record)
    return 0


def _cmd_accept_or_decline(args: argparse.Namespace, records: list[dict], baseline: dict) -> int:
    last = _last_measure(records, args.id)
    if last is None or last["decision"] != "needs_external_acceptance":
        return _error(f"id {args.id} has no pending needs_external_acceptance result")
    record = {**last, "by": args.by, "evidence": args.evidence}
    record.pop("time", None)
    if args.command == "accept":
        if differs_from(args.log, baseline, last["snapshot"]):
            return _error(f"tracked paths no longer match {args.id}'s snapshot; the accepted state must be "
                          "the one that was measured")
        record["decision"] = "keep"
    else:
        best = _best(records)
        restore(args.log, baseline, best["snapshot"])
        record.update({"decision": "declined", "restored_to": {"id": best["id"], "snapshot": best["snapshot"]}})
    _append(args.log, record)
    _print(record)
    return 0


def _cmd_restore(args: argparse.Namespace, records: list[dict], baseline: dict) -> int:
    best = _best(records)
    abandoned = [r["id"] for r in records if r["type"] == "propose"
                 and ((_last_measure(records, r["id"]) or {}).get("decision") in PENDING
                      or _last_measure(records, r["id"]) is None)]
    restore(args.log, baseline, best["snapshot"])
    for experiment_id in abandoned:
        _append(args.log, {"type": "measure", "id": experiment_id, "tier": None, "samples": [],
                           "decision": "abandoned", "reason": args.reason,
                           "restored_to": {"id": best["id"], "snapshot": best["snapshot"]}})
    record = {"type": "restore", "restored_to": {"id": best["id"], "snapshot": best["snapshot"]},
              "abandoned": abandoned, "reason": args.reason}
    _append(args.log, record)
    _print(record)
    return 0


def _cmd_summary(records: list[dict], baseline: dict) -> int:
    proposals = {r["id"]: r for r in records if r["type"] == "propose"}
    rows = [{"id": r["id"], "tier": proposals[r["id"]]["tier"], "change": proposals[r["id"]]["change"],
             "mean": round(statistics.fmean(r["samples"]), 6) if r["samples"] else None,
             "decision": r["decision"], "snapshot": r.get("snapshot")}
            for r in records if r["type"] == "measure"]
    unmeasured = [pid for pid in proposals if not any(row["id"] == pid for row in rows)]
    best = _best(records)
    _print({"metric": baseline["metric"], "direction": baseline["direction"],
            "baseline_mean": round(statistics.fmean(baseline["samples"]), 6),
            "best_id": best["id"], "best_snapshot": best["snapshot"], "experiments": rows,
            "proposed_not_measured": unmeasured})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    base = sub.add_parser("baseline")
    base.add_argument("--log", type=Path, required=True)
    base.add_argument("--workdir", type=Path, required=True, help="directory the experiments change")
    base.add_argument("--exclude", nargs="*", default=[],
                      help="paths under the tracked directories never snapshotted or restored: data, "
                           "checkpoints, outputs and logs, caches, environments")
    base.add_argument("--track", nargs="+", required=True,
                      help="directories under --workdir the loop may change (launchers, configs, patched "
                           "sources live there); '.' for the whole workdir")
    base.add_argument("--metric", required=True)
    base.add_argument("--direction", choices=["higher", "lower"], required=True)
    base.add_argument("--samples", type=float, nargs="+", required=True)
    base.add_argument("--quality", type=float, help="quality measured on the reproduced run")
    base.add_argument("--quality-direction", choices=["higher", "lower"], required=True,
                      help="whether a higher or a lower quality value is better")
    base.add_argument("--quality-reference", type=float, required=True, help="gate reference from requirements.md")
    quality_margin = base.add_mutually_exclusive_group(required=True)
    quality_margin.add_argument("--quality-margin", type=float,
                                help="allowed relative worsening from the reference, e.g. 0.01")
    quality_margin.add_argument("--quality-absolute-margin", type=float,
                                help="allowed worsening in the metric's own units, e.g. 0.5")
    base.add_argument("--launcher", nargs="+", required=True,
                      help="files under --workdir that carry every setting an experiment may change; they must "
                           "exist before the baseline")
    base.add_argument("--completion", choices=["pass", "fail"], required=True,
                      help="the baseline repeats completed all issued work, per requirements.md `Completion evidence`")
    base.add_argument("--completion-evidence", required=True, help="the signals read and where")
    base.add_argument("--min-gain", type=float, default=0.0, help="smallest relative gain worth keeping")
    base.add_argument("--config", help="human-readable label for the reproduced configuration")
    base.add_argument("--output-length", type=float,
                      help="mean output tokens per sample in the performance run (generative workloads)")
    length_band = base.add_mutually_exclusive_group()
    length_band.add_argument("--output-length-band", type=float, nargs=2, metavar=("LOW", "HIGH"),
                             help="absolute band from the benchmark's rules")
    length_band.add_argument("--output-length-tolerance", type=float,
                             help="relative band around the reproduced mean, agreed in requirements.md")

    prop = sub.add_parser("propose")
    prop.add_argument("--log", type=Path, required=True)
    prop.add_argument("--id", required=True)
    prop.add_argument("--tier", type=int, choices=[0, 1, 2], required=True)
    prop.add_argument("--change", required=True)
    prop.add_argument("--hypothesis", required=True)

    meas = sub.add_parser("measure")
    meas.add_argument("--log", type=Path, required=True)
    meas.add_argument("--id", required=True)
    meas.add_argument("--samples", type=float, nargs="+", required=True)
    meas.add_argument("--quality", type=float)
    meas.add_argument("--completion", choices=["pass", "fail"],
                      help="the performance run completed all issued work, per requirements.md `Completion evidence`")
    meas.add_argument("--completion-evidence", help="the signals read and where (required with --completion)")
    meas.add_argument("--equivalence", choices=["pass", "fail"], help="tier 0 per-sample output equivalence")
    meas.add_argument("--config", help="human-readable label for the measured configuration")
    meas.add_argument("--output-length", type=float, help="mean output tokens per sample in this performance run")

    for name in ("accept", "decline"):
        person = sub.add_parser(name)
        person.add_argument("--log", type=Path, required=True)
        person.add_argument("--id", required=True)
        person.add_argument("--by", required=True, help="who decided, e.g. the user's name")
        person.add_argument("--evidence", required=True, help="where the decision and its evidence are recorded")

    rest = sub.add_parser("restore")
    rest.add_argument("--log", type=Path, required=True)
    rest.add_argument("--reason", required=True, help="why, e.g. 'candidate crashed before measurement'")

    for name in ("best", "summary"):
        sub.add_parser(name).add_argument("--log", type=Path, required=True)

    args = parser.parse_args()
    records = _read(args.log)
    try:
        if args.command == "baseline":
            return _cmd_baseline(args, records)
        baseline = _baseline(records)
        if baseline is None:
            return _error("no baseline recorded; the reproduced run comes first")
        if args.command == "propose":
            return _cmd_propose(args, records, baseline)
        if args.command == "measure":
            return _cmd_measure(args, records, baseline)
        if args.command in ("accept", "decline"):
            return _cmd_accept_or_decline(args, records, baseline)
        if args.command == "restore":
            return _cmd_restore(args, records, baseline)
        if args.command == "best":
            _print(_best(records))
            return 0
        return _cmd_summary(records, baseline)
    except SnapshotError as error:
        return _error(str(error))


if __name__ == "__main__":
    sys.exit(main())
