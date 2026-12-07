import oracledb

from database import TABLE, connect_database
from ingestion_pipeline.config import VECTOR_DIMENSIONS


# Creates the Oracle table with the configured vector size and recognizes when the table already
# exists.
def main():
    with connect_database() as connection, connection.cursor() as cursor:
        try:
            cursor.execute(f"""
                CREATE TABLE {TABLE} (
                    id NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    document_id VARCHAR2(64 CHAR) NOT NULL,
                    section_number NUMBER(5) NOT NULL,
                    text CLOB NOT NULL,
                    preserved_original_text CLOB NOT NULL,
                    embedding VECTOR({VECTOR_DIMENSIONS}, FLOAT32) NOT NULL,
                    metadata CLOB NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    CONSTRAINT bank_product_section_uk
                        UNIQUE (document_id, section_number),
                    CONSTRAINT bank_product_metadata_json
                        CHECK (metadata IS JSON)
                )
            """)
        except oracledb.DatabaseError as exc:
            if exc.args[0].code != 955:
                raise
            cursor.execute(
                "SELECT table_name FROM user_tables WHERE table_name = :name",
                name=TABLE,
            )
            if cursor.fetchone() is None:
                raise
            print(f"{TABLE} already exists.")
        else:
            print(f"Created {TABLE}.")


if __name__ == "__main__":
    main()
