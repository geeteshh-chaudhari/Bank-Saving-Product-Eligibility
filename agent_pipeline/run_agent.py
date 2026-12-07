import argparse
import asyncio
import json
import logging
import os
from pathlib import Path

import yaml
from iat_agent.interfaces.interfaces import ConfigCrate, InputCrate
from iat_agent.pipelines.pipeline import IATAgentPipeline

from agent_pipeline.bank_tools import BankSession, TurnIntent
from agent_pipeline.requirements import Requirements
from agent_pipeline.rule_checker import RULE_HEADINGS, TYPE_LABELS, inr
from database import BankDatabaseError
from ingestion_pipeline.config import CONFIG as INGESTION_CONFIG


CONFIG_PATH = Path(__file__).with_name("agent_config.yaml")
LOGGER = logging.getLogger("bank.agent")
TURN_TIMEOUT = 420
FIELD_GUIDE = "\n".join(
    f"- {name}: {definition.get('description', definition['title'])}"
    for name, definition in Requirements.model_json_schema()["properties"].items()
)
START = (
    "Who is the applicant and what account do they need? Tell me the applicant type "
    "and age if applicable, plus any opening or ongoing balance limits and must-have facilities."
)
STATUS_LABELS = {
    "MATCH": "Matches",
    "NEEDS_INFO": "Need more information",
    "NO_MATCH": "Do not match",
    "SOURCE_REVIEW": "Source needs review",
}


# Loads the graph YAML, configures the model's output schema, and binds the tools to this
# conversation.
async def build_agent(session):
    settings = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    endpoint_override = os.getenv(INGESTION_CONFIG["embeddings"]["base_url_env"])
    if endpoint_override:
        settings["llms"]["local_model"]["endpoint"] = endpoint_override.rstrip("/")
    settings["llms"]["local_model"]["model_kwargs"]["format"] = TurnIntent.model_json_schema()
    config = ConfigCrate(**settings)
    for name in ("compare_savings_accounts", "search_product_documents"):
        config.lambdas[name].config = session
    pipeline = await IATAgentPipeline.instantiate(config)
    logging.getLogger("iat-agent").setLevel(logging.WARNING)
    return pipeline


PROFILE_LABELS = {
    "resident": "Resident applicant",
    "holders": "Account holders",
    "joint_adults": "Additional holders are adults",
    "woman": "Primary holder is a woman",
    "kyc": "Identity and address verification",
    "branch": "Branch category",
    "opening_budget": "Opening deposit budget",
    "balance_budget": "Average balance budget",
    "zero_balance_only": "Requires no average balance",
    "accepts_loan_balance_waiver": "Accepts conditional loan-linked waiver",
    "fd_amount": "Linked fixed deposit budget",
    "fd_term": "Linked fixed deposit term",
    "required_facilities": "Required facilities",
    "other_required_facilities": "Other required facilities",
    "guardian_verified": "Verified adult guardian available",
    "guardian_card_consent": "Guardian consents to a debit card",
    "monthly_guardian_funding": "Monthly guardian funding",
    "has_other_savings": "Other savings account at this bank",
    "has_other_accounts": "Other bank accounts or deposits",
    "farming": "Current farming with proof",
    "gig_work": "Current independent work with proof",
    "family_ready": "Family accounts, relationship and consent confirmed",
    "banking_relationship": "Existing banking relationship value",
    "active_home_loan": "Qualifying same-bank home loan",
    "repayment_mandate": "Qualifying loan repayment mandate",
    "institution_ready": "Institutional registration and authority confirmed",
    "yearly_credits": "Expected financial-year credits",
    "monthly_outflow": "Expected monthly withdrawals and transfers",
    "india_residence_days": "Days resident in India",
    "foreign_resident_documents": "Required foreign resident documents available",
    "huf_authorized": "Karta has documented authority",
}
MONEY_FIELDS = {
    "opening_budget", "balance_budget", "fd_amount", "monthly_guardian_funding",
    "annual_income", "banking_relationship", "peak_balance", "yearly_credits", "monthly_outflow",
}
CHECK_LABELS = {
    "FAIL": "Unmet requirements",
    "NEEDS_INFO": "Needs confirmation",
    "PASS": "Requirements met",
}


# Formats known profile values as labels and readable text for the response.
def profile_details(profile):
    details = []
    for key, value in profile.model_dump(exclude_none=True).items():
        label = PROFILE_LABELS.get(key, key.replace("_", " ").capitalize())
        if key in MONEY_FIELDS:
            display = inr(value)
        elif isinstance(value, bool):
            display = "Yes" if value else "No"
        elif key == "applicant_type":
            kind = TYPE_LABELS.get(value, value)
            display = kind[0].upper() + kind[1:]
        elif key == "required_facilities":
            display = ", ".join(item.replace("_", " ") for item in value) or "None required"
        elif isinstance(value, list):
            display = ", ".join(value) or "None required"
        elif key == "branch":
            display = value.replace("_", "-").capitalize()
        else:
            display = str(value).replace("_", " ")
        details.append({"label": label, "value": display})
    return details


