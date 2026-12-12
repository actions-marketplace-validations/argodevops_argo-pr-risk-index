# internal-pr-risk-index

Scores every pull request **0–100** for risk from five signals, posts the breakdown on
the PR, labels it, and (in `enforce` mode) decides how many human approvals it needs
and whether it can auto-merge. Each repo tunes it with one file, `.github/pr-risk.yml`.

```
PR opened / pushed ──► score from the diff ─────────────┐
Copilot reviews   ──► re-score with the AI signal ──────┼──► comment + risk:* label + pass/fail check
Person approves   ──► re-count approvals ───────────────┘        └─► auto-merge (low tiers, enforce mode)
```

## The five signals

Each is scored 0–100% and weighted; the weighted total is the score.

| Signal | Default weight | Measures |
| --- | ---: | --- |
| `size` | 0.20 | Lines added + deleted (log scale between `low_lines` and `high_lines`), lockfiles etc. ignored |
| `surface_area` | 0.15 | Files changed, and how many top-level `areas` are touched |
| `critical_files` | 0.30 | Highest % of any changed file, from the repo's `paths` map (auth, infra, money, CI). Per file, the first matching pattern wins |
| `deploy_blast_radius` | 0.15 | Highest % of any changed file: what a merge actually deploys. Per file, the first matching pattern wins |
| `validation` | 0.20 | Starts at `baseline`; tests changed with the code lowers it, a clean AI review lowers it, each open AI review thread raises it. 0 when no code changed |

Weights are relative, so they don't have to add up to 1.

### How to lower the score

The comment ends with up to three suggestions, biggest saving first, each worked out by
re-scoring the PR with that change made. The suggestions it can give:

- **Split out the riskiest files:** the files setting the critical (or blast radius) score go in their own PR, and the comment shows what both PRs would score.
- **Split out docs and non-code files:** they move to their own PR.
- **Add tests alongside the code.**
- **Get a clean AI review, or resolve its open threads:** this assumes the best case, a clean review with no open threads.
- **Keep the PR under `low_lines`.**

## Tiers

The first tier whose `max` is at or above the score applies:

| Score up to | Tier | Human approvals | AI review | Auto-merge |
| ---: | --- | ---: | --- | --- |
| 5 | none | 0 | no | yes |
| 15 | low | 0 | yes (or 1 approval instead) | yes |
| 60 | medium | 1 | no | no |
| 100 | high | 2 | no | no |

Approvals count only from people with write access (`eligible_associations`), never the
PR author, bots or the AI reviewer, using each person's latest decisive review. An
outstanding "Request changes" always blocks. `approvals.max_required` caps the number
for small teams.

## How the AI reviewer fits in (GitHub Copilot)

Copilot code review never approves; it always leaves a "Comment" review. So it can't
count as an approval. It feeds the score instead:

- **Copilot reviewed and every thread is resolved or outdated:** validation risk drops by `ai_review_clean` (−30 by default).
- **Each open Copilot thread:** adds `ai_comment_each` (+10), capped at `ai_comment_cap`.
- **The `low` tier** (`require_ai_review: true`) waits for Copilot's review, or one human approval instead, before it passes or auto-merges. That stops a small PR merging before Copilot has looked.

The scoring itself never asks the AI for a number. Size, critical files and blast radius
are measured from the diff, so Copilot liking a change can't make a risky one look safe.

Setup per repo (or once for the org):

1. **Turn on Copilot review:** in Settings → Rules → Rulesets, add a branch ruleset for the default branch with **"Automatically request Copilot code review"**, and tick its option to review new pushes.
2. **Tell Copilot what matters:** add `.github/copilot-instructions.md` saying what matters in that repo. Its comments become sharper, and so does the signal.
3. **Check Copilot's reviewer name:** after the first Copilot review, check its login in the action log. It should match one of `ai_review.reviewers` (compared without `[bot]` and ignoring case).

