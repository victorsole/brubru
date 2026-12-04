"""
Multi-Provider AI Service with Fallback Chain

Provides resilient AI chat with automatic failover.

Since the 10 June 2026 OSS migration (memory/project_chat_oss_migration.md) the
chat generator runs on a stacked chain, rebuilt on 11 September 2026 after a
request failed on all six providers at once. The order, as built in
MultiProviderService.__init__ and reported by /api/chat/health:

    Cerebras gpt-oss-120b (OPEN, PRIMARY, streams, ~0.8s)
      → Gemini 2.5-flash (free tier, streams, full context)
      → Scaleway (EU-hosted, paid but cheap: the lane that answers when both
        free tiers are rate-limited)
      → Mistral (free, EU; reads only ~30% of injected context)
      → Groq qwen3.6-27b (free tier's 1,000 output-token/min cap refuses a
        normal answer; kept for short prompts)
      → OpenAI (paid last resort)

NVIDIA was removed from the chain on 11 September 2026: its model reached end
of life (410) and no model our key can invoke streams usable content.

NO ANTHROPIC. Removed 6 August 2026 by explicit decision: too expensive, and
the open models are what Brubru runs on. The provider class was deleted, not
merely unregistered, so it cannot come back through an env var. Do not re-add
it here or anywhere in the chat path.

The chain order in `self.providers` IS the priority. `prefer_claude` is a
no-op, so `generate()` iterates the chain and returns the first provider that
succeeds; a rate-limit (429) or error on a free tier degrades to the next.

Every SDK client sets max_retries=0. The chain IS the retry: retrying inside
one provider while five alternatives sit idle turned an instant Cerebras 429
into a 122-second wait, which was essentially the whole of Brubru's former
126-second answer latency. See feedback_provider_chain_max_retries_zero.

Each provider implements the same interface, allowing seamless switching.

Cost: €0 at current volume on the open/free tiers. OpenAI is the only paid
link and sits last.
"""

import asyncio
import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional

# Wall-clock ceilings for a SINGLE provider attempt. The chain has seven links;
# no one of them may hold the caller hostage. Two budgets because the callers
# differ: generate() also backs document generation (position papers, tender
# sections, compliance analyses) where a long output is legitimate, whereas a
# chat stream that has produced no token in half a minute is simply stuck.
PROVIDER_TIMEOUT_S = float(os.getenv("PROVIDER_TIMEOUT_S", "90"))
FIRST_TOKEN_TIMEOUT_S = float(os.getenv("FIRST_TOKEN_TIMEOUT_S", "30"))
# One extra pass over the providers whose failure was TRANSIENT (rate limit,
# timeout, connection, 5xx, empty output) when the whole chain produced nothing.
# Added 8 Oct 2026: on 7 Oct three consecutive requests got "providers are
# temporarily unavailable" within two minutes while Cerebras was already 402 and
# every other lane was a one-shot try; a single transient refusal from the last
# working lane was therefore a total outage. 0 turns the second pass off.
CHAIN_RETRY_PASSES = int(os.getenv("CHAIN_RETRY_PASSES", "1"))
CHAIN_RETRY_BACKOFF_S = float(os.getenv("CHAIN_RETRY_BACKOFF_S", "2.5"))
# No second pass when the first one already took this long (a chain of timeouts): the user has
# waited enough, and a retry would double a wait that is already the worst case.
CHAIN_RETRY_MAX_ELAPSED_S = float(os.getenv("CHAIN_RETRY_MAX_ELAPSED_S", "45"))
from datetime import datetime, date
from dataclasses import dataclass, field

from openai import AsyncOpenAI
import openai

from core.config import settings

# Optional Mistral import
try:
    from mistralai import Mistral
    MISTRAL_AVAILABLE = True
except ImportError:
    MISTRAL_AVAILABLE = False

logger = logging.getLogger(__name__)


@dataclass
class ProviderResponse:
    """Standardised response from any AI provider"""
    message: str
    tokens_used: int
    model: str
    provider: str


