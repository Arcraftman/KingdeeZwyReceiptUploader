"""Typed identities and workflow-stage contracts."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .errors import CompanyRegistryError


@dataclass(frozen=True)
class AccountbookProfile:
    key: str
    name: str
    session_file: str
    login_account: str = "default"
    company_id: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class DatasetProfile:
    key: str
    entity_name: str
    data_root: str
    enabled: bool = True


@dataclass(frozen=True)
class TemplateCompanyProfile:
    key: str
    name: str
    directory: str
    enabled: bool = True


@dataclass(frozen=True)
class CompanyProfile:
    key: str
    company_id: str
    name: str
    template_company: str
    data_root: str


@dataclass(frozen=True)
class CompanyJob:
    accountbook: str
    dataset: str
    month: str
    stage: str = "ocr"
    source: str = "all"
    purpose: str = "production"
    upload_to_dataset_enabled: bool = False
    prior_target_accountbook: str = ""
    enabled: bool = True
    overrides: dict[str, Any] = field(default_factory=dict)
    template_company: str = ""
    target_company_id: str = ""
    target_company_name: str = ""
    input_config: dict[str, str] = field(default_factory=dict)


WORKFLOW_STAGE_PLAN = {
    "ocr": ("analysis-only", "ocr"),
    "match": ("analysis-only", "match"),
    "llm": ("analysis-only", "llm"),
    "prepare": ("prepare", "existing"),
    "verify": ("verify", "existing"),
    "send": ("confirm", "existing"),
    "all": ("confirm", "all"),
}


def workflow_stage_plan(stage: str) -> tuple[str, str]:
    normalized = str(stage or "").strip().lower()
    if normalized not in WORKFLOW_STAGE_PLAN:
        raise CompanyRegistryError("stage 只支持 ocr、match、llm、prepare、verify、send 或 all")
    return WORKFLOW_STAGE_PLAN[normalized]
