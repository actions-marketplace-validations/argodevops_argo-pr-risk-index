"""Entry point run by the GitHub Action.

Reads the PR from the event, loads the config from the PR's *base* branch (so a PR
can't loosen the controls it is judged by), scores it, then comments, labels,
switches auto-merge on or off and sets the exit code.

With PR_RISK_RESCORE=true (the `rescore` input, for `pull_request_review` events) it
scores nothing itself: it re-runs the latest `pull_request_target` run of the scoring
workflow, so the required check always comes from the base branch's workflow.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

from .config import ConfigError, load_config
from .github import GitHub, GitHubError
from .report import MARKER, render, to_json
from .scoring import Recent, evaluate, human_reviewers

RESCORE_POLL_SECONDS = 10
RESCORE_POLLS = 30


def log(msg: str) -> None:
    print(msg, flush=True)


def run(env: dict, client: GitHub, merge_client: GitHub | None,
        now: datetime | None = None, sleep=time.sleep) -> int:
    with open(env["GITHUB_EVENT_PATH"]) as fh:
        event = json.load(fh)
    pr_event = event.get("pull_request")
    if not pr_event:
        log("::notice::Not a pull request event; nothing to score.")
        return 0
    number = pr_event["number"]
    if env.get("PR_RISK_RESCORE") == "true":
        return rescore(env, client, pr_event, sleep)
    config_path = env.get("PR_RISK_CONFIG") or ".github/pr-risk.yml"
    workflow_path = env.get("PR_RISK_WORKFLOW_PATH", "")

    pr = client.pull(number)
    base_sha = pr["base"]["sha"]
    text = client.file_text(config_path, base_sha)
    source = f"`{config_path}` on the base branch" if text else "defaults (no config on the base branch)"
    try:
        cfg = load_config(text)
    except ConfigError as exc:
        log(f"::error file={config_path}::Invalid PR Risk Index config: {exc}")
        return 1
    mode = env.get("PR_RISK_MODE")
    if mode:
        if mode not in ("advisory", "enforce"):
            log("::error::mode input must be 'advisory' or 'enforce'")
            return 1
        if mode == "advisory" and cfg["mode"] == "enforce":
            log("::notice::The mode input can only make the check stricter; the config says enforce.")
        else:
            cfg["mode"] = mode

    files = client.files(number)
    reviews = client.reviews(number)
    try:
        threads = client.review_threads(number)
    except GitHubError as exc:
        log(f"::warning::Could not read review threads, so the AI review isn't counted: {exc}")
        threads = None

    permissions = {}
    for login in human_reviewers(cfg, pr, reviews):
        try:
            permissions[login] = client.permission(login)
        except GitHubError as exc:
            log(f"::warning::Could not read {login}'s permission, so their review isn't counted: {exc}")
            permissions[login] = "none"
    recent = recent_auto_merged(client, cfg, pr, now or datetime.now(timezone.utc))

    protected = [p for p in (config_path, workflow_path) if p]
    result = evaluate(cfg, pr, files, reviews, threads, protected, permissions, recent)
    body = render(result, cfg, source)
    summary = to_json(result)
    log(json.dumps(summary, indent=2))

    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(body.replace(MARKER, ""))
    if env.get("GITHUB_OUTPUT"):
        with open(env["GITHUB_OUTPUT"], "a") as fh:
            fh.write(f"score={result.score}\n")
            fh.write(f"tier={result.tier['name']}\n")
            fh.write(f"satisfied={str(result.satisfied).lower()}\n")
            fh.write(f"json={json.dumps(summary)}\n")

    if env.get("PR_RISK_COMMENT", "true") == "true":
        client.upsert_comment(number, MARKER, body)
    current = [l["name"] for l in pr.get("labels") or []]
    client.set_risk_label(number, current, result.tier["label"], [t["label"] for t in cfg["tiers"]])

    if result.auto_merge_eligible and not pr.get("auto_merge"):
        if merge_client is None:
            log("::warning::Eligible for auto-merge, but no merge-token was given. A merge made with "
                "GITHUB_TOKEN would not start push workflows (e.g. deploys), so auto-merge was not switched on.")
        else:
            try:
                merge_client.enable_auto_merge(pr["node_id"], cfg["auto_merge"]["method"])
                log("Auto-merge switched on.")
            except GitHubError as exc:
                log(f"::warning::Could not switch on auto-merge (is 'Allow auto-merge' on for the repo?): {exc}")
    elif not result.auto_merge_eligible and pr.get("auto_merge") and merge_client is not None:
        switch_off_own_auto_merge(pr, merge_client, result.auto_merge_reason)

    if cfg["mode"] == "enforce" and not result.satisfied:
        log("::error::PR Risk Index: " + "; ".join(result.blockers))
        return 1
    return 0


def switch_off_own_auto_merge(pr: dict, merge_client: GitHub, reason: str) -> None:
    """Switch auto-merge off if this action (the merge token) switched it on and the PR no longer qualifies.

    Auto-merge a person switched on is left alone: that person chose to merge.
    """
    enabled_by = ((pr.get("auto_merge") or {}).get("enabled_by") or {}).get("login")
    try:
        if not enabled_by or enabled_by != merge_client.viewer_login():
            return
        merge_client.disable_auto_merge(pr["node_id"])
        log(f"Auto-merge switched off: {reason}.")
    except GitHubError as exc:
        log(f"::warning::Could not switch off auto-merge ({reason}): {exc}")


def recent_auto_merged(client: GitHub, cfg: dict, pr: dict, now: datetime) -> Recent | None:
    """The author's other PRs merged within the window from a tier that auto-merges."""
    hours = cfg["signals"]["size"].get("recent_window_hours") or 0
    author = (pr.get("user") or {}).get("login")
    if not hours or not author:
        return None
    labels = {t["label"] for t in cfg["tiers"] if t.get("auto_merge")}
    since = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        picked = [i for i in client.recent_merged_prs(author, since)
                  if i.get("number") != pr.get("number")
                  and labels & {l.get("name") for l in i.get("labels") or []}]
        files = [f for i in picked for f in client.files(i["number"])]
    except GitHubError as exc:
        log(f"::warning::Could not read the author's recently merged PRs, so they aren't counted: {exc}")
        return None
    return Recent(prs=len(picked), files=files)


