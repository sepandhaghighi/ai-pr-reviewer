from __future__ import annotations

import json

from typing import Any

from reviewer.utils import ReviewerError, http_request


class GitHubClient:
    def __init__(self, token: str, repo: str) -> None:
        if not token:
            raise ReviewerError("Missing GitHub token.")
        if "/" not in repo:
            raise ReviewerError(f"Invalid repository '{repo}'.")
        self.token = token
        self.owner, self.repo = repo.split("/", 1)
        self.api_base = f"https://api.github.com/repos/{self.owner}/{self.repo}"

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "serverless-ai-pr-reviewer/1.0",
        }

    def get_pr(self, pr_number: int) -> dict[str, Any]:
        _, raw = http_request(
            f"{self.api_base}/pulls/{pr_number}",
            headers=self._headers(),
        )
        return json.loads(raw)

    def get_pr_diff(self, pr_number: int) -> str:
        _, diff = http_request(
            f"{self.api_base}/pulls/{pr_number}",
            headers=self._headers(accept="application/vnd.github.v3.diff"),
        )
        return diff

    def react_comment(self, comment_id: int, reaction: str = "eyes") -> None:
        try:
            http_request(
                f"{self.api_base}/issues/comments/{comment_id}/reactions",
                method="POST",
                headers=self._headers(),
                body=json.dumps({"content": reaction}),
            )
        except ReviewerError:
            pass

    def post_review(self, pr_number: int, commit_sha: str, body: str, event: str) -> None:
        http_request(
            f"{self.api_base}/pulls/{pr_number}/reviews",
            method="POST",
            headers=self._headers(),
            body=json.dumps({"commit_id": commit_sha, "body": body, "event": event}),
        )

    def post_comment(self, issue_number: int, body: str) -> None:
        http_request(
            f"{self.api_base}/issues/{issue_number}/comments",
            method="POST",
            headers=self._headers(),
            body=json.dumps({"body": body}),
        )