class AIProvider(ABC):
    """Abstract base class for AI providers"""

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name for logging"""
        pass

    @property
    @abstractmethod
    def is_available(self) -> bool:
        """Check if provider is configured and available"""
        pass

    @abstractmethod
    async def generate(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3
    ) -> ProviderResponse:
        """Generate a response from the AI model"""
        pass


class MistralProvider(AIProvider):
    """Mistral AI provider. Cap-day primary + base-chain head for non-knowledge
    queries; fallback 1 when prefer_claude=True. Most cost-effective option."""

    MODEL = "mistral-small-latest"  # $0.20/1M input, $0.60/1M output

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or getattr(settings, 'MISTRAL_API_KEY', None)
        self.client = None

        if self.api_key and MISTRAL_AVAILABLE:
            try:
                self.client = Mistral(api_key=self.api_key)
            except Exception as e:
                logger.warning(f"Failed to initialise Mistral client: {e}")

    @property
    def name(self) -> str:
        return "Mistral"

    @property
    def is_available(self) -> bool:
        return bool(self.api_key and self.client and MISTRAL_AVAILABLE)

    async def generate(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3
    ) -> ProviderResponse:
        if not self.is_available:
            raise RuntimeError("Mistral provider not configured")

        # Convert messages to Mistral format
        mistral_messages = [{"role": "system", "content": system_prompt}]

        for msg in messages:
            # Handle multi-modal content (documents)
            if isinstance(msg.get("content"), list):
                # Simplify - extract text content only
                text_parts = []
                for block in msg["content"]:
                    if block.get("type") == "text":
                        text_parts.append(block.get("text", ""))
                mistral_messages.append({
                    "role": msg["role"],
                    "content": "\n".join(text_parts)
                })
            else:
                mistral_messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })

        # Use async chat completion
        response = await self.client.chat.complete_async(
            model=self.MODEL,
            messages=mistral_messages,
            max_tokens=max_tokens,
            temperature=temperature
        )

        content = response.choices[0].message.content if response.choices else ""
        tokens = response.usage.total_tokens if response.usage else 0

        return ProviderResponse(
            message=content,
            tokens_used=tokens,
            model=self.MODEL,
            provider=self.name
        )




class OpenAIProvider(AIProvider):
    """OpenAI GPT-4 provider (fallback 2)"""

    MODEL = "gpt-4o"  # 20 Apr 2026: was 'gpt-4-turbo-preview' which returns 404 model_not_found

    def __init__(self, api_key: Optional[str] = None, org_id: Optional[str] = None):
        self.api_key = api_key or settings.OPENAI_API_KEY
        self.org_id = org_id or settings.OPENAI_ORG_ID
        self.client = AsyncOpenAI(
            api_key=self.api_key,
            organization=self.org_id
        ) if self.api_key else None

    @property
    def name(self) -> str:
        return "OpenAI"

    @property
    def is_available(self) -> bool:
        return bool(self.api_key and self.client)

    async def generate(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3
    ) -> ProviderResponse:
        if not self.is_available:
            raise RuntimeError("OpenAI provider not configured")

        # Convert messages to OpenAI format (add system message)
        openai_messages = [{"role": "system", "content": system_prompt}]

        for msg in messages:
            # Handle multi-modal content (documents)
            if isinstance(msg.get("content"), list):
                # Simplify for OpenAI - extract text content only
                text_parts = []
                for block in msg["content"]:
                    if block.get("type") == "text":
                        text_parts.append(block.get("text", ""))
                openai_messages.append({
                    "role": msg["role"],
                    "content": "\n".join(text_parts)
                })
            else:
                openai_messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })

        response = await self.client.chat.completions.create(
            model=self.MODEL,
            messages=openai_messages,
            max_tokens=max_tokens,
            temperature=temperature
        )

        content = response.choices[0].message.content or ""
        tokens = response.usage.total_tokens if response.usage else 0

        return ProviderResponse(
            message=content,
            tokens_used=tokens,
            model=self.MODEL,
            provider=self.name
        )


def _strip_think(text: str) -> str:
    """Remove reasoning-model thinking blocks from a completed answer.

    The obvious version -- ``re.sub(r"<think>.*?</think>", "")`` -- only removes
    a CLOSED pair, and a reasoning model that hits ``max_tokens`` mid-thought
    never emits the closing tag. The unclosed block then survives and the user
    is shown the model's raw deliberation instead of an answer. Measured 17 Aug
    2026 on Groq's `qwen/qwen3.6-27b` at max_tokens=320: content began
    "<think> Here's a thinking process: 1. Analyze User Input..." and went
    straight through the old stripper. It does not bite at Brubru's production
    budget of 4,000 tokens, where the model closes the tag reliably -- but it is
    one lowered limit, or one very long answer, away from biting.

    Three shapes, all handled:
      1. closed pair anywhere                -> removed
      2. unclosed ``<think>`` to end of text -> removed to the end
      3. orphan leading ``</think>``         -> everything up to it removed
         (happens when a vendor splits reasoning into its own field but leaves
         the terminator on the front of ``content``)

    The streaming path does NOT use this: it suppresses inline as deltas arrive
    and already handles the unclosed case by never leaving suppression, which
    yields nothing and lets the chain fall through to the next provider.
    """
    if not text or "think>" not in text:
        return text.strip() if text else text
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"<think>.*\Z", "", text, flags=re.S)      # truncated mid-thought
    text = re.sub(r"\A.*?</think>", "", text, flags=re.S)    # orphan terminator
    return text.strip()


class _OpenAICompatibleProvider(AIProvider):
    """Base for OpenAI-compatible FREE open-model endpoints (Groq, Cerebras).

    Reuses the OpenAI async SDK with a custom ``base_url`` — no extra dependency.
    Handles reasoning models (gpt-oss, GLM-4.7, Qwen3) that may (a) leave
    ``content`` empty and put the answer in ``reasoning_content`` or (b) wrap
    thinking in ``<think>...</think>`` tags. NO Anthropic — this is the
    sanctioned free open-model generation path (10 June 2026 migration, see
    memory/project_chat_oss_migration.md).
    """

    BASE_URL: str = ""
    MODEL: str = ""
    _NAME: str = ""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None,
                 extra_body: Optional[Dict[str, Any]] = None,
                 default_headers: Optional[Dict[str, str]] = None):
        self.api_key = api_key
        self.model = model or self.MODEL
        self.extra_body = extra_body or {}
        # max_retries=0 is the whole point of having a fallback chain.
        #
        # The OpenAI SDK retries 429s internally with exponential backoff. On a
        # rate-limited free tier that turns a refusal into a very long wait:
        # measured 6 Aug 2026, Cerebras took 122.5 SECONDS to surface a 429 that
        # the server returns immediately. Production latency was ~126s and this
        # was essentially all of it -- Gemini then answered the same prompt in
        # 1.7s. Retrying inside one provider while five alternatives sit idle is
        # exactly backwards: fail fast and let the chain do the retrying.
        self.client = (
            AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.BASE_URL,
                max_retries=0,
                timeout=PROVIDER_TIMEOUT_S,
                default_headers=default_headers or None,
            )
            if self.api_key else None
        )

    @property
    def name(self) -> str:
        return self._NAME

    @property
    def is_available(self) -> bool:
        return bool(self.api_key and self.client)

    async def generate(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3
    ) -> ProviderResponse:
        if not self.is_available:
            raise RuntimeError(f"{self._NAME} provider not configured")

        oai_messages = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            if isinstance(msg.get("content"), list):
                text_parts = [b.get("text", "") for b in msg["content"] if b.get("type") == "text"]
                oai_messages.append({"role": msg["role"], "content": "\n".join(text_parts)})
            else:
                oai_messages.append({"role": msg["role"], "content": msg["content"]})

        kwargs: Dict[str, Any] = dict(
            model=self.model,
            messages=oai_messages,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        if self.extra_body:
            kwargs["extra_body"] = dict(self.extra_body)

        response = await self.client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        content = (choice.message.content or "").strip()
        # Reasoning-model recovery: some open models leave content empty and put
        # the answer in a reasoning field, or wrap thinking in <think>...</think>.
        #
        # The field name is NOT consistent across OpenAI-compatible vendors:
        #   - `reasoning_content` — DeepSeek-style (the original case handled here)
        #   - `reasoning`         — Cerebras AND OpenRouter both use this
        # Only `reasoning_content` was checked until 28 July 2026, so a Cerebras
        # or OpenRouter reply with empty content raised "returned empty content"
        # and burned a provider slot. Measured on Kimi K3 via OpenRouter: 4 of 6
        # production-shaped calls returned content=None with the answer in
        # `reasoning`. Check both names.
        if not content:
            for attr in ("reasoning_content", "reasoning"):
                content = (getattr(choice.message, attr, None) or "").strip()
                if content:
                    break
        content = _strip_think(content)
        tokens = response.usage.total_tokens if response.usage else 0

        if not content:
            raise RuntimeError(f"{self._NAME} returned empty content (finish={choice.finish_reason})")

        return ProviderResponse(
            message=content,
            tokens_used=tokens,
            model=self.model,
            provider=self.name
        )

    async def generate_stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3
    ):
        """Yield assistant `content` deltas via OpenAI-compatible SSE streaming.

        Reasoning deltas are skipped. The default Groq model
        (llama-3.3-70b-versatile) is non-thinking, so the stream is clean;
        thinking models (qwen3-32b, gpt-oss) interleave reasoning we drop, with
        a cheap inline <think>...</think> suppressor as a safety net.

        DELIBERATE ASYMMETRY WITH generate(): generate() falls back to the
        `reasoning` / `reasoning_content` fields when `content` is empty, but
        this method must NOT. Streaming those deltas would render the model's
        raw chain-of-thought straight into the user's chat window (measured
        28 July 2026: nemotron-3-super and Kimi K3 both emit "We need to
        answer..." preambles). A model that streams only reasoning therefore
        yields nothing here and correctly falls through to the next provider.
        Do not "fix" this by mirroring the generate() recovery.
        """
        if not self.is_available:
            raise RuntimeError(f"{self._NAME} provider not configured")

        oai_messages = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            if isinstance(msg.get("content"), list):
                text_parts = [b.get("text", "") for b in msg["content"] if b.get("type") == "text"]
                oai_messages.append({"role": msg["role"], "content": "\n".join(text_parts)})
            else:
                oai_messages.append({"role": msg["role"], "content": msg["content"]})

        kwargs: Dict[str, Any] = dict(
            model=self.model,
            messages=oai_messages,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=True,
        )
        if self.extra_body:
            kwargs["extra_body"] = dict(self.extra_body)

        stream = await self.client.chat.completions.create(**kwargs)
        in_think = False
        async for chunk in stream:
            # Opportunistic usage capture. Providers that attach a usage block
            # to the final chunk let us record real token counts for a streamed
            # answer; those that do not simply leave it unset. Recorded on the
            # instance and lifted by MultiProviderService into the caller's
            # telemetry dict.
            _usage = getattr(chunk, "usage", None)
            if _usage is not None:
                try:
                    self._last_stream_tokens = (
                        (getattr(_usage, "prompt_tokens", 0) or 0)
                        + (getattr(_usage, "completion_tokens", 0) or 0)
                    )
                except Exception:  # noqa: BLE001
                    pass
            if not chunk.choices:
                continue
            piece = getattr(chunk.choices[0].delta, "content", None)
            if not piece:
                continue
            # Inline <think> suppression (the default model never emits it).
            if in_think:
                if "</think>" in piece:
                    in_think = False
                    piece = piece.split("</think>", 1)[1]
                else:
                    continue
            if "<think>" in piece:
                before, _, after = piece.partition("<think>")
                if "</think>" in after:
                    piece = before + after.split("</think>", 1)[1]
                else:
                    in_think = True
                    piece = before
            if piece:
                yield piece


class GroqProvider(_OpenAICompatibleProvider):
    """Groq free tier — open models, third link in the chain. Default
    qwen/qwen3.6-27b since 17 Aug 2026, when Groq decommissioned
    llama-3.3-70b-versatile. Override with GROQ_MODEL.

    Why qwen and not Groq's other suggestion, gpt-oss-120b: on a five-act
    identifier test qwen returned 5/5 correct EU act numbers with zero
    fabrications, while gpt-oss-120b and the retired llama both invented 2 of 5
    — including the AI Act, the most-asked-about act in the corpus. gpt-oss-120b
    would also have duplicated the Cerebras primary, costing model diversity.

    qwen is a reasoning model and wraps thinking in <think>...</think>; both the
    completed-answer path (_strip_think) and the stream suppressor remove it.
    Free TPM is tight (~12K) so very large contexts 429 and fall through to
    Gemini — intended (Gemini is the big-context catcher)."""

    BASE_URL = "https://api.groq.com/openai/v1"
    MODEL = "qwen/qwen3.6-27b"
    _NAME = "Groq"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        super().__init__(
            api_key=api_key or getattr(settings, 'GROQ_API_KEY', None),
            model=model or getattr(settings, 'GROQ_MODEL', None) or self.MODEL,
        )


class CerebrasProvider(_OpenAICompatibleProvider):
    """Cerebras free tier — deep OPEN fallback (high TPD, ~60K TPM). Default
    gpt-oss-120b (reasoning model -> reasoning_effort=low, only sent for
    gpt-oss; GLM/Qwen variants handled via reasoning_content recovery)."""

    BASE_URL = "https://api.cerebras.ai/v1"
    MODEL = "gpt-oss-120b"
    _NAME = "Cerebras"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        resolved = model or getattr(settings, 'CEREBRAS_MODEL', None) or self.MODEL
        # reasoning_effort is a gpt-oss parameter; don't send it to GLM/Qwen.
        extra = {"reasoning_effort": "low"} if str(resolved).startswith("gpt-oss") else None
        super().__init__(
            api_key=api_key or getattr(settings, 'CEREBRAS_API_KEY', None),
            model=resolved,
            extra_body=extra,
        )


class NvidiaProvider(_OpenAICompatibleProvider):
    """NVIDIA NIM. NOT IN THE CHAT CHAIN since 11 September 2026.

    Kept so it can be revived if NVIDIA's entitlements change, and so the
    removal is documented where somebody looking at this class will see it.
    Do not re-register it in MultiProviderService without repeating the
    catalogue measurement recorded there: the configured model is 410 Gone
    (EOL 26 August 2026), our key can invoke 11 of 63 catalogue chat models,
    and none of those 11 streams usable content.

    Original note follows.

    NVIDIA NIM free tier — strong OPEN fallback (Llama-3.3-70B-Instruct,
    128K context so it comfortably fits Brubru's ~19K-token prompt; permanent
    free tier, no card). OpenAI-compatible at integrate.api.nvidia.com. Sits
    right below Cerebras as the second big-context open model — if Cerebras
    queues/rate-limits, NVIDIA catches before any non-open provider."""

    BASE_URL = "https://integrate.api.nvidia.com/v1"
    MODEL = "meta/llama-3.3-70b-instruct"
    _NAME = "NVIDIA"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        super().__init__(
            api_key=api_key or getattr(settings, 'NVIDIA_API_KEY', None),
            model=model or getattr(settings, 'NVIDIA_MODEL', None) or self.MODEL,
        )


class ScalewayProvider(_OpenAICompatibleProvider):
    """Scaleway Generative APIs -- EU-hosted (Paris), OpenAI-compatible.

    The reliable lane beneath the two free fast ones. Added 11 September 2026,
    after a morning on which a single request failed on EVERY provider in the
    chain: Cerebras 429, Gemini 429, Groq structurally, NVIDIA 410 end-of-life,
    Mistral 429, OpenAI out of credits. A chain of six with nothing that answers
    is not a chain.

    Paid, but per-token and cheap, and it is the EU-hosted open-weight lane the
    19 August decision said should replace OpenAI as the backstop. It sits ABOVE
    the degraded and dead free tiers rather than at the bottom, because the
    failure this fixes is "nothing answered", not "the cheap ones were slow".

    Auth is the Scaleway IAM secret key as a bearer token. Model default and the
    measurements behind it are documented on SCALEWAY_MODEL in core/config.py.
    Read that note before changing the model: the most ACCURATE candidate is not
    the right one, because it streams reasoning and never reaches content, and
    generate_stream() rightly refuses to render chain-of-thought to a user.
    """

    BASE_URL = "https://api.scaleway.ai/v1"
    MODEL = "qwen3-235b-a22b-instruct-2507"
    _NAME = "Scaleway"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        super().__init__(
            api_key=api_key or getattr(settings, 'SCW_SECRET_KEY', None),
            model=model or getattr(settings, 'SCALEWAY_MODEL', None) or self.MODEL,
        )


class OpenRouterProvider(_OpenAICompatibleProvider):
    """OpenRouter — BATCH / EVALUATION provider. NOT part of the chat chain.

    One key fronts ~341 models behind an OpenAI-compatible API, so it costs no
    new dependency. It is constructed only on explicit request (see
    `get_openrouter_provider()`); `MultiProviderService` never appends it to the
    chat fallback list.

    Benchmarked 28 July 2026 against Brubru's real ~17K-token production prompt
    (6-test suite: KB fidelity, anti-hallucination, Catalan, British English,
    strict JSON, amendment drafting):

        nvidia/nemotron-3-super-120b-a12b:free   6/6   9.1s median
        nvidia/nemotron-3-ultra-550b-a55b:free   6/6  22.7s median (best Catalan)
        openai/gpt-oss-20b:free                  5/6  32.1s median
        inclusionai/ling-3.0-flash:free          4/6   4.1s median
        google/gemma-4-31b-it:free               0/6  (100% rate-limited)
        -- for comparison --
        cerebras gpt-oss-120b (chat primary)     6/6   1.5s median

    Why it must stay OUT of Chat:
      - Free tier is 50 requests/DAY (`X-RateLimit-Limit: 50`). A 10-request
        burst at production prompt size returned 0/10. $10 of credits lifts this
        to 1,000/day, still below chat volume.
      - Paid models reject prompts above a credit-derived ceiling: Kimi K3
        returned HTTP 402 "Prompt tokens limit exceeded: 17134 > 13264".
      - Cerebras is both faster (1.5s) and free.

    Where it earns its place: latency-insensitive batch jobs, and grading
    Brubru's own answers with a model family that is NOT already in the chat
    chain (an independent second opinion for /audit-queries and /training).

    Note on reasoning models: OpenRouter returns the answer in `reasoning` with
    `content: null` for some models (measured on Kimi K3, 4 of 6 calls). The
    base class handles both field names since 28 July 2026.
    """

    BASE_URL = "https://openrouter.ai/api/v1"
    MODEL = "nvidia/nemotron-3-super-120b-a12b:free"
    _NAME = "OpenRouter"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        super().__init__(
            api_key=api_key or getattr(settings, 'OPENROUTER_API_KEY', None),
            model=model or getattr(settings, 'OPENROUTER_MODEL', None) or self.MODEL,
            # OpenRouter attributes usage to the referring app via these headers.
            default_headers={
                "HTTP-Referer": getattr(settings, 'OPENROUTER_SITE_URL', '') or '',
                "X-Title": getattr(settings, 'OPENROUTER_APP_NAME', 'Brubru') or 'Brubru',
            },
        )


def get_openrouter_provider(model: Optional[str] = None) -> Optional[OpenRouterProvider]:
    """Explicit opt-in accessor for the batch/eval provider.

    Returns None when no key is configured, so callers can degrade quietly.
    Deliberately a standalone factory rather than a slot in
    `MultiProviderService.providers`: nothing should reach OpenRouter by simply
    falling through the chat chain (50 free requests/day would be exhausted by
    a single burst of user traffic, and paid models bill per call).

    Usage:
        p = get_openrouter_provider()                      # settings default
        p = get_openrouter_provider("moonshotai/kimi-k3")  # explicit override
        if p:
            resp = await p.generate(system_prompt, messages)
    """
    provider = OpenRouterProvider(model=model)
    return provider if provider.is_available else None


class GeminiProvider(AIProvider):
    """Google Gemini provider (fallback 3)"""

    MODEL = "gemini-2.5-flash"  # 11 Jun 2026: gemini-2.0-flash free tier was zeroed by Google (limit:0, persistent, not a daily reset); 2.5-flash has working free quota on the same key. Was 'gemini-1.5-pro' (Apr 2026, dropped from v1beta).

    # A fallback chain is only as fast as the time it wastes on a provider that
    # is not going to answer. This was a hardcoded 120s, so a single
    # unresponsive Gemini cost two minutes before the chain tried the next
    # provider. Now shares the chain-wide ceiling; the stream's first-token
    # bound (FIRST_TOKEN_TIMEOUT_S) catches a stall much earlier than this.
    TIMEOUT_S = PROVIDER_TIMEOUT_S

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or settings.GOOGLE_GEMINI_API_KEY
        self.client = None

        if self.api_key:
            try:
                import google.generativeai as genai
                genai.configure(api_key=self.api_key)
                self.client = genai.GenerativeModel(self.MODEL)
            except ImportError:
                logger.warning("google-generativeai package not installed")
            except Exception as e:
                logger.warning(f"Failed to initialise Gemini: {e}")

    @property
    def name(self) -> str:
        return "Gemini"

    @property
    def is_available(self) -> bool:
        return bool(self.api_key and self.client)

    def _flatten(self, system_prompt: str, messages: List[Dict[str, Any]]) -> str:
        """Flatten the system prompt + messages into Gemini's single-text form."""
        conversation_parts = [f"System Instructions:\n{system_prompt}\n\n---\n\n"]
        for msg in messages:
            role_label = "User" if msg["role"] == "user" else "Assistant"
            if isinstance(msg.get("content"), list):
                content = "\n".join(
                    block.get("text", "")
                    for block in msg["content"]
                    if block.get("type") == "text"
                )
            else:
                content = msg["content"]
            conversation_parts.append(f"{role_label}: {content}\n\n")
        return "".join(conversation_parts)

    def _gen_cfg(self, max_tokens: int, temperature: float) -> Dict[str, Any]:
        # Call the REST endpoint directly (not the SDK) so we can disable
        # thinking. gemini-2.5-flash is a "thinking" model that burns reasoning
        # tokens before answering (~30-150s on Brubru's large prompt); the
        # installed google-generativeai 0.8.0 SDK has no ThinkingConfig support,
        # so GenerationConfig rejects thinking_budget. The v1beta REST API does
        # accept generationConfig.thinkingConfig.thinkingBudget=0, which turns
        # thinking off entirely for a big latency win with no quality loss on
        # this bounded RAG task. See memory/feedback_mistral_ignores_context.md.
        gen_cfg: Dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        # thinkingBudget=0 is only valid on 2.5 thinking models (not -lite / 2.0).
        if "2.5-flash" in self.MODEL and "lite" not in self.MODEL:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        return gen_cfg

    async def generate_stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3,
    ):
        """Stream text deltas from Gemini via streamGenerateContent (SSE).

        Added 6 August 2026. Gemini serves about a quarter of Brubru's chat
        traffic but had no generate_stream, so MultiProviderService fell back to
        generate() and yielded the whole answer as ONE chunk. Measured on
        production: time-to-first-token 130.7s against a 130.9s total, i.e. the
        user watched a frozen "Composing response..." for the entire wait and
        then the answer appeared at once. Nothing about the product streamed.
        """
        if not self.is_available:
            raise RuntimeError("Gemini provider not configured")

        # The key goes in a header, never the query string. httpx logs the
        # full request URL at INFO, so `?key=<secret>` put the live Gemini key
        # into every backend log line -- and therefore into Railway's log
        # retention. Google accepts x-goog-api-key as an equivalent.
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.MODEL}:streamGenerateContent?alt=sse"
        )
        payload = {
            "contents": [{"parts": [{"text": self._flatten(system_prompt, messages)}]}],
            "generationConfig": self._gen_cfg(max_tokens, temperature),
        }

        import httpx
        self._last_stream_tokens = 0
        # Gemini names the end of an answer in finishReason. A stream that closes
        # without one, or with anything but a normal end, is a fragment.
        finish_reason: Optional[str] = None
        async with httpx.AsyncClient(timeout=self.TIMEOUT_S) as http_client:
            async with http_client.stream(
                "POST", url, json=payload, headers={"x-goog-api-key": self.api_key}
            ) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread())[:200]
                    raise RuntimeError(f"Gemini stream {resp.status_code}: {body!r}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("error"):
                        err = chunk["error"] if isinstance(chunk["error"], dict) else {}
                        raise IncompleteStreamError(
                            f"error frame {err.get('code')} {err.get('status', '')}".strip()
                        )
                    usage = chunk.get("usageMetadata") or {}
                    if usage.get("totalTokenCount"):
                        self._last_stream_tokens = usage["totalTokenCount"]
                    for cand in chunk.get("candidates") or []:
                        finish_reason = cand.get("finishReason") or finish_reason
                        for part in (cand.get("content", {}) or {}).get("parts", []) or []:
                            text = part.get("text")
                            if text:
                                yield text
        # MAX_TOKENS is our own output cap: another provider would hit it too.
        if finish_reason not in ("STOP", "MAX_TOKENS"):
            raise IncompleteStreamError(f"finishReason {finish_reason}")

    async def generate(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3
    ) -> ProviderResponse:
        if not self.is_available:
            raise RuntimeError("Gemini provider not configured")

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.MODEL}:generateContent"
        )
        payload = {
            "contents": [{"parts": [{"text": self._flatten(system_prompt, messages)}]}],
            "generationConfig": self._gen_cfg(max_tokens, temperature),
        }

        import httpx
        async with httpx.AsyncClient(timeout=self.TIMEOUT_S) as http_client:
            resp = await http_client.post(
                url, json=payload, headers={"x-goog-api-key": self.api_key}
            )
        if resp.status_code != 200:
            # 429 / quota / other -> raise so the chain falls through to the next provider
            raise RuntimeError(f"Gemini REST {resp.status_code}: {resp.text[:200]}")

        data = resp.json()
        candidates = data.get("candidates") or []
        content = ""
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", []) or []
            content = "".join(p.get("text", "") for p in parts)
        tokens = (data.get("usageMetadata") or {}).get("totalTokenCount", 0)

        return ProviderResponse(
            message=content,
            tokens_used=tokens,
            model=self.MODEL,
            provider=self.name
        )



