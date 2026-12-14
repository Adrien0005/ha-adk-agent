"""HTTP API in front of the agent: chat (plain and streamed), run status, images."""
import asyncio
import base64
import json
import logging
import os
import re
import time
import uuid
import warnings
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel, Field

from agent import create_agent

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("ha-adk-agent")

# ha-mcp runs as a subprocess; its shutdown raises harmless asyncio noise.
warnings.filterwarnings("ignore", message=".*cancel scope.*")

APP_NAME = "ha-adk-agent"
USER_ID = "home"
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
UPLOAD_DIR = DATA_DIR / "uploads"
AGENT_CACHE_TTL_SEC = int(os.getenv("AGENT_CACHE_TTL_SEC", "300"))
RUN_TTL_SEC = 900.0
HEARTBEAT_SEC = 15.0
MAX_IMAGES_PER_MSG = 4
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
SAFE_ID = re.compile(r"^[\w-]+$")
# Strip non-rendering control chars (keeps \n \r \t).
CTRL_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")

app = FastAPI(title=APP_NAME)
session_service: SqliteSessionService

# session_id -> (agent, created_at). Reusing the agent keeps its ha-mcp subprocess warm.
_agent_cache: dict[str, tuple[object, float]] = {}
_agent_cache_lock = asyncio.Lock()
# session_id -> run state, so a client that lost its stream can recover the answer.
_active_runs: dict[str, dict] = {}
_background_tasks: set[asyncio.Task] = set()


def _ignore_mcp_cleanup_errors(loop, context):
    exc = context.get("exception")
    if isinstance(exc, RuntimeError) and ("cancel scope" in str(exc) or "GeneratorExit" in str(exc)):
        return
    loop.default_exception_handler(context)


@app.on_event("startup")
async def startup():
    global session_service
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    session_service = SqliteSessionService(str(DATA_DIR / "sessions.db"))
    asyncio.get_event_loop().set_exception_handler(_ignore_mcp_cleanup_errors)


class ImageAttachment(BaseModel):
    mime_type: str = "image/jpeg"
    data: str  # base64, with or without a data: prefix
    name: str | None = None


class ChatRequest(BaseModel):
    message: str = ""
    homeassistant_token: str
    session_id: str | None = None  # from a previous response; omit to start a conversation
    images: list[ImageAttachment] = Field(default_factory=list)


class ChatResponse(BaseModel):
    response: str
    session_id: str


async def _ensure_session(session_id: str | None) -> str:
    """Return an existing session id, or create a session when it is missing or unknown."""
    if session_id and await session_service.get_session(
        app_name=APP_NAME, user_id=USER_ID, session_id=session_id
    ):
        return session_id
    session = await session_service.create_session(app_name=APP_NAME, user_id=USER_ID)
    logger.info("Created session %s", session.id)
    return session.id


async def _get_agent(ha_token: str, session_id: str):
    now = time.monotonic()
    async with _agent_cache_lock:
        for sid in [s for s, (_, at) in _agent_cache.items() if now - at > AGENT_CACHE_TTL_SEC]:
            del _agent_cache[sid]
        if session_id not in _agent_cache:
            _agent_cache[session_id] = (create_agent(ha_token), now)
        return _agent_cache[session_id][0]


def _runner(agent) -> Runner:
    return Runner(app_name=APP_NAME, agent=agent, session_service=session_service)


