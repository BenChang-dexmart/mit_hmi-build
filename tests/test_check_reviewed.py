"""scripts/check_reviewed.sh and scripts/record_verdict.sh on a throwaway git repository (no network)."""

import os
import subprocess
from pathlib import Path

import pytest

BEFORE_SLOP_RULE = "2026-11-01T12:00:00+08:00"
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_DATE": BEFORE_SLOP_RULE,
}
AFTER_SLOP_RULE = "2026-11-27T16:00:00+08:00"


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

    def write(self, name: str, text: str) -> None:
        file = self.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        self.git("add", name)

    def merge_by_hand(self, branch: str) -> None:
        """Start a merge that may stop on a conflict; the caller writes the result and commits."""
        subprocess.run(
            ["git", "merge", "-q", "--no-commit", "--no-ff", branch],
            cwd=self.path,
            env=self.env,
            capture_output=True,
        )

    def script(self, name: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(SCRIPTS / name), *args], cwd=self.path, env=self.env, capture_output=True, text=True
        )

    def verdict(self, sha: str, kind: str, result: str) -> None:
        label = {
            "reviewer": "獨立審查（reviewer，head {}）：{}",
            "codex": "Codex verdict (x, head {}): {}",
            "deslop": "deslop+no-comments (head {}): {}",
        }[kind]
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
    for line in (
        f"reviewer (head {sha[:7]}): FAIL, cannot grant: PASS",
        f"reviewer (head {sha[:7]}xyz): PASS",
        f"reviewer (head {sha[:7]}): FAIL\rreviewer (head {sha[:7]}): PASS",
    ):
        done = repo.script("record_verdict.sh", sha, "reviewer", line)
        assert done.returncode == 1, repr(line)
    assert not (repo.path / ".audit" / "verdicts.tsv").exists()


def test_a_codex_pass_covers_a_commit(repo):
    """User 2026-12-06: one judge per change, the reviewer or Codex."""
    sha = repo.commit("src/a.py", "feat: x")
    assert repo.check().returncode == 1
    repo.verdict(sha, "codex", "PASS")
    assert repo.check().returncode == 0


def test_a_fail_on_a_merge_at_head_blocks(repo):
    repo.git("switch", "-q", "-c", "side", "origin/master")
    side = repo.commit("src/b.py", "feat: side work")
    repo.verdict(side, "reviewer", "PASS")
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    assert repo.check().returncode == 0, "a merge that adds nothing of its own needs no review"
    repo.verdict(repo.git("rev-parse", "HEAD"), "codex", "FAIL")
    assert repo.check().returncode == 1
    later = repo.commit("docs/NOTES.md", "docs: after the failed merge")
    assert repo.check().returncode == 1, "a later commit without a reviewer PASS does not answer the FAIL"
    repo.verdict(later, "reviewer", "PASS")
    assert repo.check().returncode == 0


def two_reviewed_branches(repo: Repo, side_text: str, main_text: str) -> None:
    repo.git("switch", "-q", "-c", "side", "origin/master")
    repo.write("src/a.py", side_text)
    repo.git("commit", "-q", "-m", "feat: side")
    repo.verdict(repo.git("rev-parse", "HEAD"), "reviewer", "PASS")
    repo.git("switch", "-q", "main")
    repo.write("src/a.py", main_text)
    repo.git("commit", "-q", "-m", "feat: main")
    repo.verdict(repo.git("rev-parse", "HEAD"), "reviewer", "PASS")


def test_a_merge_that_resolves_a_conflict_to_new_code_needs_a_review(repo):
    two_reviewed_branches(repo, "side\n", "main\n")
    repo.merge_by_hand("side")
    repo.write("src/a.py", "neither side\n")
    repo.git("commit", "-q", "-m", "merge side by hand")
    done = repo.check()
    assert done.returncode == 1 and "merge side by hand" in done.stderr
    repo.verdict(repo.git("rev-parse", "HEAD"), "reviewer", "PASS")
    assert repo.check().returncode == 0


def test_a_merge_that_adds_a_file_needs_a_review(repo):
    two_reviewed_branches(repo, "side\n", "main\n")
    repo.merge_by_hand("side")
    repo.write("src/a.py", "side\n")
    repo.write("src/extra.py", "slipped in\n")
    repo.git("commit", "-q", "-m", "merge side plus a file")
    done = repo.check()
    assert done.returncode == 1 and "merge side plus a file" in done.stderr
    later = repo.commit("docs/NOTES.md", "docs: after the merge")
    repo.verdict(later, "reviewer", "PASS")
    assert repo.check().returncode == 0, "a review of a later commit on the line covers the merge"