class AnthropicProvider(AIProvider):
    """Anthropic Claude Sonnet — NON-CHAT fallback only.

    Deliberately absent from the chat chain (cost decision, 6 Aug 2026: it was
    serving 12% of chat traffic at ~37,352 tokens an answer). It is reachable
    only through get_extended_provider_service(), which backs the non-chat
    services -- AI summaries, content analysis, proactive notifications -- and
    puts it LAST, after every free tier. Do not add it to get_multi_provider_service().
    """

    # claude-sonnet-4-20250514 was configured here and returns 404 for our key:
    # it is deprecated (retires 15 June 2026) and its documented drop-in
    # replacement is claude-sonnet-5. Because the id was dead, the non-chat
    # services hardwired to Anthropic were failing silently.
    MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5")

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or settings.ANTHROPIC_API_KEY
        self.client = None
        if self.api_key:
            # Imported lazily so the chat path never loads the SDK.
            from anthropic import AsyncAnthropic
            self.client = AsyncAnthropic(api_key=self.api_key, max_retries=0,
                                         timeout=PROVIDER_TIMEOUT_S)

    @property
    def name(self) -> str:
        return "Anthropic"

    @property
    def is_available(self) -> bool:
        return bool(self.api_key and self.client)

    async def generate(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3
    ) -> ProviderResponse:
        if not self.is_available:
            raise RuntimeError("Anthropic provider not configured")

        # `temperature` is REJECTED on Sonnet 5 and the other current models
        # (400: "`temperature` is deprecated for this model"). The parameter
        # stays in the signature because every provider in the chain shares one
        # interface; it is simply not forwarded. Steer this model by prompt.
        response = await self.client.messages.create(
            model=self.MODEL,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=messages
        )

        content = response.content[0].text if response.content else ""
        tokens = response.usage.input_tokens + response.usage.output_tokens

        return ProviderResponse(
            message=content,
            tokens_used=tokens,
            model=self.MODEL,
            provider=self.name
        )