def _save_images(images: list[ImageAttachment], session_id: str):
    """Store images under DATA_DIR and return (model parts, metadata for the UI)."""
    parts, meta = [], []
    for img in images[:MAX_IMAGES_PER_MSG]:
        mime = (img.mime_type or "image/jpeg").lower().split(";")[0].strip()
        ext = IMAGE_EXT.get(mime)
        if not ext:
            raise HTTPException(status_code=400, detail=f"Unsupported image type: {mime}")
        try:
            raw = base64.b64decode(img.data.split(",", 1)[-1], validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 image data") from exc
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Image exceeds 8MB limit")
        blob = f"{session_id}/{uuid.uuid4().hex}.{ext}"
        path = UPLOAD_DIR / blob
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        parts.append(types.Part.from_bytes(data=raw, mime_type=mime))
        meta.append({"blob": blob, "mime_type": mime, "name": img.name or f"image.{ext}"})
    return parts, meta


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def _prune_active_runs() -> None:
    cutoff = time.time() - RUN_TTL_SEC
    for sid in [s for s, run in _active_runs.items() if run["updated_at"] < cutoff]:
        del _active_runs[sid]


@app.get("/health")
async def health():
    return {"status": "healthy"}


@app.get("/chat/image/{session_id}/{filename}")
async def chat_image(session_id: str, filename: str):
    ext = filename.rsplit(".", 1)[-1]
    if not SAFE_ID.match(session_id) or not SAFE_ID.match(filename.replace(".", "_")):
        raise HTTPException(status_code=400, detail="Invalid image path")
    path = UPLOAD_DIR / session_id / filename
    if ext not in IMAGE_EXT.values() or not path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/chat/status/{session_id}")
async def chat_status(session_id: str):
    _prune_active_runs()
    return _active_runs.get(session_id) or {"status": "unknown", "session_id": session_id}


@app.post("/chat/stream")
async def chat_stream(request: ChatRequest):
    """Server-Sent Events variant of /chat.

    Events: meta {session_id, images}, tool {name, phase}, text {delta},
    done {response, session_id}, error {message}, ping {} (heartbeat).
    """

    async def event_gen():
        # Send bytes before any await so proxies treat this as a live stream.
        yield b": stream open\n\n"
        try:
            _prune_active_runs()
            session_id = await _ensure_session(request.session_id)
            run_state = {
                "status": "running",
                "session_id": session_id,
                "text": "",
                "events": [],
                "error": None,
                "updated_at": time.time(),
            }
            _active_runs[session_id] = run_state

            img_parts, img_meta = await asyncio.to_thread(_save_images, request.images, session_id)
            yield _sse("meta", {"session_id": session_id, "images": img_meta})

            agent = await _get_agent(request.homeassistant_token, session_id)
            text = request.message.strip() or ("Analyze this image." if img_parts else "")
            user_content = types.Content(role="user", parts=[types.Part(text=text)] + img_parts)
            queue: asyncio.Queue = asyncio.Queue()

            async def emit(kind: str, payload: dict) -> None:
                run_state["updated_at"] = time.time()
                await queue.put((kind, payload))

            async def produce():
                """Run the agent and queue frames.

                ADK yields partial=True events for each token chunk, then a final
                partial=False event holding the full text of the turn.
                """
                streamed, final = "", ""
                try:
                    async for event in _runner(agent).run_async(
                        user_id=USER_ID,
                        session_id=session_id,
                        new_message=user_content,
                        run_config=RunConfig(streaming_mode=StreamingMode.SSE),
                    ):
                        if not (event.content and event.content.parts):
                            continue
                        for part in event.content.parts:
                            if part.function_call and part.function_call.name:
                                ev = {"name": part.function_call.name, "phase": "call"}
                                run_state["events"].append(ev)
                                await emit("tool", ev)
                            elif part.function_response and part.function_response.name:
                                ev = {"name": part.function_response.name, "phase": "result"}
                                run_state["events"].append(ev)
                                await emit("tool", ev)
                            elif part.text and event.partial:
                                streamed += part.text
                                run_state["text"] = CTRL_RE.sub("", streamed)
                                await emit("text", {"delta": part.text})
                            elif part.text:
                                final = part.text
                    full = CTRL_RE.sub("", final or streamed).strip()
                    run_state.update(status="done", text=full)
                    await emit("done", {"response": full, "session_id": session_id})
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Agent run failed")
                    run_state.update(status="error", error=str(exc))
                    await emit("error", {"message": str(exc)})
                finally:
                    await queue.put(("__eof__", {}))

            # The task keeps running if the client disconnects (phone locked);
            # the answer stays available through /chat/status/{session_id}.
            task = asyncio.create_task(produce())
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)

            while True:
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SEC)
                except asyncio.TimeoutError:
                    yield _sse("ping", {})
                    continue
                if kind == "__eof__":
                    break
                yield _sse(kind, payload)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Stream failed")
            yield _sse("error", {"message": str(getattr(exc, "detail", exc))})

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # disable buffering on reverse proxies
        },
    )


@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """One-shot chat, used by the Home Assistant Assist conversation agent."""
    try:
        session_id = await _ensure_session(request.session_id)
        agent = await _get_agent(request.homeassistant_token, session_id)
        text = ""
        async for event in _runner(agent).run_async(
            user_id=USER_ID,
            session_id=session_id,
            new_message=types.Content(role="user", parts=[types.Part(text=request.message)]),
        ):
            if event.content and event.content.parts:
                text += "".join(part.text for part in event.content.parts if part.text)
        return ChatResponse(response=CTRL_RE.sub("", text).strip(), session_id=session_id)
    except Exception as exc:
        logger.exception("Chat failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc
