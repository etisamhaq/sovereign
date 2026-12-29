"""Tests for the multi-provider router and cost estimation."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.test import override_settings

from agents import llm as llm_module
from agents.llm import (
    AMDvLLMProvider,
    LLMError,
    LLMResponse,
    LLMRouter,
    OpenRouterFreeProvider,
    OpenRouterProvider,
    estimate_cost_usd,
)


class _StubProvider:
    """Minimal stand-in implementing the provider interface."""

    def __init__(self, *, name='stub', configured=True, raises=None, response=None):
        self.name = name
        self._configured = configured
        self._raises = raises
        self._response = response or LLMResponse(content='ok', provider=name, model='m')

    def is_configured(self):
        return self._configured

    def chat(self, **kwargs):
        if self._raises:
            raise self._raises
        return self._response

    def stream_chat(self, **kwargs):
        # Minimal compliance — converted into events.
        if self._raises:
            raise self._raises
        from agents.llm import LLMStreamEvent
        yield LLMStreamEvent(type='delta', delta=self._response.content)
        yield LLMStreamEvent(type='done', finish_reason='stop')


def test_estimate_cost_usd_uses_table():
    cost = estimate_cost_usd('groq', 'llama-3.3-70b-versatile', 1000, 1000)
    # Expect (0.00059 + 0.00079)
    assert cost == Decimal('0.00059') + Decimal('0.00079')


def test_estimate_cost_usd_falls_back_to_default():
    cost = estimate_cost_usd('groq', 'never-heard-of-this-model', 1000, 1000)
    assert cost > Decimal('0')


def test_router_falls_back_to_next_provider(monkeypatch):
    primary = _StubProvider(name='groq', raises=RuntimeError('boom'))
    secondary = _StubProvider(name='openai', response=LLMResponse(content='2nd ok', provider='openai', model='gpt'))
    router = LLMRouter(chain=['groq', 'openai'])
    router._cache = {'groq': primary, 'openai': secondary}
    monkeypatch.setattr(router, '_provider', lambda name: router._cache[name])
    res = router.chat(messages=[{'role': 'user', 'content': 'hi'}])
    assert res.content == '2nd ok'
    assert res.provider == 'openai'


def test_router_raises_when_all_fail(monkeypatch):
    primary = _StubProvider(name='groq', raises=RuntimeError('boom'))
    router = LLMRouter(chain=['groq'])
    router._cache = {'groq': primary}
    monkeypatch.setattr(router, '_provider', lambda name: primary)
    import pytest
    with pytest.raises(LLMError):
        router.chat(messages=[{'role': 'user', 'content': 'hi'}])


# ── AMD provider ──────────────────────────────────────────────


def test_amd_is_registered():
    assert llm_module._PROVIDER_CLASSES['amd'] is AMDvLLMProvider


@override_settings(AMD_VLLM_BASE_URL='')
def test_amd_unconfigured_without_base_url():
    assert AMDvLLMProvider().is_configured() is False


@override_settings(AMD_VLLM_BASE_URL='http://instinct-host:8000/v1', AMD_VLLM_API_KEY='EMPTY')
def test_amd_configured_with_base_url_only():
    """A self-hosted vLLM box needs only a base_url — no real API key."""
    provider = AMDvLLMProvider()
    assert provider.is_configured() is True
    assert provider.base_url == 'http://instinct-host:8000/v1'


def test_amd_self_hosted_is_zero_cost():
    """The whole pitch: running on your own AMD GPUs has no per-token cost."""
    assert estimate_cost_usd('amd', 'meta-llama/Llama-3.1-8B-Instruct', 10_000, 10_000) == Decimal('0')


# ── OpenRouter ─────────────────────────────────────────────────────────────


@override_settings(OPENROUTER_API_KEY='')
def test_openrouter_requires_api_key():
    assert llm_module._PROVIDER_CLASSES['openrouter'] is OpenRouterProvider
    assert OpenRouterProvider().is_configured() is False


@override_settings(OPENROUTER_API_KEY='or-secret', OPENROUTER_MODEL='some/model')
def test_openrouter_request_leaves_room_to_think_and_refuses_data_collection():
    params = OpenRouterProvider()._kwargs(
        messages=[], tools=None, tool_choice='auto', temperature=0.0, max_tokens=3000,
    )
    assert params['model'] == 'some/model'
    assert params['max_tokens'] == 11000
    assert 'temperature' not in params
    assert params['extra_body']['provider'] == {'data_collection': 'deny'}


@override_settings(OPENROUTER_API_KEY='or-secret', OPENROUTER_FREE_MODELS=['a/one:free', 'b/two:free'])
def test_openrouter_free_sends_every_free_model_and_costs_nothing():
    params = OpenRouterFreeProvider()._kwargs(
        messages=[], tools=None, tool_choice='auto', temperature=0.0, max_tokens=3000,
    )
    assert params['model'] == 'a/one:free'
    assert params['extra_body']['models'] == ['a/one:free', 'b/two:free']
    assert params['extra_body']['provider'] == {'data_collection': 'deny'}
    assert estimate_cost_usd('openrouter-free', 'a/one:free', 1000, 1000) == Decimal('0')


@override_settings(AGENTS_DEFAULT_PROVIDER='amd', AGENTS_FALLBACK_PROVIDERS=['groq', 'openrouter-free'])
def test_default_order_is_amd_then_groq_then_openrouter_free():
    assert LLMRouter().chain == ['amd', 'groq', 'openrouter-free']


# ── Cloudflare ─────────────────────────────────────────────────────────────

_CLOUDFLARE = dict(CLOUDFLARE_ACCOUNT_ID='acc', CLOUDFLARE_API_TOKEN='cf-secret', CLOUDFLARE_MODELS=['@cf/a', '@cf/b'])


def _status_error(code):
    import httpx
    import openai
    cls = {401: openai.AuthenticationError, 429: openai.RateLimitError}[code]
    return cls('no', response=httpx.Response(code, request=httpx.Request('POST', 'http://x')), body=None)


def _cloudflare_calls(monkeypatch, outcomes):
    calls = []

    def fake_chat(self, **kwargs):
        calls.append(kwargs['model'])
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(llm_module.OpenAICompatibleProvider, 'chat', fake_chat)
    return calls


@pytest.mark.parametrize('missing', ['CLOUDFLARE_ACCOUNT_ID', 'CLOUDFLARE_API_TOKEN'])
def test_cloudflare_needs_account_and_token(missing):
    with override_settings(**{**_CLOUDFLARE, missing: ''}):
        assert llm_module.CloudflareProvider().is_configured() is False


@override_settings(**_CLOUDFLARE)
def test_cloudflare_moves_to_its_next_model_when_one_is_refused(monkeypatch):
    provider = llm_module.CloudflareProvider()
    assert provider.is_configured() and provider.base_url.endswith('/accounts/acc/ai/v1')
    calls = _cloudflare_calls(monkeypatch, [_status_error(429), 'answer'])
    assert provider.chat(model='someone-elses-model', messages=[]) == 'answer'
    assert calls == ['@cf/a', '@cf/b']


@override_settings(**_CLOUDFLARE)
def test_cloudflare_stops_at_once_when_the_token_is_refused(monkeypatch):
    calls = _cloudflare_calls(monkeypatch, [_status_error(401)])
    with pytest.raises(Exception):
        llm_module.CloudflareProvider().chat(messages=[])
    assert calls == ['@cf/a']


def test_stream_falls_back_when_first_provider_fails_before_answering(monkeypatch):
    router = LLMRouter(chain=['amd', 'groq'])
    providers = {'amd': _StubProvider(name='amd', raises=RuntimeError('down')), 'groq': _StubProvider(name='groq')}
    monkeypatch.setattr(router, '_provider', lambda name: providers[name])
    events = list(router.stream_chat(messages=[]))
    assert [e.type for e in events] == ['delta', 'done']
    assert {e.provider for e in events} == {'groq'}
