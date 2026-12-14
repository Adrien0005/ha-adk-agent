FROM python:3.14-slim

WORKDIR /app

RUN pip install --no-cache-dir uv
COPY requirements.txt .
RUN uv pip install --system --no-cache -r requirements.txt

COPY . .

# Send tool schemas as raw JSON Schema: Gemini rejects ADK's converted form of some ha-mcp tools.
ENV PYTHONUNBUFFERED=1 ADK_ENABLE_JSON_SCHEMA_FOR_FUNC_DECL=1
VOLUME /data
EXPOSE 8080
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
