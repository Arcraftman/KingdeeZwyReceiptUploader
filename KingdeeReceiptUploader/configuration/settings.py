"""Build per-job pipeline settings from validated identities."""
from __future__ import annotations

import copy
from typing import Any

from ..source_profile import BUILT_IN_SOURCES, normalize_source_key
from .errors import CompanyRegistryError
from .models import AccountbookProfile, CompanyJob, DatasetProfile, workflow_stage_plan
from .paths import workspace_relative_path


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


DEFAULT_PIPELINE_PATHS = {
    "month_dir": "runtime/data/inbox/{company}/{month}",
    "input_dir": "runtime/data/inbox/{company}/{month}/input",
    "map_file": "{workspace_root}/generated/maps/{source}/xlsx_pdf_map.json",
    "sales_map_file": "{workspace_root}/generated/maps/{source}/sales_map.json",
    "sales_map_report_file": "{workspace_root}/generated/maps/{source}/sales_map.report.json",
    "purchase_map_file": "{workspace_root}/generated/maps/{source}/purchase_map.json",
    "purchase_map_report_file": "{workspace_root}/generated/maps/{source}/purchase_map.report.json",
    "bank_split_output_dir": "{workspace_root}/generated/bank_receipts",
    "bank_split_report_file": "{workspace_root}/generated/bank_receipts/split.report.json",
    "item_class_map_file": "{workspace_root}/generated/maps/{source}/item_class_maps.json",
    "upload_map_file": "{workspace_root}/generated/maps/{source}/upload_pdf_map.json",
    "receipt_dir": "{workspace_root}/generated/receipts/{source}",
    "receipts_ocr_dir": "{workspace_root}/generated/ocr/{source}",
    "preupload_review_file": "{workspace_root}/generated/maps/{source}/preupload_review.report.json",
}


def build_job_settings(defaults: dict[str, Any], accountbook: AccountbookProfile, dataset: DatasetProfile, job: CompanyJob) -> dict[str, Any]:
    internal_mode, analysis_stage = workflow_stage_plan(job.stage)
    if normalize_source_key(job.source) not in {"sales", "purchase", "bank", "misc", "all"}:
        raise CompanyRegistryError(f"不支持的责任链来源：{job.source}")
    settings = deep_merge(defaults, job.overrides)
    if normalize_source_key(job.source) == "bank" and isinstance(settings.get("banks"), dict):
        settings["banks"] = {
            bank_key: bank_config
            for bank_key, bank_config in settings["banks"].items()
            if isinstance(bank_config, dict) and bank_config.get("enabled") is True
        }
    settings.pop("version", None)
    settings.update({
        "accountbook_source": "live",
        "item_source_columns": [],
        "voucher_defaults": {},
        "entry_defaults": [],
        "pdf_folders": list(BUILT_IN_SOURCES),
        "generate_overwrite": True,
        "paths": copy.deepcopy(DEFAULT_PIPELINE_PATHS),
        "input": copy.deepcopy(job.input_config),
    })
    settings["workflow_stage"] = job.stage
    settings["mode"] = internal_mode
    settings["analysis_stage"] = analysis_stage
    settings["preload_items"] = "auto"
    analysis_validation = str(settings.get("analysis_validation", "strict")).strip().lower()
    if analysis_validation not in {"strict", "relaxed", "exceptions"}:
        raise CompanyRegistryError('analysis_validation 只支持 "strict"、"relaxed" 或 "exceptions"')
    settings["analysis_validation"] = analysis_validation
    paths = settings["paths"]
    if not isinstance(paths, dict):
        raise CompanyRegistryError("pipeline defaults 的 paths 必须是对象")
    login_account = accountbook.login_account or "default"
    workspace_root = workspace_relative_path(login_account, accountbook.key, dataset.key, job.month).as_posix()
    for key, value in list(paths.items()):
        if isinstance(value, str):
            if "workspaces/{login_account}/{accountbook}/{company}/{month}" in value:
                raise CompanyRegistryError(f"paths.{key} 仍使用已移除的旧工作区模板")
            value = value.replace("{workspace_root}", workspace_root)
            value = value.replace("{login_account}", login_account).replace("{accountbook}", accountbook.key)
            normalized_value = value.replace("\\", "/")
            if "/generated/" in normalized_value and normalized_value.startswith(("data/inbox/", "runtime/data/inbox/")):
                raise CompanyRegistryError(f"生成目录不再支持 data/inbox 旧路径：{key}={value}")
            paths[key] = value.replace("runtime/data/inbox/{company}", dataset.data_root)
    paths["month_dir"] = f"{dataset.data_root}/{{month}}"
    paths["input_dir"] = f"{dataset.data_root}/{{month}}/input"
    settings.update({
        "company": dataset.key,
        "company_name": dataset.entity_name,
        "document_entity_name": dataset.entity_name,
        "accountbook_key": accountbook.key,
        "accountbook_name": accountbook.name,
        "target_company_id": accountbook.company_id,
        "target_company_name": accountbook.name,
        "login_account": login_account,
        "workspace_root": workspace_root,
        "source_company_key": dataset.key,
        "month": job.month,
        "source": normalize_source_key(job.source) or job.source,
        "purpose": job.purpose,
        "cross_entity": accountbook.key != dataset.key,
        "session_file": accountbook.session_file,
    })
    return settings