# Turns rule-check results into a readable summary and links checks to available citation sections.
def format_comparison(report, details):
    if not details:
        return START, []

    products = report["products"]
    lines = [
        "Comparison summary",
        f"Products reviewed — {len(products)}",
        *(f"- {label} — {sum(product['status'] == status for product in products)}"
          for status, label in STATUS_LABELS.items()),
        "",
        "Customer requirements",
        *(f"- {fact['label']} — {fact['value']}" for fact in details),
        "",
    ]
    if report["questions"]:
        lines.extend(["Follow-up questions", *(f"- {q}" for q in report["questions"]), ""])

    citations = []
    for status, label in STATUS_LABELS.items():
        group = [product for product in products if product["status"] == status]
        if not group:
            continue
        lines.append(label)
        for product in group:
            lines.append(product["name"])
            for check_status, check_label in CHECK_LABELS.items():
                checks = [check for check in product["checks"] if check["status"] == check_status]
                if checks:
                    lines.append(f"  {check_label}")
                for check in checks:
                    lines.append(f"  - {check['reason']}")
                    if check_status == "NEEDS_INFO" and check["question"]:
                        lines.append(f"    {check['question']}")

            if product["notices"]:
                lines.append("  Product conditions")
                lines.extend(f"  - {notice}" for notice in product["notices"])

            headings = list(dict.fromkeys(check["section"] for check in product["checks"]))
            if product["notices"] and status != "SOURCE_REVIEW":
                headings.extend(heading for heading in RULE_HEADINGS if heading not in headings)
            headings = [heading for heading in headings if heading in product["citations"]]
            if headings:
                source_label = f"{product['filename']} · {', '.join(headings)}"
                citations.append({
                    "label": source_label, "document_id": product["id"], "sections": headings,
                })
                lines.append(f"  Source [{source_label}]")
            lines.append("")
    return "\n".join(lines).strip(), citations

# Runs one graph turn and builds the response from the comparison, search evidence, or follow-up.
async def run_turn(pipeline, session, message):
    session.comparison = None
    session.evidence.clear()
    session.tools.clear()
    session.feedback = None
    try:
        await asyncio.wait_for(
            pipeline.lowcode_pipeline_async(
                pipeline_input=InputCrate(pipeline_placeholders={
                    "message": message,
                    "field_guide": FIELD_GUIDE,
                    "known_profile": json.dumps(session.profile.model_dump(exclude_none=True)),
                    "follow_up": " ".join(session.follow_up),
                }),
                predefined_runtime_graph_label="eligibility_graph",
            ),
            timeout=TURN_TIMEOUT,
        )
    except BankDatabaseError as error:
        return {"status": "ERROR", "answer": str(error), "tools": list(session.tools)}
    except Exception:
        LOGGER.exception("IAT agent turn failed")
        return {
            "status": "ERROR",
            "answer": "The local assistant could not finish this turn. Check Ollama and the Oracle connection, then retry.",
            "tools": list(session.tools),
        }

    facts = profile_details(session.profile)
    citations = []
    if session.comparison is not None:
        answer, citations = format_comparison(session.comparison, facts)
    elif session.evidence:
        passages = session.evidence[:3]
        answer = "Relevant source passages\n\n" + "\n\n".join(
            f"{item['section_title']}\n{item['text']}\nSource [{item['source_reference']}]" for item in passages
        )
        citations = [
            {
                "label": item["source_reference"], "document_id": item["document_id"],
                "sections": [item["section_title"]],
            }
            for item in passages
        ]
    else:
        answer = session.feedback or START
    return {
        "status": "COMPLETE", "answer": answer, "tools": list(session.tools),
        "profile": session.profile.model_dump(exclude_none=True),
        "profile_details": facts,
        "comparison": session.comparison, "evidence": list(session.evidence),
        "citations": citations,
    }


# Runs the assistant from the terminal for one message or an interactive conversation.
async def main():
    parser = argparse.ArgumentParser(description="Fictional Bank Product Eligibility assistant")
    parser.add_argument("message", nargs="?")
    args = parser.parse_args()
    session = BankSession()
    pipeline = await build_agent(session)
    if args.message:
        result = await run_turn(pipeline, session, args.message)
        print(result["answer"])
        if result["status"] == "ERROR":
            raise SystemExit(1)
        return

    print(START)
    while True:
        try:
            message = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if message.lower() == "/exit":
            return
        if message:
            print((await run_turn(pipeline, session, message))["answer"])


if __name__ == "__main__":
    asyncio.run(main())

