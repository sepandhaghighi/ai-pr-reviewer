from __future__ import annotations

import os
import tomllib

from dataclasses import dataclass, field

from reviewer.utils import ReviewerError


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
            allowed_users=[str(u).strip().lstrip("@").lower() for u in rev.get("allowed_users", []) if str(u).strip()],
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