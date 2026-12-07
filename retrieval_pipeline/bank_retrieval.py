import json

import oracledb

from iat_common.db import OracleDB
from iat_common.models.database import IATDBConfig
from iat_rag_retrieval.models import RetrievalQueryConfig
from iat_rag_retrieval.retriever import IATRAGRetriever

from database import TABLE, BankDatabaseError, connection_parameters, oracle_error_code
from ingestion_pipeline.config import VECTOR_DIMENSIONS
from local_embeddings import LocalQwenEmbeddings


# Reads Oracle LOB values when needed and decodes JSON text into citation metadata.
def decode_metadata(value):
    if hasattr(value, "read"):
        value = value.read()
    return json.loads(value) if isinstance(value, (str, bytes)) else value


# Runs the supplied SQL through IAT Retrieval, returns passages with metadata, and closes the Oracle
# pool.
async def fetch(query, params, method):
    database = OracleDB(
        config=IATDBConfig(**connection_parameters(), min_pool_size=1, max_pool_size=2),
        auth_config=None,
    )
    try:
        query_config = RetrievalQueryConfig(
            query=query, params=params,
            id_col="CHUNK_ID", content_col="CONTENT", score_col="SCORE",
            additional_metadata_cols=["METADATA"],
            retrieval_source="bank_product_oracle",
            retrieval_method=method,
        )
        results = await IATRAGRetriever(db=database).fetch_result_single_retrieval(query_config)
        return [
            {**decode_metadata(result.result_metadata["METADATA"]), "text": result.content}
            for result in results
        ]
    except oracledb.Error as error:
        raise BankDatabaseError(
            f"Oracle retrieval failed ({oracle_error_code(error)}). "
            "Run start_server.ps1 to verify the Oracle login and index."
        ) from error
    finally:
        await database.close(force=True)


# Returns the ordered catalog or the passages for one product for its browser source page.
async def product_documents(document_id=None):
    # Preserve document order for both the catalog comparison and source viewer.
    conditions = "WHERE document_id = :document_id" if document_id is not None else ""
    params = {"document_id": document_id} if document_id is not None else {}
    return await fetch(
        f"""
        SELECT id AS CHUNK_ID, preserved_original_text AS CONTENT, 1 AS SCORE,
               metadata AS METADATA
        FROM {TABLE}
        {conditions}
        ORDER BY document_id, section_number
        """,
        params, "lexical",
    )


# Embeds the question and asks Oracle for the five passages with the highest cosine similarity.
async def search_documents(question):
    vector = await LocalQwenEmbeddings().aembed_query(question)
    return await fetch(
        f"""
        SELECT id AS CHUNK_ID, preserved_original_text AS CONTENT, metadata AS METADATA,
               1 - VECTOR_DISTANCE(
                   embedding, TO_VECTOR(:query_vector, {VECTOR_DIMENSIONS}, FLOAT32), COSINE
               ) AS SCORE
        FROM {TABLE}
        ORDER BY SCORE DESC, CHUNK_ID
        FETCH FIRST 5 ROWS ONLY
        """,
        {"query_vector": json.dumps(vector)}, "semantic",
    )
