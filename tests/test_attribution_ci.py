"""CI의 AI 표시 검사 범위 (scripts/check-attribution-push.sh) 회귀 테스트. 임시 git 저장소에서 돌린다."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
TRAILER = "Co-Authored-By: " + "Clau" + "de <noreply@anthropic.com>"  # 이 파일 자체가 검사에 걸리지 않게 나눠 씀
ZERO = "0" * 40

pytestmark = pytest.mark.skipif(shutil.which("git") is None or shutil.which("bash") is None, reason="git·bash 필요")


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo, msg, body=""):
    args = ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", msg]
    if body:
        args += ["-m", body]
    _git(repo, *args)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    base = _commit(tmp_path, "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/dev", base)
    return tmp_path


def _check(repo, before, sha):
    script = ROOT / "scripts" / "check-attribution-push.sh"
    return subprocess.run(["bash", str(script), before, sha], cwd=repo, capture_output=True, text=True).returncode


def test_existing_before_checks_range(repo):
    before = _git(repo, "rev-parse", "HEAD")
    bad = _commit(repo, "x", TRAILER)
    head = _commit(repo, "y")
    assert _check(repo, before, head) == 1
    assert _check(repo, bad, head) == 0


def test_first_push_checks_middle_commits(repo):
    _commit(repo, "x", TRAILER)
    head = _commit(repo, "y")
    assert _check(repo, ZERO, head) == 1


def test_force_push_with_missing_before_uses_dev_range(repo):
    _commit(repo, "x", TRAILER)
    head = _commit(repo, "y")
    assert _check(repo, "deadbeef" * 5, head) == 1


def test_dev_itself_checks_last_commit(repo):
    head = _commit(repo, "x", TRAILER)
    _git(repo, "update-ref", "refs/remotes/origin/dev", head)  # 범위 origin/dev..head가 비는 경우
    assert _check(repo, ZERO, head) == 1


def test_clean_history_passes(repo):
    head = _commit(repo, "y")
    assert _check(repo, ZERO, head) == 0
