"""A stand-in AI Platform for browser tests (AMY-238): OpenAI-compatible, fixed answers, no GPU.

CI can't reach a real AI Platform, so an app's AI features (Draft with Amy, summaries, ask Amy,
voice) are tested against this instead. It speaks the parts of the API the apps use:

- ``GET /v1/models``: one chat model (``fake-chat``, with tools), one speech model and one
  transcription model.
- ``POST /v1/chat/completions``: the reply of the first *answer* whose ``match`` (a regular
  expression, case ignored) is found in the request's messages, else ``default``. Streamed as
  server-sent events when ``stream`` is set, word by word, otherwise one JSON body. An answer
  with ``tool`` (``{"name", "arguments"}``) answers with that tool call instead, when the
  request offered tools.
- ``POST /v1/audio/speech``: a short silent WAV. ``POST /v1/audio/transcriptions``: the
  ``transcript`` text.
- ``POST /v1/embeddings``: small vectors made from the text, the same text giving the same one.
- ``GET /fake/requests`` lists what was asked (path and body), newest last, and
  ``DELETE /fake/requests`` forgets them, so a test can check what the app sent.

Answers come from a JSON file, ``{"answers": [{"match", "reply" | "tool"}], "default",
"transcript"}``, given with ``--answers`` or ``AMY_FAKE_AI_ANSWERS``. Any bearer key is accepted.

Run it with ``python -m amy_common.fake_ai --port 8099 --answers e2e/fake-ai.json``.
"""

import argparse
import hashlib
import io
import json
import os
import re
import struct
import time
import wave
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

DEFAULT_REPLY = "This is a reply from the test AI."
DEFAULT_TRANSCRIPT = "This was said to the test AI."
CHAT_MODEL = "fake-chat"


def load_answers(path: str | os.PathLike | None) -> dict:
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _words(messages: list) -> str:
    out = []
    for m in messages or []:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            out.extend(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return "\n".join(out)


def pick(answers: dict, messages: list) -> dict:
    """The answer for these messages: the first that matches, else the default reply."""
    said = _words(messages)
    for answer in answers.get("answers", []):
        if re.search(answer.get("match", ""), said, re.I | re.S):
            return answer
    return {"reply": answers.get("default", DEFAULT_REPLY)}


def silent_wav(seconds: float = 0.3, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return buf.getvalue()


def vector(text: str, size: int = 16) -> list[float]:
    digest = hashlib.sha256(text.encode()).digest()
    raw = struct.unpack(f"{size}B", digest[:size])
    return [round(b / 255 - 0.5, 4) for b in raw]


def create_app(answers: dict | None = None) -> FastAPI:
    app = FastAPI(title="Fake AI Platform")
    app.state.answers = answers if answers is not None else {}
    app.state.requests = []

    async def remember(request: Request) -> dict:
        body: dict = {}
        if request.headers.get("content-type", "").startswith("application/json"):
            body = await request.json()
        app.state.requests.append({"path": request.url.path, "body": body, "at": time.time()})
        return body

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True}

    @app.get("/v1/models")
    async def models() -> dict:
        return {
            "object": "list",
            "data": [
                {"id": CHAT_MODEL, "object": "model", "capability": "chat", "tools": True},
                {"id": "fake-speech", "object": "model", "capability": "speech"},
                {"id": "fake-whisper", "object": "model", "capability": "transcription"},
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await remember(request)
        answer = pick(app.state.answers, body.get("messages", []))
        model = body.get("model") or CHAT_MODEL
        tool = answer.get("tool") if body.get("tools") else None
        reply = str(answer.get("reply", app.state.answers.get("default", DEFAULT_REPLY)))
        made = int(time.time())
        if tool:
            call = {
                "id": "call_fake",
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "arguments": json.dumps(tool.get("arguments", {})),
                },
            }
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": reply}
            finish = "stop"
        if not body.get("stream"):
            return {
                "id": "chatcmpl-fake",
                "object": "chat.completion",
                "created": made,
                "model": model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }

        def chunk(delta: dict, end: str | None = None) -> str:
            data = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "created": made,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": end}],
            }
            return f"data: {json.dumps(data)}\n\n"

        async def events():
            yield chunk({"role": "assistant"})
            if tool:
                yield chunk({"tool_calls": [{"index": 0, **message["tool_calls"][0]}]})
            else:
                for piece in re.findall(r"\S+\s*|\s+", reply):
                    yield chunk({"content": piece})
            yield chunk({}, finish)
            yield "data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.post("/v1/audio/speech")
    async def speech(request: Request) -> Response:
        await remember(request)
        return Response(silent_wav(), media_type="audio/wav")

    @app.post("/v1/audio/transcriptions")
    async def transcribe(request: Request) -> dict:
        app.state.requests.append({"path": request.url.path, "body": {}, "at": time.time()})
        return {"text": app.state.answers.get("transcript", DEFAULT_TRANSCRIPT)}

    @app.post("/v1/embeddings")
    async def embeddings(request: Request) -> dict:
        body = await remember(request)
        items = body.get("input", "")
        items = [items] if isinstance(items, str) else list(items)
        return {
            "object": "list",
            "model": body.get("model", "fake-embed"),
            "data": [
                {"object": "embedding", "index": i, "embedding": vector(str(t))}
                for i, t in enumerate(items)
            ],
        }

    @app.get("/fake/requests")
    async def asked() -> list[dict]:
        return app.state.requests

    @app.delete("/fake/requests", status_code=204)
    async def forget() -> Response:
        app.state.requests.clear()
        return Response(status_code=204)

    @app.exception_handler(ValueError)
    async def bad(request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse({"error": {"message": str(exc)}}, status_code=400)

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="A stand-in AI Platform for browser tests.")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--answers", default=os.environ.get("AMY_FAKE_AI_ANSWERS"))
    args = parser.parse_args()
    uvicorn.run(create_app(load_answers(args.answers)), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
