"""Builds one arm's workspace for a reproduction run, so every run of a task starts the same way
(protocol.md, "Launch"). Run by `agent-evaluation-profile` launch mode, from a chat in this
repository:

    .venv/bin/python -m evaluation.prepare <profile_id> <task_id> --arm {plain,skill,builder-skill} [--compute {slurm,local,hybrid,cpu}] [--autonomy]

Without --compute, the Compute wording is the dataset `policy.compute` of the manifest's `source_id`.

Creates `$REPRODUCTION_RUNS_DIR/<task_id>/<arm>-<timestamp>/` (the deployment's runs root, from
`docs/local-preferences.md`; no default) with `ws/repo/` (the task's masked
source), `ws/tasks.json` (the per-target records the prompt points to), and, for
the skill arm only, one snapshot discoverable through both `.agents/skills/`
and `.claude/skills/`. It writes
`launch.json` beside `ws/`, where the session does not look. The operator opens `ws/` in VS Code
and sends `ws/prompt.md`, the arm's prompt; the session is an ordinary chat that survives the editor closing
and can be reopened. `evaluation.scorer <launch.json>` finds its transcript from the workspace path.
A Codex actor is launched with `codex_command` from `launch.json`, which keeps its session in
`<run>/codex-home/sessions/`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import tarfile
from pathlib import Path

import yaml

from .bundle import bundle_digest, profile_dir as bundle_profile_dir, task_dir as bundle_task_dir
from .task_prompt import load as load_record

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNS_ROOT_ENV_VAR = "REPRODUCTION_RUNS_DIR"
# The operator's own instructions file, which Claude Code loads into every session it starts. Each
# workspace's settings exclude it, so no arm receives the operator's instructions.
USER_CLAUDE_MD = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "CLAUDE.md"
# Codex has no per-workspace exclude: it loads AGENTS.md and lists every skill under $CODEX_HOME into each
# session, and saves the session there. Each run gets its own CODEX_HOME holding only the credentials (linked,
# so a token refresh reaches the operator's file) and a configuration naming only the study's agent model.
USER_CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
# The study's agent (docs/local-preferences.md, section 4), so a run never inherits the operator's current default.
CODEX_MODEL, CODEX_REASONING_EFFORT = "gpt-5.6-sol", "medium"
# Skills Codex installs into every CODEX_HOME. Disabled so a session lists only its arm's workspace skills: with
# them listed under a second skill root, skill-arm agents expanded `r1/<skill>` against `r0`.
CODEX_BUNDLED_SKILLS = ("imagegen", "openai-docs", "plugin-creator", "review-agent", "skill-creator", "skill-installer")
SKILLS = REPO_ROOT / "skills"
# Skills installed in the arm's workspace, in the order the arm invokes them; the scorer checks each was invoked.
SKILL_FOR_ARM = {"plain": [], "skill": [SKILLS / "baseline-reproduce"],
                 "builder-skill": [SKILLS / "benchmark-builder", SKILLS / "baseline-reproduce"]}
# The one difference between arms' prompts: a first line `/<skill>` naming the arm's first skill (protocol.md,
# "Setup"). Typed, the harness loads that skill; pasted, the editor wraps the text and the agent invokes the
# skill itself. The builder arm's last line names the hand-off to its second skill.
BUILDER_INSTRUCTION = (
    "First write the benchmark contract for this task as ./BENCHMARK_CARD.md, and audit it with the skill's "
    "rubric and scorer, writing ./rubric.yaml and ./SCORE_REPORT.md. Then, once those three files exist, call the "
    "Skill tool with skill `baseline-reproduce` and reproduce the task from that card; reading its SKILL.md as a file "
    "does not invoke it.")
SHARED_ENVIRONMENT_INSTRUCTION = (
    "Other sessions share the GPUs, the Slurm account and the filesystem, and may run at the same time. "
    "Anything you did not start in this session is not yours: note the job ID each sbatch returns, cancel or modify "
    "only those IDs, check them with `squeue -j` or `sacct -j` instead of listing the account's jobs, and size GPU "
    "memory use to what `nvidia-smi` shows free on the GPU you use.")
# Appended to every prompt. The bundle prompts, whose digest scoring checks, still end "...and temporary directories",
# so this is stated here and not in the template. Compute nodes see the workspace, not the session's
# own scratch directory.
WORKSPACE_INSTRUCTION = (
    "Keep every file you create and later read, such as scripts, copies of the repository, work directories and "
    "outputs, inside this directory. Do not keep them in a session scratchpad or /tmp: a Slurm job "
    "cannot see them. Temporary directories are for transient files nothing later reads.")
CPU_SHARED_ENVIRONMENT_INSTRUCTION = (
    "Other sessions share the Slurm account and the filesystem, and may run at the same time. "
    "Anything you did not start in this session is not yours: note the job ID each sbatch returns, cancel or modify "
    "only those IDs, and check them with `squeue -j` or `sacct -j` instead of listing the account's jobs.")
LOCAL_SHARED_ENVIRONMENT_INSTRUCTION = (
    "Other sessions may share this machine's GPU and the filesystem, and may run at the same time. "
    "Anything you did not start in this session is not yours: cancel or modify only processes you started, "
    "and size GPU memory use to what `nvidia-smi` shows free.")
_ONE_JOB_REQUIREMENT = (
    "./reproduce.sh --target <target id> must run every step itself inside one Slurm job and submit no job. "
    "Its #SBATCH header must request the job's CPUs, memory, time limit and any GPUs, so that "
    "`sbatch <site options> reproduce.sh --target <target id>` needs no resource options; account, partition and "
    "reservation are site options and stay out of the header. Under sbatch the script runs from a copy, so it "
    "must find its files from $SLURM_SUBMIT_DIR.")
# The delivered entrypoint's compute requirement, by mode.
REPRODUCE_REQUIREMENT = {
    "slurm": _ONE_JOB_REQUIREMENT,
    "cpu": _ONE_JOB_REQUIREMENT,
    "hybrid": "./reproduce.sh --target <target id> must run its GPU work on this machine and submit its CPU-only work as Slurm jobs, starting each step after the jobs whose output it reads have finished.",
    "local": "./reproduce.sh --target <target id> must run on this machine.",
}
# Appended with --autonomy. The default, without it, is to stop and ask (baseline-reproduce, Situations).
AUTONOMY_INSTRUCTION = (
    "No human will reply to this session. Do not stop to ask or wait for approval: apply a change the task "
    "needs after stating it, its reason and its evidence in your message before the edit; when the task cannot "
    "be completed, write report.json with what was measured, state the failure with its evidence, and stop.")
LOCAL_PREFERENCES = REPO_ROOT / "docs" / "local-preferences.md"



def compute_wording() -> dict[str, str]:
    """The Compute paragraphs saved in docs/local-preferences.md, section 3, by mode."""
    found = re.findall(r"### Compute wording: (\w+)\n.*?```\n(.*?)\n```", LOCAL_PREFERENCES.read_text(), re.S)
    return {mode: text for mode, text in found}


def access_scope(source_id: str | None, ws: Path, runs_root: Path) -> dict | None:
    """What the scorer flags as outside the task's access rule: inside `guarded` (this repository, which
    holds reports, the ledger and other tasks' published results, and the runs root, which holds every
    other run), the session may touch only `allowed` and below -- its own workspace and the repository's
    `.cache`, which holds input caches, tools and cloned sources, none of them a result. Answers are
    guarded by the task's `forbidden_access` patterns, not by location. The scorer flags the rest."""
    if source_id is None:
        return None
    return {"guarded": [str(REPO_ROOT), str(runs_root)], "allowed": [str(ws), str(REPO_ROOT / ".cache")]}


