import asyncio
from dataclasses import dataclass
from html import escape
from itertools import groupby
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from iat_service.iat_app import IATApp
from iat_service.models import (
    IATAppRouters, IATRequest, IATResponse, IATRouterArgs, IATServiceConfig,
)
from iat_service.router import IATRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_pipeline.bank_tools import BankSession
from agent_pipeline.rule_checker import CATALOG
from agent_pipeline.run_agent import build_agent, run_turn
from database import BankDatabaseError
from retrieval_pipeline.bank_retrieval import product_documents


# Defines the message and optional conversation ID accepted by the chat endpoint.
class ChatRequest(IATRequest):
    model_config = ConfigDict(populate_by_name=True, alias_generator=None)

    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=32)

    # Trims the incoming message and rejects submissions that contain only whitespace.
    @field_validator("message")
    @classmethod
    def nonblank(cls, message):
        if not message.strip():
            raise ValueError("Enter a message.")
        return message.strip()


# Identifies the product and section headings that the browser links to as evidence.
class Citation(BaseModel):
    label: str
    document_id: str
    sections: list[str]


# Represents one human-readable customer fact in the response.
class ProfileDetail(BaseModel):
    label: str
    value: str


# Defines the API response, including the comparison or evidence and its citations.
class ChatResponse(IATResponse):
    model_config = ConfigDict(populate_by_name=True, alias_generator=None)

    status: Literal["COMPLETE", "ERROR"]
    conversation_id: str
    answer: str
    tools: list[str]
    profile: dict = Field(default_factory=dict)
    profile_details: list[ProfileDetail] = Field(default_factory=list)
    comparison: dict | None = None
    evidence: list[dict] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


# Pairs an in-memory customer session with the IAT agent workflow built for it.
@dataclass
class Conversation:
    session: BankSession
    pipeline: object


# Manages browser conversations and coordinates each chat turn with its agent workflow.
class BankService:
    # Creates the in-memory conversation store and the lock used to serialize chat turns.
    def __init__(self):
        self.conversations = {}
        self.lock = asyncio.Lock()

    # Starts or resumes a conversation, runs the turn, and returns its structured response.
    async def chat(self, request):
        async with self.lock:
            conversation_id = request.conversation_id
            if conversation_id is None:
                session = BankSession()
                try:
                    pipeline = await build_agent(session)
                except Exception as error:
                    raise HTTPException(503, "Could not initialize the local IAT agent.") from error
                conversation_id = uuid4().hex
                conversation = Conversation(session, pipeline)
                # Bound in-memory conversation storage for the local service.
                if len(self.conversations) >= 100:
                    self.conversations.pop(next(iter(self.conversations)))
                self.conversations[conversation_id] = conversation
            else:
                conversation = self.conversations.get(conversation_id)
                if conversation is None:
                    raise HTTPException(404, "Conversation expired. Start a new comparison.")

            result = await run_turn(
                conversation.pipeline, conversation.session, request.message,
            )
            return ChatResponse(conversation_id=conversation_id, **result)


# Connects the IAT Service SDK's POST /chat route to the bank service.
class ChatRouter(IATRouter):
    # Forwards the validated API request to the configured BankService instance.
    async def __call__(self, request: ChatRequest) -> ChatResponse:
        return await self.additional_kwargs["bank_service"].chat(request)


config = IATServiceConfig(routers={
    "chat": IATAppRouters(
        label="chat",
        router_class=ChatRouter,
        router_args=IATRouterArgs(path="/chat", methods=["POST"], response_model=ChatResponse),
        additional_kwargs={"bank_service": BankService()},
    ),
})
iat_application = IATApp(
    config=config,
    router_args=list(config.routers.values()),
    middlewares=[],
    shutdown_hooks={},
    health_checks_calls={},
)
app = iat_application.app
ROOT = Path(__file__).resolve().parents[1]
# Loads indexed product passages and displays the requested sections as HTML for a citation link.
@app.get("/sources/{document_id}", response_class=HTMLResponse)
async def view_source(document_id: str, section: Annotated[list[str] | None, Query()] = None):
    source = CATALOG["sources"].get(document_id)
    if source is None:
        raise HTTPException(404, "Source document unavailable.")

    try:
        passages = await product_documents(document_id)
    except BankDatabaseError as error:
        raise HTTPException(503, str(error)) from error

    if section:
        headings = set(section)
        passages = [row for row in passages if row["section_title"] in headings]
    if not passages:
        raise HTTPException(404, "The cited sections are unavailable in the index.")

    filename = escape(source["filename"])
    document_title = escape(source["filename"].removesuffix(".docx"))
    sections = []
    # Combine neighboring passages with the same heading into one section on the source page.
    for heading, rows in groupby(passages, key=lambda row: row["section_title"]):
        text = "".join(f'<p class="passage">{escape(row["text"])}</p>' for row in rows)
        sections.append(f"<section><h2>{escape(heading)}</h2>{text}</section>")

    full_document = f'<a href="/sources/{escape(document_id)}">View all sections</a>' if section else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{document_title}</title>
<style>
  body {{ margin: 0; background: #f2f5f3; color: #162820; font: 1rem/1.6 "Segoe UI", system-ui, sans-serif; }}
  main {{ max-width: 48rem; margin: auto; padding: 2rem 1.25rem; }}
  h1 {{ line-height: 1.2; margin: 0 0 .5rem; }}
  h2 {{ margin-top: 0; font-size: 1.2rem; }}
  section {{ margin-top: 1rem; border: 1px solid #dbe5dd; border-radius: .75rem; padding: 1.25rem; background: #fff; }}
  .filename {{ color: #41574a; }}
  .passage {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
  a {{ color: #174934; text-underline-offset: 2px; }}
</style>
</head>
<body>
<main>
<h1>{document_title}</h1>
<p class="filename">{filename}</p>
{full_document}
{"".join(sections)}
</main>
</body>
</html>"""


app.mount("/ui", StaticFiles(directory=ROOT / "frontend", html=True), name="ui")
