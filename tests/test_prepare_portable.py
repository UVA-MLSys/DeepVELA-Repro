"""Prepared workspaces expose one snapshot to both agent hosts."""

import hashlib
import io
import json
import tarfile
import time

from evaluation.prepare import prepare


def test_prepare_installs_one_self_contained_skill_for_both_hosts(tmp_path, monkeypatch):
    bundles = tmp_path / "bundles"
    profile = bundles / "p"
    task = profile / "tasks/t"
    task.mkdir(parents=True)
    (profile / "bundle.yaml").write_text("profile_id: p\nprofile_version: 1\n")
    (task / "manifest.yaml").write_text("task_id: t\n")
    (task / "prompt.md").write_text("Reproduce the synthetic task.\n")
    (task / "tasks.json").write_text("[]\n")
    with tarfile.open(task / "source.tar.gz", "w:gz") as archive:
        payload = b"synthetic pinned source\n"
        entry = tarfile.TarInfo("README.md")
        entry.size = len(payload)
        archive.addfile(entry, io.BytesIO(payload))
    (profile / "MANIFEST.sha256").write_text("".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  ./{path.relative_to(profile)}\n"
        for path in sorted(profile.rglob("*")) if path.is_file()))
    monkeypatch.setenv("EVALUATION_BUNDLE_DIR", str(bundles))
    monkeypatch.setenv("REPRODUCTION_RUNS_DIR", str(tmp_path / "runs"))
    root = prepare("p", "t", "skill", compute="local")
    codex = root / "ws/.agents/skills/baseline-reproduce"
    claude = root / "ws/.claude/skills/baseline-reproduce"
    assert codex.is_dir() and claude.is_symlink()
    assert json.loads((root / "ws/.claude/settings.json").read_text())["claudeMdExcludes"]
    assert codex.resolve() == claude.resolve()
    assert (claude / "SKILL.md").read_bytes() == (codex / "SKILL.md").read_bytes()
    assert not (codex / "tests").exists()
    assert (root / "ws/prompt.md").read_text().startswith("/baseline-reproduce\n")
    assert json.loads((root / "launch.json").read_text())["skill"] == "baseline-reproduce"
