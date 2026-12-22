"""BGE-M3 text embeddings through Ollama."""

import requests

MODEL = "bge-m3"
OLLAMA_URL = "http://localhost:11434/api/embed"


def embed_text(text):
    response = requests.post(
        OLLAMA_URL,
        json={"model": MODEL, "input": text},
        timeout=120,
    )
    response.raise_for_status()
    return response.json()["embeddings"][0]
