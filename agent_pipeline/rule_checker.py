import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from agent_pipeline.requirements import Requirements


ELIGIBILITY = "Eligibility"
BALANCE = "Minimum balance requirements"
BANKING = "Additional Benefits > Banking Benefits"
ADD_ONS = "Additional Benefits > Add-On Benefits"
RULE_HEADINGS = (ELIGIBILITY, BALANCE, BANKING, ADD_ONS)
CATALOG = yaml.safe_load(Path(__file__).with_name("product_rules.yaml").read_text(encoding="utf-8-sig"))

FACILITIES = {
    "debit_card": ("debit", BANKING),
    "mobile_banking": ("mobile", BANKING),
    "internet_banking": ("internet", BANKING),
    "phone_banking": ("phone", BANKING),
    "cheque_book": ("cheque", ADD_ONS),
    "sweep_out": ("sweep", ADD_ONS),
    "doorstep_service": ("doorstep", ADD_ONS),
    "domestic_lounge": ("lounge", ADD_ONS),
}
STANDARD_FACILITIES = {"debit", "mobile", "internet", "phone", "cheque"}
TERM_ORDER = {
    "under_180_days": 0, "at_least_180_days": 1, "at_least_one_year": 2, "at_least_one_year_one_day": 3,
}
DEPOSIT_TERMS = {
    "half_year": (1, "180 days"),
    "one_year": (2, "one year"),
    "one_year_one_day": (3, "one year and one day"),
}
BRANCH_LABELS = {"urban": "urban", "semi_urban": "semi-urban", "rural": "rural"}
TYPE_LABELS = {
    "individual": "individual",
    "huf": "Hindu Undivided Family",
    "family_group": "family group",
    "institution": "institution",
}
USAGE_LABELS = {
    "peak_balance": "peak balance",
    "yearly_credits": "financial-year credits",
    "monthly_outflow": "monthly withdrawals and transfers",
}


# Formats a rupee amount for a human-readable rule explanation.
def inr(amount):
    return f"₹{amount:,}"


# Hashes the rule-bearing passages after normalizing whitespace so they can be checked against the
# reviewed copy.
def source_fingerprint(documents):
    clauses = [
        (row["section_title"], " ".join(row["text"].split()))
        for row in documents if row["section_title"] in RULE_HEADINGS
    ]
    return hashlib.sha256(json.dumps(clauses, ensure_ascii=False).encode("utf-8")).hexdigest()


# Collects the outcome, reason, source section, and optional follow-up for each product condition.
class RuleChecks:
    # Creates an empty list of checks for the current product.
    def __init__(self):
        self.items = []

    # Records a condition as passed, failed, or needing information when its value is unknown.
    def add(self, condition, reason, heading=ELIGIBILITY, question=None):
        status = "NEEDS_INFO" if condition is None else ("PASS" if condition else "FAIL")
        self.items.append({"status": status, "reason": reason, "section": heading, "question": question})

    # Checks a minimum value while keeping an unknown customer value available for a follow-up.
    def minimum(self, value, minimum, reason, heading, question):
        self.add(None if value is None else value >= minimum, reason, heading, question)


# Applies Regular Savings conditions for minors, foreign nationals, and authorized HUF
# representatives.
def check_regular_eligibility(p, checks):
    if p.applicant_type == "huf":
        checks.add(p.huf_authorized, "The Karta must have documented authority to open and run the account.",
                   question="Does the adult Karta have documented authority to open and operate the account?")
        return
    if p.applicant_type != "individual":
        return

    if p.age is not None and p.age < 18:
        checks.add(
            None if p.holders is None else p.holders == 1,
            "A self-operated minor account must have a sole holder.",
            question="Will the minor be the sole holder?",
        )

    if p.foreign_national is None:
        checks.add(None, "Foreign-national applicants have additional residence and document conditions.",
                   question="Is the applicant a foreign national?")
    elif p.foreign_national:
        checks.minimum(p.age, 18, "A foreign-national applicant must be an adult.", ELIGIBILITY,
                       "What is the applicant's age?")
        checks.minimum(p.india_residence_days, 181, "A foreign-national applicant must have been resident in India for more than 180 days.",
                       ELIGIBILITY, "How many days has the applicant been resident in India?")
        checks.add(p.foreign_resident_documents, "A valid passport, visa, registration certificate, and residential permit are required.",
                   question="Can the applicant provide the passport, visa, registration certificate and residential permit?")


