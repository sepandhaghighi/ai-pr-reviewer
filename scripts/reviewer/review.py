from __future__ import annotations

import json
import os
import re
import fnmatch
from typing import Any
from memor import Prompt, PromptTemplate
from reviewer.config import load_config
from reviewer.github import GitHubClient
from reviewer.llm import call_llm
from reviewer.utils import ReviewerError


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



def build_prompt(
    pr: dict[str, Any],
    diff_text: str,
    extra_note: str,
    truncated: bool,
) -> str:
    template = PromptTemplate(
        title="GitHub Pull Request Review",
        content=(
            "# Pull Request: {title}\n"
            "- **Author:** @{author}\n"
            "- **Branch:** `{head_ref}` -> `{base_ref}`\n"
            "- **Diff Truncated:** {truncated}\n\n"
            "## Description\n"
            "{body}\n"
            "{extra_note_section}"
            "\n## Diff\n"
            "```diff\n"
            "{diff_text}\n"
            "```"
        ),
        custom_map={
            "title": str(pr.get("title", "")),
            "author": str((pr.get("user") or {}).get("login", "unknown")),
            "head_ref": str((pr.get("head") or {}).get("ref", "")),
            "base_ref": str((pr.get("base") or {}).get("ref", "")),
            "truncated": "Yes" if truncated else "No",
            "body": (pr.get("body") or "").strip() or "(No description provided)",
            "extra_note_section": (
                f"\n## Extra Instructions From Comment\n{extra_note}\n"
                if extra_note else ""
            ),
            "diff_text": diff_text,
        },
    )

    prompt = Prompt(
        message="",
        template=template,
    )

    return prompt.render()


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