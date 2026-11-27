"""scripts/check_reviewed.sh and scripts/record_verdict.sh on a throwaway git repository (no network)."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


class Repo:
    def __init__(self, path: Path):
        self.path = path
        self.env = {**os.environ, **GIT_ENV}
        self.git("init", "-q", "-b", "main")
        self.commit("README.md", "base")
        self.git("update-ref", "refs/remotes/origin/master", "HEAD")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=self.path, env=self.env, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self, name: str, subject: str) -> str:
        file = self.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf-8") as f:
            f.write(subject + "\n")
        self.git("add", name)
        self.git("commit", "-q", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def script(self, name: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(SCRIPTS / name), *args], cwd=self.path, env=self.env, capture_output=True, text=True
        )

    def verdict(self, sha: str, kind: str, result: str) -> None:
        label = {"reviewer": "獨立審查（reviewer，head {}）：{}", "codex": "Codex verdict (x, head {}): {}"}[
            kind
        ]
        done = self.script("record_verdict.sh", sha, kind, label.format(sha[:7], result))
        assert done.returncode == 0, done.stderr

    def check(self, *args: str) -> subprocess.CompletedProcess:
        return self.script("check_reviewed.sh", *args)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def test_a_review_of_a_later_head_covers_earlier_commits_of_the_branch(repo):
    first = repo.commit("src/a.py", "feat: first")
    later = repo.commit("src/a.py", "fix: later")
    repo.verdict(first, "reviewer", "PASS")
    done = repo.check()
    assert done.returncode == 1
    assert f"{later[:7]} fix: later" in done.stderr and "feat: first" not in done.stderr
    repo.verdict(later, "reviewer", "PASS+NOTES")
    assert repo.check().returncode == 0


def test_docs_only_commits_need_no_review(repo):
    code = repo.commit("scripts/build.sh", "build: a step")
    repo.commit("docs/GUIDE.md", "docs: the step")
    repo.commit("tests/test_x.py", "test: the step")
    repo.verdict(code, "reviewer", "PASS")
    assert repo.check().returncode == 0


def test_a_fail_on_the_newest_head_blocks_even_with_a_reviewer_pass(repo):
    head = repo.commit("packaging/app.spec", "build: bundle")
    repo.verdict(head, "reviewer", "PASS")
    repo.verdict(head, "codex", "FAIL")
    done = repo.check()
    assert done.returncode == 1 and f"head {head[:7]}): FAIL" in done.stderr
    fixed = repo.commit("packaging/app.spec", "fix: bundle")
    repo.verdict(fixed, "reviewer", "PASS")
    assert repo.check().returncode == 0, "a FAIL on an older head is answered by the fix"


def test_a_merged_branch_is_not_covered_by_a_review_of_the_merge(repo):
    repo.git("switch", "-q", "-c", "side", "origin/master")
    side = repo.commit("src/b.py", "feat: side work")
    repo.git("switch", "-q", "main")
    main = repo.commit("src/a.py", "feat: main work")
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    repo.verdict(repo.git("rev-parse", "HEAD"), "reviewer", "PASS")
    done = repo.check()
    assert done.returncode == 1
    assert f"{side[:7]} feat: side work" in done.stderr and main[:7] not in done.stderr


def test_allow_unreviewed_lists_the_commits_and_goes_on(repo):
    repo.commit("src/a.py", "feat: unreviewed")
    done = repo.check("--allow-unreviewed")
    assert done.returncode == 0
    assert "feat: unreviewed" in done.stderr and "WARNING: --allow-unreviewed" in done.stderr


def test_record_verdict_refuses_a_line_that_is_not_a_verdict_on_that_sha(repo):
    sha = repo.commit("src/a.py", "feat: x")
    other = repo.commit("src/a.py", "feat: y")
    wrong_head = repo.script(
        "record_verdict.sh", sha, "reviewer", f"獨立審查（reviewer，head {other[:7]}）：PASS"
    )
    no_result = repo.script("record_verdict.sh", sha, "codex", f"Codex 回應 head {sha[:7]} 的 FAIL：不採納")
    assert wrong_head.returncode == 1 and no_result.returncode == 1
    assert not (repo.path / ".audit" / "verdicts.tsv").exists()


def test_only_a_reviewer_pass_covers_a_commit(repo):
    sha = repo.commit("src/a.py", "feat: x")
    repo.verdict(sha, "codex", "PASS")
    assert repo.check().returncode == 1


def test_a_fail_on_a_merge_at_head_blocks(repo):
    repo.git("switch", "-q", "-c", "side", "origin/master")
    side = repo.commit("src/b.py", "feat: side work")
    repo.verdict(side, "reviewer", "PASS")
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    assert repo.check().returncode == 0
    repo.verdict(repo.git("rev-parse", "HEAD"), "codex", "FAIL")
    assert repo.check().returncode == 1


def test_a_side_branch_whose_merge_changes_nothing_is_still_checked(repo):
    repo.git("switch", "-q", "-c", "side", "origin/master")
    side = repo.commit("src/a.py", "feat: same change")
    repo.git("switch", "-q", "main")
    repo.git("cherry-pick", side)
    repo.git("commit", "-q", "--amend", "-m", "feat: same change on main")
    main = repo.git("rev-parse", "HEAD")
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    repo.verdict(main, "reviewer", "PASS")
    done = repo.check()
    assert done.returncode == 1 and side[:7] in done.stderr


def test_uncommitted_code_blocks_and_a_subdirectory_checks_the_whole_repo(repo):
    sha = repo.commit("src/a.py", "feat: x")
    repo.verdict(sha, "reviewer", "PASS")
    (repo.path / "src" / "a.py").write_text("changed after the review\n", encoding="utf-8")
    done = subprocess.run(
        ["bash", str(SCRIPTS / "check_reviewed.sh")],
        cwd=repo.path / "src",
        env=repo.env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1 and "src/a.py" in done.stderr
