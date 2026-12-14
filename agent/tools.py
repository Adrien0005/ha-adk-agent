"""Tools given to the agent: Home Assistant (via ha-mcp) and Google Search."""
from google.adk.tools.google_search_agent_tool import (
    GoogleSearchAgentTool,
    create_google_search_agent,
)
from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from mcp import StdioServerParameters


def create_ha_mcp_tools(homeassistant_url: str, homeassistant_token: str):
    """Start ha-mcp as a subprocess bound to one Home Assistant instance."""
    return [
        McpToolset(
            connection_params=StdioConnectionParams(
                server_params=StdioServerParameters(
                    command="python",
                    args=["-m", "ha_mcp"],
                    env={
                        "HOMEASSISTANT_URL": homeassistant_url,
                        "HOMEASSISTANT_TOKEN": homeassistant_token,
                    },
                ),
                timeout=60,
            )
        )
    ]


def create_google_search_tool(model: str):
    """Wrap google_search in its own agent.

    Gemini rejects mixing the built-in google_search with function calling,
    so search runs in a separate agent that the root agent calls as a tool.
    """
    return GoogleSearchAgentTool(create_google_search_agent(model))
