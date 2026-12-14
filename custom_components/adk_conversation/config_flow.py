"""Config flow for the ADK Conversation Agent integration."""
from __future__ import annotations

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

DOMAIN = "adk_conversation"
DEFAULT_ENDPOINT = "http://127.0.0.1:8082"


class ADKConversationConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        defaults = user_input or {}
        if self.source == SOURCE_RECONFIGURE:
            defaults = user_input or self._get_reconfigure_entry().data

        if user_input is not None:
            user_input["api_endpoint"] = user_input["api_endpoint"].rstrip("/")
            if await self._agent_reachable(user_input["api_endpoint"]):
                if self.source == SOURCE_RECONFIGURE:
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(), data_updates=user_input
                    )
                return self.async_create_entry(title="ADK Conversation Agent", data=user_input)
            errors["base"] = "cannot_connect"

        schema = vol.Schema(
            {
                vol.Required(
                    "api_endpoint", default=defaults.get("api_endpoint", DEFAULT_ENDPOINT)
                ): str,
                vol.Required("ha_token", default=defaults.get("ha_token", "")): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async_step_reconfigure = async_step_user

    async def _agent_reachable(self, endpoint: str) -> bool:
        try:
            async with async_get_clientsession(self.hass).get(
                f"{endpoint}/health", timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                return resp.status == 200
        except (aiohttp.ClientError, TimeoutError):
            return False