# Words that turn a 429 from "wait a moment" into "this lane is dead until a
# human tops it up". OpenAI reports exhausted credits as a 429 with the code
# insufficient_quota, so a status check alone would retry a hopeless lane.
_EXHAUSTED_MARKERS = ("insufficient_quota", "no credits", "billing", "payment required",
                      "exceeded your current quota")
_TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
_STATUS_IN_TEXT = re.compile(r"\b([45]\d\d)\b")


def _failure_status(exc: BaseException) -> Optional[int]:
    """The HTTP status behind a provider failure, if there is one.

    The OpenAI-compatible providers raise openai.APIStatusError (status on the
    exception); Gemini raises RuntimeError("Gemini stream 429: ...") so its
    status only exists in the text.
    """
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    m = _STATUS_IN_TEXT.search(str(exc)[:80])
    return int(m.group(1)) if m else None


class IncompleteStreamError(RuntimeError):
    """A provider stopped streaming before the end of its answer.

    Measured 4 Dec 2026: 5 of 33 Gemini answers reached the user as "De Europese
    ontbossingsverordening ([" or "Welcome to Brubru! As your guide to EU
    legislative affairs, I". The HTTP stream closed normally, nothing was logged
    and the fragment was saved as the answer, because nobody looked at whether
    the model had said it was finished.
    """


