import json

import pytest

from pr_risk.github import GitHubError
from pr_risk.main import run
from pr_risk.report import MARKER


class FakeGitHub:
    def __init__(self, config=None, files=None, reviews=None, threads=None, labels=(), auto_merge=None,
                 threads_error=False):
        self.config = config
        self._files = files or [{"filename": "README.md", "additions": 3, "deletions": 0}]
        self._reviews = reviews or []
        self._threads = threads or []
        self.labels = list(labels)
        self.auto_merge = auto_merge
        self.threads_error = threads_error
        self.comments = []
        self.label_calls = []
        self.auto_merge_calls = []
        self.config_refs = []

    def pull(self, number):
        return {"number": number, "node_id": "PR_1", "user": {"login": "alice"}, "draft": False,
                "head": {"sha": "head"}, "base": {"sha": "base"}, "auto_merge": self.auto_merge,
                "labels": [{"name": l} for l in self.labels]}

    def file_text(self, path, ref):
        self.config_refs.append((path, ref))
        return self.config

    def files(self, number):
        return self._files

    def reviews(self, number):
        return self._reviews

    def review_threads(self, number):
        if self.threads_error:
            raise GitHubError(403, "no")
        return self._threads

    def upsert_comment(self, number, marker, body):
        self.comments.append(body)

    def set_risk_label(self, number, current, wanted, all_labels):
        self.label_calls.append((current, wanted))

    def enable_auto_merge(self, node_id, method):
        self.auto_merge_calls.append((node_id, method))


@pytest.fixture
def env(tmp_path):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 7}}))
    return {"GITHUB_EVENT_PATH": str(event), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
            "GITHUB_OUTPUT": str(tmp_path / "out.txt")}


def test_reads_config_from_base_and_comments(env, tmp_path):
    gh = FakeGitHub()
    assert run(env, gh, None) == 0
    assert gh.config_refs == [(".github/pr-risk.yml", "base")]
    assert MARKER in gh.comments[0]
    assert "defaults (no config" in gh.comments[0]
    assert gh.label_calls == [([], "risk:none")]
    assert "score=0.0" in (tmp_path / "out.txt").read_text()
    assert "PR Risk Index" in (tmp_path / "summary.md").read_text()


def test_advisory_never_fails_or_merges(env):
    gh = FakeGitHub(files=[{"filename": "src/a.py", "additions": 900, "deletions": 0}])
    merge = FakeGitHub()
    assert run(env, gh, merge) == 0
    assert merge.auto_merge_calls == []


def test_enforce_fails_until_requirements_met(env):
    gh = FakeGitHub(config="version: 1\nmode: enforce\n",
                    files=[{"filename": "src/a.py", "additions": 900, "deletions": 0}])
    assert run(env, gh, None) == 1


def test_enforce_auto_merges_with_merge_token_only(env, capsys):
    gh = FakeGitHub(config="version: 1\nmode: enforce\n")
    assert run(env, gh, None) == 0
    assert "no merge-token" in capsys.readouterr().out
    merge = FakeGitHub()
    assert run(env, gh, merge) == 0
    assert merge.auto_merge_calls == [("PR_1", "squash")]


def test_does_not_re_enable_auto_merge(env):
    gh = FakeGitHub(config="version: 1\nmode: enforce\n", auto_merge={"merge_method": "SQUASH"})
    merge = FakeGitHub()
    run(env, gh, merge)
    assert merge.auto_merge_calls == []


def test_mode_input_overrides_config(env):
    gh = FakeGitHub(files=[{"filename": "src/a.py", "additions": 900, "deletions": 0}])
    assert run({**env, "PR_RISK_MODE": "enforce"}, gh, None) == 1
    assert run({**env, "PR_RISK_MODE": "nope"}, gh, None) == 1


def test_invalid_config_fails(env, capsys):
    assert run(env, FakeGitHub(config="version: 9\n"), None) == 1
    assert "Invalid PR Risk Index config" in capsys.readouterr().out


def test_thread_errors_are_a_warning(env, capsys):
    assert run(env, FakeGitHub(threads_error=True), None) == 0
    assert "Could not read review threads" in capsys.readouterr().out


def test_non_pr_event_is_ignored(tmp_path):
    event = tmp_path / "e.json"
    event.write_text("{}")
    assert run({"GITHUB_EVENT_PATH": str(event)}, FakeGitHub(), None) == 0


def test_comment_can_be_turned_off(env):
    gh = FakeGitHub()
    run({**env, "PR_RISK_COMMENT": "false"}, gh, None)
    assert gh.comments == []


def test_workflow_change_is_critical(env):
    gh = FakeGitHub(files=[{"filename": ".github/workflows/pr-risk.yml", "additions": 2, "deletions": 0}])
    run({**env, "PR_RISK_WORKFLOW_PATH": ".github/workflows/pr-risk.yml"}, gh, None)
    assert "changes the PR Risk Index config or workflow" in gh.comments[0]


def test_tier_table_shows_capped_approvals(env):
    gh = FakeGitHub(config="version: 1\napprovals: {max_required: 1}\n")
    run(env, gh, None)
    assert "| 100 (high) | 1 |" in gh.comments[0]


def test_comment_lists_tips(env):
    gh = FakeGitHub(files=[{"filename": "src/a.py", "additions": 300, "deletions": 0}])
    run(env, gh, None)
    assert "How to lower this score" in gh.comments[0]
    assert "Add or update tests alongside the code" in gh.comments[0]
