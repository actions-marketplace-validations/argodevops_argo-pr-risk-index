import pytest

from pr_risk.config import ConfigError, load_config
from pr_risk.scoring import evaluate, glob_regex, pick_tier


def f(name, add=10, dele=0, prev=None):
    d = {"filename": name, "additions": add, "deletions": dele}
    if prev:
        d["previous_filename"] = prev
    return d


def pr(author="alice", labels=(), draft=False, head="h1"):
    return {"user": {"login": author}, "labels": [{"name": l} for l in labels], "draft": draft,
            "head": {"sha": head}}


def review(login, state, assoc="MEMBER", at="2026-01-01T00:00:00Z", commit="h1", type_="User"):
    return {"user": {"login": login, "type": type_}, "state": state, "author_association": assoc,
            "submitted_at": at, "commit_id": commit}


COPILOT = review("copilot-pull-request-reviewer[bot]", "COMMENTED", assoc="NONE", type_="Bot")


def enforce(extra=""):
    return load_config("version: 1\nmode: enforce\n" + extra)


# ---------------------------------------------------------------- globs

@pytest.mark.parametrize("pattern,path,ok", [
    ("tf/**", "tf/modules/x/main.tf", True),
    ("tf/**", "tfx/main.tf", False),
    ("**/*.md", "README.md", True),
    ("**/*.md", "docs/a/b.md", True),
    ("*.md", "docs/b.md", False),
    (".github/**", ".github/workflows/x.yml", True),
    ("**/Dockerfile", "python_app/Dockerfile", True),
    ("**/test_*.py", "python_app/tests/test_x.py", True),
    ("a?.txt", "ab.txt", True),
    ("a?.txt", "a/.txt", False),
])
def test_glob(pattern, path, ok):
    assert bool(glob_regex(pattern).match(path)) is ok


# ---------------------------------------------------------------- signals

def test_docs_only_change_scores_zero_and_auto_merges():
    r = evaluate(enforce(), pr(), [f("README.md", 5), f("docs/a.md", 5)], [], [])
    assert r.score < 1          # only a trace of surface area
    assert r.tier["name"] == "none"
    assert r.satisfied and r.auto_merge_eligible


def test_size_log_scale():
    cfg = load_config(None)
    small = evaluate(cfg, pr(), [f("src/a.py", 50)], [], [])
    mid = evaluate(cfg, pr(), [f("src/a.py", 224)], [], [])
    big = evaluate(cfg, pr(), [f("src/a.py", 5000)], [], [])
    risk = lambda r: r.signals[0].risk
    assert risk(small) == 0
    assert abs(risk(mid) - 0.5) < 0.01   # 224 is the log midpoint of 50..1000
    assert risk(big) == 1


def test_size_ignores_lockfiles():
    r = evaluate(load_config(None), pr(), [f("package-lock.json", 9000), f("src/a.py", 10)], [], [])
    assert r.signals[0].measured == "10 lines"
    assert r.signals[1].measured == "1 files"


def test_critical_file_first_match_wins_and_lists_files():
    cfg = load_config('version: 1\nsignals:\n  critical_files:\n    paths: {"tf/modules/proxy/**": 100, "tf/**": 70}\n')
    r = evaluate(cfg, pr(), [f("tf/modules/proxy/main.tf"), f("tf/main.tf")], [], [])
    crit = r.signals[2]
    assert crit.risk == 1.0
    assert "tf/modules/proxy/main.tf" in crit.notes[0]


def test_renamed_file_matches_old_name():
    cfg = load_config('version: 1\nsignals:\n  critical_files:\n    paths: {"secure/**": 100}\n')
    r = evaluate(cfg, pr(), [f("other/x.py", prev="secure/x.py")], [], [])
    assert r.signals[2].risk == 1.0


def test_changing_the_config_is_critical():
    r = evaluate(load_config(None), pr(), [f(".github/pr-risk.yml", 1)], [], [], [".github/pr-risk.yml"])
    assert r.signals[2].risk == 1.0
    assert "config" in r.signals[2].notes[0]


def test_surface_area_counts_areas():
    cfg = load_config("version: 1\nsignals:\n  surface_area:\n    areas: [api, web, infra]\n    area_each: 25\n")
    r = evaluate(cfg, pr(), [f("api/a.py"), f("web/b.js"), f("infra/c.tf")], [], [])
    assert r.signals[1].risk == 0.5


def test_tests_lower_validation_risk():
    cfg = load_config(None)
    without = evaluate(cfg, pr(), [f("src/a.py")], [], [])
    with_tests = evaluate(cfg, pr(), [f("src/a.py"), f("tests/test_a.py")], [], [])
    assert without.signals[4].risk == 0.5
    assert with_tests.signals[4].risk == 0.2


