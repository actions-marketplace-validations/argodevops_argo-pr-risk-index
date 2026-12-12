"""Pure scoring: turn a PR's files, reviews and review threads into a risk result.

Nothing here calls GitHub, so it can be tested with plain data.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache


# ---------------------------------------------------------------- globs

@lru_cache(maxsize=512)
def glob_regex(pattern: str) -> re.Pattern:
    """`**/` = any folders (or none), `**` = anything, `*` = within one folder, `?` = one char."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(f"^{out}$")


def matches(path: str, patterns) -> bool:
    return any(glob_regex(p).match(path) for p in patterns or ())


def file_names(f: dict) -> list[str]:
    names = [f["filename"]]
    if f.get("previous_filename"):
        names.append(f["previous_filename"])
    return names


# ---------------------------------------------------------------- results

@dataclass
class Signal:
    name: str
    label: str
    weight: float
    risk: float          # 0..1
    measured: str
    notes: list[str] = field(default_factory=list)
    points: float = 0.0  # filled in once weights are normalised


@dataclass
class Result:
    score: float
    tier: dict
    signals: list[Signal]
    approvals_needed: int
    approvers: list[str]
    changes_requested_by: list[str]
    ai_reviewed: bool
    ai_reviewer: str | None
    ai_open_threads: int
    ai_requirement: bool
    blockers: list[str]
    satisfied: bool
    auto_merge_eligible: bool
    auto_merge_reason: str
    mode: str
    forced_review: bool
    tips: list = field(default_factory=list)


# ---------------------------------------------------------------- signals

def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def size_signal(cfg: dict, files: list[dict]) -> Signal:
    s = cfg["signals"]["size"]
    counted = [f for f in files if not matches(f["filename"], s.get("ignore"))]
    lines = sum(f.get("additions", 0) + f.get("deletions", 0) for f in counted)
    low, high = s["low_lines"], s["high_lines"]
    if lines <= low:
        risk = 0.0
    elif s["scale"] == "log":
        risk = (math.log(lines) - math.log(low)) / (math.log(high) - math.log(low))
    else:
        risk = (lines - low) / (high - low)
    ignored = len(files) - len(counted)
    notes = [f"{ignored} ignored file(s) not counted"] if ignored else []
    return Signal("size", "Size", s["weight"], _clamp(risk), f"{lines} lines", notes)


def surface_signal(cfg: dict, files: list[dict]) -> Signal:
    s = cfg["signals"]["surface_area"]
    counted = [f for f in files if not matches(f["filename"], cfg["signals"]["size"].get("ignore"))]
    n = len(counted)
    file_risk = (n - 1) / (s["high_files"] - 1) if n > 1 else 0.0
    areas = s.get("areas") or []
    touched = sorted({a for f in counted for a in areas
                      if f["filename"] == a or f["filename"].startswith(a.rstrip("/") + "/")})
    area_risk = max(0, len(touched) - 1) * s.get("area_each", 0) / 100
    measured = f"{n} files"
    if areas:
        measured += f", {len(touched)} area(s)"
    notes = [f"areas: {', '.join(touched)}"] if len(touched) > 1 else []
    return Signal("surface_area", "Surface area", s["weight"], _clamp(max(file_risk, area_risk)), measured, notes)


def path_pct(settings: dict, name: str) -> float | None:
    """% of the first pattern (in config order) matching this path, or None."""
    for pattern, value in (settings.get("paths") or {}).items():
        if glob_regex(pattern).match(name):
            return value
    return None


def _path_score(settings: dict, files: list[dict]) -> tuple[float, list[str]]:
    """Highest per-file % across the PR; returns (risk 0..1, top files).

    Per file the FIRST matching pattern wins, so list specific paths (tests, docs)
    before broad ones. A renamed file takes the higher of its old and new names.
    """
    default = settings.get("default", 0)
    best, top = 0.0, []
    for f in files:
        found = [p for p in (path_pct(settings, n) for n in file_names(f)) if p is not None]
        pct = max(found) if found else default
        if pct > best:
            best, top = pct, [f["filename"]]
        elif pct == best and pct > 0:
            top.append(f["filename"])
    return best / 100, top


