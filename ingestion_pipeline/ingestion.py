import argparse
import asyncio
import json
from array import array
from collections import Counter
from copy import deepcopy
from pathlib import Path

import oracledb
from iat_rag_ingestion.components.indexers.base import BaseIndexer
from iat_rag_ingestion.components.loaders.method.local_loader import LocalStorageLoader
from iat_rag_ingestion.config.config_manager import AppConfig, ConfigManager
from iat_rag_ingestion.core.core import IATIngestionPipeline
from iat_rag_ingestion.utils.pipeline_checkpointer import (
    DocumentPipelineStage, PipelineCheckpointer, PipelineStatus,
)
from iat_rag_ingestion.utils.logging_utils import setup_logging
from pydantic import SecretStr, model_validator

from database import DATABASE_NAME, TABLE, connect_database, connection_parameters
from ingestion_pipeline.bank_docx_parser import BankDocxParser
from ingestion_pipeline.config import CONFIG
from local_embeddings import LocalQwenEmbeddings


ROOT = Path(__file__).resolve().parents[1]
SOURCE_NAME = "savings_documents"


# Allows the ingestion check to validate pipeline settings without opening an Oracle connection.
class CheckConfig(AppConfig):
    # Overrides the SDK database validation hook for check-only mode.
    @model_validator(mode="after")
    def validate_and_register_db(self):
        # The SDK normally opens an Oracle connection while validating its config.
        return self


# Extends the IAT local file loader with the rules and batch settings for the bank catalog.
class BankLocalStorageLoader(LocalStorageLoader):
    # Returns the configured source files in order, skipping temporary Word files and configured
    # exclusions.
    async def list_documents(self):
        excluded = CONFIG["ingestion"]["sources"][SOURCE_NAME].get("exclude_paths", [])
        return sorted(
            path for path in await super().list_documents()
            if not path.name.startswith("~$")
            and path.relative_to(self.directory_path).as_posix() not in excluded
        )

    # Hands file loading to the SDK with the batch size configured for this source.
    async def process_files_batch(self, doc_queue, semaphore, checkpointer=None):
        await super().process_files_batch(
            doc_queue, semaphore, batch_size=self.config.batch_size, checkpointer=checkpointer,
        )


# Collects chunks from IAT, then embeds and publishes the validated corpus to Oracle.
class BankOracleIndexer(BaseIndexer):
    # Sets up the indexer and its in-memory buffer for chunks from the pipeline.
    def __init__(self):
        super().__init__()
        self.chunks = []

    # Receives chunk batches from the IAT queue until the end-of-stream marker arrives.
    async def process_chunks_batch(self, chunker_queue, checkpointer=None):
        # Buffer SDK batches so a parser or chunker failure cannot publish a partial corpus.
        while True:
            batch = await chunker_queue.get()
            chunker_queue.task_done()
            if batch is None:
                return
            self.chunks.extend(batch)

    # Builds embedding inputs and citation metadata, then stores the original passages and vectors.
    async def index(self, chunks):
        if CONFIG["indexer"]["vector_precision"] != "float32":
            raise ValueError("The bank vector table requires indexer.vector_precision: float32.")
        rows = []
        texts = []
        for chunk in chunks:
            metadata = {
                key: chunk.metadata[key]
                for key in (
                    "document_id", "product_name", "section_title",
                    "original_filename", "source_reference", "fictional",
                )
            }
            number = chunk.metadata["chunk_number"]
            metadata["section_number"] = number
            text = "\n".join((metadata["product_name"], metadata["section_title"], chunk.text))
            texts.append(text)
            rows.append((
                metadata["document_id"], number, text, chunk.text,
                json.dumps(metadata, ensure_ascii=False),
            ))

        embeddings = await LocalQwenEmbeddings().aembed_documents(texts)
        store_chunks(rows, embeddings)

    # Implements the SDK cleanup hook. Chunk collection opens no persistent resources.
    async def cleanup(self):
        # No persistent resources are opened while collecting chunks.
        pass


# Configures the bank loader, parser, and indexer within the IAT ingestion pipeline.
class BankIngestionPipeline(IATIngestionPipeline):
    # Reads the chosen source settings, installs the bank loader, and returns the pipeline for
    # chaining.
    def with_loader(self, source_name=SOURCE_NAME):
        self._source_config = self.config_manager.get_source_config(source_name)
        self._loader = BankLocalStorageLoader(self._source_config)
        return self

    # Installs the bank Word parser with the SDK parser, validator, source, and logging settings.
    def with_parser(self):
        self._parser = BankDocxParser(
            self.config_manager.parser_config,
            self.config_manager.validator_config,
            self._source_config,
            self.config_manager.logging_config,
        )
        return self

    # Installs the Oracle indexer that buffers chunks for validation before publishing.
    def with_indexer(self):
        self._indexer = BankOracleIndexer()
        return self


