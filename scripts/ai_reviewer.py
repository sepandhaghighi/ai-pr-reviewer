#!/usr/bin/env python3
"""Serverless GitHub Actions PR Reviewer (read-only code, comment/review only)."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any


class ReviewerError(Exception):
    """Raised on invalid configuration, network errors, or API failures."""


@dataclass(frozen=True)
class ReviewerConfig:
    mention: str = "@ai-reviewer review"
    allowed_users: list[str] = field(default_factory=list)
    post_pr_comment: bool = True
    review_event: str = "COMMENT"
    max_diff_chars: int = 60_000
    ignore_patterns: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AIConfig:
    provider: str = "gemini"
    model: str = "gemini-2.5-flash"
    temperature: float = 0.1
    max_tokens: int = 2048
    api_key_env: str = "AI_API_KEY"
    base_url: str = ""


@dataclass(frozen=True)
class PromptConfig:
    system: str = (
        "You are a senior software engineer reviewing a GitHub pull request. "
        "Focus on bugs, security issues, edge cases, breaking changes, and missing tests. "
        "Be concise, specific, and constructive."
    )


@dataclass(frozen=True)
class AppConfig:
    reviewer: ReviewerConfig
    ai: AIConfig
    prompt: PromptConfig


def load_config(path: str) -> AppConfig:
    if not os.path.isfile(path):
        raise ReviewerError(f"Config file not found at '{path}'.")

    with open(path, "rb") as f:
        raw = tomllib.load(f)

    rev = raw.get("reviewer", {})
    ai = raw.get("ai", {})
    prompt = raw.get("prompt", {})

    review_event = str(rev.get("review_event", "COMMENT")).upper()
    if review_event not in {"COMMENT", "REQUEST_CHANGES", "APPROVE"}:
        raise ReviewerError(f"Invalid review_event '{review_event}'.")

    provider = str(ai.get("provider", "gemini")).lower()
    if provider not in {"gemini", "openai", "anthropic", "openrouter"}:
        raise ReviewerError(f"Unsupported provider '{provider}'.")

    max_diff_chars = int(rev.get("max_diff_chars", 60_000))
    if max_diff_chars <= 0:
        raise ReviewerError("max_diff_chars must be > 0.")

    return AppConfig(
        reviewer=ReviewerConfig(
            mention=str(rev.get("mention", "@ai-reviewer review")).strip(),
            allowed_users=[str(u).lstrip("@").lower() for u in rev.get("allowed_users", [])],
            post_pr_comment=bool(rev.get("post_pr_comment", True)),
            review_event=review_event,
            max_diff_chars=max_diff_chars,
            ignore_patterns=[str(p) for p in rev.get("ignore_patterns", [])],
        ),
        ai=AIConfig(
            provider=provider,
            model=str(ai.get("model", "gemini-2.5-flash")).strip(),
            temperature=float(ai.get("temperature", 0.1)),
            max_tokens=int(ai.get("max_tokens", 2048)),
            api_key_env=str(ai.get("api_key_env", "AI_API_KEY")).strip(),
            base_url=str(ai.get("base_url", "")).strip().rstrip("/"),
        ),
        prompt=PromptConfig(
            system=str(prompt.get("system", "")).strip() or PromptConfig.system,
        ),
    )


def http_request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | str | None = None,
    timeout: int = 60,
) -> tuple[int, str]:
    data = body.encode("utf-8") if isinstance(body, str) else body
    req = urllib.request.Request(url=url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise ReviewerError(f"HTTP {exc.code} from {url}: {err_body[:500]}") from exc
    except urllib.error.URLError as exc:
        raise ReviewerError(f"Network error for {url}: {exc.reason}") from exc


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
        _, raw = http_request(f"{self.api_base}/pulls/{pr_number}", headers=self._headers())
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


def filter_diff(diff_text: str, ignore_patterns: list[str], max_chars: int) -> tuple[str, bool]:
    if not diff_text.strip():
        return "", False

    chunks = re.split(r"(?=^diff --git )", diff_text, flags=re.MULTILINE)
    kept: list[str] = []

    for chunk in chunks:
        if not chunk.strip():
            continue
        first_line = chunk.splitlines()[0]
        match = re.match(r"^diff --git a/(.+?) b/(.+?)$", first_line)
        file_path = match.group(2) if match else ""
        if file_path and any(
            fnmatch.fnmatch(file_path, pat) or fnmatch.fnmatch(os.path.basename(file_path), pat)
            for pat in ignore_patterns
        ):
            continue
        kept.append(chunk)

    combined = "".join(kept)
    truncated = False
    if len(combined) > max_chars:
        combined = combined[:max_chars] + "\n\n... [Diff truncated due to max_diff_chars limit] ..."
        truncated = True

    return combined, truncated


def call_llm(ai: AIConfig, system_prompt: str, user_prompt: str) -> str:
    api_key = os.environ.get(ai.api_key_env, "").strip()
    if not api_key:
        raise ReviewerError(f"Environment variable '{ai.api_key_env}' is not set.")

    if ai.provider == "gemini":
        base = ai.base_url or "https://generativelanguage.googleapis.com/v1beta"
        model_path = ai.model if ai.model.startswith("models/") else f"models/{ai.model}"
        url = f"{base}/{model_path}:generateContent?key={urllib.parse.quote(api_key)}"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": ai.temperature,
                "maxOutputTokens": ai.max_tokens,
            },
        }
        _, raw = http_request(
            url,
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps(payload),
            timeout=120,
        )
        data = json.loads(raw)
        candidates = data.get("candidates") or []
        if not candidates:
            raise ReviewerError(f"Gemini returned no candidates: {raw[:400]}")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            raise ReviewerError("Gemini returned empty text.")
        return text

    if ai.provider == "anthropic":
        url = f"{ai.base_url or 'https://api.anthropic.com'}/v1/messages"
        payload = {
            "model": ai.model,
            "max_tokens": ai.max_tokens,
            "temperature": ai.temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        _, raw = http_request(url, method="POST", headers=headers, body=json.dumps(payload), timeout=120)
        data = json.loads(raw)
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        if not text:
            raise ReviewerError("Anthropic returned empty text.")
        return text

    default_base = "https://openrouter.ai/api/v1" if ai.provider == "openrouter" else "https://api.openai.com/v1"
    url = f"{ai.base_url or default_base}/chat/completions"
    payload = {
        "model": ai.model,
        "temperature": ai.temperature,
        "max_tokens": ai.max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    if ai.provider == "openrouter":
        headers["HTTP-Referer"] = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        headers["X-Title"] = os.environ.get("GITHUB_REPOSITORY", "ai-pr-reviewer")

    _, raw = http_request(url, method="POST", headers=headers, body=json.dumps(payload), timeout=120)
    data = json.loads(raw)
    choices = data.get("choices") or []
    if not choices:
        raise ReviewerError(f"{ai.provider} returned no choices: {raw[:400]}")
    text = (choices[0].get("message", {}).get("content") or "").strip()
    if not text:
        raise ReviewerError(f"{ai.provider} returned empty text.")
    return text


def build_prompt(pr: dict[str, Any], diff_text: str, extra_note: str, truncated: bool) -> str:
    title = pr.get("title", "")
    body = (pr.get("body") or "").strip() or "(No description provided)"
    author = (pr.get("user") or {}).get("login", "unknown")
    base_ref = (pr.get("base") or {}).get("ref", "")
    head_ref = (pr.get("head") or {}).get("ref", "")

    lines = [
        f"# Pull Request: {title}",
        f"- **Author:** @{author}",
        f"- **Branch:** `{head_ref}` -> `{base_ref}`",
        f"- **Diff Truncated:** {'Yes' if truncated else 'No'}",
        "",
        "## Description",
        body,
    ]
    if extra_note:
        lines.extend(["", "## Extra Instructions From Comment", extra_note])
    lines.extend(["", "## Diff", "```diff", diff_text, "```"])
    return "\n".join(lines)


def run() -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("BOT_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
    config_path = os.environ.get("AI_REVIEWER_CONFIG", ".ai-reviewer.toml")

    if not event_path or not os.path.isfile(event_path):
        raise ReviewerError("GITHUB_EVENT_PATH is missing.")

    with open(event_path, "r", encoding="utf-8") as f:
        event = json.load(f)

    issue = event.get("issue") or {}
    if "pull_request" not in issue:
        print("Not a pull request comment; skipping.")
        return 0

    comment = event.get("comment") or {}
    comment_body = str(comment.get("body") or "")
    comment_author = str((comment.get("user") or {}).get("login") or "")
    comment_id = int(comment.get("id") or 0)
    pr_number = int(issue.get("number") or 0)

    cfg = load_config(config_path)

    if cfg.reviewer.allowed_users and comment_author.lower() not in cfg.reviewer.allowed_users:
        print(f"@{comment_author} is not permitted to trigger reviews.")
        return 0

    mention_re = re.compile(re.escape(cfg.reviewer.mention), re.IGNORECASE)
    match = mention_re.search(comment_body)
    if not match:
        print(f"Trigger '{cfg.reviewer.mention}' not found.")
        return 0

    extra_note = comment_body[match.end() :].strip()
    gh = GitHubClient(token=token, repo=repo)

    if comment_id:
        gh.react_comment(comment_id, "eyes")

    pr = gh.get_pr(pr_number)
    head_sha = ((pr.get("head") or {}).get("sha") or "").strip()
    if not head_sha:
        raise ReviewerError(f"Unable to read head SHA for PR #{pr_number}.")

    raw_diff = gh.get_pr_diff(pr_number)
    filtered_diff, truncated = filter_diff(
        raw_diff,
        ignore_patterns=cfg.reviewer.ignore_patterns,
        max_chars=cfg.reviewer.max_diff_chars,
    )

    if not filtered_diff.strip():
        msg = f"### AI Review (`{cfg.ai.provider}/{cfg.ai.model}`)\n\nNo non-ignored diff changes to review."
        if cfg.reviewer.post_pr_comment:
            gh.post_comment(pr_number, msg)
        else:
            gh.post_review(pr_number, head_sha, msg, "COMMENT")
        return 0

    prompt = build_prompt(pr, filtered_diff, extra_note, truncated)
    review_output = call_llm(cfg.ai, cfg.prompt.system, prompt)

    body = (
        f"### AI Review (`{cfg.ai.provider}` · `{cfg.ai.model}`)\n\n"
        f"{review_output}\n\n"
        f"---\n"
        f"*Requested by @{comment_author} on `{head_sha[:7]}` (read-only code mode).*"
    )

    if cfg.reviewer.post_pr_comment:
        gh.post_comment(pr_number, body)
    else:
        gh.post_review(pr_number, head_sha, body, cfg.reviewer.review_event)

    print(f"Reviewed PR #{pr_number} with {cfg.ai.provider}/{cfg.ai.model}.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except ReviewerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)