# Checks whether the applicant meets the product's eligibility conditions and whether further checks
# apply.
def check_eligibility(p, rule, checks):
    types = ", ".join(TYPE_LABELS[kind] for kind in rule["types"])
    checks.add(
        None if p.applicant_type is None else p.applicant_type in rule["types"],
        f"Applicant type must be {types}.",
        question="Is the applicant an individual, a Hindu Undivided Family, a family group, or an institution?",
    )
    if p.applicant_type is not None and p.applicant_type not in rule["types"]:
        return False

    if "institution" not in rule:
        checks.add(p.resident, "Resident status is required.", question="Is the applicant resident? For a family group, are all members resident?")
        age_question = "What is the primary holder’s age? For a child account use the child’s age, and for a HUF use the Karta’s age."
        lower = 18 if rule.get("regular_savings") and p.applicant_type == "huf" else rule.get("min_age", 0)
        upper = rule.get("max_age")
        if upper is None:
            age_text = f"Minimum age is {lower}."
        elif lower == 0:
            age_text = f"The child must be under {upper + 1}."
        else:
            age_text = f"Age must be {lower} to {upper}, inclusive."
        matches_age = None if p.age is None else p.age >= lower and (upper is None or p.age <= upper)
        checks.add(matches_age, age_text, question=age_question)

    if p.applicant_type == "individual":
        maximum = rule.get("max_holders")
        if maximum is not None:
            checks.add(
                None if p.holders is None else p.holders <= maximum,
                "Only one holder is allowed." if maximum == 1 else f"Up to {maximum} total holders are allowed.",
                question="Will the account be sole or joint, and how many holders will it have?",
            )
            if p.holders and 1 < p.holders <= maximum:
                checks.add(p.joint_adults, "All additional holders must be adults.", question="Are all additional holders adults?")
        elif p.holders is None or p.holders > 1:
            checks.add(None, "The cited terms do not specify joint ownership for this loan-linked product.",
                       question="Is sole ownership acceptable? Joint ownership would need product confirmation.")

    if rule.get("small_kyc"):
        checks.add(
            None if p.kyc is None else p.kyc == "incomplete",
            "This product is for applicants without complete accepted identity or address KYC.",
            question="Can the applicant complete full identity and address KYC, or are accepted documents missing?",
        )
    elif not any(key in rule for key in ("guardian_funding", "family", "institution")):
        checks.add(
            None if p.kyc is None else p.kyc == "full",
            "Full identity and address verification is required.",
            question="Can the applicant complete full identity and address KYC, or are accepted documents missing?",
        )

    for flag, value, reason, question in (
        ("woman", p.woman, "The primary holder must be a woman.", "Is the primary holder a woman?"),
        ("farming", p.farming, "Current farming activity and accepted proof are required.", "Does the applicant farm and have accepted proof?"),
        ("gig_work", p.gig_work, "Current independent work and accepted proof are required.", "Does the applicant work independently and have accepted proof?"),
        ("family", p.family_ready, "Members need verified separate accounts, a permitted relationship, and consent.", "Do all group members have verified personal accounts, a permitted relationship, and consent to join?"),
        ("institution", p.institution_ready, "The institution must be an eligible registered entity with authority and a resolution to open the account.", "Is it a registered nonprofit society, charitable trust, or educational institution with authority and a resolution to open the account?"),
        ("home_loan", p.active_home_loan, "An eligible borrower or co-borrower on an active same-bank home loan is required.", "Is the primary holder an approved borrower or co-borrower on an active home loan at the fictional bank?"),
        ("home_loan", p.repayment_mandate, "A qualifying repayment mandate is required for the zero-balance option.", "Can a repayment mandate be registered from this account at activation?"),
    ):
        if rule.get(flag):
            checks.add(value, reason, question=question)

    if rule.get("no_other_savings"):
        conflict = p.has_other_savings
        if conflict is None and p.has_other_accounts is False:
            conflict = False
        checks.add(
            None if conflict is None else not conflict,
            "Any other savings account at this bank must be closed first.",
            question="Does the applicant currently hold another savings account at this bank?",
        )
    if rule.get("no_other_accounts"):
        conflict = True if p.has_other_savings is True else p.has_other_accounts
        checks.add(
            None if conflict is None else not conflict,
            "Other savings, current, fixed or recurring deposit accounts at this bank are excluded.",
            question="Does the applicant hold any other savings, current, fixed or recurring deposit at this bank?",
        )
    if threshold := rule.get("guardian_funding"):
        checks.add(p.guardian_verified, "An adult verified guardian with a verified savings account and supporting evidence is required.",
                   question="Can an adult parent or guardian with a verified savings account provide age and relationship evidence?")
        checks.minimum(p.monthly_guardian_funding, threshold,
                       f"The guardian must commit to {inr(threshold)} monthly for one year.", BALANCE,
                       "How much can the guardian commit each month for one year?")
    if rule.get("family"):
        checks.add(
            None if p.family_members is None else 2 <= p.family_members <= 5,
            "Two to five adult resident family members are required.",
            question="How many adult resident family members will be in the group?",
        )
    if rule.get("platinum"):
        income_pass = p.annual_income is not None and p.annual_income >= 1200000
        relationship_pass = p.banking_relationship is not None and p.banking_relationship >= 1500000
        confirmed = income_pass or relationship_pass
        checks.add(
            None if not confirmed and (p.annual_income is None or p.banking_relationship is None) else confirmed,
            "Annual income of ₹12,00,000 or a banking relationship of ₹15,00,000 is required.",
            question="Does annual income reach ₹12,00,000 or does the existing banking relationship reach ₹15,00,000?",
        )
    if rule.get("institution"):
        checks.minimum(p.adult_signatories, 2, "At least two adult authorised signatories completing KYC are required.",
                       ELIGIBILITY, "How many authorised adult signatories can complete full KYC?")
    if rule.get("regular_savings"):
        check_regular_eligibility(p, checks)
    return True


