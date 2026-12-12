# Changelog

Versions follow [semantic versioning](https://semver.org). Repos pin `@v1` and get every 1.x
release. See [Releasing](README.md#releasing) for what counts as major, minor and patch.

## 1.0.0

First release.

- Scores every PR 0–100 from five signals (size, surface area, critical files, deploy blast
  radius, validation), comments the breakdown with ways to lower it, and labels it `risk:*`.
- Tiers decide the human approvals, AI review and auto-merge a PR needs; `enforce` mode makes
  the `pr-risk` check fail until they are met.
- Low-risk PRs auto-merge once Copilot has reviewed the latest commit and left no open threads
  (or one person approves instead). A later push switches auto-merge off until Copilot has
  reviewed again.
- The required check runs on `pull_request_target`, so a PR can't edit the workflow that judges
  it; a second workflow re-runs it when someone reviews.
- Approvals count only from people with write access to the repo, checked through the API.
- `critical_files.min_tier` sets the lowest tier for a PR touching a path, whatever its score.
- Tests count only for the code they are named after, and only when they change something.
- Deleted lines count at 25%, and lines from the author's PRs auto-merged in the last 24 hours
  count towards size, so splitting a change doesn't skip review.
- Config is read from the PR's base branch and validated; a PR changing it or the workflow
  counts as critical.