def critical_signal(cfg: dict, files: list[dict], protected_paths: list[str]) -> Signal:
    s = cfg["signals"]["critical_files"]
    risk, top = _path_score(s, files)
    notes = []
    if cfg["overrides"].get("protect_config"):
        touched = [f["filename"] for f in files if any(n in protected_paths for n in file_names(f))]
        if touched:
            risk, top = 1.0, touched
            notes.append("changes the PR Risk Index config or workflow")
    if top and risk > 0:
        shown = ", ".join(f"`{t}`" for t in top[:3]) + (f" +{len(top) - 3} more" if len(top) > 3 else "")
        notes.append(shown)
    measured = f"{round(risk * 100)}% file" if risk > 0 else "none"
    return Signal("critical_files", "Critical files", s["weight"], risk, measured, notes)


def blast_signal(cfg: dict, files: list[dict]) -> Signal:
    s = cfg["signals"]["deploy_blast_radius"]
    risk, top = _path_score(s, files)
    notes = [", ".join(f"`{t}`" for t in top[:3])] if top and risk > 0 else []
    return Signal("deploy_blast_radius", "Deploy blast radius", s["weight"], risk, f"{round(risk * 100)}%", notes)


def validation_signal(cfg: dict, files: list[dict], ai_reviewed: bool, ai_open: int,
                      assume_tests: bool = False) -> Signal:
    s = cfg["signals"]["validation"]
    tests = [f for f in files if matches(f["filename"], s.get("test_paths"))]
    code = [f for f in files
            if not matches(f["filename"], s.get("test_paths"))
            and not matches(f["filename"], s.get("non_code_paths"))]
    notes = []
    if not code:
        return Signal("validation", "Validation", s["weight"], 0.0, "no code changed", ["docs/tests only"])
    pct = s.get("baseline", 50)
    if tests or assume_tests:
        pct += s.get("tests_changed_with_code", 0)
        notes.append(f"tests changed ({len(tests)} file(s))")
    else:
        notes.append("no tests changed")
    if ai_reviewed and ai_open == 0:
        pct += s.get("ai_review_clean", 0)
        notes.append("AI review clean")
    elif ai_open:
        pct += min(ai_open * s.get("ai_comment_each", 0), s.get("ai_comment_cap", 100))
        notes.append(f"{ai_open} open AI review thread(s)")
    else:
        notes.append("no AI review yet")
    measured = f"{len(tests)} test file(s)"
    return Signal("validation", "Validation", s["weight"], _clamp(pct / 100), measured, notes)


# ---------------------------------------------------------------- reviews

def normalise_login(login: str | None) -> str:
    return (login or "").lower().removesuffix("[bot]")


def ai_review_state(cfg: dict, reviews: list[dict], threads: list[dict]) -> tuple[bool, str | None, int]:
    names = {normalise_login(r) for r in cfg["ai_review"].get("reviewers") or []}
    reviewer = None
    for r in reviews:
        login = (r.get("user") or {}).get("login")
        if normalise_login(login) in names:
            reviewer = login
    open_threads = sum(1 for t in threads
                       if normalise_login(t.get("author")) in names
                       and not t.get("is_resolved") and not t.get("is_outdated"))
    return reviewer is not None, reviewer, open_threads