class StreamRestart(str):
    """Marker yielded by MultiProviderService.generate_stream(): forget what came before.

    A provider failed in the middle of its answer and the next one starts the
    answer again from its first word. It is an EMPTY string, so a consumer that
    does not know it appends nothing.
    """


def _failure_reason(exc: BaseException) -> str:
    """Short, loggable reason a provider failed: '429', 'timeout', 'empty output'.

    Until 8 Oct 2026 the attempts list held only the exception CLASS
    ("Scaleway: APIStatusError"), which cannot tell a 402 from a 429 from a 503,
    so the 7 Oct all-providers-down window could not be diagnosed afterwards.
    """
    if isinstance(exc, (asyncio.TimeoutError, openai.APITimeoutError)):
        return "timeout"
    if isinstance(exc, openai.APIConnectionError):
        return "connection error"
    status = _failure_status(exc)
    if status is not None:
        return f"HTTP {status}"
    if isinstance(exc, IncompleteStreamError):
        return f"cut short ({str(exc)[:80]})"
    text = str(exc).strip().lower()
    if "empty" in text:
        return "empty output"
    if "not configured" in text:
        return "not configured"
    return type(exc).__name__


def _is_transient_failure(exc: BaseException) -> bool:
    """True when asking the same provider again a moment later can succeed.

    Transient: timeout, dropped connection, empty output, 408/409/425/429/5xx.
    Permanent: 401/402/403/404/410/413 (key, billing, retired model, request
    too large), an exhausted-credits 429, or a provider that is not configured.
    Anything unclassified is NOT retried: an unknown error should reach the log
    once, not be repeated.
    """
    if isinstance(exc, (asyncio.TimeoutError, openai.APITimeoutError, openai.APIConnectionError,
                        IncompleteStreamError)):
        return True
    text = str(exc).lower()
    if any(marker in text for marker in _EXHAUSTED_MARKERS):
        return False
    status = _failure_status(exc)
    if status is not None:
        return status in _TRANSIENT_STATUS
    if "empty" in text:
        return True
    return False


