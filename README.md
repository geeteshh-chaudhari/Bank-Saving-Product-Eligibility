# Bank Product Eligibility

The ingestion service uses IAT RAG Ingestion SDK 3.0.6 to load fictional savings account terms from `Dummy_Savings_Account_RAG_Documents` into Oracle `FREEPDB1`. It uses the IT Support project's Ollama model `qwen3-embedding:0.6b` and stores 1,024-dimensional Float32 vectors. The reference chat model is `qwen3:4b`.

## Connect to the existing Oracle schema

The project uses the existing `BANK_PRODUCT_ELIGIBILITY` account in `FREEPDB1`. From this folder, load its current password into your PowerShell session, then check the table.

```powershell
$env:IAT_BANK_PASSWORD = [pscredential]::new('BANK_PRODUCT_ELIGIBILITY', (Read-Host 'Existing Oracle password' -AsSecureString)).GetNetworkCredential().Password
& '.venv/Scripts/python.exe' -m create_ingestion_table
```

The IAT source, queues, parser, chunker, indexer, logging, and Oracle and Ollama settings are in [ingestion_config.yaml](ingestion_pipeline/ingestion_config.yaml). The default DSN is `localhost:1521/FREEPDB1`. Set `IAT_BANK_DSN` to override it. The embedding client uses `http://localhost:11434` unless `OLLAMA_URL` is set. Changing embedding dimensions requires a table migration.

For a fresh Oracle installation where this schema is absent, an administrator can provision it with `sqlplus -L '/ as sysdba' '@database.sql'` before running the commands above. Use letters, digits, and underscores for the SQL*Plus setup prompt.

The local Oracle instance registered FREEPDB1 after its running listener address was pointed to 127.0.0.1. This was a memory-only change. If a restart brings back ORA-12514, check FREEPDB1 registration before running ingestion.

## Ingest and refresh the corpus

```powershell
& '.venv/Scripts/python.exe' -m ingestion_pipeline.ingestion --check
& '.venv/Scripts/python.exe' -m ingestion_pipeline.ingestion
```

The check runs the IAT loader, Word parser, and recursive chunker without connecting to Ollama or Oracle. The ingestion command checks that all eligible sources finished loading, parsing, and chunking. The bank indexer then generates embeddings with local Ollama and rebuilds the dedicated `BANK_PRODUCT_EMBEDDINGS` table in one transaction. Each indexed section retains the product ID, original filename, section heading, original text, and a citation reference. Section numbers record chunk order within each document. The YAML parser.parsers_config.bank_docx block sets the Word styles and fictional-data label. The chunking.strategies.text block sets the size and overlap in characters. Sections are grouped by heading, and long sections are split into chunks that share the same heading citation.

The corpus contains 18 fictional product documents. The reviewed Regular Savings Account fixture lives under `Dummy_Savings_Account_RAG_Documents/reviewed`. The ingestion configuration excludes the original real-bank source at the root of that folder. The database contains product documentation only.


## Run the assistant

Keep Ollama running with `qwen3:4b` and `qwen3-embedding:0.6b` installed. From this folder, launch the service and enter the existing `BANK_PRODUCT_ELIGIBILITY` password at the hidden prompt. The launcher verifies Oracle login and the index before starting Uvicorn.

```powershell
.\start_server.ps1
```

You can also set `IAT_BANK_PASSWORD` in your current terminal and launch Uvicorn directly.

```powershell
& '.venv/Scripts/python.exe' -m uvicorn service_pipeline.app:app --host 127.0.0.1 --port 8001
```

Open [the local comparison interface](http://127.0.0.1:8001/ui/) and select a fictional example or type the customer's requirements. The UI keeps the conversation ID for follow-up questions. Start a new comparison for a different fictional customer. Service conversations are held in memory.

The CLI uses the same IAT agent and tools.

```powershell
& '.venv/Scripts/python.exe' -m agent_pipeline.run_agent
```

The [agent YAML](agent_pipeline/agent_config.yaml) configures the `qwen3:4b` intent model and IAT workflow. The model emits schema-constrained JSON, and the workflow routes the validated intent to the appropriate tool. The agent captures explicit customer requirements and calls tools for comparisons and source questions. IAT Retrieval reads Oracle for both operations. Comparisons check the full catalog, or the explicitly named products, using [the reviewed fictional rules](agent_pipeline/product_rules.yaml). Source questions use vector similarity.

The rule checker reports a match, a mismatch, or missing information and supplies citations to the source filename and section. It requests review if a rule's indexed source passages differ from the reviewed text. Review the rule and its source fingerprint together when changing product terms or chunk boundaries. The checker covers the facility types listed in its tool schema. A custom facility requirement needs document review before the checker can confirm a match.

## Run the rule checks

```powershell
& '.venv/Scripts/python.exe' -m unittest discover -s tests -v
```

