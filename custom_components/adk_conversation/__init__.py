"""The ADK Conversation Agent integration."""
from __future__ import annotations
import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
import aiohttp
from aiohttp import web
from homeassistant.components import frontend
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)
DOMAIN = "adk_conversation"
STORAGE_KEY = "adk_conversation_history"
STORAGE_VERSION = 1
FRONTEND_DIR = Path(__file__).parent / "frontend"
PANEL_URL = "ai-agent"
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

class ADKHistoryStore:
    """Persistent conversation history backed by HA's storage."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)

    async def async_load(self) -> dict:
        data = await self._store.async_load()
        return data if data is not None else {"conversations": {}}

    async def async_save_conversation(self, conv: dict) -> None:
        data = await self.async_load()
        data["conversations"][conv["id"]] = conv
        await self._store.async_save(data)

    async def async_delete_conversation(self, conv_id: str) -> None:
        data = await self.async_load()
        data["conversations"].pop(conv_id, None)
        await self._store.async_save(data)


def _check_key(request, hass: HomeAssistant) -> bool:
    """Accept either HA auth (Authorization: Bearer) OR ?k=<ui_key> matching stored key."""
    if getattr(request, "get", None) and request.get("hass_user") is not None:
        return True
    expected = hass.data.get(DOMAIN, {}).get("ui_key")
    if not expected:
        return False
    provided = request.query.get("k") or request.headers.get("X-ADK-Key")
    return bool(provided) and provided == expected


class FrontendView(HomeAssistantView):
    """Serve frontend/index.html with no-store headers.

    `StaticPathConfig(cache_headers=False)` lets the browser/iOS Companion app
    aggressively cache the file. We serve it through a view that forces
    `Cache-Control: no-store` and signs the body with an ETag based on the
    file's mtime so reloads always fetch fresh bytes.
    """

    url = "/adk_chat/index.html"
    name = "adk_conversation:frontend"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._path = FRONTEND_DIR / "index.html"

    async def get(self, request: web.Request) -> web.Response:
        if not self._path.is_file():
            return web.Response(status=404, text="frontend not installed")
        body = await self._hass.async_add_executor_job(self._path.read_bytes)
        return web.Response(
            body=body,
            content_type="text/html",
            charset="utf-8",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )


class HistoryListView(HomeAssistantView):
    """GET/POST /api/adk_conversation/history – list or upsert conversations.
    Accepts HA auth OR ?k=<ui_key>."""

    url = "/api/adk_conversation/history"
    name = "api:adk_conversation:history"
    requires_auth = False

    def __init__(self, hass: HomeAssistant, history_store: ADKHistoryStore) -> None:
        self._hass = hass
        self._store = history_store

    async def get(self, request):
        if not _check_key(request, self._hass):
            return self.json_message("Unauthorized", status_code=401)
        data = await self._store.async_load()
        return self.json(data)

    async def post(self, request):
        if not _check_key(request, self._hass):
            return self.json_message("Unauthorized", status_code=401)
        body = await request.json()
        conv = body.get("conversation")
        if not conv or not isinstance(conv, dict):
            return self.json_message("Missing 'conversation' field", status_code=400)
        if "id" not in conv:
            conv["id"] = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        conv.setdefault("created_at", now)
        conv["updated_at"] = now
        await self._store.async_save_conversation(conv)
        return self.json({"ok": True, "id": conv["id"]})


class HistoryConversationView(HomeAssistantView):
    """DELETE /api/adk_conversation/history/{conv_id}"""

    url = "/api/adk_conversation/history/{conv_id}"
    name = "api:adk_conversation:history:conversation"
    requires_auth = False

    def __init__(self, hass: HomeAssistant, history_store: ADKHistoryStore) -> None:
        self._hass = hass
        self._store = history_store

    async def delete(self, request, conv_id: str):
        if not _check_key(request, self._hass):
            return self.json_message("Unauthorized", status_code=401)
        await self._store.async_delete_conversation(conv_id)
        return self.json({"ok": True})


class ChatProxyView(HomeAssistantView):
    """POST /api/adk_conversation/chat – SSE stream-proxy to the agent.

    Accepts HA auth OR ?k=<ui_key>.

    Streaming rationale: the agent can take 60-180s for complex prompts. A single
    long-lived POST is killed by edge proxies (Cloudflare ~100s, Nabu Casa ~60s).
    SSE keeps the connection warm via heartbeats from upstream and delivers tokens
    incrementally for a much better UX.
    """

    url = "/api/adk_conversation/chat"
    name = "api:adk_conversation:chat"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def post(self, request: web.Request) -> web.StreamResponse:
        if not _check_key(request, self._hass):
            return self.json_message("Unauthorized", status_code=401)
        body = await request.json()
        message = body.get("message") or ""
        session_id = body.get("session_id")
        images = body.get("images") or []

        if not message and not images:
            return self.json_message("Missing 'message' or 'images' field", status_code=400)

        entries = self._hass.config_entries.async_entries(DOMAIN)
        if not entries:
            return self.json_message("Integration not configured", status_code=503)

        cfg = entries[0].data
        payload: dict = {
            "message": message,
            "homeassistant_token": cfg["ha_token"],
            "images": images,
        }
        if session_id:
            payload["session_id"] = session_id

        # Open the SSE stream to the browser FIRST so headers flush before we wait
        # on the upstream (which may take a few seconds to start emitting events).
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                # Disable buffering on common reverse proxies (NGINX, Cloudflare).
                "X-Accel-Buffering": "no",
            },
        )
        # Force chunked transfer so each write is flushed immediately rather than
        # buffered until Content-Length is known.
        response.enable_chunked_encoding()
        await response.prepare(request)

        # Immediate flush byte: tells edge proxies "this is a live stream" and
        # makes the browser show the connection as open in DevTools right away.
        try:
            await response.write(b": proxy open\n\n")
        except (ConnectionResetError, asyncio.CancelledError):
            return response

        async def _send_error(msg: str) -> None:
            try:
                payload_str = json.dumps({"message": msg}, ensure_ascii=False)
                await response.write(
                    f"event: error\ndata: {payload_str}\n\n".encode("utf-8")
                )
            except (ConnectionResetError, asyncio.CancelledError):
                pass

        try:
            timeout = aiohttp.ClientTimeout(total=None, sock_read=300)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{cfg['api_endpoint']}/chat/stream",
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                    },
                ) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        _LOGGER.error("Chat stream upstream error %s: %s", resp.status, text)
                        await _send_error(f"Backend {resp.status}: {text[:200]}")
                        await response.write_eof()
                        return response

                    async for chunk in resp.content.iter_any():
                        if not chunk:
                            continue
                        try:
                            await response.write(chunk)
                        except (ConnectionResetError, asyncio.CancelledError):
                            _LOGGER.debug("Client disconnected mid-stream")
                            break

        except aiohttp.ClientError as err:
            _LOGGER.error("Chat stream connection error: %s", err)
            await _send_error(f"Connection error: {err}")
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("Chat stream unexpected error")
            await _send_error(f"Unexpected error: {err}")
        finally:
            try:
                await response.write_eof()
            except Exception:  # noqa: BLE001
                pass

        return response


class ChatStatusProxyView(HomeAssistantView):
    """GET /api/adk_conversation/chat/status/{session_id} – run status proxy (recovers an answer after a dropped stream)."""

    url = "/api/adk_conversation/chat/status/{session_id}"
    name = "api:adk_conversation:chat_status"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, session_id: str) -> web.Response:
        if not _check_key(request, self._hass):
            return self.json_message("Unauthorized", status_code=401)
        entries = self._hass.config_entries.async_entries(DOMAIN)
        if not entries:
            return self.json_message("Integration not configured", status_code=503)
        cfg = entries[0].data
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    f"{cfg['api_endpoint']}/chat/status/{session_id}"
                ) as resp:
                    data = await resp.json()
                    return self.json(data, status_code=resp.status)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Chat status proxy error: %s", err)
            return self.json({"status": "unknown", "session_id": session_id})


class ChatImageProxyView(HomeAssistantView):
    """GET /api/adk_conversation/chat/image/{blob_path:.*} – image proxy."""

    url = "/api/adk_conversation/chat/image/{blob_path:.*}"
    name = "api:adk_conversation:chat_image"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, blob_path: str) -> web.Response:
        if not _check_key(request, self._hass):
            return self.json_message("Unauthorized", status_code=401)
        entries = self._hass.config_entries.async_entries(DOMAIN)
        if not entries:
            return self.json_message("Integration not configured", status_code=503)
        cfg = entries[0].data
        try:
            timeout = aiohttp.ClientTimeout(total=30)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    f"{cfg['api_endpoint']}/chat/image/{blob_path}"
                ) as resp:
                    if resp.status != 200:
                        return web.Response(status=resp.status)
                    data = await resp.read()
                    return web.Response(
                        body=data,
                        content_type=resp.headers.get("Content-Type", "image/jpeg"),
                        headers={"Cache-Control": "private, max-age=86400"},
                    )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Chat image proxy error: %s", err)
            return web.Response(status=502)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up ADK Conversation Agent from a config entry."""
    ui_key = entry.data.get("ui_key")
    if not ui_key:
        ui_key = uuid.uuid4().hex
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "ui_key": ui_key}
        )

    if DOMAIN not in hass.data:
        history_store = ADKHistoryStore(hass)
        hass.data[DOMAIN] = {"history_store": history_store, "ui_key": ui_key}
        hass.http.register_view(HistoryListView(hass, history_store))
        hass.http.register_view(HistoryConversationView(hass, history_store))
        hass.http.register_view(ChatProxyView(hass))
        hass.http.register_view(ChatStatusProxyView(hass))
        hass.http.register_view(ChatImageProxyView(hass))
        if FRONTEND_DIR.is_dir():
            # FrontendView serves index.html with no-store headers (defeats iOS
            # Companion / browser cache). Static path stays for any future asset.
            hass.http.register_view(FrontendView(hass))
            await hass.http.async_register_static_paths(
                [StaticPathConfig("/adk_chat", str(FRONTEND_DIR), cache_headers=False)]
            )
            _LOGGER.info("ADK chat frontend registered at /adk_chat/index.html")
        else:
            _LOGGER.warning("ADK frontend directory not found: %s", FRONTEND_DIR)

    hass.data[DOMAIN]["ui_key"] = ui_key
    frontend.async_register_built_in_panel(
        hass,
        "iframe",
        sidebar_title="AI Agent",
        sidebar_icon="mdi:robot-outline",
        frontend_url_path=PANEL_URL,
        config={"url": f"/adk_chat/index.html?k={ui_key}"},
        require_admin=True,
    )

    await hass.config_entries.async_forward_entry_setups(entry, [Platform.CONVERSATION])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    frontend.async_remove_panel(hass, PANEL_URL)
    return await hass.config_entries.async_unload_platforms(entry, [Platform.CONVERSATION])
