"""Conversation entity: lets Assist (voice and text) talk to the agent."""
from __future__ import annotations

import asyncio
import logging
import uuid

import aiohttp
from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    async_add_entities([ADKConversationEntity(entry)])


class ADKConversationEntity(conversation.ConversationEntity):
    _attr_name = "ADK Conversation Agent"

    def __init__(self, entry: ConfigEntry) -> None:
        self._attr_unique_id = entry.entry_id
        self._ha_token = entry.data["ha_token"]
        self._api_endpoint = entry.data["api_endpoint"]
        self._session_ids: dict[str, str] = {}  # HA conversation_id -> agent session_id

    @property
    def supported_languages(self) -> str:
        return MATCH_ALL

    async def async_process(
        self, user_input: conversation.ConversationInput
    ) -> conversation.ConversationResult:
        conversation_id = user_input.conversation_id or uuid.uuid4().hex
        text, session_id = await self._call_api(
            user_input.text, self._session_ids.get(conversation_id)
        )
        if session_id:
            self._session_ids[conversation_id] = session_id

        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech(text)
        return conversation.ConversationResult(response=response, conversation_id=conversation_id)

    async def _call_api(self, message: str, session_id: str | None) -> tuple[str, str | None]:
        """Return (response text, agent session id)."""
        payload = {"message": message, "homeassistant_token": self._ha_token}
        if session_id:
            payload["session_id"] = session_id
        try:
            async with async_get_clientsession(self.hass).post(
                f"{self._api_endpoint}/chat",
                json=payload,
                timeout=aiohttp.ClientTimeout(total=120),
            ) as resp:
                if resp.status != 200:
                    _LOGGER.error("Agent error %s: %s", resp.status, await resp.text())
                    return f"Sorry, the agent returned an error ({resp.status}).", None
                data = await resp.json()
                return data.get("response") or "No response received", data.get("session_id")
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            _LOGGER.error("Agent connection error: %s", err)
            return f"Sorry, I couldn't reach the agent: {err}", None
