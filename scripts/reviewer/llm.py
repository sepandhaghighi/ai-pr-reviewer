from __future__ import annotations

import json
import os
import urllib.parse

from reviewer.config import AIConfig
from reviewer.utils import ReviewerError, http_request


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