The calling workflow listens to `pull_request_review`, so a Copilot review (or a person's)
re-scores the PR straight away. GitHub Actions has no trigger for a thread being resolved:
resolving Copilot's threads shows up on the next push or review, or when you re-run the check.

## Adding it to a repo

1. **Grant access to the action:** this repo is private, so in this repo's Settings → Actions → General → Access, choose **"Accessible from repositories in the argodevops organization"**.
2. **Add the workflow:** copy [`examples/workflow.yml`](examples/workflow.yml) to `.github/workflows/pr-risk.yml`.
3. **Add the config:** copy [`examples/pr-risk.yml`](examples/pr-risk.yml) to `.github/pr-risk.yml`, then edit the paths and thresholds. Anything you leave out comes from [`pr_risk/default-config.yml`](pr_risk/default-config.yml).
4. **Run it in advisory mode first:** leave `mode: advisory` for a couple of weeks and compare the scores with your own judgement.
5. **Switch to enforce:**
   - set `mode: enforce`;
   - in the repo's branch ruleset, set required approvals to **0** and add the `pr-risk` job as a **required status check** (the check now decides how many approvals a PR needs);
   - turn on **Settings → General → Allow auto-merge**;
   - pass a `merge-token`.

### Why auto-merge needs its own token

A merge made with `GITHUB_TOKEN` doesn't start `push` workflows, so a repo that deploys on
merge to `main` would silently not deploy. Give the action a GitHub App installation token
(e.g. from `actions/create-github-app-token`) or a fine-grained token with Pull requests:
write and Contents: write as `merge-token`. Without one, eligible PRs are reported but not
auto-merged.

### The config can't be loosened by the PR it judges

The config is always read from the PR's **base** branch. A PR that changes
`.github/pr-risk.yml` or the workflow scores 100% on critical files
(`overrides.protect_config`), and the new settings only apply once it has merged.

## Options

Everything is in [`pr_risk/default-config.yml`](pr_risk/default-config.yml) with comments.

The most used options:

- **`signals.critical_files.paths` and `signals.deploy_blast_radius.paths`:** map a glob to a %.
  - In globs, `**/` matches any folders (or none), `**` matches anything, and `*` matches within one folder.
  - **For each file, the first pattern that matches wins**, so list specific paths before broad ones (e.g. `"app/tests/**": 0` before `"app/**": 70`). The PR then scores its riskiest file.
  - A repo's map replaces the default map; it doesn't add to it.
  - Renamed files match on both their old and new names.
- **`signals.validation.test_paths` and `non_code_paths`:** which changed files count as tests, and which need no tests at all.
- **`tiers`:** the score bands, with the approvals, AI review and auto-merge setting for each.
- **`approvals.max_required` and `approvals.count_stale`:** cap the approvals needed, and choose whether an approval given on an earlier commit still counts.
- **`overrides.force_review_label`:** anyone can add this label (default `needs-review`) to push a PR into the first tier that needs a person.
- **`overrides.never_auto_merge_authors`:** authors whose PRs are never auto-merged.

Action inputs:

| Input | Default | Use |
| --- | --- | --- |
| `github-token` | `github.token` | Read the PR, write the comment and label |
| `merge-token` | empty | Switch on auto-merge (see above) |
| `config-path` | `.github/pr-risk.yml` | Config file, read from the base branch |
| `workflow-path` | `.github/workflows/pr-risk.yml` | Changing it counts as critical |
| `mode` | from config | Override `advisory` / `enforce` |
| `comment` | `true` | Post/update the PR comment |

Outputs: `score`, `tier`, `satisfied` and `json` (the full breakdown), for stats jobs or later steps.

## Developing

```bash
pip install -r requirements.txt pytest
python -m pytest -q
```

The code is split into:

- **`pr_risk/scoring.py`:** pure scoring with no network calls, so it can be tested with plain data;
- **`pr_risk/config.py`:** loading and validating the config;
- **`pr_risk/report.py`:** the PR comment;
- **`pr_risk/github.py`:** the REST/GraphQL client;
- **`pr_risk/main.py`:** ties them together for the Action.

Releases: tag `vX.Y.Z` and move the `v1` tag; repos pin `@v1`.
