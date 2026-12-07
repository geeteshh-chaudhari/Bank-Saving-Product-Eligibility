from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt


Facility = Literal[
    "debit_card", "mobile_banking", "internet_banking", "phone_banking",
    "cheque_book", "sweep_out", "doorstep_service", "domestic_lounge",
]


# Validates customer facts and requirements. A value of None means the employee has yet to supply
# it.
class Requirements(BaseModel):
    model_config = ConfigDict(extra="forbid")

    applicant_type: Literal["individual", "huf", "family_group", "institution", "other"] | None = None
    age: int | None = Field(default=None, ge=0, le=130, description="Primary holder or child's age. For HUF, the Karta's age.")
    resident: bool | None = Field(default=None, description="Applicant is resident. For a family group, all members are resident.")
    holders: int | None = Field(default=None, ge=1, description="Total individual account holders. Sole is 1.")
    joint_adults: bool | None = Field(default=None, description="All additional joint holders are adults.")
    woman: bool | None = Field(default=None, description="Primary holder is a woman, if stated.")
    kyc: Literal["full", "incomplete"] | None = Field(default=None, description="Ability to complete full KYC or missing accepted identity/address documents.")
    branch: Literal["urban", "semi_urban", "rural"] | None = None
    opening_budget: NonNegativeInt | None = Field(default=None, description="Maximum INR available for initial account deposit. Zero only if stated.")
    balance_budget: NonNegativeInt | None = Field(default=None, description="Maximum INR average balance the customer can maintain for the applicable assessment period.")
    zero_balance_only: bool | None = Field(default=None, description="Requires no published average balance requirement. Distinct from fee waivers or a zero opening deposit.")
    accepts_loan_balance_waiver: bool | None = Field(default=None, description="Accepts the conditional zero balance and the INR 8000 monthly fallback after loan or mandate ends.")
    fd_amount: NonNegativeInt | None = Field(default=None, description="INR available and willing to place in a qualifying linked fixed deposit. Zero if declined.")
    fd_term: Literal["under_180_days", "at_least_180_days", "at_least_one_year", "at_least_one_year_one_day"] | None = None
    required_facilities: list[Facility] | None = Field(default=None, description="All explicit must-have supported facilities. Empty only when customer states none.")
    other_required_facilities: list[str] | None = Field(default=None, description="Must-have facilities or facility conditions outside the supported list, such as free card or unrestricted mobile payments.")
    guardian_verified: bool | None = Field(default=None, description="An adult parent/legal guardian has a fully verified savings account and can provide age/relationship evidence.")
    guardian_card_consent: bool | None = None
    monthly_guardian_funding: NonNegativeInt | None = Field(default=None, description="Monthly INR standing instruction guardian can commit to for one year.")
    has_other_savings: bool | None = Field(default=None, description="Has another savings account at the fictional bank.")
    has_other_accounts: bool | None = Field(default=None, description="Has any other savings, current, fixed or recurring deposit at the fictional bank.")
    farming: bool | None = Field(default=None, description="Currently farms and can give accepted proof.")
    gig_work: bool | None = Field(default=None, description="Currently works independently and can give accepted proof.")
    family_members: int | None = Field(default=None, ge=1, description="Number of adult resident family group members.")
    family_ready: bool | None = Field(default=None, description="Members have verified individual savings accounts, permitted relationships and consent.")
    new_family_accounts: NonNegativeInt | None = Field(default=None, description="Number of additional newly opened family member accounts.")
    annual_income: NonNegativeInt | None = None
    banking_relationship: NonNegativeInt | None = Field(default=None, description="INR relationship value at the fictional bank.")
    active_home_loan: bool | None = Field(default=None, description="Eligible borrower or co-borrower on an active home loan at the fictional bank.")
    repayment_mandate: bool | None = Field(default=None, description="Loan repayment mandate can be registered from the account at activation.")
    institution_ready: bool | None = Field(default=None, description="Eligible registered nonprofit society, charitable trust or educational institution with governing authority, registration and account resolution.")
    adult_signatories: NonNegativeInt | None = Field(default=None, description="Number of adult authorised signatories who can complete full KYC.")


    peak_balance: NonNegativeInt | None = Field(default=None, description="Expected highest balance in INR.")
    yearly_credits: NonNegativeInt | None = Field(default=None, description="Expected incoming credits per financial year in INR.")
    monthly_outflow: NonNegativeInt | None = Field(default=None, description="Expected monthly withdrawals and transfers in INR.")


    foreign_national: bool | None = Field(default=None, description="Whether the applicant is a foreign national.")
    india_residence_days: NonNegativeInt | None = Field(default=None, description="Number of days a foreign-national applicant has been resident in India.")
    foreign_resident_documents: bool | None = Field(default=None, description="Applicant can supply a valid passport, visa, registration certificate, and residential permit.")
    huf_authorized: bool | None = Field(default=None, description="The adult Karta has documented authority to open and operate the HUF account.")