class MultiProviderService:
    """
    Orchestrates AI providers with automatic fallback.

    Runtime routing (see `feedback_claude_is_runtime_primary.md`):
      - prefer_claude=True (knowledge-bearing queries, the default for Brubru):
        Claude Sonnet primary ($10/day cap) → Mistral → Claude Sonnet fallback
        → OpenAI → Gemini
      - prefer_claude=False OR Sonnet daily cap reached:
        Base chain only: Mistral → Claude Sonnet fallback → OpenAI → Gemini

    Base chain ordering (cost-effectiveness):
      - Mistral Small 3: $0.20/$0.60 per 1M tokens
      - Claude Sonnet 4: $3.00/$15.00 per 1M tokens
      - GPT-4 Turbo: $10.00/$30.00 per 1M tokens
      - Gemini 1.5 Pro: $1.25/$5.00 per 1M tokens

    Sonnet-primary slot (consulted FIRST when prefer_claude=True):
      - Same Claude Sonnet model, separate $10/day soft cap.

    Usage:
        service = MultiProviderService()
        response = await service.generate(system_prompt, messages, prefer_claude=True)
    """

    def __init__(
        self,
        mistral_key: Optional[str] = None,
        anthropic_key: Optional[str] = None,
        openai_key: Optional[str] = None,
        gemini_key: Optional[str] = None
    ):
        self.providers: List[AIProvider] = []
        # Sonnet-primary slot: consulted FIRST when prefer_claude=True (most
        # Brubru queries). Distinct from the base-chain Sonnet entry below
        # which is fallback 1. Was named `haiku_provider` until 5 May 2026.
        self.sonnet_primary_provider: Optional[AIProvider] = None

        # Daily spend cap for the Sonnet-primary slot ($10/day soft cap).
        # When exceeded, prefer_claude=True traffic falls back to the base chain
        # (Mistral first). Was named `_haiku_daily_*` until 5 May 2026.
        self._sonnet_daily_cap_usd = 10.00
        self._sonnet_daily_tokens = 0
        self._sonnet_daily_date = date.today()

        # Free open-model chain (10 June 2026 migration, see
        # memory/project_chat_oss_migration.md). List order = fallback priority.
        # NOTE: sonnet_primary_provider is intentionally left None so generate()
        # iterates this chain in order instead of routing to Claude first.

        # 1. Cerebras (OPEN-SOURCE PRIMARY — gpt-oss-120b, ~60K TPM fits Brubru's
        #    large (~19K-token) prompt; 1M tokens/day free; ~0.8s. Groq was the
        #    original primary but its 12K free TPM 413s on every Brubru request
        #    (the prompt alone exceeds it), so it is demoted below.)
        cerebras = CerebrasProvider()
        if cerebras.is_available:
            self.providers.append(cerebras)
            logger.info(f"Cerebras provider available (OPEN primary, model={cerebras.model})")

        # THREE FAST full-context lanes first (11 June 2026, fix C). Cerebras,
        # Gemini, and Groq all read Brubru's full KB context AND respond fast.
        # Stacking all three near the top triples the concurrent-request ceiling
        # before traffic falls to the slow NVIDIA backstop (measured: the free-
        # tier provider layer, not the backend, is the responsiveness wall — see
        # memory/query_audit.md). Mistral (~30% context, shallow) stays a
        # last-resort; see memory/feedback_mistral_ignores_context.md.

        # 2. Gemini 2.5-flash (free; 1M context, thinking off) — fast full-context
        #    catch when Cerebras 429s.
        gemini = GeminiProvider(gemini_key)
        if gemini.is_available:
            self.providers.append(gemini)
            logger.info("Gemini provider available (full-context fast catch)")

        # 3. Scaleway (EU-hosted, OpenAI-compatible, paid but cheap) — the lane
        #    that actually answers when the two free ones are rate-limited.
        #
        #    Added 11 September 2026 for a measured reason. On that morning a
        #    single request failed on ALL SIX providers in the chain: Cerebras
        #    429, Gemini 429, Groq structurally (below), NVIDIA 410 end-of-life,
        #    Mistral 429, OpenAI out of credits. The user got the graceful
        #    "providers are temporarily unavailable" message, which is the right
        #    behaviour and still a total outage. Six slots with nothing behind
        #    them is not a fallback chain.
        #
        #    It is placed HERE, above the degraded and dead free tiers, rather
        #    than at the bottom next to OpenAI, because the failure being fixed
        #    is "nothing answered at all", not "the free ones were slow". A
        #    backstop reached only after four hopeless hops is not a backstop.
        scaleway = ScalewayProvider()
        if scaleway.is_available:
            self.providers.append(scaleway)
            logger.info(f"Scaleway provider available (EU-hosted reliable lane, model={scaleway.model})")

        # 4. NVIDIA NIM — REMOVED FROM THE CHAIN on 11 September 2026, on evidence.
        #
        # The class is kept, not deleted, so this can be revived if NVIDIA's
        # entitlements change. It must NOT be re-added without repeating the
        # measurement below.
        #
        # The configured model has been permanently retired:
        #   410 Gone: "The model 'meta/llama-3.3-70b-instruct' has reached its
        #              end of life on 2026-08-26T09:00:00Z"
        # That is not a quota to wait out, so "keep it until the quota returns"
        # never applied to this slot.
        #
        # The question was whether ANOTHER model could take its place. Measured
        # across NVIDIA's whole catalogue with our key:
        #
        #   * /v1/models lists 80 models, 63 of them plausible chat models.
        #     That listing is the CATALOGUE, not our entitlements, and the two
        #     errors look nothing alike:
        #       404 "Function '<id>': Not found for account '<ours>'"  -> not entitled
        #       410 "reached its end of life"                          -> dead globally
        #   * Of the 63: 44 not entitled, 4 timed out, 2 internal errors,
        #     2 not found. ELEVEN were invocable.
        #   * Of those 11, most are not chat at all (riva-translate x2,
        #     nemotron-parse, ising-calibration, poolside/laguna). Of the rest:
        #       nemotron-3-super-120b, kimi-k3  -- this file already records, on
        #         28 July 2026, that both emit "We need to answer..." preambles
        #       nemotron-3.5-lightning-30b      -- 1,154 reasoning deltas, ONE
        #         content delta, 62s to first content, "Here's a thinking process:"
        #       deepseek-v4-flash-0731          -- reasoning-only on stream,
        #         proved separately on Scaleway the same day
        #       openai/gpt-oss-20b              -- timed out at 150s, twice, and
        #         would duplicate the Cerebras family anyway
        #       meta/muse-glimmer-30b           -- 0/5 EU act numbers, 231
        #         reasoning deltas against 7 content
        #
        # So there is no NVIDIA model our account can invoke that streams usable
        # content. Leaving the slot in place cost a guaranteed failed hop on
        # every traversal that got past Scaleway, which now fills the
        # full-context backstop role this provider was added for.

        # 5. Mistral (free, EU) — DEGRADED: fast but reads only ~30% of the
        #    injected context. Below all full-context readers.
        mistral = MistralProvider(mistral_key)
        if mistral.is_available:
            self.providers.append(mistral)
            logger.info("Mistral provider available (DEGRADED: ~30% context, last-resort)")

        # 6. Groq — LOWERED from the fast lanes on 11 September 2026, because its
        #    free tier cannot serve a Brubru answer at all. The error is not a
        #    load 429, it is a structural ceiling:
        #      "Request too large for model `qwen/qwen3.6-27b` ... on output
        #       tokens per minute (OTPM): Limit 1000, Requested 1246."
        #    A normal answer wants more output tokens than the tier permits, so
        #    the request is refused before any generation happens. It was
        #    promoted to a fast lane in June on the basis that the trimmed prompt
        #    fit the INPUT limit; the binding constraint turned out to be OUTPUT.
        #
        #    Left in the chain rather than removed: it costs nothing until
        #    everything above it has failed, and it becomes useful again the
        #    moment the tier is raised or max_tokens is capped under 1000.
        groq = GroqProvider()
        if groq.is_available:
            self.providers.append(groq)
            logger.info(f"Groq provider available (LOWERED: free-tier OTPM ceiling 1000, model={groq.model})")

        # NO Anthropic. Removed from the chain on 6 August 2026 by explicit
        # decision: it is too expensive, and the open-model chain above is what
        # Brubru runs on. Despite being documented as "opportunistic, only when
        # the free chain is exhausted", it had served 41 of 341 assistant
        # messages over 60 days -- 12% of traffic -- at an average of 37,352
        # tokens each, while the same measurement showed its configured model
        # returning 404. Do not re-add it. The provider class is gone, not just
        # unregistered, so it cannot be revived by setting an env var.

        # 7. OpenAI (paid last resort). NOTE: as of 11 Sep 2026 the configured
        #    key reports "You have no credits remaining", so this slot refuses
        #    every request. Retained by explicit decision; Scaleway is now the
        #    lane that carries the load this one was meant to.
        openai_provider = OpenAIProvider(openai_key)
        if openai_provider.is_available:
            self.providers.append(openai_provider)
            logger.info("OpenAI provider available (paid last resort)")

        if not self.providers:
            raise RuntimeError("No AI providers configured. Set at least one API key.")

        logger.info(f"Multi-provider service initialised with {len(self.providers)} providers")

    @property
    def available_providers(self) -> List[str]:
        """List of available provider names"""
        return [p.name for p in self.providers]

    @property
    def primary_provider(self) -> str:
        """Name of the primary (first) provider"""
        return self.providers[0].name if self.providers else "None"

    async def generate(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3,
        prefer_claude: bool = False
    ) -> ProviderResponse:
        """
        Generate a response, falling back through providers on failure.

        Args:
            system_prompt: System prompt for the AI
            messages: Conversation messages
            max_tokens: Maximum response tokens
            temperature: Response temperature
            prefer_claude: If True, route to Claude Sonnet (primary slot) first
                for knowledge-heavy queries; falls through to the base chain on
                Sonnet daily-cap or failure.

        Returns:
            ProviderResponse with message and metadata

        Raises:
            RuntimeError: If all providers fail
        """
        # Route knowledge-heavy queries to Claude Sonnet (primary slot) for
        # better extraction quality on injected guide content.
        if prefer_claude and self.sonnet_primary_provider:
            # Reset daily counter if new day
            today = date.today()
            if today != self._sonnet_daily_date:
                self._sonnet_daily_tokens = 0
                self._sonnet_daily_date = today

            # Estimate cost: Sonnet = $3.00/1M input + $15.00/1M output
            # Average query ~5K tokens. $10/day cap = ~50-100 queries/day
            estimated_daily_cost = (self._sonnet_daily_tokens / 1_000_000) * 15.00
            if estimated_daily_cost >= self._sonnet_daily_cap_usd:
                logger.warning(
                    f"Claude Sonnet daily cap reached (${estimated_daily_cost:.2f}/"
                    f"${self._sonnet_daily_cap_usd:.2f}). Falling back to Mistral."
                )
            else:
                try:
                    logger.info("Routing to Claude Sonnet (knowledge guide matched)")
                    start = datetime.now()
                    response = await self.sonnet_primary_provider.generate(
                        system_prompt=system_prompt,
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature
                    )
                    elapsed = (datetime.now() - start).total_seconds()
                    self._sonnet_daily_tokens += response.tokens_used
                    logger.info(
                        f"Claude Sonnet succeeded in {elapsed:.2f}s "
                        f"({response.tokens_used} tokens, "
                        f"daily: {self._sonnet_daily_tokens} tokens)"
                    )
                    return response
                except Exception as e:
                    logger.warning(f"Claude Sonnet primary failed, falling back to chain: {e}")

        errors = []

        for provider in self.providers:
            try:
                logger.info(f"Attempting generation with {provider.name}")
                start = datetime.now()

                # Same ceiling as generate_stream: no single link in a
                # seven-link chain may hold the caller.
                response = await asyncio.wait_for(
                    provider.generate(
                        system_prompt=system_prompt,
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature
                    ),
                    timeout=PROVIDER_TIMEOUT_S,
                )

                elapsed = (datetime.now() - start).total_seconds()
                logger.info(
                    f"{provider.name} succeeded in {elapsed:.2f}s "
                    f"({response.tokens_used} tokens)"
                )

                return response

            # The anthropic.* handlers that used to sit here were removed with
            # the provider. Leaving them would have been worse than untidy:
            # with the import gone, Python evaluating `except anthropic.X`
            # while unwinding ANY provider error raises NameError, so a routine
            # Cerebras 429 would have taken down every request.

            except openai.APIConnectionError as e:
                logger.warning(f"{provider.name} connection error: {e}")
                errors.append(f"{provider.name}: Connection error")

            except openai.RateLimitError as e:
                logger.warning(f"{provider.name} rate limited: {e}")
                errors.append(f"{provider.name}: Rate limited")

            except openai.APIStatusError as e:
                logger.warning(f"{provider.name} API error {e.status_code}: {e.message}")
                errors.append(f"{provider.name}: API error {e.status_code}")

            except Exception as e:
                logger.warning(f"{provider.name} unexpected error: {type(e).__name__}: {e}")
                errors.append(f"{provider.name}: {type(e).__name__}")

        # All providers failed
        error_summary = "; ".join(errors)
        logger.error(f"All AI providers failed: {error_summary}")
        raise RuntimeError(f"All AI providers failed: {error_summary}")

    async def generate_stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4000,
        temperature: float = 0.3,
        telemetry: Optional[Dict[str, Any]] = None,
    ):
        """Stream text from the first provider in the chain that works.

        OpenAI-compatible providers (Groq, Cerebras) stream token deltas
        natively; the others (Gemini, Mistral, Anthropic, OpenAI) fall back to a
        single full-text chunk via generate(). Fallback semantics mirror
        generate(): a connect/429 error BEFORE any output falls through to the
        next provider. An error AFTER output has started, or an answer cut short,
        yields a StreamRestart marker and the next provider answers from the
        start (4 Dec 2026): the caller must drop the pieces it already has.

        telemetry: a CALLER-OWNED dict. On success it receives `provider`,
        `model`, `tokens_used` (0 when the provider sends no usage block) and
        `attempts` (the providers tried and why each failed). It is passed in
        rather than stored on self because production runs a single uvicorn
        worker with many concurrent streams: instance state would let one
        request read another's provider. Until 6 Aug 2026 nothing reported
        this at all, so 22% of assistant rows had model=NULL and the slowest
        defect in the product could not be attributed to a provider.
        """
        errors: List[str] = []
        # provider name -> was its latest failure transient? Drives the retry pass.
        transient: Dict[str, bool] = {}
        candidates = list(self.providers)
        started = time.monotonic()
        for pass_no in range(1 + max(0, CHAIN_RETRY_PASSES)):
            if pass_no > 0:
                # Second pass only over lanes whose failure can pass on its own.
                # Either nothing has been emitted, or a StreamRestart has told the
                # caller to drop what was: the answer starts from its first word.
                candidates = [p for p in candidates if transient.get(p.name)]
                if not candidates:
                    break
                if time.monotonic() - started > CHAIN_RETRY_MAX_ELAPSED_S:
                    logger.warning("[stream] first pass took too long to retry; giving up")
                    break
                logger.warning(
                    f"[stream] no provider answered; retrying "
                    f"{[p.name for p in candidates]} after {CHAIN_RETRY_BACKOFF_S}s"
                )
                await asyncio.sleep(CHAIN_RETRY_BACKOFF_S)
            suffix = " (retry)" if pass_no else ""
            for provider in candidates:
                produced = False
                try:
                    # Any provider exposing generate_stream streams. Testing for
                    # _OpenAICompatibleProvider instead meant Gemini -- about a
                    # quarter of traffic -- was forced down the single-blob path
                    # even after it grew a working generate_stream.
                    if hasattr(provider, "generate_stream"):
                        provider._last_stream_tokens = 0
                        agen = provider.generate_stream(
                            system_prompt, messages, max_tokens, temperature
                        )
                        # Bound the wait for the FIRST delta. Once tokens are
                        # flowing we let the provider finish; before that, a silent
                        # provider must not stall the chain.
                        # StopAsyncIteration must not escape an async generator
                        # (Python turns that into RuntimeError); convert it to the
                        # empty-output signal the loop below already handles.
                        try:
                            first = await asyncio.wait_for(
                                agen.__anext__(), timeout=FIRST_TOKEN_TIMEOUT_S
                            )
                        except StopAsyncIteration:
                            raise RuntimeError("empty output")
                        produced = True
                        yield first
                        async for delta in agen:
                            yield delta
                        _tokens = getattr(provider, "_last_stream_tokens", 0) or 0
                    else:
                        resp = await asyncio.wait_for(
                            provider.generate(
                                system_prompt, messages, max_tokens, temperature
                            ),
                            timeout=PROVIDER_TIMEOUT_S,
                        )
                        if resp.message:
                            produced = True
                            yield resp.message
                        _tokens = getattr(resp, "tokens_used", 0) or 0
                    if produced:
                        logger.info(f"[stream] {provider.name} produced response")
                        if telemetry is not None:
                            telemetry["provider"] = provider.name
                            # _OpenAICompatibleProvider carries an instance `model`;
                            # Gemini/Mistral/Anthropic/OpenAI carry a class `MODEL`.
                            # Reading only the lowercase one recorded provider=Gemini
                            # with model=NULL on the first production probe.
                            telemetry["model"] = (
                                getattr(provider, "model", "")
                                or getattr(provider, "MODEL", "")
                                or ""
                            )
                            telemetry["tokens_used"] = _tokens
                            telemetry["attempts"] = list(errors)
                        return
                    raise RuntimeError("empty output")
                except Exception as e:
                    # The reason, not just the class: "Scaleway: HTTP 429" and
                    # "Cerebras: HTTP 402" are different problems.
                    errors.append(f"{provider.name}: {_failure_reason(e)}{suffix}")
                    transient[provider.name] = _is_transient_failure(e)
                    if produced:
                        logger.warning(
                            f"[stream] {provider.name} stopped in the middle of its answer, "
                            f"starting again with the next provider: {type(e).__name__}: {e}"
                        )
                        yield StreamRestart()
                    else:
                        logger.warning(f"[stream] {provider.name} unavailable, trying next: {e}")
                    continue

        if telemetry is not None:
            telemetry["attempts"] = list(errors)
        raise RuntimeError(f"All AI providers failed (stream): {'; '.join(errors)}")

    def get_status(self) -> Dict[str, Any]:
        """Get status of all providers"""
        return {
            "providers": [
                {
                    "name": p.name,
                    "available": p.is_available,
                    "priority": i + 1
                }
                for i, p in enumerate(self.providers)
            ],
            "primary": self.primary_provider,
            "total_available": len(self.providers)
        }


