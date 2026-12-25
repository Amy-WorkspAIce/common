import asyncio
import io
import json
import wave

import httpx
from fastapi.testclient import TestClient

from amy_common.ai import AIClient
from amy_common.fake_ai import create_app, load_answers, pick

ANSWERS = {
    "answers": [
        {
            "match": r"status update",
            "reply": '{"status": "at_risk", "body": "Two things slipped."}',
        },
        {"match": r"look it up", "tool": {"name": "search", "arguments": {"q": "otters"}}},
    ],
    "default": "Hello from the fake.",
    "transcript": "Buy milk tomorrow",
}


def ai_client(app) -> AIClient:
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fake")
    return AIClient("http://fake", "any-key", http, app="Tests")


def test_models_list_a_chat_model_with_tools():
    app = create_app(ANSWERS)

    async def go():
        return await ai_client(app).chat_models()

    (model,) = asyncio.run(go())
    assert model.id == "fake-chat" and model.tools


def test_streamed_and_whole_replies_follow_the_answers():
    app = create_app(ANSWERS)

    async def go():
        ai = ai_client(app)
        drafted = await ai.complete(
            "fake-chat", [{"role": "user", "content": "Write a status update"}]
        )
        chunks = [c async for c in ai.stream_chat("fake-chat", [{"role": "user", "content": "hi"}])]
        return drafted, chunks

    drafted, chunks = asyncio.run(go())
    assert json.loads(drafted)["status"] == "at_risk"
    assert "".join(text for kind, text in chunks if kind == "text") == "Hello from the fake."
    assert len(chunks) > 1


def test_tool_calls_only_when_tools_are_offered():
    with TestClient(create_app(ANSWERS)) as http:
        body = {"model": "fake-chat", "messages": [{"role": "user", "content": "look it up"}]}
        plain = http.post("/v1/chat/completions", json=body).json()
        assert plain["choices"][0]["message"]["content"]
        tools = [{"type": "function", "function": {"name": "search"}}]
        called = http.post("/v1/chat/completions", json=body | {"tools": tools}).json()
        call = called["choices"][0]["message"]["tool_calls"][0]["function"]
        assert call["name"] == "search" and json.loads(call["arguments"]) == {"q": "otters"}
        streamed = http.post(
            "/v1/chat/completions", json=body | {"tools": tools, "stream": True}
        ).text
        assert '"tool_calls"' in streamed and streamed.rstrip().endswith("data: [DONE]")


def test_speech_transcription_embeddings_and_request_log():
    with TestClient(create_app(ANSWERS)) as http:
        audio = http.post("/v1/audio/speech", json={"model": "fake-speech", "input": "Hi"})
        with wave.open(io.BytesIO(audio.content)) as w:
            assert w.getnframes() > 0
        heard = http.post("/v1/audio/transcriptions", files={"file": ("a.wav", audio.content)})
        assert heard.json()["text"] == "Buy milk tomorrow"
        one = http.post("/v1/embeddings", json={"input": ["a", "b", "a"]}).json()["data"]
        assert one[0]["embedding"] == one[2]["embedding"] != one[1]["embedding"]
        paths = [r["path"] for r in http.get("/fake/requests").json()]
        assert paths == ["/v1/audio/speech", "/v1/audio/transcriptions", "/v1/embeddings"]
        http.delete("/fake/requests")
        assert http.get("/fake/requests").json() == []


def test_answers_from_a_file(tmp_path):
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(ANSWERS), encoding="utf-8")
    answers = load_answers(path)
    assert pick(answers, [{"role": "user", "content": "nothing special"}]) == {
        "reply": "Hello from the fake."
    }
    assert load_answers(None) == {}
