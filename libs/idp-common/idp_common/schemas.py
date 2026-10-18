"""Shared API contracts (BRD 10.2 Application Input Schema, 10.12 Decision Response Schema)."""
from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

RuleStatus = Literal["PASS", "FAIL", "UNCERTAIN", "NOT_APPLICABLE"]
Outcome = Literal["APPROVE", "RETURN", "REJECT", "REFER"]


class Applicant(BaseModel):
    type: Literal["Individual", "Establishment"]
    emirates_id: str | None = None
    passport_no: str | None = None
    name_en: str | None = None
    name_ar: str | None = None
    trade_license_no: str | None = None
    establishment_name: str | None = None
    date_of_birth: str | None = None
    nationality: str | None = None
    mobile: str | None = None
    email: str | None = None

    @field_validator("name_en")
    @classmethod
    def _names(cls, v, info):
        return v


class AttachmentIn(BaseModel):
    attachment_id: str
    slot_role: str
    file_name: str
    mime_type: str
    size_bytes: int | None = None
    sha256: str | None = None
    storage_uri: str | None = Field(None, description="claim-check URI when the file was uploaded separately")
    content_base64: str | None = Field(None, description="inline content (alternative to storage_uri)")


class ApplicationIn(BaseModel):
    request_id: str = Field(..., description="Digital UAQ request identifier (idempotency key)")
    service_id: str
    sdf_version: str | None = None
    submission_date: dt.datetime
    channel: Literal["portal", "app", "whatsapp"] = "portal"
    applicant: Applicant
    application_data: dict[str, Any] = Field(default_factory=dict)
    attachments: list[AttachmentIn] = Field(default_factory=list)
    callback_url: str | None = None


class Evidence(BaseModel):
    doc_role: str | None = None
    attachment_id: str | None = None
    field: str | None = None
    value: Any = None
    page: int | None = None
    bbox: list[float] | None = None
    confidence: float | None = None
    source: str | None = None


class RuleResult(BaseModel):
    rule_id: str
    rule_version: int = 1
    class_: str = Field(..., alias="class")
    scope: str = "service"  # global | service
    doc_role: str | None = None
    status: RuleStatus
    outcome_on_fail: Outcome | None = None
    confidence: float | None = None
    error_code: str | None = None
    message_en: str | None = None
    message_ar: str | None = None
    evidence: list[dict] = Field(default_factory=list)
    reason: str | None = None
    evaluation: str = "dsl"  # builtin | dsl | llm

    model_config = {"populate_by_name": True}


class Message(BaseModel):
    error_code: str
    message_en: str
    message_ar: str
    doc_role: str | None = None


class DecisionResponse(BaseModel):
    request_id: str
    application_id: str
    service_id: str
    sdf_version: str
    status: str
    decision: Outcome | None = None
    decision_mode: Literal["auto", "recommended"] | None = None
    rule_results: list[dict] = Field(default_factory=list)
    messages: list[Message] = Field(default_factory=list)
    extracted_data: dict = Field(default_factory=dict)
    officer_queue: dict | None = None
    model_versions: dict = Field(default_factory=dict)
    processed_at: str | None = None
    processing_ms: float | None = None
    audit_id: str | None = None
    trace_id: str | None = None
    final_decision: dict | None = None
