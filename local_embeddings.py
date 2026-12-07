import math
import os

import httpx

from ingestion_pipeline.config import CONFIG, VECTOR_DIMENSIONS


# Calls the local Ollama embedding model for both document indexing and question search.
class LocalQwenEmbeddings:
    # Loads the Ollama endpoint, model, expected vector size, batch size, and request timeout.
    def __init__(self):
        settings = CONFIG["embeddings"]
        base_url = os.getenv(settings["base_url_env"], settings["base_url"]).rstrip("/")
        self.endpoint = base_url + "/api/embed"
        self.model = settings["model"]
        self.dimension = VECTOR_DIMENSIONS
        self.batch_size = CONFIG["indexer"]["batch_size"]
        self.timeout = settings["timeout_seconds"]
        if type(self.batch_size) is not int or self.batch_size < 1:
            raise ValueError("embeddings.batch_size must be a positive integer.")

    # Sends passages to Ollama in batches and verifies that each input has one usable vector.
    async def aembed_documents(self, texts):
        if not texts:
            return []

        if any(
            not isinstance(text, str) or not text.strip()
            for text in texts
        ):
            raise ValueError("Embedding input contains empty text.")

        vectors = []
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for start in range(0, len(texts), self.batch_size):
                batch = texts[start:start + self.batch_size]
                response = await client.post(
                    self.endpoint,
                    json={
                        "model": self.model,
                        "input": batch,
                        "truncate": False,
                    },
                )
                response.raise_for_status()
                batch_vectors = response.json()["embeddings"]
                if len(batch_vectors) != len(batch):
                    raise ValueError("Unexpected embedding count.")
                for vector in batch_vectors:
                    if len(vector) != self.dimension:
                        raise ValueError(
                            f"Expected {self.dimension}-dimensional vectors."
                        )
                    if (
                        not all(math.isfinite(value) for value in vector)
                        or not any(vector)
                    ):
                        raise ValueError("Invalid embedding vector.")

                vectors.extend(batch_vectors)

        return vectors

    # Adds the retrieval instruction to a question and returns its single search vector.
    async def aembed_query(self, question):
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Query must not be empty.")

        query = (
            "Instruct: Retrieve relevant passages that answer "
            "the question.\nQuery: " + question
        )
        return (await self.aembed_documents([query]))[0]

