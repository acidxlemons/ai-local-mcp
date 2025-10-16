import os
import time
import json
import hashlib
from typing import Dict, List, Tuple

import requests
from requests.exceptions import RequestException
from tqdm import tqdm

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from qdrant_client import QdrantClient
from qdrant_client.http.models import Distance, VectorParams, Filter, FieldCondition, MatchValue, PointStruct

# MSAL (según tu requirements)
import msal

# =========================
# Config / Entorno
# =========================
TENANT_ID = os.getenv("AZURE_TENANT_ID", "")
CLIENT_ID = os.getenv("AZURE_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET", "")

SP_SITE_ID = os.getenv("SP_SITE_ID", "")          # 'tenant,site-guid,web-guid'
SP_DRIVE_ID = os.getenv("SP_DRIVE_ID", "")        # 'b!...'
SP_FOLDER_PATH = os.getenv("SP_FOLDER_PATH", "/") # '/' = raíz del drive
SYNC_INTERVAL = int(os.getenv("SP_SYNC_INTERVAL_SECONDS", "300"))
RAG_COLLECTION = os.getenv("SP_RAG_COLLECTION", "sharepoint_rag")

DOCLING_URL = os.getenv("DOCLING_URL", "http://docling:5001")
QDRANT_URL  = os.getenv("QDRANT_URL", "http://qdrant-ai:6333")
POSTGRES_DSN = os.getenv("POSTGRES_DSN", "postgresql+psycopg2://aiuser:password@postgres-agent:5432/aiops")

# extensiones a saltar (se puede sobreescribir desde .env / compose)
_skip = os.getenv("SP_SKIP_EXT", "xlsx,xls")
SKIP_EXT = {e.strip().lower().lstrip(".") for e in _skip.split(",") if e.strip()}

# fuerza recrawl completo ignorando delta_link en DB
SP_FORCE_FULL = os.getenv("SP_FORCE_FULL", "0") == "1"

# modelo embeddings (mismo que en tu Open WebUI/compose)
EMB_MODEL_NAME = os.getenv("RAG_EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-mpnet-base-v2")
EMB_DIM = 768  # dim del modelo anterior

# chunking
CHUNK_SIZE = int(os.getenv("RAG_CHUNK_SIZE", "1000"))
CHUNK_OVERLAP = int(os.getenv("RAG_CHUNK_OVERLAP", "150"))

# =========================
# Utilidades
# =========================
def log(msg: str) -> None:
    print(msg, flush=True)

def ext_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""

def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[str]:
    if not text:
        return []
    out, n, start = [], len(text), 0
    while start < n:
        end = min(n, start + size)
        out.append(text[start:end])
        if end == n:
            break
        start = max(0, end - overlap)
    return out

def safe_item_name(item: dict) -> str:
    """Algunos items ‘delta’ no traen name; intenta variantes seguras."""
    if not isinstance(item, dict):
        return "<non-dict>"
    if item.get("name"):
        return item["name"]
    for k in ("remoteItem", "driveItem", "file", "folder"):
        v = item.get(k)
        if isinstance(v, dict) and v.get("name"):
            return v["name"]
    return item.get("id", "<no-name>")

# =========================
# MS Graph (token + delta)
# =========================
def get_graph_token_msal() -> str:
    """Usa MSAL (compatible con tu requirements)."""
    authority = f"https://login.microsoftonline.com/{TENANT_ID}"
    app = msal.ConfidentialClientApplication(
        client_id=CLIENT_ID,
        client_credential=CLIENT_SECRET,
        authority=authority,
    )
    scope = ["https://graph.microsoft.com/.default"]
    # primero cache silenciosa
    result = app.acquire_token_silent(scopes=scope, account=None)
    if not result:
        result = app.acquire_token_for_client(scopes=scope)
    if "access_token" not in result:
        raise RuntimeError(f"MSAL error: {result.get('error')} {result.get('error_description')}")
    return result["access_token"]

def graph_headers(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}

def delta_url_base() -> str:
    path = SP_FOLDER_PATH.strip()
    if not path or path == "/":
        return f"https://graph.microsoft.com/v1.0/sites/{SP_SITE_ID}/drives/{SP_DRIVE_ID}/root/delta"
    if not path.startswith("/"):
        path = "/" + path
    return f"https://graph.microsoft.com/v1.0/sites/{SP_SITE_ID}/drives/{SP_DRIVE_ID}/root:{path}:/delta"

