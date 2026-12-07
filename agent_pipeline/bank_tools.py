from dataclasses import dataclass, field
from typing import Literal
import re

from iat_agent.lambdas.lambda_type import LambdaFunction
from pydantic import BaseModel, ConfigDict, Field

from agent_pipeline.requirements import Requirements
from agent_pipeline.rule_checker import CATALOG, compare
from retrieval_pipeline.bank_retrieval import product_documents, search_documents


# Defines the model output for a turn, including the requested action and any new customer facts.
class TurnIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["compare", "search", "clarify"]
    requirements: Requirements = Field(description="Every new or corrected fact, or an empty object.")
    product_names: list[str] | None = Field(description="Named products, empty list for all, or null to retain scope.")
    replace_facilities: bool = Field(default=False, description="Replace previous facility requirements.")
    query: str | None = Field(default=None, description="Document search query for the search action.")


# Keeps the customer profile, product scope, and latest tool results for a conversation.
@dataclass
class BankSession:
    profile: Requirements = field(default_factory=Requirements)
    product_ids: list[str] | None = None
    comparison: dict | None = None
    evidence: list = field(default_factory=list)
    tools: list = field(default_factory=list)
    feedback: str | None = None
    follow_up: list[str] = field(default_factory=list)


# Normalizes a product name for lookup so differences in case and punctuation are ignored.
def product_key(name):
    return re.sub(r"[^a-z0-9]+", " ", name.casefold()).strip()


# Maps recognized product names and aliases to catalog IDs and reports unknown names.
def resolve_products(names):
    by_name = {}
    for product_id, source in CATALOG["sources"].items():
        name = source["filename"].split(" - ", 1)[1].removesuffix(".docx")
        keys = [product_id, name, name.removesuffix(" Account")]
        if product_id == "SAVINGS_06":
            keys.extend(["BSBDA", "Basic Savings Bank Deposit Account"])
        if product_id == "SAVINGS_18":
            keys.append("Regular Saving Account")
        for key in keys:
            by_name[product_key(key)] = product_id

    unknown = [name for name in names if product_key(name) not in by_name]
    if unknown:
        raise ValueError(f"Unknown fictional product: {', '.join(unknown)}")
    return list(dict.fromkeys(by_name[product_key(name)] for name in names))


# Provides the IAT graph step that validates the chat model's response.
class DecodeRequest(LambdaFunction):
    # Parses the model's JSON and passes the validated intent to the next graph node.
    def __call__(self, output):
        intent = TurnIntent.model_validate_json(output.content)
        return {"intent": intent.model_dump(exclude_unset=True)}


# Provides the IAT graph step that selects the next action for a validated turn.
class RouteRequest(LambdaFunction):
    # Returns the action label the graph uses to choose comparison, search, or clarification.
    def __call__(self, intent):
        return intent["action"]


# Provides the IAT graph tool that compares savings products against the customer's requirements.
class CompareSavingsAccounts(LambdaFunction):
    # Merges new facts into the session, resolves the product scope, and runs the rule checker on
    # retrieved evidence.
    # Stores the comparison and any follow-up questions for the response and the next turn.
    async def __call__(self, intent):
        session = self.config
        request = TurnIntent.model_validate(intent)
        updates = request.requirements.model_dump(exclude_unset=True, exclude_none=True)
        for key in ("required_facilities", "other_required_facilities"):
            if updates.get(key) and not request.replace_facilities:
                updates[key] = list(dict.fromkeys([*(getattr(session.profile, key) or []), *updates[key]]))
        profile = Requirements.model_validate({**session.profile.model_dump(), **updates})
        try:
            product_ids = session.product_ids if request.product_names is None else resolve_products(request.product_names)
        except ValueError as error:
            session.feedback = f"{error}. What is the account name in the fictional catalog?"
            return {"tool_status": "UNKNOWN_PRODUCT"}

        documents = await product_documents()
        result = compare(profile, documents, product_ids)
        session.profile = profile
        session.product_ids = product_ids
        session.comparison = result
        session.follow_up = result["questions"]
        session.tools.append("compare_savings_accounts")
        return {"tool_status": "CHECKED"}


# Provides the IAT graph tool for questions about the published product terms.
class SearchProductDocuments(LambdaFunction):
    # Searches for relevant passages and saves the evidence or a request for a more specific
    # question.
    async def __call__(self, intent, message):
        session = self.config
        session.evidence = await search_documents(intent.get("query") or message)
        if not session.evidence:
            session.feedback = "No source passages were retrieved. What product or facility should I look up?"
        session.tools.append("search_product_documents")
        return {"tool_status": "FOUND" if session.evidence else "NO_EVIDENCE"}

