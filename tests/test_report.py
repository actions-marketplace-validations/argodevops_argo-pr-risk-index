import pytest

from pr_risk.config import load_config
from pr_risk.github import GitHub, GitHubError
from pr_risk.report import render, tier_style, whole
from pr_risk.scoring import evaluate

PERMS = {"bob": "write"}
COPILOT = {"user": {"login": "copilot-pull-request-reviewer[bot]", "type": "Bot"}, "state": "APPROVED",
           "submitted_at": "2026-01-01T00:00:00Z", "commit_id": "h1"}
OPEN = {"author": "copilot-pull-request-reviewer", "is_resolved": False, "is_outdated": False}


def f(name, add=10, dele=0):
    return {"filename": name, "additions": add, "deletions": dele}


def pr(draft=False):
    return {"user": {"login": "alice"}, "labels": [], "draft": draft, "head": {"sha": "h1"}}


def approval(login="bob"):
    return {"user": {"login": login, "type": "User"}, "state": "APPROVED", "submitted_at": "2026-01-01T00:00:00Z",
            "commit_id": "h1"}


def comment(cfg_text, files, reviews=(), threads=(), draft=False):
    cfg = load_config(cfg_text)
    r = evaluate(cfg, pr(draft), files, list(reviews), list(threads), [], PERMS, None)
    return render(r, cfg, "defaults"), r


ENFORCE = "version: 1\nmode: enforce\n"
LOW = [f("src/a.py", 5), f("tests/test_a.py", 5)]
MEDIUM = [f("src/a.py", 400)]


def test_low_with_clean_ai_review_leads_with_auto_merge():
    body, r = comment(ENFORCE, LOW, [COPILOT])
    lines = body.splitlines()
    assert lines[1] == f"### 🟢 Risk: low · {whole(r.score)}/100"
    assert lines[2] == "**Auto-merge is on.** It merges when all checks pass."
    assert "| ✅ | AI review of the latest commit (or 1 approval) | reviewed the latest commit, no open comments |" in body
    assert "How to lower this score" not in body          # no tips for tiers that auto-merge


def test_low_waiting_for_ai_review():
    body, _ = comment(ENFORCE, LOW)
    assert "**Waiting for the AI review** of the latest commit, or one approval." in body
    assert "| ⏳ | AI review of the latest commit (or 1 approval) | waiting for it |" in body


def test_open_ai_comments_and_an_approval_standing_in():
    body, _ = comment(ENFORCE, LOW, [COPILOT], [OPEN])
    assert "**Resolve 1 open AI review comment**, or get one approval." in body
    body, _ = comment(ENFORCE, LOW, [COPILOT, approval()], [OPEN])
    assert "| ✅ | AI review of the latest commit (or 1 approval) | not needed: approved by @bob |" in body


def test_medium_needs_an_approval_and_shows_tips():
    body, r = comment(ENFORCE, MEDIUM)
    assert body.splitlines()[1] == f"### 🟡 Risk: medium · {whole(r.score)}/100"
    assert "**Needs 1 more approval** from someone with write access." in body
    assert "| ⏳ | Human approval | 0 of 1 |" in body
    assert "**How to lower this score**" in body
    body, _ = comment(ENFORCE, MEDIUM, [approval()])
    assert "**Ready to merge.** This tier needs a person to merge it." in body
    assert "| ✅ | Human approval | 1 of 1: @bob |" in body


def test_changes_requested_comes_first():
    rejected = dict(approval(), state="CHANGES_REQUESTED")
    body, _ = comment(ENFORCE, MEDIUM, [rejected])
    assert "**Changes requested** by @bob." in body
    assert "| ❌ | No outstanding change requests | requested by @bob |" in body


def test_high_is_red_and_floor_is_explained():
    cfg = ENFORCE + 'signals:\n  critical_files:\n    paths: {"auth/**": 100}\n    min_tier: {"auth/**": high}\n'
    body, _ = comment(cfg, [f("auth/login.py", 5)])
    assert "### 🔴 Risk: high" in body
    assert "At least high because it changes `auth/login.py`." in body


def test_advisory_and_draft_verdicts():
    body, _ = comment("version: 1\n", LOW, [COPILOT])
    assert "**Requirements met.** In enforce mode this would auto-merge." in body
    assert "_Advisory mode:" in body
    body, _ = comment(ENFORCE, LOW, [COPILOT], draft=True)
    assert "**Ready, but a draft.** Mark it ready for review to auto-merge." in body


def test_breakdown_is_sorted_by_points_with_plain_names():
    body, _ = comment(ENFORCE, [f("src/a.py", 120, 40), f("tests/test_a.py", 5)], [COPILOT])
    rows = [l for l in body.splitlines() if l.startswith("| 📏") or l.startswith("| 🗂️") or l.startswith("| 🔒")
            or l.startswith("| 🚀") or l.startswith("| 🧪")]
    points = [float(r.split("|")[3]) for r in rows]
    assert points == sorted(points, reverse=True) and len(rows) == 5
    assert any("| Deploys |" in r and "`src/a.py`, `tests/test_a.py` (50%)" in r for r in rows)
    assert any("| Size |" in r and "135 lines changed (+125 −40; deleted lines count 25%)" in r for r in rows)
    assert any("| Spread |" in r and "2 files" in r for r in rows)


def test_tiers_and_config_are_folded_away():
    body, _ = comment(ENFORCE, LOW, [COPILOT])
    folded = body[body.index("<details>"):]
    assert "| 15 | 🟢 low ◀ | clean AI review (or 1 approval) | yes |" in folded
    assert "Config: defaults" in folded


def test_tier_colours():
    cfg = load_config(None)
    styles = {t["name"]: tier_style(cfg, t) for t in cfg["tiers"]}
    assert styles == {"none": ("🟢", "2da44e"), "low": ("🟢", "2da44e"),
                      "medium": ("🟡", "fbca04"), "high": ("🔴", "d73a4a")}


class LabelGitHub(GitHub):
    def __init__(self, existing):
        super().__init__("t", "o/r")
        self.existing, self.calls = existing, []

    def rest(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET":
            if self.existing is None:
                raise GitHubError(404, "Not Found")
            return {"color": self.existing}
        return {}


@pytest.mark.parametrize("existing,expected", [
    (None, ("POST", "repos/o/r/labels")),               # missing: created in colour
    ("ededed", ("PATCH", "repos/o/r/labels/risk%3Alow")),  # GitHub's default grey: recoloured
    ("ff00ff", None),                                    # chosen on purpose: left alone
])
def test_ensure_label(existing, expected):
    gh = LabelGitHub(existing)
    gh.ensure_label("risk:low", "2da44e", "PR Risk Index: low risk")
    writes = [(m, p) for m, p, _ in gh.calls if m != "GET"]
    assert writes == ([expected] if expected else [])


@pytest.mark.parametrize("score,shown", [(14.7, 15), (15.0, 15), (15.2, 16), (0.0, 0), (99.99, 100), (5.01, 6)])
def test_whole_score_never_crosses_into_a_lower_tier(score, shown):
    assert whole(score) == shown