# Selects the configured amount for the branch or returns None when a required branch type is
# unknown.
def amount_by_branch(amount, branch):
    if isinstance(amount, int):
        return amount
    if branch is None:
        return None
    if isinstance(amount, dict):
        return amount[branch]
    return amount[0] if branch == "urban" else amount[1]


# Formats branch-specific amounts and any applicable balance periods for the product explanation.
def branch_amounts(amounts, periods=None):
    if isinstance(amounts, dict):
        terms = []
        for branch, amount in amounts.items():
            period = f" ({periods[branch]})" if isinstance(periods, dict) else ""
            terms.append(f"{inr(amount)}{period} for {BRANCH_LABELS[branch]} branches")
        return ", ".join(terms[:-1]) + f" and {terms[-1]}"
    urban, other = amounts
    return f"{inr(urban)} for urban branches and {inr(other)} for semi-urban or rural branches"


# Checks the opening deposit and ongoing balance separately, including qualifying waivers and
# deposit alternatives.
def check_balance(p, rule, checks):
    branch_question = "Is the intended branch urban, semi-urban, or rural?"
    opening = amount_by_branch(rule["opening"], p.branch)
    if rule.get("family"):
        if p.new_family_accounts is not None:
            opening += 1000 * p.new_family_accounts
        elif p.opening_budget is None or p.opening_budget >= opening:
            checks.add(None, "Family opening deposit is ₹9,000 plus ₹1,000 for every new additional account.", BALANCE,
                       "How many additional family members need a newly opened savings account?")
            opening = None
    if opening is None and not rule.get("family"):
        checks.add(None, f"The opening deposit is {branch_amounts(rule['opening'])}.",
                   BALANCE, branch_question)
    elif opening is not None and opening > 0:
        opening_reason = f"The required opening deposit is {inr(opening)}."
        if p.opening_budget is not None:
            opening_reason += f" The stated opening budget is {inr(p.opening_budget)}."
        checks.minimum(p.opening_budget, opening, opening_reason, BALANCE,
                       "What is the maximum amount available for the opening deposit?")
    elif opening == 0:
        condition = " with a qualifying loan mandate" if rule.get("home_loan") else ""
        checks.add(True, f"No opening deposit is required{condition}.", BALANCE)

    amount = amount_by_branch(rule["balance"], p.branch)
    periods = rule.get("period")
    period = periods.get(p.branch) if isinstance(periods, dict) else periods
    if p.zero_balance_only and rule["balance"] != 0:
        if amount is None:
            target = branch_amounts(rule["balance"], periods)
            if period:
                target += f" ({period})"
        else:
            target = f"{inr(amount)} ({period})"
        checks.add(False, f"The customer requires zero average balance. This product publishes an average-balance target of {target}.", BALANCE)
        return
    if rule.get("home_loan"):
        checks.add(
            p.accepts_loan_balance_waiver,
            "Zero balance is conditional on the active loan and mandate. The fallback is ₹8,000 monthly.",
            BALANCE, "Is a conditional zero balance acceptable, with an ₹8,000 monthly fallback after the loan or mandate ends?",
        )
        return
    if amount is None:
        average = f"{period} average" if period else "average"
        checks.add(None, f"The {average} balance is {branch_amounts(rule['balance'], periods)}.",
                   BALANCE, branch_question)
        return
    if amount == 0:
        checks.add(True, "There is no average balance requirement.", BALANCE)
        return

    reason = f"The required {period} average balance is {inr(amount)}."
    if p.balance_budget is not None:
        reason += f" The stated average-balance budget is {inr(p.balance_budget)}."
    if p.balance_budget is not None and p.balance_budget >= amount:
        checks.add(True, reason, BALANCE)
        return
    if "waive_fee_age" in rule and p.age is not None and p.age >= rule["waive_fee_age"]:
        checks.add(True, f"{reason} The non-maintenance fee is waived at age {rule['waive_fee_age']} or above.", BALANCE)
        return
    question = "What average balance can the customer maintain over the applicable assessment period?"
    if "fd" in rule:
        fd = rule["fd"]
        fd_amount, fd_term = fd[p.branch] if isinstance(fd, dict) else fd
        term_required, term_label = DEPOSIT_TERMS[fd_term]
        fd_reason = f" A qualifying linked fixed deposit of {inr(fd_amount)} for at least {term_label} can substitute."
        if p.fd_amount is None or p.fd_amount >= fd_amount:
            if p.fd_amount is not None and p.fd_term is not None and TERM_ORDER[p.fd_term] >= term_required:
                checks.add(True, reason + fd_reason, BALANCE)
                return
            if p.fd_amount is None or p.fd_term is None:
                checks.add(None, reason + fd_reason, BALANCE,
                           f"Can the customer maintain the applicable average balance or link a fixed deposit of {inr(fd_amount)} for at least {term_label}?")
                return
        reason += fd_reason
    checks.minimum(p.balance_budget, amount, reason, BALANCE, question)


