import re
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from iat_rag_ingestion.components.parsers.parser_processor import ParserProcessor
from iat_rag_ingestion.models.document_models import DocumentStructure, ParsedDocument


# Adapts fictional bank Word documents to the IAT ingestion SDK's parser interface.
class BankDocxParser(ParserProcessor):
    # Turns one loaded file into an IAT ParsedDocument or reports the failure with its file path.
    def _parse_document(self, raw_doc, config, logging_config=None):
        path = Path(raw_doc.metadata["path"])
        try:
            settings = config.parsers_config["bank_docx"]
            structures = parse_sections(path, raw_doc.content, settings)
            parsed = ParsedDocument(
                id=raw_doc.id, structures=structures, metadata=raw_doc.metadata,
            )
            return str(raw_doc.id), str(path), self.normalize_document(parsed, config), None
        except Exception as error:
            return str(raw_doc.id), str(path), None, error


# Reads the fictional-data label and splits the Word content into sections with citation metadata.
def parse_sections(path, content, settings):
    document = Document(BytesIO(content))
    marker = settings["fictional_marker"]
    if not marker or not marker.strip():
        raise ValueError("The fictional-data label must be nonempty.")
    if not any(
        marker in paragraph.text
        for paragraph in document.paragraphs
        if paragraph.style.name == settings["fictional_marker_style"]
    ):
        return []

    product_number = re.match(r"^(\d+) - ", path.name)
    if product_number is None or not path.stem[product_number.end():]:
        raise ValueError(f"Expected a numbered product filename: {path.name}")
    document_id = f"SAVINGS_{int(product_number[1]):02d}"
    product = path.stem[product_number.end():]
    initial_heading = settings["initial_section_title"]
    section_style = settings["section_heading_style"]
    subsection_style = settings["subsection_heading_style"]

    structures = []
    headings = [initial_heading]
    blocks = []

    # Saves the accumulated text under the current heading and clears the buffer for the next
    # section.
    def finish_section():
        content = "\n".join(blocks)
        if content.strip():
            heading = " > ".join(headings)
            structures.append(DocumentStructure(
                content=content,
                structure_type="text",
                metadata={
                    "position": len(structures),
                    "document_id": document_id,
                    "product_name": product,
                    "section_title": heading,
                    "original_filename": path.name,
                    "source_reference": f"{path.name} — {heading}",
                    "fictional": True,
                },
            ))
        blocks.clear()

    for item in document.iter_inner_content():
        if isinstance(item, Table):
            for row in item.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    blocks.append(settings["table_cell_separator"].join(cells))
            continue
        if not isinstance(item, Paragraph):
            continue
        text = item.text.strip()
        style = item.style.name
        if not text or style in settings["ignored_styles"]:
            continue
        if style in (section_style, subsection_style):
            finish_section()
            headings = [text] if style == section_style else [headings[0], text]
        else:
            blocks.append(text)

    finish_section()
    if not structures or structures[0].metadata["section_title"] != initial_heading:
        raise ValueError(f"Missing eligibility text: {path.name}")
    return structures
