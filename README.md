# ha-adk-agent

An AI agent for **Home Assistant**, built with [Google ADK](https://google.github.io/adk-docs/) and Gemini.

Chat with your home from a sidebar panel or through Assist. The agent reads states, controls devices, writes automations and scenes, edits dashboards, and can search the web. It works on your real Home Assistant through [ha-mcp](https://github.com/homeassistant-ai/ha-mcp).

```
Home Assistant  <-->  adk_conversation integration  <-->  agent container  <-->  Gemini
   (chat panel, Assist)                                  (ADK + ha-mcp tools)
```

## Features

- **Chat panel** in the Home Assistant sidebar: streamed answers, live tool activity, conversation history, image attachments, light and dark themes.
- **Assist agent**: select it in a voice assistant to use it by voice or from the Assist dialog.
- **Full Home Assistant toolset** from ha-mcp: entities, services, automations, scripts, scenes, dashboards, history and more.
- **Web search** through Google Search grounding.
- **Any language**: the agent answers in the language you write in.
- **Self-hosted**: one container, with sessions and images stored locally. Your data only leaves your network in the calls to Gemini.

## Requirements

- Home Assistant 2024.11 or newer (tested on 2026.12).
- A machine with Docker and Compose that Home Assistant can reach (the Home Assistant host itself, a NAS, a Raspberry Pi…). On Home Assistant OS, run it on another machine.
- A Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).

## Quick start

### 1. Start the agent

```sh
git clone https://github.com/Adrien0005/ha-adk-agent.git
cd ha-adk-agent
cp .env.example .env
```

Edit `.env`:

- `HOMEASSISTANT_URL`: the address of Home Assistant on your network, for example `http://192.168.1.10:8123`. Do not use `localhost` or `127.0.0.1`: the agent runs in its own container.
- `GOOGLE_API_KEY`: your Gemini API key.

```sh
docker compose up -d --build
curl http://localhost:8082/health     # {"status":"healthy"}
```

### 2. Install the integration

1. Copy the `custom_components/adk_conversation` folder into the `custom_components` folder of your Home Assistant configuration. With [HACS](https://hacs.xyz), you can instead add this repository as a custom repository of type *Integration*.
2. Restart Home Assistant.
3. Create a token: your **profile → Security → Long-lived access tokens → Create token**. Use an administrator account: the agent acts with that user's rights.
4. **Settings → Devices & services → Add integration → ADK Conversation Agent**, then fill in:
   - **Agent URL**: `http://<agent machine IP>:8082`. Keep the default `http://127.0.0.1:8082` when the agent runs on the Home Assistant host and Home Assistant uses host networking (the standard container install).
   - **Long-lived access token**: the token from step 3.

### 3. Use it

- **Sidebar**: open **AI Agent** (visible to administrators).
- **Assist**: **Settings → Voice assistants**, edit or add an assistant and pick **ADK Conversation Agent** as the conversation agent.

Try "Which lights are on?", "Create an automation that turns off the hallway light after 5 minutes without motion", or attach a photo of a dashboard you would like to reproduce.

## Configuration

Agent settings live in `.env`. Run `docker compose up -d` after a change.

| Variable | Default | Purpose |
|---|---|---|
| `HOMEASSISTANT_URL` | required | Home Assistant address as seen from the container |
| `GOOGLE_API_KEY` | required (unless Vertex AI) | Gemini API key |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Model used by the agent |
| `RESEARCH_MODEL` | same as `GEMINI_MODEL` | Model used for web search |
| `AGENT_THINKING_LEVEL` | `high` | Reasoning effort: `low`, `medium` or `high` |
| `LOG_LEVEL` | `INFO` | Python log level |

To change the agent URL or the token later, use **Reconfigure** on the integration.

The agent's behaviour rules (confirmation before risky changes, the "AI Made -" prefix on what it creates…) are in [agent/instructions.py](agent/instructions.py). Edit them to taste and rebuild.

### Using Vertex AI instead of an API key

Replace `GOOGLE_API_KEY` in `.env` with:

```sh
GOOGLE_GENAI_USE_VERTEXAI=TRUE
GOOGLE_CLOUD_PROJECT=your-project-id
GOOGLE_CLOUD_LOCATION=global
GOOGLE_APPLICATION_CREDENTIALS=/adc.json
```

and mount your credentials with a `docker-compose.override.yml`:

```yaml
services:
  agent:
    volumes:
      - ~/.config/gcloud/application_default_credentials.json:/adc.json:ro
```

## Updating

```sh
git pull
docker compose up -d --build
```

Then copy `custom_components/adk_conversation` again and restart Home Assistant.

## Security

- The agent can change your Home Assistant configuration. It is instructed to ask before risky or destructive changes, but review what it proposes.
- **Keep port 8082 on your local network.** Requests carry the Home Assistant token, so nobody can reach your home without it, but an exposed port would let strangers spend your Gemini quota.
- Remote access works through Home Assistant itself (Nabu Casa, VPN, reverse proxy): the browser only ever talks to Home Assistant, which relays to the agent.
- Your token is stored in Home Assistant's config entry and sent to the agent on each request. The agent keeps it in memory only.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The setup form says the agent did not answer | Wrong Agent URL, container not running, or a firewall blocking port 8082 between Home Assistant and the agent |
| The agent answers but knows nothing about your home | `HOMEASSISTANT_URL` is not reachable from the container, or the token is invalid |
| `API key not valid` / `PERMISSION_DENIED` in the answer | Wrong `GOOGLE_API_KEY`, or Vertex AI credentials missing |
| Model `not found` | `GEMINI_MODEL` is not available to your key or project |
| No **AI Agent** entry in the sidebar | You are not signed in as an administrator, or the integration is not set up |

Logs: `docker logs ha-adk-agent`, and Home Assistant's own log for the integration.

## Project layout

| Path | Content |
|---|---|
| `agent/` | The agent container: FastAPI server, ADK agent, tools, instructions |
| `custom_components/adk_conversation/` | Home Assistant integration: setup form, chat panel, Assist entity, proxy to the agent |

## Credits

Built on [Google ADK](https://google.github.io/adk-docs/) and [ha-mcp](https://github.com/homeassistant-ai/ha-mcp).

## License

[MIT](LICENSE). Not affiliated with Home Assistant or Google.
