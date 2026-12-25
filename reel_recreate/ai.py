"""Ask the user's chosen AI model about pictures and get checked JSON back."""
from __future__ import annotations

import base64
import json
import re

import anthropic
import openai

PROVIDERS = {
    "claude": {"label": "Claude", "url": None, "key": True, "models": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
               "help": "https://platform.claude.com/settings/keys"},
    "openai": {"label": "OpenAI (GPT)", "url": "https://api.openai.com/v1", "key": True, "models": [],
               "help": "https://platform.openai.com/api-keys"},
    "gemini": {"label": "Google Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai/", "key": True, "models": ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-pro"],
               "help": "https://aistudio.google.com/apikey"},
    "openrouter": {"label": "OpenRouter", "url": "https://openrouter.ai/api/v1", "key": True, "models": [],
                   "help": "https://openrouter.ai/keys"},
    "omniroute": {"label": "OmniRoute (free models)", "url": "http://127.0.0.1:20128/v1", "key": True, "models": [], "help": None},
    "custom": {"label": "Others", "url": "", "key": True, "models": [], "help": None},
}


class AIError(RuntimeError):
    """A problem the user can fix, in plain words. detail keeps the original message."""

    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = str(detail)[:1500]


def explain(error):
    """Turn either SDK's error into one clear sentence."""
    for sdk in (anthropic, openai):
        if isinstance(error, sdk.AuthenticationError):
            return AIError("The API key was not accepted. Check the key and try again.", error)
        if isinstance(error, sdk.PermissionDeniedError):
            return AIError("This API key is not allowed to use that model.", error)
        if isinstance(error, sdk.NotFoundError):
            return AIError("That model was not found. Choose another one in Settings.", error)
        if isinstance(error, sdk.RateLimitError):
            return AIError("The AI service says you reached its limit or have no credit left. Wait a little or check your balance.", error)
        if isinstance(error, sdk.BadRequestError):
            return AIError("The AI service did not accept this request. The model may not be able to read pictures.", error)
        if isinstance(error, sdk.APITimeoutError):
            return AIError("The AI model took too long to answer. Try again.", error)
        if isinstance(error, sdk.APIConnectionError):
            return AIError("The AI service could not be reached. Check your internet. For OmniRoute, make sure it is running.", error)
        if isinstance(error, sdk.APIStatusError):
            return AIError("The AI service had a problem. Try again in a minute.", error)
    return error


def read_json(text):
    """JSON from a reply, even when a model wraps it in extra words."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON in the reply")
    return json.JSONDecoder().raw_decode(text[start:])[0]


def check(value, schema, where="answer"):
    """Small check for the few schema features we use."""
    kind = schema["type"]
    types = {"object": dict, "array": list, "string": str, "integer": (int, float), "number": (int, float), "boolean": bool}
    if not isinstance(value, types[kind]) or (kind in ("integer", "number") and isinstance(value, bool)):
        raise ValueError(f"{where} should be {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{where} has an unknown value")
    if kind == "object":
        for k in schema["required"]:
            if k not in value:
                raise ValueError(f"{where}.{k} is missing")
            check(value[k], schema["properties"][k], f"{where}.{k}")
    elif kind == "array":
        for i, v in enumerate(value):
            check(v, schema["items"], f"{where}[{i}]")
    return value


def obj(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


class Model:
    def __init__(self, provider, model, key=None, url=None):
        if provider not in PROVIDERS:
            raise AIError("Choose an AI service in Settings.")
        info = PROVIDERS[provider]
        if info["key"] and not key:
            raise AIError(f"Add your {info['label']} API key in Settings first.")
        if provider == "custom" and not url:
            raise AIError("Add the address of your AI service in Settings.")
        self.provider, self.model, self.tokens = provider, model, {"input": 0, "output": 0}
        self.claude = provider == "claude"  # Free services are often busy for a few seconds, so both clients try again by themselves.
        if self.claude:
            self.client = anthropic.Anthropic(api_key=key, timeout=600, max_retries=6)
        else:
            self.client = openai.OpenAI(api_key=key or "not-needed", base_url=url or info["url"], timeout=600, max_retries=6)

    def models(self):
        try:
            return sorted(m.id for m in self.client.models.list())
        except (anthropic.APIError, openai.APIError) as e:
            raise explain(e) from e

    def ask(self, system, text, images, schema):
        """images are JPEG bytes. Invalid answers get one retry that names the mistake."""
        if not self.model:
            raise AIError("Choose a model in Settings.")
        problem = ""
        for _ in range(2):
            try:
                reply = (self._claude if self.claude else self._compatible)(system, text + problem, images, schema)
                return check(read_json(reply), schema)
            except (ValueError, KeyError, TypeError) as e:
                problem, last = f"\n\nYour last answer could not be used: {e}. Reply with only the JSON.", e
            except (anthropic.APIError, openai.APIError) as e:
                raise explain(e) from e
        raise AIError("The model's answer could not be understood. Try again, or choose a stronger model.", last)

    def _count(self, given, made):
        self.tokens["input"] += given or 0
        self.tokens["output"] += made or 0

    def _claude(self, system, text, images, schema):
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(i).decode()}} for i in images]
        extra = {}
        if "haiku" not in self.model:  # A declined request continues on another Claude model.
            extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        r = self.client.beta.messages.create(
            model=self.model, max_tokens=16000, system=system, messages=[{"role": "user", "content": [*content, {"type": "text", "text": text}]}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}}, **extra)
        self._count(r.usage.input_tokens, r.usage.output_tokens)
        if r.stop_reason == "refusal":
            raise AIError("The model declined to read this reel. Try another model.", getattr(r, "stop_details", ""))
        if r.stop_reason == "max_tokens":
            raise AIError("This reel has too much text for one answer. Try a shorter reel.")
        return next((b.text for b in r.content if b.type == "text"), "")

    def _compatible(self, system, text, images, schema):
        content = [{"type": "text", "text": text}]
        content += [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(i).decode()}} for i in images]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        shape = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
        try:
            r = self.client.chat.completions.create(model=self.model, messages=messages, response_format=shape)
        except openai.BadRequestError:
            # Some services do not support a fixed answer shape, so describe it in words.
            messages[0] = {"role": "system", "content": system + "\nReply with only JSON that follows this schema:\n" + json.dumps(schema)}
            r = self.client.chat.completions.create(model=self.model, messages=messages)
        if r.usage:
            self._count(r.usage.prompt_tokens, r.usage.completion_tokens)
        if not r.choices:
            raise AIError("The AI service sent an empty answer. Try again.")
        return r.choices[0].message.content