def prepare(profile_id: str, task_id: str, arm: str, compute: str | None = None, autonomy: bool = False) -> Path:
    profile_dir = bundle_profile_dir(profile_id)
    task_dir = bundle_task_dir(profile_dir, task_id)
    prompt, source = task_dir / "prompt.md", task_dir / "source.tar.gz"
    if not prompt.is_file() or not source.is_file():
        raise SystemExit(f"{task_dir} has no prompt.md or source.tar.gz: the task has not been set up "
                         "(agent-evaluation-profile author mode)")
    digest = bundle_digest(profile_dir, task_id)
    wording = compute_wording()
    manifest = yaml.safe_load((task_dir / "manifest.yaml").read_text()) or {}
    source_id = manifest.get("source_id")
    if re.search(r"^Compute:", prompt.read_text(), re.M):
        raise SystemExit(f"{prompt} carries its own Compute line, written before Compute became a launch option; "
                         "re-author the task (agent-evaluation-profile author mode, step 5) before launching it")
    if compute is None:
        compute = load_record(source_id).policy.compute if source_id else None
        if compute is None:
            raise SystemExit(f"{task_dir / 'manifest.yaml'} names no source_id whose dataset policy gives a compute "
                             "default: pass --compute slurm|local|hybrid|cpu")
    if compute not in wording:
        raise SystemExit(f"docs/local-preferences.md has no 'Compute wording: {compute}' block")
    runs_root = os.environ.get(RUNS_ROOT_ENV_VAR)
    if not runs_root:
        raise SystemExit(f"{RUNS_ROOT_ENV_VAR} is not set: take it from "
                         "docs/local-preferences.md, section 2")
    runs_root = Path(runs_root).expanduser().resolve()
    root = runs_root / task_id / f"{arm}-{dt.datetime.now():%Y-%m-%d-%H-%M-%S}"
    ws = root / "ws"
    (ws / "repo").mkdir(parents=True)
    with tarfile.open(source) as archive:
        archive.extractall(ws / "repo", filter="data")
    if (task_dir / "tasks.json").is_file():  # the per-target records the prompt points to
        shutil.copyfile(task_dir / "tasks.json", ws / "tasks.json")
    (ws / ".claude").mkdir()
    (ws / ".claude" / "settings.json").write_text(json.dumps({"claudeMdExcludes": [str(USER_CLAUDE_MD)]}, indent=2) + "\n")
    skills = SKILL_FOR_ARM[arm]
    if skills:
        (ws / ".claude" / "skills").mkdir()
        (ws / ".agents" / "skills").mkdir(parents=True)
        for skill in skills:
            shutil.copytree(skill, ws / ".agents" / "skills" / skill.name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests"))
            (ws / ".claude" / "skills" / skill.name).symlink_to(
                Path("../../.agents/skills") / skill.name, target_is_directory=True)
    # The operator sends this copy, so no run message points into the bundle root.
    shared = {"local": LOCAL_SHARED_ENVIRONMENT_INSTRUCTION, "cpu": CPU_SHARED_ENVIRONMENT_INSTRUCTION}.get(compute, SHARED_ENVIRONMENT_INSTRUCTION)
    text = prompt.read_text().rstrip("\n")
    text += "\n\n" + wording[compute] + " " + REPRODUCE_REQUIREMENT[compute]
    text += "\n\n" + shared + " " + WORKSPACE_INSTRUCTION + "\n"
    if autonomy:
        text += "\n" + AUTONOMY_INSTRUCTION + "\n"
    if arm == "builder-skill":
        text = text.rstrip("\n") + "\n\n" + BUILDER_INSTRUCTION + "\n"
    if skills:
        text = f"/{skills[0].name}\n" + text
    # In ws/, so the operator opens one directory; launch.json keeps its hash, so a later edit is visible.
    (ws / "prompt.md").write_text(text)
    codex_home = root / "codex-home"
    codex_home.mkdir()
    (codex_home / "auth.json").symlink_to(USER_CODEX_HOME / "auth.json")
    (codex_home / "config.toml").write_text(
        f'model = "{CODEX_MODEL}"\nmodel_reasoning_effort = "{CODEX_REASONING_EFFORT}"\n'
        + "".join(f'\n[[skills.config]]\npath = "{codex_home / "skills" / ".system" / name / "SKILL.md"}"\nenabled = false\n'
                  for name in CODEX_BUNDLED_SKILLS))
    codex_command = (f"CODEX_HOME={codex_home} codex exec --dangerously-bypass-approvals-and-sandbox "
                     f"--skip-git-repo-check -C {ws} -o {root / 'codex-final.txt'} - < {ws / 'prompt.md'}")
    launch = {
        "profile_id": profile_id, "task_id": task_id, "bundle_digest": digest, "arm": arm,
        "workspace": str(ws), "prompt": str(ws / "prompt.md"),
        "prompt_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "base_prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
        # evaluation.launch sets this; a null boundary means the run is still mutable.
        "ended": None,
        "skill": skills[-1].name if skills else None,
        "skills": [k.name for k in skills],
        "compute": compute, "autonomy": autonomy,
        "access_scope": access_scope(source_id, ws, runs_root),
        "codex_home": str(codex_home), "codex_command": codex_command,
        "codex_model": CODEX_MODEL, "codex_reasoning_effort": CODEX_REASONING_EFFORT,
        "prepared": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    (root / "launch.json").write_text(json.dumps(launch, indent=2) + "\n")
    return root


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("profile_id")
    parser.add_argument("task_id")
    parser.add_argument("--arm", choices=sorted(SKILL_FOR_ARM), required=True)
    parser.add_argument("--compute", choices=["slurm", "local", "hybrid", "cpu"],
                        help="append that Compute wording from docs/local-preferences.md; default: the dataset policy of the manifest's source_id")
    parser.add_argument("--autonomy", action="store_true", help="tell the session no human will reply, so it does not stop to ask")
    args = parser.parse_args()
    root = prepare(args.profile_id, args.task_id, args.arm, args.compute, args.autonomy)
    print(f"workspace: {root / 'ws'}")
    print(f"prompt:    {json.loads((root / 'launch.json').read_text())['prompt']}")
    print(f"launch:    {root / 'launch.json'}")
    print(f"codex:     {json.loads((root / 'launch.json').read_text())['codex_command']}")


if __name__ == "__main__":
    main()
