"""The AI Platform client against a fake platform."""

import asyncio
import json

import httpx
import pytest

from amy_common.ai import AIClient, AIError


def sse(*chunks: dict) -> bytes:
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def delta(**d) -> dict:
    return {"choices": [{"delta": d}]}


def client_for(handler) -> AIClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AIClient("http://ai/", "k", http, app="Docs")


def run(coro):
    return asyncio.run(coro)


async def collect(ai: AIClient, **options) -> list:
    return [x async for x in ai.stream_chat("m", [{"role": "user", "content": "hi"}], **options)]


def test_stream_splits_text_and_reasoning():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        assert req.headers["authorization"] == "Bearer k"
        assert str(req.url) == "http://ai/v1/chat/completions"
        body = sse(delta(reasoning="hmm"), delta(content="Hel"), {"x": 1}, delta(content="lo"))
        return httpx.Response(200, content=body)

    out = run(collect(client_for(handler)))
    assert out == [("reasoning", "hmm"), ("text", "Hel"), ("text", "lo")]
    assert seen[0]["reasoning_effort"] == "none" and seen[0]["stream"] is True


def test_retries_without_reasoning_effort_when_refused():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        calls.append(payload)
        if "reasoning_effort" in payload:
            return httpx.Response(422, text="unknown field")
        return httpx.Response(200, content=sse(delta(content="ok")))

    assert run(collect(client_for(handler))) == [("text", "ok")]
    assert len(calls) == 2 and "reasoning_effort" not in calls[1]


def test_errors_name_the_app():
    ai = client_for(lambda req: httpx.Response(401, text="no"))
    with pytest.raises(AIError, match="rejected Docs' API key"):
        run(collect(ai))
    tavern = AIClient("http://ai", "k", ai.client, app="Tavern")
    with pytest.raises(AIError, match="rejected Tavern's API key"):
        run(collect(tavern))
    with pytest.raises(AIError, match="Install Docs from the hub"):
        run(collect(AIClient(None, None, httpx.AsyncClient(), app="Docs")))
    bare = AIClient("", "", httpx.AsyncClient())
    assert not bare.configured
    with pytest.raises(AIError, match="Install this app from the hub"):
        run(collect(bare))


def test_stream_error_chunk_is_raised():
    ai = client_for(lambda req: httpx.Response(200, content=sse({"error": {"message": "boom"}})))
    with pytest.raises(AIError, match="boom"):
        run(collect(ai))


def test_chat_models_skips_embeddings():
    def handler(req: httpx.Request) -> httpx.Response:
        data = [
            {"id": "qwen3", "tools": True},
            {"id": "nomic-embed-text"},
            {"id": "whisper", "capability": "transcribe"},
        ]
        return httpx.Response(200, json={"data": data})

    models = run(client_for(handler).chat_models())
    assert [(m.id, m.tools) for m in models] == [("qwen3", True)]


def test_complete_strips_thinking_and_retries_with_more_room():
    budgets = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        budgets.append(payload.get("max_tokens"))
        if len(budgets) == 1:  # only thinks the first time
            return httpx.Response(200, content=sse(delta(reasoning="long thought")))
        return httpx.Response(200, content=sse(delta(content="<think>x</think>Answer")))

    msgs = [{"role": "user", "content": "q"}]
    text = run(client_for(handler).complete("m", msgs, max_tokens=100))
    assert text == "Answer" and budgets == [100, 400]


def test_complete_gives_up_when_it_only_thinks():
    ai = client_for(lambda req: httpx.Response(200, content=sse(delta(reasoning="..."))))
    with pytest.raises(AIError, match="spent its whole reply thinking"):
        run(ai.complete("m", [{"role": "user", "content": "q"}]))