def fetch_delta_pages(token: str, delta_link_from_db: str | None) -> Tuple[List[dict], str]:
    """Devuelve (items, next_delta_link) trayendo todas las páginas de delta."""
    items: List[dict] = []
    url = delta_link_from_db if (delta_link_from_db and not SP_FORCE_FULL) else delta_url_base()

    while True:
        r = requests.get(url, headers=graph_headers(token), timeout=60)
        r.raise_for_status()
        data = r.json()
        value = data.get("value", [])
        if value:
            items.extend(value)
        next_link = data.get("@odata.nextLink")
        delta_link = data.get("@odata.deltaLink")
        if next_link:
            url = next_link
            continue
        if delta_link:
            return items, delta_link
        # fallback (raro)
        return items, url

# =========================
# Docling
# =========================
def docling_convert_from_url(file_url: str) -> dict | None:
    """
    Usa Docling Serve: POST /v1/convert/source  body: {"source":{"url":...}}
    """
    endpoint = f"{DOCLING_URL}/v1/convert/source"
    payload = {"source": {"url": file_url}}
    try:
        resp = requests.post(endpoint, json=payload, timeout=120)
        if resp.status_code != 200:
            log(f"Docling error {resp.status_code} {resp.text[:200]}")
            return None
        return resp.json()
    except RequestException as e:
        log(f"Docling request error: {e}")
        return None

def docling_json_to_text(doc: dict) -> str:
    """Intenta extraer texto robustamente del JSON de Docling."""
    if not doc:
        return ""
    if isinstance(doc.get("text"), str):
        return doc["text"]
    if isinstance(doc.get("pages"), list):
        parts = [p.get("text", "") for p in doc["pages"] if p.get("text")]
        if parts:
            return "\n\n".join(parts)
    document = doc.get("document")
    if isinstance(document, dict) and isinstance(document.get("text"), str):
        return document["text"]
    # último recurso
    return json.dumps(doc)

# =========================
# DB (Postgres)
# =========================
def ensure_tables(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("""
        CREATE TABLE IF NOT EXISTS sp_sync_state (
            id SERIAL PRIMARY KEY,
            scope TEXT UNIQUE,
            delta_link TEXT,
            updated_at TIMESTAMPTZ DEFAULT NOW()
        );
        """))

def get_scope_key() -> str:
    return f"{SP_SITE_ID}|{SP_DRIVE_ID}|{SP_FOLDER_PATH}|{RAG_COLLECTION}"

def load_delta_link(engine: Engine) -> str | None:
    scope = get_scope_key()
    with engine.begin() as conn:
        row = conn.execute(text("SELECT delta_link FROM sp_sync_state WHERE scope=:s"), {"s": scope}).fetchone()
        return row[0] if row and row[0] else None

def save_delta_link(engine: Engine, delta_link: str) -> None:
    scope = get_scope_key()
    with engine.begin() as conn:
        conn.execute(text("""
        INSERT INTO sp_sync_state (scope, delta_link)
        VALUES (:s, :d)
        ON CONFLICT (scope) DO UPDATE SET delta_link = EXCLUDED.delta_link, updated_at = NOW();
        """), {"s": scope, "d": delta_link})

# =========================
# Qdrant
# =========================
def ensure_collection(client: QdrantClient, name: str) -> None:
    existing = [c.name for c in client.get_collections().collections]
    if name not in existing:
        client.recreate_collection(
            collection_name=name,
            vectors_config=VectorParams(size=EMB_DIM, distance=Distance.COSINE),
        )

def delete_points_by_item_id(client: QdrantClient, name: str, item_id: str) -> None:
    client.delete(
        collection_name=name,
        points_selector=Filter(
            must=[FieldCondition(key="item_id", match=MatchValue(value=item_id))]
        )
    )

# =========================
# Embeddings (sentence-transformers 3.x)
# =========================
_embedder = None

def get_embedder():
    global _embedder
    if _embedder is None:
        from sentence_transformers import SentenceTransformer
        _embedder = SentenceTransformer(EMB_MODEL_NAME)
    return _embedder

