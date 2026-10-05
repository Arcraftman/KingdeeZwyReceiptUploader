"""Final, per-document analysis gate for voucher submission."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping


MIN_TEMPLATE_CONFIDENCE = 0.90


def analysis_rejection_reason(analysis: Mapping[str, Any] | None) -> str:
    if not isinstance(analysis, Mapping):
        return "缺少模板分析"
    try:
        confidence = float(analysis.get("confidence"))
    except (TypeError, ValueError):
        return "置信度无效"
    if not math.isfinite(confidence):
        return "置信度无效"
    if confidence < MIN_TEMPLATE_CONFIDENCE:
        return f"模板置信度 {confidence:g} 低于 {MIN_TEMPLATE_CONFIDENCE:g}"
    if analysis.get("status") != "success" or analysis.get("analysisStatus") != "ready_for_review":
        return str(analysis.get("reason") or "模板分析未就绪")
    if not analysis.get("templatePath"):
        return "模板路径为空"
    return ""


def load_template_analysis(runtime_root: Path, source: str) -> dict[str, Mapping[str, Any]]:
    path = runtime_root / "generated" / "ocr" / source / "template_analysis.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"模板分析必须是对象：{path}")
    return data


def receipt_analysis_key(path: Path, receipt: Any, source: str) -> str:
    if source == "bank":
        return path.parent.name.removeprefix("receipt_")
    codes = receipt.invoice_codes
    return str(codes[0]) if codes else path.parent.name.removeprefix("receipt_")


def partition_by_analysis(
    receipts: list[tuple[Path, Any]],
    analyses: Mapping[str, Mapping[str, Any]],
    source: str,
) -> tuple[list[tuple[Path, Any]], list[dict[str, str]]]:
    eligible = []
    excluded = []
    for path, receipt in receipts:
        key = receipt_analysis_key(path, receipt, source)
        reason = analysis_rejection_reason(analyses.get(key))
        if reason:
            excluded.append({"documentId": key, "receiptId": receipt.receipt_id, "reason": reason, "receipt": str(path)})
        else:
            eligible.append((path, receipt))
    return eligible, excluded