def test_ai_review_clean_and_open_threads():
    cfg = load_config(None)
    clean = evaluate(cfg, pr(), [f("src/a.py")], [COPILOT], [])
    threads = [{"author": "copilot-pull-request-reviewer", "is_resolved": False, "is_outdated": False}] * 3
    threads += [{"author": "copilot-pull-request-reviewer", "is_resolved": True, "is_outdated": False},
                {"author": "Copilot", "is_resolved": False, "is_outdated": True},
                {"author": "bob", "is_resolved": False, "is_outdated": False}]
    noisy = evaluate(cfg, pr(), [f("src/a.py")], [COPILOT], threads)
    assert clean.ai_reviewed and clean.signals[4].risk == 0.2
    assert noisy.ai_open_threads == 3
    assert noisy.signals[4].risk == 0.8


def test_weights_normalise_and_points_add_up():
    cfg = load_config("version: 1\nsignals:\n  size: {weight: 2}\n")
    r = evaluate(cfg, pr(), [f("src/a.py", 400), f("Dockerfile", 5)], [], [])
    assert abs(sum(s.points for s in r.signals) - r.score) < 0.05


# ---------------------------------------------------------------- tiers & approvals

def test_pick_tier_boundaries():
    cfg = load_config(None)
    assert pick_tier(cfg, 5)["name"] == "none"
    assert pick_tier(cfg, 5.01)["name"] == "low"
    assert pick_tier(cfg, 60)["name"] == "medium"
    assert pick_tier(cfg, 99)["name"] == "high"


def low_risk_files():
    return [f("src/a.py", 40), f("tests/test_a.py", 20)]


def test_low_tier_waits_for_ai_review():
    r = evaluate(enforce(), pr(), low_risk_files(), [], [])
    assert r.tier["name"] == "low"
    assert not r.satisfied
    assert "AI review" in r.blockers[0]


def test_low_tier_met_by_ai_review_or_one_approval():
    assert evaluate(enforce(), pr(), low_risk_files(), [COPILOT], []).satisfied
    assert evaluate(enforce(), pr(), low_risk_files(), [review("bob", "APPROVED")], []).satisfied


def test_medium_needs_one_eligible_approval():
    files = [f("src/a.py", 400), f("src/b.py", 100)]
    r = evaluate(enforce(), pr(), files, [], [])
    assert r.tier["name"] == "medium" and not r.satisfied
    ok = evaluate(enforce(), pr(), files, [review("bob", "APPROVED")], [])
    assert ok.satisfied and not ok.auto_merge_eligible
    # author, outsiders, bots and the AI don't count
    ignored = [review("alice", "APPROVED"), review("eve", "APPROVED", assoc="CONTRIBUTOR"),
               review("dependabot[bot]", "APPROVED", type_="Bot"), COPILOT]
    assert not evaluate(enforce(), pr(), files, ignored, []).satisfied


def test_latest_review_per_person_wins_and_changes_requested_blocks():
    files = [f("src/a.py", 400)]
    reviews = [review("bob", "APPROVED", at="2026-01-01T00:00:00Z"),
               review("bob", "CHANGES_REQUESTED", at="2026-01-02T00:00:00Z"),
               review("carol", "APPROVED")]
    r = evaluate(enforce(), pr(), files, reviews, [])
    assert r.approvers == ["carol"]
    assert any("changes requested by bob" in b for b in r.blockers)
    later = reviews + [review("bob", "COMMENTED", at="2026-01-03T00:00:00Z"),
                       review("bob", "APPROVED", at="2026-01-04T00:00:00Z")]
    assert evaluate(enforce(), pr(), files, later, []).satisfied


def test_stale_approvals_can_be_ignored():
    cfg = enforce("approvals: {count_stale: false}\n")
    files = [f("src/a.py", 400)]
    assert not evaluate(cfg, pr(head="h2"), files, [review("bob", "APPROVED", commit="h1")], []).satisfied
    assert evaluate(cfg, pr(head="h2"), files, [review("bob", "APPROVED", commit="h2")], []).satisfied


def test_high_tier_needs_two_unless_capped():
    cfg = enforce('signals:\n  critical_files:\n    paths: {"**": 100}\n  deploy_blast_radius:\n    default: 100\n')
    files = [f("src/a.py", 3000)] + [f(f"src/{i}.py") for i in range(30)]
    r = evaluate(cfg, pr(), files, [review("bob", "APPROVED")], [])
    assert r.tier["name"] == "high" and r.approvals_needed == 2 and not r.satisfied
    capped = load_config("version: 1\nmode: enforce\napprovals: {max_required: 1}\n"
                         'signals:\n  critical_files:\n    paths: {"**": 100}\n  deploy_blast_radius:\n    default: 100\n')
    assert evaluate(capped, pr(), files, [review("bob", "APPROVED")], []).satisfied