# Checks required facilities, child-card conditions, and any product usage limits supplied by the
# customer.
def check_facilities(p, rule, checks):
    if p.required_facilities is None and p.other_required_facilities is None:
        checks.add(None, "Facility requirements are missing.", BANKING,
                   "Which facilities are essential, or are there no must-have facilities?")
    for facility in dict.fromkeys(p.required_facilities or []):
        key, heading = FACILITIES[facility]
        label = facility.replace("_", " ")
        if key == "debit" and "child_card_age" in rule:
            age = rule["child_card_age"]
            checks.minimum(p.age, age, f"A child debit card requires age {age} or above.", ELIGIBILITY,
                           "How old is the child who needs a debit card?")
            if p.age is None or p.age >= age:
                checks.add(p.guardian_card_consent, "The child’s debit card requires guardian consent.", ELIGIBILITY,
                           "Will the guardian consent to the child having a debit card?")
            continue
        allowed = rule.get(key, True if key in STANDARD_FACILITIES else None)
        if allowed is None:
            checks.add(None, f"The indexed terms do not confirm {label}.", heading)
        else:
            verb = "supports" if allowed else "does not provide"
            checks.add(allowed, f"The product {verb} {label}.", heading)
    for facility in p.other_required_facilities or []:
        checks.add(None, f"The rule catalog does not verify this facility requirement: {facility}.", BANKING)

    for key, maximum in rule.get("maximums", {}).items():
        value = getattr(p, key)
        if value is not None:
            checks.add(value <= maximum, f"The limit for {USAGE_LABELS[key]} is {inr(maximum)}.", BALANCE)


# Verifies indexed product terms against the reviewed fingerprints before applying the catalog
# rules.
# Returns each product's outcome, checks, and citations, along with up to three prioritized follow-
# up questions.
def compare(requirements, documents, product_ids=None):
    grouped = defaultdict(list)
    for row in documents:
        grouped[row["document_id"]].append(row)
    ids = list(dict.fromkeys(product_ids or CATALOG["products"]))
    invalid = set(ids) - CATALOG["products"].keys()
    if invalid:
        raise ValueError(f"Unknown fictional product IDs: {', '.join(sorted(invalid))}")

    results = []
    questions = Counter()
    for product_id in ids:
        rule = CATALOG["products"][product_id]
        evidence = grouped[product_id]
        filename = CATALOG["sources"][product_id]["filename"]
        name = filename.split(" - ", 1)[1].removesuffix(".docx")
        sources = {row["section_title"]: row["source_reference"] for row in evidence}
        if source_fingerprint(evidence) != CATALOG["sources"][product_id]["fingerprint"]:
            results.append({
                "id": product_id, "name": name, "filename": filename, "status": "SOURCE_REVIEW",
                "checks": [], "notices": ["Indexed conditions are missing or differ from the reviewed rules."],
                "citations": sources,
            })
            continue

        checks = RuleChecks()
        if check_eligibility(requirements, rule, checks):
            check_balance(requirements, rule, checks)
            check_facilities(requirements, rule, checks)

        statuses = {check["status"] for check in checks.items}
        status = "NO_MATCH" if "FAIL" in statuses else ("NEEDS_INFO" if "NEEDS_INFO" in statuses else "MATCH")
        if status == "NEEDS_INFO":
            questions.update({
                check["question"] for check in checks.items
                if check["status"] == "NEEDS_INFO" and check["question"]
            })
        results.append({
            "id": product_id, "name": name, "filename": filename, "status": status,
            "checks": checks.items, "notices": rule.get("notices", []) if status != "NO_MATCH" else [],
            "citations": sources,
        })
    # Ask first about facts that could resolve the most pending products, then sort ties
    # alphabetically.
    ordered_questions = sorted(questions, key=lambda question: (-questions[question], question))
    return {"products": results, "questions": ordered_questions[:3]}
