"""Reuse target-independent OCR and template choices after switching accountbooks."""
from __future__ import annotations

import json
import shutil
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from KingdeeReceiptUploader.api import KdzwyApi
from KingdeeReceiptUploader.bank_final_receipts import (
    build_bank_ocr_artifacts, load_bank_records, source_values, validate_bank_analysis_rules,
)
from KingdeeReceiptUploader.config import AppConfig
from KingdeeReceiptUploader.final_template_sample import build_final_template_context
from KingdeeReceiptUploader.final_template_sample import load_final_template_sample
from KingdeeReceiptUploader.ocr.engine import load_ocr_artifacts
from KingdeeReceiptUploader.ocr.models import OcrPipelineError
from KingdeeReceiptUploader.ocr.rendering import enforce_template_explanation
from KingdeeReceiptUploader.pipeline_paths import resolve_config_path


class StalePriorAnalysis(OcrPipelineError):
    """The source documents changed after the earlier template analysis."""


def prior_workspace(settings: Mapping[str, Any], root: Path) -> Path | None:
    configured = str(settings.get("analysis_reuse_workspace_root") or "").strip()
    if not configured:
        return None
    workspace = resolve_config_path(configured, root, "", "", "")
    runtime_root = (root / "runtime" / "workspaces").resolve()
    try:
        workspace.relative_to(runtime_root)
    except ValueError as exc:
        raise OcrPipelineError("历史分析工作区不在 runtime/workspaces 内") from exc
    return workspace


def reuse_invoice_analysis(
    *, root: Path, settings: Mapping[str, Any], source: str,
    destination: Path, allowed_codes: set[str], pdf_index: Mapping[str, list[Path]],
    map_values: Mapping[str, Mapping[str, Any]], template_root: Path,
    final_sample: Mapping[str, Any], account_catalog: Any, item_catalog: Any,
) -> int:
    """Copy matching OCR and choices; the caller rebinds after OCR fills map amounts."""
    workspace = prior_workspace(settings, root)
    if workspace is None:
        raise OcrPipelineError(f"缺少已批准Qwen分析：{destination / 'template_analysis.json'}")
    previous = workspace / "generated" / "ocr" / source
    analysis_path = previous / "template_analysis.json"
    report_path = previous / "ocr_stage.report.json"
    if not analysis_path.is_file() or not report_path.is_file():
        raise OcrPipelineError(f"原目标账套缺少已批准Qwen分析或OCR报告：{previous}")
    analysis = json.loads(analysis_path.read_text(encoding="utf-8-sig"))
    if not isinstance(analysis, dict):
        raise OcrPipelineError(f"历史Qwen分析不是JSON对象：{analysis_path}")
    # Validate every selected document before copying any historical OCR output.
    for code in sorted(allowed_codes & analysis.keys()):
        metadata_path = previous / code / "ocr.json"
        if not metadata_path.is_file():
            raise OcrPipelineError(f"历史OCR元数据缺失：{metadata_path}")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
        pdfs = pdf_index.get(code, [])
        if len(pdfs) != 1:
            raise OcrPipelineError(f"PDF数量变化，不能复用历史分析：{code}")
        pdf = pdfs[0].resolve()
        fingerprint = metadata.get("sourceFingerprint") or {}
        stat = pdf.stat()
        if (str(metadata.get("invoiceCode")) != code
                or Path(str(metadata.get("sourcePdf") or "")).resolve() != pdf
                or fingerprint.get("size") != stat.st_size
                or fingerprint.get("modifiedNs") != stat.st_mtime_ns):
            raise StalePriorAnalysis(f"PDF与历史OCR指纹不一致，需重新分析：{code}")
        if not (previous / code / "ocr.txt").is_file():
            raise OcrPipelineError(f"历史OCR文字缺失：{code}")
    destination.mkdir(parents=True, exist_ok=True)
    copied_codes = sorted(allowed_codes & analysis.keys())
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    if not isinstance(report, dict):
        raise OcrPipelineError(f"历史OCR报告不是JSON对象：{report_path}")
    report["artifacts"] = [str((destination / code / "ocr.json").resolve()) for code in copied_codes]
    report["outputDirectory"] = str(destination.resolve())
    (destination / report_path.name).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for code in copied_codes:
        shutil.copytree(previous / code, destination / code, dirs_exist_ok=True)
    refreshed = {code: dict(original) if isinstance(original, dict) else original
                 for code, original in analysis.items() if code in allowed_codes}
    destination_path = destination / "template_analysis.json"
    temporary = destination_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(refreshed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination_path)
    return sum(isinstance(item, dict) and item.get("analysisStatus") == "ready_for_review" for item in refreshed.values())


