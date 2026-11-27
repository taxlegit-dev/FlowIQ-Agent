"""Output contracts for every Claude task. Claude must return exactly these shapes (validated before use)."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Decision(BaseModel):
    finding_id: str
    decision: Literal["keep", "drop"]
    reason: str = Field(min_length=12, max_length=400)
    confidence: float = Field(ge=0, le=1)
    evidence_used: list[str] = Field(default_factory=list, max_length=20)
    rule_suggestion: str | None = Field(default=None, max_length=300)

    @field_validator("reason")
    @classmethod
    def no_vendor_names(cls, v: str) -> str:
        low = v.lower()
        if "claude" in low or "anthropic" in low:
            raise ValueError("reason must not mention the AI vendor; it is shown as FlowIQ Review")
        return v.strip()


class ReviewOut(BaseModel):
    decisions: list[Decision]


class PenaltyOut(BaseModel):
    selected: list[str]
    unclear: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=500)


class UseCaseView(BaseModel):
    use_case: str
    proposed_outcome: str
    agree: bool
    concern: str | None = Field(default=None, max_length=400)
    owner_explanation: str = Field(min_length=10, max_length=400)


class ApplicabilityOut(BaseModel):
    use_cases: list[UseCaseView]
    summary: str = Field(max_length=800)


class ReplyOut(BaseModel):
    type: Literal["paid", "part_paid", "promise", "dispute", "query", "acknowledged", "out_of_office", "pod"]
    summary: str = Field(max_length=200)
    promised_amount: float | None = Field(default=None, ge=0)
    promised_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    references: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(ge=0, le=1)


class FieldMap(BaseModel):
    field: str
    header: str | None
    confidence: float = Field(ge=0, le=1)


class MappingOut(BaseModel):
    mapping: list[FieldMap]
    missing_required: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=500)


class DocumentClass(BaseModel):
    """What a file from an owner's folder is. `type` is one of the catalogue's keys or "unknown"; nothing else is accepted."""
    type: str = Field(max_length=60)
    confidence: float = Field(ge=0, le=1)
    period: str | None = Field(default=None, max_length=7, description="YYYY-MM when the document covers one month or tax period")
    parties: list[str] = Field(default_factory=list, max_length=10)
    sheet: str | None = Field(default=None, max_length=120, description="for a workbook: the sheet that holds the data")
    mapping: list[FieldMap] = Field(default_factory=list, max_length=40)
    reasons: str = Field(min_length=8, max_length=600)

    @field_validator("period")
    @classmethod
    def _period(cls, v):
        import re
        return v if v and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", v) else None
