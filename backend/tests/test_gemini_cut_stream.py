"""
A Gemini stream that closes without saying it is finished is a fragment, not an answer.

4 Dec 2026, local probe: 5 of 33 Gemini answers were saved and shown as "De Europese
ontbossingsverordening ([" or "Welcome to Brubru! As your guide to EU legislative affairs, I".
The HTTP stream ended normally, so nothing failed and nothing was logged.

No network: the HTTP client is a fake that replays server-sent events.
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.ai import multi_provider_service as mps  # noqa: E402


def _frame(text="", finish=None):
    cand = {"content": {"parts": [{"text": text}]}}
    if finish:
        cand["finishReason"] = finish
    return "data: " + json.dumps({"candidates": [cand]})


class _Resp:
    status_code = 200

    def __init__(self, lines):
        self.lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def aiter_lines(self):
        for line in self.lines:
            yield line


class _Client:
    lines = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, *a, **k):
        return _Resp(_Client.lines)


def _run(monkeypatch, lines):
    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    _Client.lines = lines
    provider = mps.GeminiProvider.__new__(mps.GeminiProvider)
    provider.api_key, provider.client = "test", object()
    out = []

    async def go():
        async for piece in provider.generate_stream("sys", [{"role": "user", "content": "q"}], 100, 0.0):
            out.append(piece)

    return out, go


@pytest.mark.parametrize("finish", ["STOP", "MAX_TOKENS"])
def test_a_finished_answer_passes(monkeypatch, finish):
    out, go = _run(monkeypatch, [_frame("Yes, "), _frame("it applies."), _frame("", finish)])
    asyncio.run(go())
    assert "".join(out) == "Yes, it applies."


@pytest.mark.parametrize("last", [None, _frame("", "RECITATION"), _frame("", "SAFETY"),
                                  'data: {"error": {"code": 503, "status": "UNAVAILABLE"}}'])
def test_a_fragment_raises(monkeypatch, last):
    out, go = _run(monkeypatch, [_frame("De Europese ontbossingsverordening (")] + ([last] if last else []))
    with pytest.raises(mps.IncompleteStreamError):
        asyncio.run(go())
    assert out == ["De Europese ontbossingsverordening ("]


def test_the_chat_swaps_the_fragment_for_the_new_answer(monkeypatch):
    """chat_stream(): what the router and the page receive when the first provider cuts."""
    from services import ai_service as a

    class Chain:
        async def generate_stream(self, **k):
            yield "De Europese ("
            yield mps.StreamRestart()
            yield "De verordening "
            yield "geldt vanaf 30 december 2026."
            k["telemetry"]["provider"] = "Scaleway"

    svc = a.AIService("test", None)
    monkeypatch.setattr(svc, "use_fallback", True, raising=False)
    monkeypatch.setattr(svc, "multi_provider", Chain(), raising=False)
    monkeypatch.setattr(svc, "_post_process_text", lambda text, **k: text)

    async def same(message, **k):
        return message

    monkeypatch.setattr(svc, "_validate_and_maybe_override", same)

    async def go():
        return [c async for c in svc.chat_stream("Vanaf wanneer geldt de ontbossingsverordening?",
                                                 use_context=False)]

    chunks = asyncio.run(go())
    shown = ""  # what the page and the saved row end up with: the router's own rule
    for c in chunks:
        if c.startswith("{"):
            d = json.loads(c)
            if d.get("type") == "replace" and d["content"]:
                shown = d["content"]
            continue
        shown += c
    assert shown == "De verordening geldt vanaf 30 december 2026."