def rescore(env: dict, client: GitHub, pr_event: dict, sleep) -> int:
    """Re-run the latest pull_request_target run of the scoring workflow for this PR's head commit."""
    workflow = os.path.basename(env.get("PR_RISK_WORKFLOW_PATH") or ".github/workflows/pr-risk.yml")
    head = pr_event["head"]["sha"]
    try:
        for _ in range(RESCORE_POLLS):
            runs = client.workflow_runs(workflow, head, "pull_request_target")
            if not runs:
                log(f"::warning::No pull_request_target run of {workflow} for {head[:7]} to re-run. "
                    "Is that workflow triggered by pull_request_target?")
                return 0
            latest = runs[0]
            if latest.get("status") == "completed":
                client.rerun(latest["id"])
                log(f"Re-running {workflow} run {latest['id']} to re-score the PR.")
                return 0
            sleep(RESCORE_POLL_SECONDS)
    except GitHubError as exc:
        log(f"::error::Could not re-run {workflow} (does this workflow have actions: write?): {exc}")
        return 1
    log(f"::warning::{workflow} run for {head[:7]} still hasn't finished; not re-running it.")
    return 0


def main() -> int:
    env = dict(os.environ)
    token = env.get("PR_RISK_TOKEN") or env.get("GITHUB_TOKEN")
    if not token:
        log("::error::No GitHub token")
        return 1
    api = env.get("GITHUB_API_URL", "https://api.github.com")
    client = GitHub(token, env["GITHUB_REPOSITORY"], api)
    merge_token = env.get("PR_RISK_MERGE_TOKEN")
    merge_client = GitHub(merge_token, env["GITHUB_REPOSITORY"], api) if merge_token else None
    return run(env, client, merge_client)


if __name__ == "__main__":
    sys.exit(main())