def human_reviews(cfg: dict, pr: dict, reviews: list[dict]) -> tuple[list[str], list[str]]:
    """Approvers and people with an outstanding change request (latest decisive review per person)."""
    eligible = set(cfg["approvals"].get("eligible_associations") or [])
    ai_names = {normalise_login(r) for r in cfg["ai_review"].get("reviewers") or []}
    author = (pr.get("user") or {}).get("login")
    head = (pr.get("head") or {}).get("sha")
    latest: dict[str, str] = {}
    for r in sorted(reviews, key=lambda r: r.get("submitted_at") or ""):
        user = r.get("user") or {}
        login = user.get("login")
        if not login or login == author or user.get("type") == "Bot" or normalise_login(login) in ai_names:
            continue
        if r.get("author_association") not in eligible:
            continue
        state = r.get("state")
        if state == "APPROVED" and not cfg["approvals"].get("count_stale", True) and r.get("commit_id") != head:
            continue
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[login] = state
    approvers = sorted(k for k, v in latest.items() if v == "APPROVED")
    blocking = sorted(k for k, v in latest.items() if v == "CHANGES_REQUESTED")
    return approvers, blocking


# ---------------------------------------------------------------- evaluate

def pick_tier(cfg: dict, score: float) -> dict:
    for tier in cfg["tiers"]:
        if score <= tier["max"]:
            return tier
    return cfg["tiers"][-1]


def score_signals(cfg: dict, files: list[dict], ai_reviewed: bool, ai_open: int,
                  protected_paths: list[str] | None = None, assume_tests: bool = False):
    """The five signals and the 0-100 score for a set of files and AI-review state."""
    signals = [
        size_signal(cfg, files),
        surface_signal(cfg, files),
        critical_signal(cfg, files, protected_paths or []),
        blast_signal(cfg, files),
        validation_signal(cfg, files, ai_reviewed, ai_open, assume_tests),
    ]
    total_weight = sum(s.weight for s in signals)
    for s in signals:
        s.points = round(100 * s.weight * s.risk / total_weight, 2)
    score = round(min(100.0, sum(100 * s.weight * s.risk / total_weight for s in signals)), 2)
    return signals, score


def evaluate(cfg: dict, pr: dict, files: list[dict], reviews: list[dict], threads: list[dict],
             protected_paths: list[str] | None = None) -> Result:
    ai_reviewed, ai_reviewer, ai_open = ai_review_state(cfg, reviews, threads)
    signals, score = score_signals(cfg, files, ai_reviewed, ai_open, protected_paths)

    tier = pick_tier(cfg, score)
    labels = {l.get("name") for l in pr.get("labels") or []}
    force_label = cfg["overrides"].get("force_review_label")
    forced = bool(force_label and force_label in labels and tier["approvals"] == 0)
    if forced:
        tier = next((t for t in cfg["tiers"] if t["approvals"] > 0), cfg["tiers"][-1])

    approvers, blocking = human_reviews(cfg, pr, reviews)
    needed = tier["approvals"]
    cap = cfg["approvals"].get("max_required")
    if cap is not None:
        needed = min(needed, cap)

    blockers = []
    if len(approvers) < needed:
        blockers.append(f"needs {needed - len(approvers)} more approval(s) ({len(approvers)} of {needed})")
    if blocking:
        blockers.append("changes requested by " + ", ".join(blocking))
    ai_requirement = bool(tier.get("require_ai_review"))
    if ai_requirement and not ai_reviewed and not approvers:
        blockers.append("waiting for the AI review (or one human approval)")
    satisfied = not blockers

    author = (pr.get("user") or {}).get("login")
    if not tier.get("auto_merge"):
        eligible, reason = False, f"tier '{tier['name']}' needs a person to merge"
    elif pr.get("draft"):
        eligible, reason = False, "draft PR"
    elif author in (cfg["overrides"].get("never_auto_merge_authors") or []):
        eligible, reason = False, f"{author} is never auto-merged"
    elif not satisfied:
        eligible, reason = False, "requirements not met yet"
    elif cfg["mode"] != "enforce":
        eligible, reason = False, "advisory mode (would auto-merge in enforce mode)"
    else:
        eligible, reason = True, "eligible"

    return Result(score=score, tier=tier, signals=signals, approvals_needed=needed, approvers=approvers,
                  changes_requested_by=blocking, ai_reviewed=ai_reviewed, ai_reviewer=ai_reviewer,
                  ai_open_threads=ai_open, ai_requirement=ai_requirement, blockers=blockers,
                  satisfied=satisfied, auto_merge_eligible=eligible, auto_merge_reason=reason,
                  mode=cfg["mode"], forced_review=forced,
                  tips=lower_score_tips(cfg, files, ai_reviewed, ai_open, protected_paths or [], score))


