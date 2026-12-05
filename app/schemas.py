from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class RealtimeTransactionEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=160)
    account_id: str = Field(min_length=1, max_length=120)
    external_reference: str | None = Field(default=None, max_length=160)
    event_type: Literal[
        "incoming_transfer",
        "outgoing_transfer",
        "merchant_payment",
        "refund",
        "reversal",
        "adjustment",
    ]
    direction: Literal["income", "expense"]
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    currency: Literal["USD", "KHR"]
    occurred_at: datetime
    description: str = Field(min_length=1, max_length=500)
    sender: str | None = Field(default=None, max_length=160)
    category: str | None = Field(default=None, max_length=80)

    @field_validator("event_id", "account_id")
    @classmethod
    def identifiers_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Identifier must not be blank")
        return value

    @field_validator("external_reference")
    @classmethod
    def reference_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value


class TransactionIn(BaseModel):
    transaction_id: str = Field(min_length=3, max_length=120)
    reference_number: str | None = Field(default=None, max_length=120)
    account_id: str | None = Field(default=None, max_length=120)
    direction: Literal["income", "expense"]
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    currency: Literal["USD", "KHR"] = "USD"
    occurred_at: datetime = Field(
        validation_alias=AliasChoices("occurred_at", "transaction_date")
    )
    occurred_at_precision: Literal["date", "minute", "second"] | None = None
    description: str = Field(default="ABA transaction", max_length=10000)
    original_description: str | None = Field(default=None, max_length=10000)
    counterparty: str | None = Field(default=None, max_length=160)
    category: str | None = Field(default=None, max_length=80)
    source: Literal["aba_statement", "authorized_api", "manual"] = "manual"
    statement_id: str | None = Field(default=None, max_length=120)
    balance_after: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    verification_status: Literal[
        "unverified", "reviewed", "statement_confirmed"
    ] = "unverified"
    is_internal_transfer: bool = False
    classification_confidence: Decimal | None = Field(default=None, ge=0, le=1)
    classification_reason: str | None = Field(default=None, max_length=250)
    source_confidence: Decimal = Field(default=Decimal("1"), ge=0, le=1)
    needs_manual_review: bool = False

    @field_validator("transaction_id")
    @classmethod
    def transaction_id_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("transaction_id must not be blank")
        return value

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    transaction_id: str
    direction: str
    amount: Decimal
    currency: str
    occurred_at: datetime
    description: str
    counterparty: str | None = None
    category: str
    source: str


class ConfirmImportIn(BaseModel):
    transactions: list[TransactionIn] = Field(min_length=1, max_length=1000)
    account_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("account_id")
    @classmethod
    def account_id_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("account_id must not be blank")
        return value


class TransactionPatch(BaseModel):
    description: str | None = Field(default=None, min_length=1, max_length=2000)
    category: str | None = Field(default=None, min_length=1, max_length=80)
    is_internal_transfer: bool | None = None
    verification_status: Literal["unverified", "reviewed", "statement_confirmed"] | None = None


class CategoryRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    keywords: list[str] = Field(min_length=1, max_length=50)
    direction: Literal["income", "expense"] | None = None
