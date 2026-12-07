from pathlib import Path

import yaml


CONFIG_PATH = Path(__file__).with_name("ingestion_config.yaml")
CONFIG = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8-sig"))

VECTOR_DIMENSIONS = CONFIG["embeddings"]["dimensions"]
if type(VECTOR_DIMENSIONS) is not int or VECTOR_DIMENSIONS < 1:
    raise ValueError("embeddings.dimensions must be a positive integer.")