# Global singleton
_multi_provider_service: Optional[MultiProviderService] = None


def get_multi_provider_service() -> MultiProviderService:
    """The CHAT chain: free open models only, no Anthropic.

    Everything a user talks to runs on this. Do not add a paid provider here.
    """
    global _multi_provider_service

    if _multi_provider_service is None:
        _multi_provider_service = MultiProviderService()

    return _multi_provider_service


_extended_provider_service: Optional[MultiProviderService] = None


def get_extended_provider_service() -> MultiProviderService:
    """The NON-CHAT chain: the same free open models, with Anthropic LAST.

    For background work that is not a user conversation -- AI summaries,
    content analysis, proactive notifications. Those services were hardwired
    straight to Anthropic with no fallback at all; this gives them the free
    tiers first and keeps Anthropic as a genuine last resort rather than the
    default.

    Separate instance rather than a flag, so there is no way for a chat request
    to reach the paid provider through shared state.
    """
    global _extended_provider_service

    if _extended_provider_service is None:
        svc = MultiProviderService()
        anthropic_provider = AnthropicProvider()
        if anthropic_provider.is_available:
            svc.providers = list(svc.providers) + [anthropic_provider]
            logger.info(
                "Extended (non-chat) chain: %s",
                ", ".join(p.name for p in svc.providers),
            )
        _extended_provider_service = svc

    return _extended_provider_service
