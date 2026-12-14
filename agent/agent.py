"""Gemini agent with Home Assistant tools (ha-mcp) and web search."""
import os

from google.adk.agents import LlmAgent
from google.genai.types import GenerateContentConfig, ThinkingConfig

from instructions import ROOT_AGENT_INSTRUCTIONS
from tools import create_google_search_tool, create_ha_mcp_tools

HOMEASSISTANT_URL = os.environ["HOMEASSISTANT_URL"].rstrip("/")
MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.8-flash"
RESEARCH_MODEL = os.getenv("RESEARCH_MODEL") or MODEL
THINKING_LEVEL = (os.getenv("AGENT_THINKING_LEVEL") or "high").strip().lower()


def create_agent(homeassistant_token: str) -> LlmAgent:
    """Build an agent whose Home Assistant tools act with the given token."""
    return LlmAgent(
        name="root_agent",
        model=MODEL,
        instruction=ROOT_AGENT_INSTRUCTIONS,
        description="Home Assistant helper that can also search the web.",
        tools=[
            *create_ha_mcp_tools(HOMEASSISTANT_URL, homeassistant_token),
            create_google_search_tool(RESEARCH_MODEL),
        ],
        generate_content_config=GenerateContentConfig(
            thinking_config=ThinkingConfig(thinking_level=THINKING_LEVEL),
        ),
    )
