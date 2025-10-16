from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import os, requests, json
import psycopg
from qdrant_client import QdrantClient

QDRANT_URL = os.getenv("QDRANT_URL","http://qdrant-ai:6333")
DOCLING_URL = os.getenv("DOCLING_URL","http://docling:5001")
POSTGRES_DSN = os.getenv("POSTGRES_DSN")  # CAMBIA si usas Postgres externo

app = FastAPI()
qdr = QdrantClient(url=QDRANT_URL)

TOOLS = {
  "docling.convert": "Convierte documento con Docling. args={url|file_path, ocr_lang?}",
  "qdrant.list_collections": "Lista colecciones en Qdrant. args={}",
  "postgres.query": "Ejecuta SELECT (limitado). args={sql}"
}

class CallIn(BaseModel):
  tool: str
  args: dict

@app.get("/tools")
def tools():
  return TOOLS

@app.post("/call")
def call(payload: CallIn):
  t = payload.tool
  a = payload.args or {}

  if t == "docling.convert":
    data = {"url": a.get("url"), "ocr": True, "lang": a.get("ocr_lang","eng+spa")}
    r = requests.post(f"{DOCLING_URL}/convert", json=data, timeout=600)
    if r.status_code != 200:
      raise HTTPException(r.status_code, r.text)
    return r.json()

  elif t == "qdrant.list_collections":
    cols = qdr.get_collections()
    return cols.dict()

  elif t == "postgres.query":
    sql = (a.get("sql") or "").strip()
    if not sql.lower().startswith("select"):
      raise HTTPException(400, "Solo SELECT permitido")
    with psycopg.connect(POSTGRES_DSN) as conn:
      cur = conn.execute(sql)
      cols = [desc[0] for desc in cur.description] if cur.description else []
      rows = [list(r) for r in cur]
    return {"columns": cols, "rows": rows}

  else:
    raise HTTPException(404, f"Tool no encontrada: {t}")