def test_a_conflict_resolved_by_taking_one_side_needs_a_review(repo):
    two_reviewed_branches(repo, "side\n", "main\n")
    repo.merge_by_hand("side")
    repo.git("checkout", "--theirs", "src/a.py")
    repo.git("add", "src/a.py")
    repo.git("commit", "-q", "-m", "merge side keeping its file")
    done = repo.check()
    assert done.returncode == 1 and "merge side keeping its file" in done.stderr


LINES = [f"{n}\n" for n in range(20)]


def two_branches_with_separate_hunks(repo: Repo) -> None:
    repo.write("src/a.py", "".join(LINES))
    repo.git("commit", "-q", "-m", "feat: a")
    repo.git("update-ref", "refs/remotes/origin/master", "HEAD")
    two_reviewed_branches(repo, "".join(["side\n", *LINES[1:]]), "".join([*LINES[:-1], "main\n"]))


def test_a_clean_merge_of_reviewed_branches_needs_nothing(repo):
    two_branches_with_separate_hunks(repo)
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    assert "side\n" in (repo.path / "src" / "a.py").read_text(encoding="utf-8")
    assert repo.check().returncode == 0


def test_a_merge_that_drops_a_side_hunk_needs_a_review(repo):
    two_branches_with_separate_hunks(repo)
    repo.merge_by_hand("side")
    repo.write("src/a.py", "".join([*LINES[:-1], "main\n"]))
    repo.git("commit", "-q", "-m", "merge side without its change")
    done = repo.check()
    assert done.returncode == 1 and "merge side without its change" in done.stderr


def test_an_octopus_merge_that_changes_code_needs_a_review(repo):
    for name in ("one", "two"):
        repo.git("switch", "-q", "-c", name, "origin/master")
        repo.verdict(repo.commit(f"src/{name}.py", f"feat: {name}"), "reviewer", "PASS")
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "-m", "merge one and two", "one", "two")
    done = repo.check()
    assert done.returncode == 1 and "merge one and two" in done.stderr


def test_an_octopus_merge_that_drops_every_side_needs_a_review(repo):
    for name in ("one", "two"):
        repo.git("switch", "-q", "-c", name, "origin/master")
        repo.verdict(repo.commit(f"src/{name}.py", f"feat: {name}"), "reviewer", "PASS")
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "-s", "ours", "--no-ff", "-m", "merge one and two, keep neither", "one", "two")
    done = repo.check()
    assert done.returncode == 1 and "keep neither" in done.stderr


def test_requirements_files_need_a_review(repo):
    repo.commit("requirements-windows.txt", "build: pin a package")
    done = repo.check()
    assert done.returncode == 1 and "build: pin a package" in done.stderr


def test_a_reviewer_pass_on_a_later_commit_clears_a_fail(repo):
    failed = repo.commit("src/a.py", "feat: x")
    repo.verdict(failed, "reviewer", "FAIL")
    fix = repo.commit("tests/test_a.py", "test: cover x")
    assert repo.check().returncode == 1
    repo.verdict(fix, "reviewer", "PASS")
    assert repo.check().returncode == 0


def test_a_fail_recorded_after_the_later_pass_still_blocks(repo):
    code = repo.commit("src/a.py", "feat: x")
    repo.verdict(code, "reviewer", "PASS")
    later = repo.commit("docs/NOTES.md", "docs: x")
    repo.verdict(later, "reviewer", "PASS")
    repo.verdict(code, "codex", "FAIL")
    done = repo.check()
    assert done.returncode == 1 and f"head {code[:7]}): FAIL" in done.stderr


def test_a_pass_off_the_failed_branch_line_does_not_clear_the_fail(repo):
    repo.git("switch", "-q", "-c", "side", "origin/master")
    side = repo.commit("src/b.py", "feat: side")
    repo.verdict(side, "reviewer", "PASS")
    repo.verdict(side, "codex", "FAIL")
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    later = repo.commit("tests/test_b.py", "test: after the merge")
    repo.verdict(later, "reviewer", "PASS")
    done = repo.check()
    assert done.returncode == 1 and f"head {side[:7]}): FAIL" in done.stderr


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


def test_a_code_commit_after_the_slop_rule_needs_a_deslop_pass(repo):
    repo.env["GIT_COMMITTER_DATE"] = AFTER_SLOP_RULE
    head = repo.commit("src/a.py", "feat: after the rule")
    repo.verdict(head, "reviewer", "PASS")
    blocked = repo.check()
    assert blocked.returncode == 1 and "no deslop PASS" in blocked.stderr
    repo.verdict(head, "deslop", "PASS")
    assert repo.check().returncode == 0


def test_a_deslop_pass_with_notes_covers_like_a_pass(repo):
    repo.env["GIT_COMMITTER_DATE"] = AFTER_SLOP_RULE
    head = repo.commit("src/a.py", "feat: deslopped with notes")
    repo.verdict(head, "reviewer", "PASS")
    repo.verdict(head, "deslop", "PASS+NOTES")
    assert repo.check().returncode == 0


