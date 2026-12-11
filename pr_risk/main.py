"""Entry point run by the GitHub Action.

Reads the PR from the event, loads the config from the PR's *base* branch (so a PR
can't loosen the controls it is judged by), scores it, then comments, labels,
switches on auto-merge where allowed and sets the exit code.
"""

from __future__ import annotations

import json
import os
import sys

from .config import ConfigError, load_config
from .github import GitHub, GitHubError
from .report import MARKER, render, to_json
from .scoring import evaluate


def log(msg: str) -> None:
    print(msg, flush=True)


def run(env: dict, client: GitHub, merge_client: GitHub | None) -> int:
    with open(env["GITHUB_EVENT_PATH"]) as fh:
        event = json.load(fh)
    pr_event = event.get("pull_request")
    if not pr_event:
        log("::notice::Not a pull request event; nothing to score.")
        return 0
    number = pr_event["number"]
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
    if env.get("PR_RISK_MODE"):
        cfg["mode"] = env["PR_RISK_MODE"]
        if cfg["mode"] not in ("advisory", "enforce"):
            log("::error::mode input must be 'advisory' or 'enforce'")
            return 1

    files = client.files(number)
    reviews = client.reviews(number)
    try:
        threads = client.review_threads(number)
    except GitHubError as exc:
        log(f"::warning::Could not read review threads, counting none: {exc}")
        threads = []

    protected = [p for p in (config_path, workflow_path) if p]
    result = evaluate(cfg, pr, files, reviews, threads, protected)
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

    if cfg["mode"] == "enforce" and not result.satisfied:
        log("::error::PR Risk Index: " + "; ".join(result.blockers))
        return 1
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
