"""Minimal GitHub REST/GraphQL client (stdlib only)."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request


class GitHubError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


class GitHub:
    def __init__(self, token: str, repo: str, api_url: str = "https://api.github.com"):
        self.token = token
        self.repo = repo
        self.api = api_url.rstrip("/")

    # -------------------------------------------------------------- transport
    def _request(self, method: str, url: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "internal-pr-risk-index",
            **({"Content-Type": "application/json"} if data else {}),
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise GitHubError(exc.code, detail) from exc

    def rest(self, method: str, path: str, body: dict | None = None):
        return self._request(method, f"{self.api}/{path.lstrip('/')}", body)

    def paged(self, path: str) -> list:
        out, page = [], 1
        sep = "&" if "?" in path else "?"
        while True:
            batch = self.rest("GET", f"{path}{sep}per_page=100&page={page}") or []
            out.extend(batch)
            if len(batch) < 100:
                return out
            page += 1

    def graphql(self, query: str, variables: dict) -> dict:
        result = self._request("POST", f"{self.api}/graphql", {"query": query, "variables": variables})
        if result.get("errors"):
            raise GitHubError(200, json.dumps(result["errors"])[:500])
        return result["data"]

    # -------------------------------------------------------------- reads
    def pull(self, number: int) -> dict:
        return self.rest("GET", f"repos/{self.repo}/pulls/{number}")

    def files(self, number: int) -> list[dict]:
        return self.paged(f"repos/{self.repo}/pulls/{number}/files")

    def reviews(self, number: int) -> list[dict]:
        return self.paged(f"repos/{self.repo}/pulls/{number}/reviews")

    def file_text(self, path: str, ref: str) -> str | None:
        try:
            data = self.rest("GET", f"repos/{self.repo}/contents/{path}?ref={ref}")
        except GitHubError as exc:
            if exc.status == 404:
                return None
            raise
        return base64.b64decode(data["content"]).decode()

    def review_threads(self, number: int) -> list[dict]:
        owner, name = self.repo.split("/", 1)
        query = """
        query($owner: String!, $name: String!, $number: Int!, $after: String) {
          repository(owner: $owner, name: $name) {
            pullRequest(number: $number) {
              reviewThreads(first: 100, after: $after) {
                pageInfo { hasNextPage endCursor }
                nodes { isResolved isOutdated comments(first: 1) { nodes { author { login } } } }
              }
            }
          }
        }"""
        out, after = [], None
        while True:
            data = self.graphql(query, {"owner": owner, "name": name, "number": number, "after": after})
            threads = data["repository"]["pullRequest"]["reviewThreads"]
            for node in threads["nodes"]:
                first = (node["comments"]["nodes"] or [{}])[0]
                out.append({"is_resolved": node["isResolved"], "is_outdated": node["isOutdated"],
                            "author": ((first or {}).get("author") or {}).get("login")})
            if not threads["pageInfo"]["hasNextPage"]:
                return out
            after = threads["pageInfo"]["endCursor"]

    # -------------------------------------------------------------- writes
    def upsert_comment(self, number: int, marker: str, body: str) -> None:
        for c in self.paged(f"repos/{self.repo}/issues/{number}/comments"):
            if marker in (c.get("body") or ""):
                if c["body"] != body:
                    self.rest("PATCH", f"repos/{self.repo}/issues/comments/{c['id']}", {"body": body})
                return
        self.rest("POST", f"repos/{self.repo}/issues/{number}/comments", {"body": body})

    def set_risk_label(self, number: int, current: list[str], wanted: str, all_risk_labels: list[str]) -> None:
        for label in current:
            if label in all_risk_labels and label != wanted:
                try:
                    self.rest("DELETE", f"repos/{self.repo}/issues/{number}/labels/{label}")
                except GitHubError as exc:
                    if exc.status != 404:
                        raise
        if wanted not in current:
            self.rest("POST", f"repos/{self.repo}/issues/{number}/labels", {"labels": [wanted]})

    def enable_auto_merge(self, node_id: str, method: str) -> None:
        self.graphql(
            """mutation($id: ID!, $method: PullRequestMergeMethod!) {
                 enablePullRequestAutoMerge(input: {pullRequestId: $id, mergeMethod: $method}) { clientMutationId }
               }""",
            {"id": node_id, "method": method.upper()},
        )
