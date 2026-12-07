import os
import re

import oracledb

from ingestion_pipeline.config import CONFIG


DATABASE_NAME = CONFIG["indexer"]["vector_store"]
SETTINGS = CONFIG["databases"][DATABASE_NAME]
TABLE = SETTINGS["embeddings_table_name"]
if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", TABLE):
    raise ValueError("embeddings_table_name must be an uppercase Oracle identifier.")


# Signals an Oracle connection or index problem with a message the caller can show to the user.
class BankDatabaseError(RuntimeError):
    pass


# Gets the Oracle error code for diagnostics, falling back to the Python exception type.
def oracle_error_code(error):
    details = error.args[0] if error.args else None
    return getattr(details, "full_code", None) or type(error).__name__


# Builds Oracle connection settings from YAML and environment variables, including the password.
def connection_parameters():
    password_env = SETTINGS["password_env"]
    password = os.environ.get(password_env)
    if not password:
        raise BankDatabaseError(
            f"The server is missing {password_env}. Start it with start_server.ps1 "
            "and enter the existing Oracle password when prompted."
        )

    return {
        "user": SETTINGS["user"],
        "password": password,
        "dsn": os.environ.get(SETTINGS["dsn_env"], SETTINGS["dsn"]),
    }


# Opens an Oracle connection for scripts that create, verify, or refresh the index.
def connect_database():
    return oracledb.connect(**connection_parameters())


# Checks that Oracle can read the index and returns the number of chunks and distinct products.
def verify_index_connection():
    with connect_database() as connection, connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*), COUNT(DISTINCT document_id) FROM {TABLE}")
        chunks, products = cursor.fetchone()
    if not chunks:
        raise BankDatabaseError(f"The index {SETTINGS['user']}.{TABLE} is empty.")
    return chunks, products


if __name__ == "__main__":
    try:
        chunks, products = verify_index_connection()
    except BankDatabaseError as error:
        raise SystemExit(str(error)) from None
    except oracledb.Error as error:
        raise SystemExit(
            f"Oracle check failed for {SETTINGS['user']} ({oracle_error_code(error)}). "
            "Verify the existing password, Oracle listener, and IAT_BANK_DSN."
        ) from None
    print(f"Oracle login verified for {SETTINGS['user']}. Indexed {chunks} chunks from {products} products.")
