from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import os, json, requests
from sqlalchemy import create_engine, text
import redis

POSTGRES_DSN = os.getenv("POSTGRES_DSN")   # CAMBIA si usas Postgres externo
engine = create_engine(POSTGRES_DSN, future=True)

rdb = redis.from_url(os.getenv("REDIS_URL","redis://redis-agent:6379/0"))

LITELLM_BASE = os.getenv("LLM_BASE","http://litellm:4000")
LITELLM_MODEL = os.getenv("LLM_MODEL","gemma3-12b-it-local")
LITELLM_KEY = os.getenv("LITELLM_MASTER_KEY","sk-litellm-local-demo-123")

MCP_URL = os.getenv("MCP_SERVER_URL","http://mcp-server:7000")

app = FastAPI()

class ChatIn(BaseModel):
    conversation_id: str | None = None
    user_message: str

class WebSearchIn(BaseModel):
    query: str
    top_k: int = 3

class MCPCall(BaseModel):
    tool: str
    args: dict

def litellm_chat(messages):
    # OpenAI-compatible → LiteLLM → Ollama(Gemma3)
    resp = requests.post(
        f"{LITELLM_BASE}/v1/chat/completions",
        headers={"Authorization": f"Bearer {LITELLM_KEY}",
                 "Content-Type":"application/json"},
        json={"model": LITELLM_MODEL, "messages": messages},
        timeout=120
    )
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]

@app.post("/chat")
def chat(payload: ChatIn):
    """
    /chat: proxy de chat opcional que guarda en Postgres.
    USO (host):
      curl -s -X POST http://localhost:8100/chat -H "Content-Type: application/json" -d "{\"user_message\":\"Hola\"}"
    """
    with engine.begin() as conn:
        if payload.conversation_id:
            conv_id = payload.conversation_id
        else:
            conv_id = conn.execute(text(
                "INSERT INTO conversation(title, model_name) VALUES (:t,:m) RETURNING id"
            ), {"t": "Nueva conversación", "m": LITELLM_MODEL}).scalar_one()

        conn.execute(text(
            "INSERT INTO message(conversation_id, role, content) VALUES (:cid,'user',:c)"
        ), {"cid": conv_id, "c": payload.user_message})

    answer = litellm_chat([{"role":"user","content":payload.user_message}])

    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO message(conversation_id, role, content) VALUES (:cid,'assistant',:c)"
        ), {"cid": conv_id, "c": answer})

    return {"conversation_id": conv_id, "answer": answer}

@app.post("/tool/web_search")
def web_search(payload: WebSearchIn):
    """
    External Tool para Open WebUI.
    Configurar en Open WebUI:
      Name: web_search
      URL:  http://controller:80/tool/web_search
      Method: POST
      Body JSON Schema:
        { "type":"object",
          "properties":{"query":{"type":"string"},"top_k":{"type":"integer"}},
          "required":["query"] }
    USO (host):
      curl -s -X POST http://localhost:8100/tool/web_search -H "Content-Type: application/json" -d "{\"query\":\"Qdrant RAG\",\"top_k\":2}"
    """
    key = f"ws:{payload.query}:{payload.top_k}"
    cached = rdb.get(key)
    if cached:
        return json.loads(cached)
    # DEMO: aquí integrarías Bing/SerpAPI/lo que quieras
    results = [f"Resultado sobre {payload.query} #{i+1}" for i in range(payload.top_k)]
    out = {"results": results}
    rdb.setex(key, 300, json.dumps(out))
    return out

@app.post("/tool/mcp_call")
def mcp_call(payload: MCPCall):
    """
    Puente genérico Open WebUI → Controller → MCP Server
    Configurar en Open WebUI:
      Name: mcp_call
      URL:  http://controller:80/tool/mcp_call
      Method: POST
      Body JSON Schema:
        {"type":"object","properties":{"tool":{"type":"string"},"args":{"type":"object"}},"required":["tool"]}
    USO (host):
      curl -s -X POST http://localhost:8100/tool/mcp_call -H "Content-Type: application/json" -d "{\"tool\":\"qdrant.list_collections\",\"args\":{}}"
    """
    resp = requests.post(f"{MCP_URL}/call", json=payload.dict(), timeout=300)
    if resp.status_code != 200:
        raise HTTPException(resp.status_code, resp.text)
    return resp.json()
