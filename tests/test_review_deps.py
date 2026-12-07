"""The review checkout installs the PR's dependencies, so a repo's pre-push hook can run.

End to end on temp git repos: a local bare remote, a pre-push hook that needs node_modules,
and a fake package manager on PATH. Nothing here reaches the network or a real remote.
"""
import os
import stat
import subprocess
from pathlib import Path

import pytest

from kanban_ui.review import adapters

HOOK = """#!/bin/sh
test -f node_modules/.installed || { echo "sh: tsc: command not found (no node_modules)"; exit 1; }
if [ -f FAIL ]; then
  echo "FAIL src/a.test.ts > adds"
  echo "AssertionError: expected 3 to be 4"
  exit 1
fi
exit 0
"""

FAKE_PM = """#!/bin/sh
echo "$(basename "$0") $*" >> "$PM_LOG"
if [ -n "$PM_FAIL" ]; then echo "npm ERR! ERESOLVE could not resolve" >&2; exit 1; fi
mkdir -p node_modules && touch node_modules/.installed
"""


def _git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   cwd=cwd, check=True, capture_output=True, text=True)


def _exe(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def world(tmp_path):
    remote = tmp_path / "remote.git"
    _git("init", "--bare", "-q", str(remote), cwd=tmp_path)
    seed = tmp_path / "seed"
    _git("clone", "-q", str(remote), str(seed), cwd=tmp_path)
    (seed / "package.json").write_text('{"name": "demo"}\n')
    (seed / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
    _git("add", "-A", cwd=seed)
    _git("commit", "-qm", "init", cwd=seed)
    _git("push", "-q", "origin", "HEAD:refs/heads/feat", cwd=seed)
    repo = tmp_path / "repo"
    _git("clone", "-q", str(remote), str(repo), cwd=tmp_path)
    _exe(repo / ".git" / "hooks" / "pre-push", HOOK)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("npm", "pnpm", "yarn", "bun"):
        _exe(bin_dir / name, FAKE_PM)
    log = tmp_path / "pm.log"
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "PM_LOG": str(log)}
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    git = adapters.Git(run_dir, env)
    wt = git.checkout(str(repo), "feat")
    return {"git": git, "wt": wt, "repo": repo, "remote": remote, "log": log, "env": env}


def _commit(wt: Path, name: str, text: str = "x\n") -> None:
    (wt / name).write_text(text)
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", f"fix: {name}", cwd=wt)


def _remote_head(remote: Path) -> str:
    return subprocess.run(["git", "-C", str(remote), "rev-parse", "refs/heads/feat"],
                          check=True, capture_output=True, text=True).stdout.strip()


def _calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def test_without_deps_the_pre_push_hook_fails(world):
    _commit(world["wt"], "a.txt")
    ok, out = world["git"].push(world["wt"], "feat")
    assert not ok and "no node_modules" in out


def test_fix_round_push_succeeds_once_deps_are_installed(world):
    git, wt = world["git"], world["wt"]
    assert git.deps(wt) == (True, "")
    assert _calls(world["log"]) == ["npm ci"]
    _commit(wt, "a.txt")
    ok, out = git.push(wt, "feat")
    assert ok, out
    assert _remote_head(world["remote"]) == git.head_sha(wt)


def test_a_real_test_failure_in_the_hook_still_fails_the_push(world):
    git, wt = world["git"], world["wt"]
    git.deps(wt)
    before = _remote_head(world["remote"])
    _commit(wt, "FAIL")
    ok, out = git.push(wt, "feat")
    assert not ok
    assert "FAIL src/a.test.ts > adds" in out and "expected 3 to be 4" in out
    assert _remote_head(world["remote"]) == before


def test_deps_install_once_per_lockfile(world):
    git, wt = world["git"], world["wt"]
    git.deps(wt)
    git.deps(wt)
    assert _calls(world["log"]) == ["npm ci"]
    _commit(wt, "package-lock.json", '{"lockfileVersion": 3, "packages": {}}\n')
    git.deps(wt)
    assert _calls(world["log"]) == ["npm ci", "npm ci"]


def test_install_failure_is_reported_with_its_output(world):
    git, wt = world["git"], world["wt"]
    git.env["PM_FAIL"] = "1"
    ok, out = git.deps(wt)
    assert not ok and "ERESOLVE" in out and "npm ci" in out


def test_missing_package_manager_is_a_failure_not_a_crash(world, monkeypatch):
    monkeypatch.setattr(adapters, "tool_dirs", list)  # no real pnpm from the host
    git, wt = world["git"], world["wt"]
    (wt / "package-lock.json").unlink()
    (wt / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    git.env["PATH"] = str(wt / "no-such-bin")
    ok, out = git.deps(wt)
    assert not ok and "pnpm" in out


def test_no_lockfile_installs_nothing(tmp_path):
    (tmp_path / "package.json").write_text("{}\n")
    git = adapters.Git(tmp_path / "run")
    assert git.deps(tmp_path) == (True, "")
    assert adapters.install_command(tmp_path) is None


@pytest.mark.parametrize("files, cmd", [
    (["package-lock.json"], ["npm", "ci"]),
    (["npm-shrinkwrap.json"], ["npm", "ci"]),
    (["pnpm-lock.yaml"], ["pnpm", "install", "--frozen-lockfile"]),
    (["yarn.lock"], ["yarn", "install", "--frozen-lockfile"]),
    (["yarn.lock", ".yarnrc.yml"], ["yarn", "install", "--immutable"]),
    (["bun.lockb"], ["bun", "install", "--frozen-lockfile"]),
    (["bun.lock"], ["bun", "install", "--frozen-lockfile"]),
    (["pnpm-lock.yaml", "package-lock.json"], ["pnpm", "install", "--frozen-lockfile"]),
])
def test_install_command_follows_the_lockfile(tmp_path, files, cmd):
    (tmp_path / "package.json").write_text("{}\n")
    for f in files:
        (tmp_path / f).write_text("x\n")
    assert adapters.install_command(tmp_path) == cmd


def test_lockfile_without_package_json_installs_nothing(tmp_path):
    (tmp_path / "package-lock.json").write_text("{}\n")
    assert adapters.install_command(tmp_path) is None



def test_a_real_push_race_is_still_recognised(world, tmp_path):
    from kanban_ui.review import runner
    git, wt = world["git"], world["wt"]
    git.deps(wt)
    other = tmp_path / "other"
    _git("clone", "-q", "-b", "feat", str(world["remote"]), str(other), cwd=tmp_path)
    _commit(other, "b.txt")
    _git("push", "-q", "origin", "HEAD:refs/heads/feat", cwd=other)
    _commit(wt, "a.txt")
    ok, out = git.push(wt, "feat")
    assert not ok and runner._PUSH_RACE.search(out), out


def test_a_hook_failure_is_not_a_push_race(world):
    from kanban_ui.review import runner
    git, wt = world["git"], world["wt"]
    git.deps(wt)
    _commit(wt, "FAIL")
    ok, out = git.push(wt, "feat")
    assert not ok and not runner._PUSH_RACE.search(out), out