def embed_texts(texts: List[str]) -> List[List[float]]:
    model = get_embedder()
    # devuelve ndarray; convertimos a list[list[float]] sin importar numpy
    vecs = model.encode(texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
    return vecs.tolist()

# =========================
# Procesado de un item (archivo)
# =========================
def process_file_item(item: dict, client: QdrantClient) -> bool:
    """Procesa un driveItem (no carpeta) y lo inserta en Qdrant."""
    name = safe_item_name(item)
    if not name or name == "<no-name>":
        log(f"WARN: item sin 'name' (id={item.get('id')}) → se ignora. keys={list(item.keys())}")
        return False

    # saltar extensión
    ext = ext_of(name)
    if ext in SKIP_EXT:
        log(f"SKIP_EXT: .{ext} {name}")
        return False

    # carpetas
    if item.get("folder"):
        return False

    # URL descarga
    dl = item.get("@microsoft.graph.downloadUrl")
    if not dl:
        drive_id = item.get("parentReference", {}).get("driveId", SP_DRIVE_ID)
        item_id = item["id"]
        dl = f"https://graph.microsoft.com/v1.0/drives/{drive_id}/items/{item_id}/content"

    # Docling
    doc = docling_convert_from_url(dl)
    if not doc:
        log(f"Docling no devolvió contenido: {name}")
        return False

    text = docling_json_to_text(doc)
    if not text.strip():
        log(f"Sin texto tras Docling: {name}")
        return False

    chunks = chunk_text(text, CHUNK_SIZE, CHUNK_OVERLAP)
    if not chunks:
        log(f"Sin chunks: {name}")
        return False

    vectors = embed_texts(chunks)  # list[list[float]]

    # reindexación: borro puntos anteriores de ese item
    item_id = item["id"]
    delete_points_by_item_id(client, RAG_COLLECTION, item_id)

    # upsert
    points = []
    for i, (chunk, vec) in enumerate(zip(chunks, vectors)):
        pid = f"{item_id}_{i}"
        payload = {
            "item_id": item_id,
            "name": name,
            "path": SP_FOLDER_PATH,
            "drive_id": SP_DRIVE_ID,
            "site_id": SP_SITE_ID,
            "chunk_index": i,
            "text": chunk,
        }
        points.append(PointStruct(id=pid, vector=vec, payload=payload))

    client.upsert(collection_name=RAG_COLLECTION, points=points)
    return True

# =========================
# Main loop
# =========================
def main():
    # DB
    engine = create_engine(POSTGRES_DSN, pool_pre_ping=True, future=True)
    ensure_tables(engine)

    # Qdrant
    client = QdrantClient(url=QDRANT_URL, timeout=60)
    ensure_collection(client, RAG_COLLECTION)

    while True:
        try:
            token = get_graph_token_msal()
            delta_prev = load_delta_link(engine)
            if SP_FORCE_FULL:
                log("INFO: SP_FORCE_FULL=1 → ignorando delta_link guardado (recrawl completo)")

            items, delta_new = fetch_delta_pages(token, delta_prev)

            added = 0
            deleted = 0

            if items:
                for item in items:
                    try:
                        # borrados
                        if "deleted" in item:
                            iid = item.get("id")
                            if iid:
                                delete_points_by_item_id(client, RAG_COLLECTION, iid)
                            deleted += 1
                            continue

                        # sólo archivos reales (file o descarga directa)
                        if not (item.get("file") or item.get("@microsoft.graph.downloadUrl")):
                            continue

                        if process_file_item(item, client):
                            added += 1
                    except KeyError as ke:
                        log(f"Sync error (KeyError {ke!s}) id={item.get('id')} keys={list(item.keys())}")
                    except Exception as ex:
                        log(f"Sync error procesando item: {ex}")

            if delta_new:
                save_delta_link(engine, delta_new)

            log(f"delta_items={len(items)}  added_or_updated={added}  deleted={deleted}")

        except Exception as loop_ex:
            log(f"[LOOP] Error superior: {loop_ex}")

        time.sleep(SYNC_INTERVAL)


if __name__ == "__main__":
    log(f"SharePoint RAG sync started. Folder: {SP_FOLDER_PATH} → Collection: {RAG_COLLECTION}")
    main()
