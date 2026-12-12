"""Render a scoring Result as the PR comment and step summary."""

from __future__ import annotations

from .scoring import Result

MARKER = "<!-- pr-risk-index -->"


def bar(score: float, width: int = 20) -> str:
    filled = round(score / 100 * width)
    return "█" * filled + "░" * (width - filled)


def status_line(r: Result) -> str:
    if r.satisfied:
        if r.auto_merge_eligible:
            return "✅ Requirements met; auto-merge is on once all checks pass."
        return f"✅ Requirements met. Auto-merge: {r.auto_merge_reason}."
    return "⏳ " + "; ".join(r.blockers) + "."


def render(r: Result, cfg: dict, config_source: str) -> str:
    total = sum(s.weight for s in r.signals) or 1
    lines = [
        MARKER,
        f"### PR Risk Index: {r.score:.2f} / 100 · {r.tier['name']}",
        "",
        f"`{bar(r.score)}`",
        "",
        "| Signal | Weight | Measured | Risk | Points | Why |",
        "| --- | ---: | --- | ---: | ---: | --- |",
    ]
    for s in r.signals:
        lines.append(f"| {s.label} | {s.weight / total:.2f} | {s.measured} | {round(s.risk * 100)}% "
                     f"| {s.points:.2f} | {'; '.join(s.notes)} |")
    lines.append(f"| **Total** | | | | **{r.score:.2f}** | |")
    lines.append("")

    approvals = f"{len(r.approvers)} of {r.approvals_needed}"
    if r.approvers:
        approvals += " (" + ", ".join(r.approvers) + ")"
    if r.ai_reviewed:
        ai = f"{r.ai_reviewer} reviewed, {r.ai_open_threads} open thread(s)"
    else:
        ai = "not reviewed yet"
    lines += [
        f"**Tier:** {r.tier['name']}" + (" (raised by the review label)" if r.forced_review else ""),
        f"**Human approvals:** {approvals}",
        f"**AI review:** {ai}" + (" · required for this tier" if r.ai_requirement else ""),
        "",
        status_line(r),
    ]
    if r.tips:
        lines += ["", "**How to lower this score**", ""]
        for t in r.tips:
            tier = f"**{t.new_tier}**" if t.new_tier != r.tier["name"] else t.new_tier
            lines.append(f"- {t.text}: −{t.saving:.2f} → {t.new_score:.2f} ({tier})")
    if r.mode == "advisory":
        lines += ["", "_Advisory mode: this check always passes and nothing is merged automatically._"]

    lines += ["", "<details><summary>Tiers</summary>", "",
              "| Score up to | Approvals | AI review | Auto-merge |", "| ---: | ---: | --- | --- |"]
    cap = cfg["approvals"].get("max_required")
    for t in cfg["tiers"]:
        needed = t["approvals"] if cap is None else min(t["approvals"], cap)
        here = " ←" if t is r.tier else ""
        lines.append(f"| {t['max']} ({t['name']}){here} | {needed} | "
                     f"{'yes, or 1 approval' if t.get('require_ai_review') else 'no'} | "
                     f"{'yes' if t.get('auto_merge') else 'no'} |")
    lines += ["", f"Config: {config_source}", "</details>"]
    return "\n".join(lines) + "\n"


def to_json(r: Result) -> dict:
    return {
        "score": r.score,
        "tier": r.tier["name"],
        "satisfied": r.satisfied,
        "auto_merge_eligible": r.auto_merge_eligible,
        "mode": r.mode,
        "approvers": r.approvers,
        "approvals_needed": r.approvals_needed,
        "ai_reviewed": r.ai_reviewed,
        "ai_open_threads": r.ai_open_threads,
        "blockers": r.blockers,
        "tips": [{"text": t.text, "saving": t.saving, "new_score": t.new_score, "new_tier": t.new_tier}
                 for t in r.tips],
        "signals": {s.name: {"risk": round(s.risk, 4), "points": s.points, "measured": s.measured}
                    for s in r.signals},
    }