# Resolves the document directory and supplies Oracle credentials for a full ingestion run.
def make_config_manager(check_only):
    config = deepcopy(CONFIG)
    source = config["ingestion"]["sources"][SOURCE_NAME]
    source["directory_path"] = str((ROOT / source["directory_path"]).resolve())
    if check_only:
        return ConfigManager.from_app_config(CheckConfig(**config))

    credentials = connection_parameters()
    credentials["password"] = SecretStr(credentials["password"])
    config["databases"][DATABASE_NAME].update(credentials)
    return ConfigManager.from_dict(config)


# Checks that parsing and chunking completed, counts agree, and product IDs are unique.
def validate_chunks(checkpointer, chunks):
    counts = Counter(chunk.id for chunk in chunks)
    skipped = []
    for path, state in checkpointer.document_states.items():
        parsed = state.stage_states.get(DocumentPipelineStage.PARSING)
        chunked = state.stage_states.get(DocumentPipelineStage.CHUNKING)
        if not parsed or parsed.status != PipelineStatus.COMPLETED:
            raise RuntimeError(f"IAT could not load or parse {path}. See the SDK logs.")
        if parsed.metadata["structure_count"] == 0:
            skipped.append(Path(path).name)
            continue
        if (
            not chunked
            or chunked.status != PipelineStatus.COMPLETED
            or chunked.metadata["failed_structures"]
            or not counts[path]
            or counts[path] != chunked.metadata["chunk_count"]
        ):
            raise RuntimeError(f"IAT could not chunk all sections of {path}. See the SDK logs.")

    if not chunks:
        raise RuntimeError("No explicitly fictional DOCX sources were found.")
    products = {chunk.metadata["document_id"] for chunk in chunks}
    if len(products) != len(counts):
        raise ValueError("Duplicate product ID in the fictional DOCX sources.")
    return len(products), sorted(skipped)


# Replaces the index rows in one Oracle transaction after pairing each passage with its vector.
def store_chunks(rows, embeddings):
    values = [
        (doc, number, text, original, array("f", vector), metadata)
        for (doc, number, text, original, metadata), vector in zip(rows, embeddings, strict=True)
    ]
    with connect_database() as connection, connection.cursor() as cursor:
        cursor.execute(f"LOCK TABLE {TABLE} IN EXCLUSIVE MODE")
        cursor.execute(f"DELETE FROM {TABLE}")
        cursor.setinputsizes(
            None, None, oracledb.DB_TYPE_CLOB, oracledb.DB_TYPE_CLOB,
            oracledb.DB_TYPE_VECTOR, oracledb.DB_TYPE_CLOB,
        )
        cursor.executemany(
            f"""
            INSERT INTO {TABLE} (
                document_id, section_number, text, preserved_original_text,
                embedding, metadata
            ) VALUES (:1, :2, :3, :4, :5, :6)
            """,
            values,
        )
        connection.commit()


# Runs the IAT pipeline, validates its output, and indexes it when check-only mode is off.
async def ingest(config, check_only):
    toolkit = await (
        BankIngestionPipeline(config_manager=config)
        .with_loader()
        .with_parser()
        .with_chunker()
        .with_indexer()
        .build()
    )
    setup_logging(config.logging_config)
    toolkit.checkpointer = PipelineCheckpointer(retain_finalized_documents=True)
    await toolkit.process_documents_in_batches()
    chunks = toolkit.indexer.chunks
    document_count, skipped = validate_chunks(toolkit.checkpointer, chunks)
    for filename in skipped:
        print(f"Skipped source without a fictional-data label: {filename}")
    print(f"IAT processed {len(chunks)} chunks across {document_count} fictional products.")
    if not check_only:
        await toolkit.indexer.index(chunks)
        print(f"Stored {len(chunks)} embeddings in {TABLE}.")


# Reads the command-line options and starts either the ingestion check or the full index refresh.
def main():
    parser = argparse.ArgumentParser(description="Index fictional savings DOCX files with IAT.")
    parser.add_argument(
        "--check", action="store_true",
        help="Run IAT loading, parsing, and chunking without calling Ollama or Oracle.",
    )
    args = parser.parse_args()
    asyncio.run(ingest(make_config_manager(args.check), args.check))


if __name__ == "__main__":
    main()