# ---------------------------------------------------------------- tips

@dataclass
class Tip:
    text: str
    new_score: float
    saving: float
    new_tier: str


def _risky_files(cfg: dict, files: list[dict], protected_paths: list[str]) -> list[dict]:
    """Files that set the critical score (or, if none, the blast radius score)."""
    for name in ("critical_files", "deploy_blast_radius"):
        settings = cfg["signals"][name]
        risk, top = _path_score(settings, files)
        if name == "critical_files" and cfg["overrides"].get("protect_config"):
            prot = [f["filename"] for f in files if any(n in protected_paths for n in file_names(f))]
            if prot:
                risk, top = 1.0, prot
        if risk > 0 and top:
            return [f for f in files if f["filename"] in top]
    return []


def lower_score_tips(cfg: dict, files: list[dict], ai_reviewed: bool, ai_open: int,
                     protected_paths: list[str], score: float, limit: int = 3,
                     min_saving: float = 1.0) -> list[Tip]:
    """What would lower this PR's score most, each worked out by re-scoring."""
    tips: list[Tip] = []

    def add(text: str, new_score: float) -> None:
        saving = round(score - new_score, 2)
        if saving >= min_saving:
            tips.append(Tip(text, new_score, saving, pick_tier(cfg, new_score)["name"]))

    v = cfg["signals"]["validation"]
    code = [f for f in files if not matches(f["filename"], v.get("test_paths"))
            and not matches(f["filename"], v.get("non_code_paths"))]
    has_tests = any(matches(f["filename"], v.get("test_paths")) for f in files)
    if code and not has_tests:
        add("Add or update tests alongside the code",
            score_signals(cfg, files, ai_reviewed, ai_open, protected_paths, assume_tests=True)[1])

    if ai_open:
        add(f"Resolve the {ai_open} open AI review thread(s)",
            score_signals(cfg, files, True, 0, protected_paths)[1])
    elif not ai_reviewed:
        add("Get a clean AI review (e.g. request Copilot as a reviewer)",
            score_signals(cfg, files, True, 0, protected_paths)[1])

    risky = _risky_files(cfg, files, protected_paths)
    rest = [f for f in files if f not in risky]
    if risky and rest:
        rest_score = score_signals(cfg, rest, ai_reviewed, ai_open, protected_paths)[1]
        alone = score_signals(cfg, risky, ai_reviewed, ai_open, protected_paths)[1]
        names = ", ".join(f"`{f['filename']}`" for f in risky[:3]) + (f" +{len(risky) - 3} more" if len(risky) > 3 else "")
        add(f"Move {names} into their own PR (that PR would score {alone:.2f}, "
            f"{pick_tier(cfg, alone)['name']})", rest_score)

    docs = [f for f in files if f not in risky and f not in code
            and not matches(f["filename"], v.get("test_paths"))]
    if docs and len(docs) < len(files):
        remaining = [f for f in files if f not in docs]
        add(f"Move the {len(docs)} docs/non-code file(s) into their own PR",
            score_signals(cfg, remaining, ai_reviewed, ai_open, protected_paths)[1])

    size = cfg["signals"]["size"]
    signals, _ = score_signals(cfg, files, ai_reviewed, ai_open, protected_paths)
    if signals[0].risk > 0:
        add(f"Keep it under {size['low_lines']} lines changed (now {signals[0].measured})",
            round(score - signals[0].points, 2))

    tips.sort(key=lambda t: t.saving, reverse=True)
    return tips[:limit]
