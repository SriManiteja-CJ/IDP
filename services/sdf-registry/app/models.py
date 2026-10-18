"""Pydantic schemas for SDF entities (BRD 10.3 Service Definition Schema, 10.4 Document Type Schema).

Validation is strict enough to protect the engine (types, enums, references, parsable
expressions) while keeping unknown keys, so new attributes can be added as data."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from idp_common.dsl import ParseError, parse

KINDS = ("service", "doc_type", "parameter", "list", "global_rule", "error_code")
OUTCOMES = ("RETURN", "REJECT", "REFER")
CLASSES = ("C0", "C1", "C2", "C3", "C4", "C5", "C6", "C7")


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class AppField(_Open):
    key: str
    label_en: str = ""
    label_ar: str = ""
    type: Literal["text", "number", "date", "list", "boolean", "identifier"] = "text"
    mandatory: bool = False
    options: list[str] = Field(default_factory=list)


class DocSlot(_Open):
    seq: int
    role: str
    doc_type_id: str
    label_en: str = ""
    label_ar: str = ""
    requirement: Literal["M", "C", "A", "O"] = "M"
    condition: str | None = None
    condition_text: str = ""
    alternatives: list[str] = Field(default_factory=list)
    accepted_doc_types: list[str] = Field(default_factory=list)
    fields_used: list[str] = Field(default_factory=list)
    min_files: int = 1
    max_files: int = 20

    @field_validator("condition")
    @classmethod
    def _cond(cls, v):
        if v:
            try:
                parse(v)
            except ParseError as e:
                raise ValueError(f"condition does not parse: {e}")
        return v


class Rule(_Open):
    rule_id: str
    seq: int = 0
    class_: str = Field("C7", alias="class")
    condition: str
    expression: str | None = None
    evaluation: Literal["dsl", "llm"] = "llm"
    on_fail: Literal["RETURN", "REJECT", "REFER"]
    error_code: str
    active: bool = True
    version: int = 1
    basis: str = ""

    @field_validator("expression")
    @classmethod
    def _expr(cls, v):
        if v:
            try:
                parse(v)
            except ParseError as e:
                raise ValueError(f"expression does not parse: {e}")
        return v


class Service(_Open):
    service_id: str
    source_code: str = ""
    name_en: str
    name_ar: str = ""
    department: str = "Municipality"
    group: str = ""
    applicant_types: str = ""
    purpose: str = ""
    allowed_formats: list[str] = Field(default_factory=list)
    ai_level: str = "Partial"
    stp_eligible: Literal["Yes", "No", "Conditional"] = "No"
    stp_condition: str | None = None
    auto_reject_enabled: bool = False
    post_verification_step: str = ""
    review_route: list[str] = Field(default_factory=list)
    requires_fines_clearance: bool = False
    application_data: list[AppField] = Field(default_factory=list)
    documents: list[DocSlot] = Field(default_factory=list)
    rules: list[Rule] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)  # per-service parameter overrides
    status: str = "approved"
    active: bool = True


class DocField(_Open):
    name: str
    mandatory: bool = False
    type: str = "text"


class DocType(_Open):
    doc_type_id: str
    name_en: str
    name_ar: str = ""
    category: str = "letter_certificate"
    accepted_issuers: str = ""
    exp: bool = False
    max_age_param: str | None = None
    qr: Literal["E", "P", "N"] = "N"
    stamp: Literal["E", "N"] = "N"
    sign: Literal["E", "N"] = "N"
    parts: int = 1
    verify: str = "VISUAL"
    e_document: bool = False
    fields: list[DocField] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)


class Parameter(_Open):
    param_id: str
    name: str
    value: Any
    description: str = ""


class RefList(_Open):
    list_id: str
    name: str
    values: list[str] = Field(default_factory=list)
    values_ar: list[str] = Field(default_factory=list)
    status: str = "proposed"


class GlobalRule(_Open):
    rule_id: str
    class_: str = Field(..., alias="class")
    condition: str
    on_fail: Literal["RETURN", "REJECT", "REFER"]
    error_code: str
    active: bool = True


class ErrorCode(_Open):
    error_code: str
    title: str = ""
    default_outcome: str = "RETURN"
    audience: str = "Applicant"
    message_en: str = ""
    message_ar: str = ""


SCHEMAS = {"service": Service, "doc_type": DocType, "parameter": Parameter, "list": RefList,
           "global_rule": GlobalRule, "error_code": ErrorCode}
KEY_FIELD = {"service": "service_id", "doc_type": "doc_type_id", "parameter": "param_id", "list": "list_id",
             "global_rule": "rule_id", "error_code": "error_code"}


def validate_entity(kind: str, body: dict) -> dict:
    model = SCHEMAS[kind].model_validate(body)
    out = model.model_dump(by_alias=True, mode="json")
    if kind == "service":
        for r in out["rules"]:
            r["evaluation"] = "dsl" if r.get("expression") else "llm"
    return out
