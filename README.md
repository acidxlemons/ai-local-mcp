# 🧠 AI-LOCAL-MCP

Este proyecto implementa un sistema modular de chat e integración con herramientas externas, desplegado completamente en contenedores Docker.  
El objetivo original era crear **un chat simple que resumiera información**, pero se amplió para permitir el uso de modelos locales y procesamiento adicional mediante microservicios.

---

## 🧩 Estructura general

El sistema está dividido en varios servicios (contenedores), cada uno con una función específica:

- **`controller/`** → Servicio FastAPI principal que recibe las peticiones del usuario (mensajes del chat o llamadas a herramientas).  
  - Conecta con **PostgreSQL** para guardar conversaciones.  
  - Usa **Redis** como caché temporal.  
  - Llama a **LiteLLM** (proxy OpenAI-compatible) para obtener respuestas del modelo local (Gemma o Qwen).

- **`mcp-server/`** → Servidor FastAPI que expone *“tools”* o utilidades estandarizadas para el chat, como:
  - Consultar datos en Postgres (`postgres.query`)
  - Listar colecciones en Qdrant (`qdrant.list_collections`)
  - Enviar documentos a **Docling** para OCR y extracción de texto (`docling.convert`)

- **`litellm/`** → Proxy entre OpenAI API y modelos locales (Ollama).  
  En lugar de llamar a las funciones de inferencia directamente desde Python, se usa **LiteLLM** como intermediario HTTP que:
  - Expone una API igual a la de OpenAI (`/v1/chat/completions`)
  - Facilita cambiar de modelo sin modificar el código
  - Permite añadir autenticación y control centralizado de peticiones  

  👉 Esto simplifica mucho la integración entre distintos componentes, ya que todos los servicios pueden hablar con el modelo igual que si fuera una API de OpenAI.

- **`ollama-gpu/`** → Contenedor con el modelo local (por ejemplo, *Gemma 3 12B IT* o *Qwen 2.5*), gestionado por **Ollama** para ejecución en GPU.

- **`qdrant-ai/`** → Base de datos vectorial para recuperación semántica (RAG).

- **`docling/`** → Servicio de extracción y OCR de documentos PDF.

- **`sp-sync/`** → Sincronizador de documentos desde SharePoint a Qdrant mediante embeddings y Docling.  

- **`openwebui/`** → Interfaz gráfica tipo ChatGPT, conectada al `controller`.

---

## ⚙️ Tecnologías principales

- **FastAPI** — para construir los servicios web ligeros (`controller`, `mcp-server`)
- **PostgreSQL** — almacenamiento estructurado de conversaciones
- **Redis** — cacheo de resultados rápidos
- **LiteLLM + Ollama** — proxy y backend de modelos de lenguaje
- **Qdrant** — vector database para recuperación semántica
- **Docling** — OCR y procesamiento de texto
- **Docker Compose** — orquestación de todos los servicios

---

## 💬 Funcionamiento básico

1. El usuario envía un mensaje desde Open WebUI.
2. El **Controller** lo recibe en `/chat`, lo guarda en Postgres y lo reenvía a **LiteLLM**.
3. **LiteLLM** traduce la llamada HTTP al formato de Ollama y obtiene la respuesta del modelo local.
4. El **Controller** guarda la respuesta y la devuelve al usuario.
5. (Opcional) Si el usuario ejecuta un *tool*, el **Controller** redirige la petición al **MCP Server**, que se comunica con Qdrant, Docling o Postgres.

---

## 🚀 Objetivo educativo

El propósito principal es mostrar cómo crear una **arquitectura distribuida de IA local**, combinando LLMs, bases de datos y APIs.  
Aunque el requisito original era un chat que resumiera datos, este enfoque modular permite ampliar el sistema fácilmente (por ejemplo, integrando búsqueda documental, OCR o consultas SQL automáticas).

---

## 👨‍💻 Ejemplo de uso

```bash
curl -X POST http://localhost:8100/chat \
  -H "Content-Type: application/json" \
  -d "{\"user_message\": \"Resume los datos del informe trimestral\"}"