def rebind_invoice_analysis(
    *, source: str, destination: Path, allowed_codes: set[str],
    map_values: Mapping[str, Mapping[str, Any]], template_root: Path,
    final_sample: Mapping[str, Any], account_catalog: Any, item_catalog: Any,
) -> dict[str, dict[str, Any]]:
    """Regenerate target-specific entries only after the current OCR map is complete."""
    analysis_path = destination / "template_analysis.json"
    original = json.loads(analysis_path.read_text(encoding="utf-8-sig"))
    if not isinstance(original, dict):
        raise OcrPipelineError(f"Qwen分析不是JSON对象：{analysis_path}")
    artifacts = {item.invoice_code: item for item in load_ocr_artifacts(destination, allowed_codes)}
    refreshed: dict[str, dict[str, Any]] = {}
    for code in sorted(allowed_codes):
        saved = original.get(code)
        if not isinstance(saved, dict):
            continue
        decision = dict(saved)
        if decision.get("analysisStatus") == "ready_for_review":
            artifact = artifacts.get(code)
            values = map_values.get(code)
            if artifact is None or not isinstance(values, Mapping):
                raise OcrPipelineError(f"当前账套缺少OCR或业务映射：{code}")
            context = build_final_template_context(
                final_sample, account_catalog, item_catalog,
                source=source, map_values=values,
            )
            context["businessMapValues"] = values
            enforce_template_explanation(decision, artifact, template_root, context)
        refreshed[code] = decision
    temporary = analysis_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(refreshed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(analysis_path)
    return refreshed


def reuse_bank_analysis(context: Any) -> int:
    """Retain bank template choices and refresh every entry from the active accountbook."""
    workspace = prior_workspace(context.settings, context.root)
    if workspace is None:
        raise OcrPipelineError("当前账套缺少银行凭证，且未配置历史分析工作区")
    prior_maps = workspace / "generated" / "maps" / "bank"
    prior_analysis_path = workspace / "generated" / "ocr" / "bank" / "template_analysis.json"
    map_path = prior_maps / "bank_map.json"
    report_path = prior_maps / "bank_map.report.json"
    prior_analysis = json.loads(prior_analysis_path.read_text(encoding="utf-8-sig"))
    if not isinstance(prior_analysis, dict):
        raise OcrPipelineError(f"历史银行分析不是JSON对象：{prior_analysis_path}")
    matched, _ = load_bank_records(map_path, report_path)
    if set(matched) - set(prior_analysis):
        raise OcrPipelineError("历史银行分析未覆盖全部匹配流水")
    # A changed statement or source receipt requires a fresh match and analysis.
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    generated_at = datetime.fromisoformat(str(report["generatedAt"]).replace("Z", "+00:00"))
    cutoff = generated_at.astimezone(timezone.utc).timestamp()
    artifacts = {item.invoice_code: item for item in build_bank_ocr_artifacts(matched)}
    for key, record in matched.items():
        statement = record.get("statement") if isinstance(record.get("statement"), Mapping) else {}
        statement_path = Path(str(statement.get("xlsx") or ""))
        if not statement_path.is_file() or statement_path.stat().st_mtime > cutoff:
            raise StalePriorAnalysis(f"银行流水已变化或不存在，不能复用历史分析：{key}")
        artifact = artifacts[key]
        receipt = record.get("receipt") if isinstance(record.get("receipt"), Mapping) else {}
        if receipt.get("pdf"):
            metadata = json.loads(artifact.metadata_path.read_text(encoding="utf-8-sig"))
            fingerprint = metadata.get("sourceFingerprint") or {}
            pdf_stat = artifact.source_pdf.stat()
            if fingerprint.get("size") != pdf_stat.st_size or fingerprint.get("modifiedNs") != pdf_stat.st_mtime_ns:
                raise StalePriorAnalysis(f"银行回单与历史OCR指纹不一致：{key}")
    api_config = AppConfig.from_json(context.app_config_path, context.root)
    api = KdzwyApi(replace(api_config, expected_company=context.expected_company))
    # KdzwyApi uses per-request urllib response context managers; it does not
    # own a persistent client/session that needs closing here.
    api.get_dynamic_system_params()
    subject_response = api.get_subject_tree(effective=0, expand=True)
    item_catalog = api.get_all_items_v1()

    def flatten(rows: Any) -> list[dict[str, Any]]:
        result = []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict):
                result.append(row)
                result.extend(flatten(row.get("child")))
        return result

    accounts = flatten(subject_response.get("rows", []))
    final_sample_path = context.root / str(context.settings.get("final_template_sample") or "")
    final_sample = load_final_template_sample(final_sample_path)
    refreshed = {}
    for key, record in matched.items():
        original = prior_analysis[key]
        if not isinstance(original, dict):
            raise OcrPipelineError(f"历史银行分析不是对象：{key}")
        decision = dict(original)
        if decision.get("analysisStatus") == "ready_for_review":
            values = source_values(record)
            rendered_context = build_final_template_context(
                final_sample, accounts, item_catalog, source="bank", map_values=values,
            )
            rendered_context["businessMapValues"] = values
            enforce_template_explanation(decision, artifacts[key], context.template_root, rendered_context)
            validate_bank_analysis_rules(record, decision, accounts, template_root=context.template_root)
        refreshed[key] = decision
    current_maps = context.map_path.parent
    current_maps.mkdir(parents=True, exist_ok=True)
    shutil.copy2(map_path, current_maps / "bank_map.json")
    shutil.copy2(report_path, current_maps / "bank_map.report.json")
    current_analysis = context.workspace_root / "generated" / "ocr" / "bank" / "template_analysis.json"
    current_analysis.parent.mkdir(parents=True, exist_ok=True)
    temporary = current_analysis.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(refreshed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(current_analysis)
    # Preserve user-bound attachment paths; generation replaces all voucher IDs.
    prior_receipts = workspace / "generated" / "receipts" / "bank"
    for path in prior_receipts.rglob("receipt_*/receipt.json"):
        relative = path.relative_to(prior_receipts)
        key = path.parent.name.removeprefix("receipt_")
        if key not in matched or refreshed[key].get("analysisStatus") != "ready_for_review":
            continue
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        files = (payload.get("voucher") or {}).get("attachmentFiles")
        if isinstance(files, list) and files:
            destination = context.receipt_dir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps({"voucher": {"attachmentFiles": files}}, ensure_ascii=False), encoding="utf-8")
    return sum(item.get("analysisStatus") == "ready_for_review" for item in refreshed.values())
