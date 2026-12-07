import unittest
from pathlib import Path
from types import SimpleNamespace

from agent_pipeline.bank_tools import DecodeRequest, TurnIntent
from agent_pipeline.requirements import Requirements
from agent_pipeline.rule_checker import compare
from ingestion_pipeline.bank_docx_parser import parse_sections
from ingestion_pipeline.config import CONFIG


# Tests eligibility, balance, facility, and citation checks against the fictional Word documents.
class RuleChecks(unittest.TestCase):
    # Parses the configured product documents once so the tests can run without Oracle.
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        source = CONFIG["ingestion"]["sources"]["savings_documents"]
        directory = root / source["directory_path"]
        excluded = source.get("exclude_paths", [])
        parser = CONFIG["parser"]["parsers_config"]["bank_docx"]
        cls.documents = [
            {**section.metadata, "text": section.content}
            for path in sorted(directory.rglob("*.docx"))
            if not path.name.startswith("~$") and path.relative_to(directory).as_posix() not in excluded
            for section in parse_sections(path, path.read_bytes(), parser)
        ]

    # Builds a customer profile and returns its comparison result for a single product.
    def product(self, product_id, **facts):
        profile = Requirements(**facts)
        return compare(profile, self.documents, [product_id])["products"][0]

    # Verifies the full catalog returns BSBDA as the only match for this zero-balance profile.
    def test_zero_balance_personal_account(self):
        profile = Requirements(
            applicant_type="individual", age=32, resident=True, holders=1, kyc="full",
            branch="urban", opening_budget=0, zero_balance_only=True, required_facilities=["debit_card"],
            has_other_savings=False, active_home_loan=False,
        )
        report = compare(profile, self.documents)
        self.assertEqual(len(report["products"]), 18)
        self.assertEqual(
            [item["id"] for item in report["products"] if item["status"] == "MATCH"],
            ["SAVINGS_06"],
        )
        self.assertFalse(any(item["status"] == "SOURCE_REVIEW" for item in report["products"]))

    # Verifies that an unknown same-bank savings account status produces a follow-up question.
    def test_missing_other_account_fact(self):
        result = compare(Requirements(
            applicant_type="individual", age=30, resident=True, holders=1, kyc="full",
            required_facilities=[],
        ), self.documents, ["SAVINGS_06"])
        self.assertEqual(result["products"][0]["status"], "NEEDS_INFO")
        self.assertIn("Does the applicant currently hold another savings account at this bank?", result["questions"])

    # Verifies that a linked fixed deposit leaves the opening deposit requirement in force.
    def test_opening_deposit_is_independent_of_fixed_deposit(self):
        product = self.product(
            "SAVINGS_01", applicant_type="individual", age=35, resident=True, holders=1,
            kyc="full", opening_budget=10000, balance_budget=0, fd_amount=180000,
            fd_term="at_least_one_year", required_facilities=[],
        )
        self.assertEqual(product["status"], "NO_MATCH")
        self.assertTrue(any("opening deposit" in c["reason"] for c in product["checks"] if c["status"] == "FAIL"))

    # Verifies that premium eligibility also checks the customer's separate banking relationship
    # value.
    def test_premium_income_is_independent_of_balance(self):
        facts = dict(applicant_type="individual", age=35, resident=True, holders=1, kyc="full",
                     opening_budget=200000, balance_budget=200000, annual_income=1000000,
                     required_facilities=[])
        self.assertEqual(self.product("SAVINGS_13", **facts)["status"], "NEEDS_INFO")
        self.assertEqual(self.product("SAVINGS_13", **facts, banking_relationship=0)["status"], "NO_MATCH")
        self.assertEqual(self.product("SAVINGS_13", **facts, banking_relationship=1500000)["status"], "MATCH")

    # Checks that the two child accounts produce different debit-card results for the same nine-
    # year-old.
    def test_young_child_debit_card(self):
        facts = dict(applicant_type="individual", age=9, resident=True, holders=1, guardian_verified=True,
                     monthly_guardian_funding=1000, guardian_card_consent=True, opening_budget=40000,
                     balance_budget=40000, required_facilities=["debit_card"])
        self.assertEqual(self.product("SAVINGS_04", **facts)["status"], "NO_MATCH")
        self.assertEqual(self.product("SAVINGS_16", **facts)["status"], "MATCH")

    # Verifies that a monthly outflow above the Small Account limit fails the comparison.
    def test_small_account_monetary_limit(self):
        product = self.product(
            "SAVINGS_07", applicant_type="individual", age=30, resident=True, holders=1,
            kyc="incomplete", has_other_accounts=False, required_facilities=[], monthly_outflow=8001,
        )
        self.assertEqual(product["status"], "NO_MATCH")

    # Checks that the branch type is requested when missing and affects the result once known.
    def test_branch_balance_differs(self):
        facts = dict(applicant_type="individual", age=35, resident=True, holders=1, kyc="full",
                     opening_budget=600, balance_budget=600, required_facilities=[])
        self.assertEqual(self.product("SAVINGS_08", **facts)["status"], "NEEDS_INFO")
        self.assertEqual(self.product("SAVINGS_08", **facts, branch="urban")["status"], "NO_MATCH")
        self.assertEqual(self.product("SAVINGS_08", **facts, branch="rural")["status"], "MATCH")

    # Checks that Regular Savings applies branch-specific amounts and uses a quarterly period for a
    # rural branch.
    def test_regular_savings_branch_period_and_opening_budget(self):
        facts = dict(applicant_type="individual", age=35, resident=True, foreign_national=False,
                     holders=1, kyc="full", opening_budget=2500, balance_budget=2500,
                     fd_amount=0, required_facilities=[])
        rural = self.product("SAVINGS_18", **facts, branch="rural")
        self.assertEqual(rural["status"], "MATCH")
        self.assertTrue(any("quarterly average balance" in check["reason"] for check in rural["checks"]))
        semi_urban = self.product("SAVINGS_18", **facts, branch="semi_urban")
        self.assertEqual(semi_urban["status"], "NO_MATCH")
        self.assertTrue(any("₹5,000" in check["reason"] for check in semi_urban["checks"]))

    # Verifies the minimum term for the linked fixed deposit alternative.
    def test_regular_savings_fixed_deposit_needs_one_year_and_one_day(self):
        facts = dict(applicant_type="individual", age=35, resident=True, foreign_national=False,
                     holders=1, kyc="full", branch="rural", opening_budget=2500, balance_budget=0,
                     fd_amount=25000, required_facilities=[])
        self.assertEqual(self.product("SAVINGS_18", **facts, fd_term="at_least_one_year")["status"], "NO_MATCH")
        self.assertEqual(self.product("SAVINGS_18", **facts, fd_term="at_least_one_year_one_day")["status"], "MATCH")

    # Checks the age and residency cutoffs, including a follow-up when nationality is unknown.
    def test_regular_savings_minor_and_foreign_residence_boundaries(self):
        facts = dict(applicant_type="individual", resident=True, holders=1, kyc="full", branch="rural",
                     opening_budget=2500, balance_budget=2500, required_facilities=["debit_card"])
        self.assertEqual(self.product("SAVINGS_18", **facts, age=10, foreign_national=False)["status"], "NO_MATCH")
        self.assertEqual(self.product("SAVINGS_18", **facts, age=11, foreign_national=False)["status"], "MATCH")
        foreign = dict(facts, age=30, foreign_national=True, foreign_resident_documents=True)
        self.assertEqual(self.product("SAVINGS_18", **foreign, india_residence_days=180)["status"], "NO_MATCH")
        self.assertEqual(self.product("SAVINGS_18", **foreign, india_residence_days=181)["status"], "MATCH")
        self.assertEqual(self.product("SAVINGS_18", **facts, age=30)["status"], "NEEDS_INFO")

    # Checks that a Hindu Undivided Family needs an adult Karta with documented authority.
    def test_regular_savings_huf_requires_adult_authorised_karta(self):
        facts = dict(applicant_type="huf", resident=True, branch="rural", kyc="full",
                     opening_budget=2500, balance_budget=2500, required_facilities=[])
        self.assertEqual(self.product("SAVINGS_18", **facts, age=17, huf_authorized=True)["status"], "NO_MATCH")
        self.assertEqual(self.product("SAVINGS_18", **facts, age=18)["status"], "NEEDS_INFO")
        self.assertEqual(self.product("SAVINGS_18", **facts, age=18, huf_authorized=True)["status"], "MATCH")

    # Verifies that a change in indexed product text sends the comparison to source review.
    def test_source_change_blocks_decision(self):
        changed = [{**row, "text": row["text"] + " Changed."} for row in self.documents]
        report = compare(Requirements(), changed, ["SAVINGS_06"])
        self.assertEqual(report["products"][0]["status"], "SOURCE_REVIEW")



# Tests how the agent decodes the model's structured intent.
class IntentChecks(unittest.TestCase):
    # Verifies that a follow-up with null product names preserves the existing comparison scope.
    def test_follow_up_keeps_null_product_scope(self):
        message = SimpleNamespace(content='{"action":"compare","requirements":{"has_other_savings":false},"product_names":null}')
        intent = DecodeRequest()(message)["intent"]
        self.assertIsNone(TurnIntent.model_validate(intent).product_names)
        self.assertEqual(intent["requirements"], {"has_other_savings": False})