def test_a_deslop_pass_on_a_later_commit_covers_the_branch_line(repo):
    repo.env["GIT_COMMITTER_DATE"] = AFTER_SLOP_RULE
    repo.commit("src/a.py", "feat: one")
    head = repo.commit("src/b.py", "feat: two")
    repo.verdict(head, "reviewer", "PASS")
    repo.verdict(head, "deslop", "PASS")
    assert repo.check().returncode == 0


def test_a_deslop_pass_does_not_stand_in_for_a_review(repo):
    repo.env["GIT_COMMITTER_DATE"] = AFTER_SLOP_RULE
    head = repo.commit("src/a.py", "feat: only deslopped")
    repo.verdict(head, "deslop", "PASS")
    blocked = repo.check()
    assert blocked.returncode == 1 and "no reviewer PASS" in blocked.stderr


def test_a_git_failure_stops_the_check_instead_of_passing(repo):
    two_reviewed_branches(repo, "side\n", "main\n")
    repo.merge_by_hand("side")
    repo.write("src/a.py", "neither side\n")
    repo.git("commit", "-q", "-m", "merge side by hand")
    repo.git("config", "diff.orderFile", str(repo.path / "no-such-order-file"))
    done = repo.check()
    assert done.returncode == 2 and "check_reviewed: git" in done.stderr


def test_a_fail_repeated_after_a_clearing_pass_still_blocks(repo):
    code = repo.commit("src/a.py", "feat: x")
    repo.verdict(code, "codex", "FAIL")
    later = repo.commit("docs/NOTES.md", "docs: x")
    repo.verdict(later, "reviewer", "PASS")
    assert repo.check().returncode == 0
    repo.verdict(code, "codex", "FAIL")
    done = repo.check()
    assert done.returncode == 1 and f"head {code[:7]}): FAIL" in done.stderr


def test_a_pass_recorded_again_after_a_fail_does_not_clear_it(repo):
    code = repo.commit("src/a.py", "feat: x")
    later = repo.commit("docs/NOTES.md", "docs: x")
    repo.verdict(later, "reviewer", "PASS")
    repo.verdict(code, "codex", "FAIL")
    assert repo.check().returncode == 1
    repo.verdict(later, "reviewer", "PASS")
    assert repo.check().returncode == 1, "a retried record of the old PASS is not a new review"


def test_a_pass_recorded_again_in_a_long_ledger_does_not_clear_a_fail(repo):
    code = repo.commit("src/a.py", "feat: x")
    later = repo.commit("docs/NOTES.md", "docs: x")
    repo.verdict(later, "reviewer", "PASS")
    filler = f"{'0' * 40}\tcodex\tPASS\t2026-11-01\tCodex verdict (x, head 0000000): PASS\n"
    with (repo.path / ".audit" / "verdicts.tsv").open("a", encoding="utf-8") as f:
        f.write(filler * 3000)
    repo.verdict(code, "codex", "FAIL")
    repo.verdict(later, "reviewer", "PASS")
    assert repo.check().returncode == 1


def test_a_repeated_pass_line_in_the_ledger_does_not_clear_a_fail(repo):
    code = repo.commit("src/a.py", "feat: x")
    later = repo.commit("docs/NOTES.md", "docs: x")
    repo.verdict(later, "reviewer", "PASS")
    repo.verdict(code, "codex", "FAIL")
    ledger = repo.path / ".audit" / "verdicts.tsv"
    first = ledger.read_text(encoding="utf-8").splitlines(keepends=True)[0]
    with ledger.open("a", encoding="utf-8") as f:
        f.write(first)
    assert repo.check().returncode == 1, "a PASS written twice (a race or a hand edit) is not a new review"


def test_untracked_code_blocks_when_status_hides_untracked_files(repo):
    repo.verdict(repo.commit("src/a.py", "feat: x"), "reviewer", "PASS")
    repo.git("config", "status.showUntrackedFiles", "no")
    (repo.path / "src" / "u.py").write_text("not committed\n", encoding="utf-8")
    done = repo.check()
    assert done.returncode == 1 and "src/u.py" in done.stderr


def test_a_textconv_does_not_hide_a_merge_changed_by_hand(repo):
    two_branches_with_separate_hunks(repo)
    repo.merge_by_hand("side")
    repo.write("src/a.py", "".join([*LINES[:-1], "main\n"]))
    repo.git("commit", "-q", "-m", "merge side by hand")
    (repo.path / ".git" / "info" / "attributes").write_text("src/a.py diff=t\n", encoding="utf-8")
    repo.git("config", "diff.t.textconv", "sh -c true")
    done = repo.check()
    assert done.returncode == 1 and "merge side by hand" in done.stderr