def test_force_review_label_raises_tier():
    r = evaluate(enforce(), pr(labels=["needs-review"]), [f("README.md")], [], [])
    assert r.forced_review and r.tier["name"] == "medium" and not r.auto_merge_eligible


def test_auto_merge_reasons():
    docs = [f("README.md")]
    assert not evaluate(load_config(None), pr(), docs, [], []).auto_merge_eligible  # advisory
    assert evaluate(enforce(), pr(draft=True), docs, [], []).auto_merge_reason == "draft PR"
    blocked = enforce("overrides: {never_auto_merge_authors: [alice]}\n")
    assert "never auto-merged" in evaluate(blocked, pr(), docs, [], []).auto_merge_reason


# ---------------------------------------------------------------- config

def test_repo_paths_replace_default_paths():
    cfg = load_config('version: 1\nsignals:\n  critical_files:\n    paths: {"app/**": 50}\n')
    assert cfg["signals"]["critical_files"]["paths"] == {"app/**": 50}
    assert cfg["signals"]["critical_files"]["weight"] == 0.30


@pytest.mark.parametrize("text,msg", [
    ("version: 2", "version"),
    ("version: 1\nmode: yolo", "mode"),
    ("version: 1\nsignals:\n  vibes: {weight: 1}", "unknown signal"),
    ("version: 1\nsignals:\n  size: {weight: -1}", "weight"),
    ("version: 1\nsignals:\n  size: {low_lines: 500, high_lines: 100}", "low_lines"),
    ('version: 1\nsignals:\n  critical_files:\n    paths: {"a/**": 150}', "between 0 and 100"),
    ("version: 1\ntiers: [{name: a, max: 50, approvals: 0}]", "last tier"),
    ("version: 1\ntiers: [{name: a, max: 50, approvals: 0}, {name: b, max: 40, approvals: 1}]", "ascending"),
    ("version: 1\nauto_merge: {method: yolo}", "auto_merge.method"),
    ("- a\n- b", "mapping"),
    ("version: [1", "YAML"),
])
def test_invalid_configs(text, msg):
    with pytest.raises(ConfigError, match=msg):
        load_config(text)


def test_first_matching_pattern_wins_so_tests_can_be_exempt():
    cfg = load_config('version: 1\nsignals:\n  deploy_blast_radius:\n    default: 30\n'
                      '    paths: {"app/tests/**": 0, "app/**": 70}\n')
    assert evaluate(cfg, pr(), [f("app/tests/test_x.py")], [], []).signals[3].risk == 0
    assert evaluate(cfg, pr(), [f("app/main.py")], [], []).signals[3].risk == 0.7
    assert evaluate(cfg, pr(), [f("other.txt")], [], []).signals[3].risk == 0.3
    # broad pattern listed first shadows the specific one
    shadowed = load_config('version: 1\nsignals:\n  deploy_blast_radius:\n    paths: {"app/**": 70, "app/tests/**": 0}\n')
    assert evaluate(shadowed, pr(), [f("app/tests/test_x.py")], [], []).signals[3].risk == 0.7


# ---------------------------------------------------------------- tips

def tip_texts(r):
    return [t.text for t in r.tips]


def test_tips_suggest_splitting_out_the_critical_file():
    cfg = load_config('version: 1\nsignals:\n  critical_files:\n    paths: {"auth/**": 100}\n')
    r = evaluate(cfg, pr(), [f("auth/login.py", 30), f("ui/page.py", 30), f("tests/test_ui.py", 10)], [COPILOT], [])
    split = next(t for t in r.tips if t.text.startswith("Move `auth/login.py`"))
    assert split.new_score < r.score and "their own PR" in split.text
    assert r.tips == sorted(r.tips, key=lambda t: t.saving, reverse=True)


def test_tips_for_missing_tests_and_ai_review():
    r = evaluate(load_config(None), pr(), [f("src/a.py", 200)], [], [])
    texts = tip_texts(r)
    assert "Add or update tests alongside the code" in texts
    assert any(t.startswith("Get a clean AI review") for t in texts)
    for t in r.tips:
        assert abs(r.score - t.saving - t.new_score) < 0.02


def test_tips_for_open_ai_threads():
    threads = [{"author": "copilot-pull-request-reviewer", "is_resolved": False, "is_outdated": False}] * 2
    r = evaluate(load_config(None), pr(), [f("src/a.py", 200), f("tests/test_a.py")], [COPILOT], threads)
    assert any(t.startswith("Resolve the 2 open AI review thread") for t in tip_texts(r))


def test_tips_suggest_splitting_out_docs():
    r = evaluate(load_config(None), pr(), [f("src/a.py", 20), f("README.md", 400), f("docs/x.md", 400)], [COPILOT], [])
    assert any("docs/non-code" in t for t in tip_texts(r))


def test_no_tips_for_a_trivial_pr():
    assert evaluate(load_config(None), pr(), [f("README.md", 3)], [], []).tips == []
