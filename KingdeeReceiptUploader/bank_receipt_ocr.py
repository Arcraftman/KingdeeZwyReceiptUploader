"""OCR every single-page bank receipt after the complete split stage."""
from __future__ import annotations
import re

from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
import logging
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Mapping

import pymupdf


class BankReceiptOcrError(RuntimeError):
    pass


_OCR_ENGINE: Any | None = None
_OCR_CACHE_VERSION = 2
_OCR_RENDER_DPIS = (300, 400, 500)


def _get_ocr_engine() -> Any:
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _source_fingerprint(pdf_path: Path) -> dict[str, Any]:
    stat = pdf_path.stat()
    try:
        engine_version = importlib_metadata.version("rapidocr-onnxruntime")
    except importlib_metadata.PackageNotFoundError:
        engine_version = "unavailable"
    return {
        "size": stat.st_size,
        "modifiedNs": stat.st_mtime_ns,
        "ocrCacheVersion": _OCR_CACHE_VERSION,
        "nativePdfTextIncluded": True,
        "ocrEngine": "rapidocr-onnxruntime",
        "ocrEngineVersion": engine_version,
        "renderDpis": list(_OCR_RENDER_DPIS),
        "selection": "bank-field-completeness",
        "minimumScore": 0.35,
    }


def _merge_candidates(candidates: list[tuple[str, str]]) -> str:
    merged: list[str] = []
    seen: set[str] = set()
    for text, _ in candidates:
        for raw_line in text.splitlines():
            line = raw_line.strip()
            key = "".join(line.lower().split())
            if line and key and key not in seen:
                seen.add(key)
                merged.append(line)
    return "\n".join(merged).strip()


def _bank_text_quality(text: str, expected_index: str) -> tuple[int, int, int, int, int]:
    compact = "".join(str(text or "").split()).lower()
    index_hit = int(bool(expected_index) and expected_index.lower() in compact)
    date_hit = int(bool(__import__("re").search(r"20\d{2}[年./-]?\d{1,2}[月./-]?\d{1,2}", compact)))
    amount_hit = int(bool(__import__("re").search(r"(?:人民币|金额|小写|借方|贷方|收入|支出|转入|转出)?[￥¥]?\d[\d,]*\.\d{2}", compact)))
    labels = (
        "付款人", "收款人", "付款方", "收款方", "对方户名", "交易对手",
        "交易金额", "用途", "摘要", "借方金额", "贷方金额",
    )
    label_count = sum(1 for label in labels if label in compact)
    return index_hit, date_hit + amount_hit, label_count, len(text.splitlines()), min(len(text), 30000)


def _bank_text_complete(text: str, expected_index: str) -> bool:
    index_hit, date_amount, label_count, _, _ = _bank_text_quality(text, expected_index)
    return index_hit == 1 and date_amount == 2 and label_count >= 2


def _extract_text(pdf_path: Path) -> tuple[str, str]:
    with pymupdf.open(pdf_path) as document:
        expected_index = pdf_path.stem
        expected_index = re.sub(r"__part\d+_\d+$", "", expected_index)
        candidates: list[tuple[str, str]] = []
        native_text = "\n".join(
            (page.get_text("text", sort=True) or "").strip() for page in document
        ).strip()
        if native_text:
            candidates.append((native_text, "pymupdf-native-text"))
        engine = _get_ocr_engine()
        for dpi in _OCR_RENDER_DPIS:
            lines: list[tuple[int, float, float, str]] = []
            for page_index, page in enumerate(document):
                pixmap = page.get_pixmap(
                    matrix=pymupdf.Matrix(dpi / 72, dpi / 72), alpha=False
                )
                result, _ = engine(pixmap.tobytes("png"))
                for row in result or []:
                    box, text, score = row
                    if float(score) < 0.35 or not text:
                        continue
                    x = min(float(point[0]) for point in box)
                    y = min(float(point[1]) for point in box)
                    lines.append((page_index, y, x, str(text).strip()))
            ocr_text = "\n".join(item[3] for item in sorted(lines)).strip()
            if ocr_text:
                candidates.append((ocr_text, f"rapidocr-onnxruntime-{dpi}dpi"))
            merged_text = _merge_candidates(candidates)
            if merged_text:
                scored = candidates + [(merged_text, "merged-bank-ocr")]
                best = max(scored, key=lambda item: _bank_text_quality(item[0], expected_index))
                if _bank_text_complete(best[0], expected_index):
                    return best
        if not candidates:
            return "", "ocr_unavailable"
        merged_text = _merge_candidates(candidates)
        scored = candidates + [(merged_text, "merged-bank-ocr")]
        return max(scored, key=lambda item: _bank_text_quality(item[0], expected_index))


def _safe_resolve_inside(path: Path, parent: Path, label: str) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(parent.resolve())
    except ValueError as exc:
        raise BankReceiptOcrError(f"{label} 越过银行生成目录：{resolved}") from exc
    return resolved


def _discover_split_receipts(split_report: Mapping[str, Any]) -> list[tuple[str, Path, str]]:
    receipts: list[tuple[str, Path, str]] = []
    banks = split_report.get("banks")
    if not isinstance(banks, list) or not banks:
        raise BankReceiptOcrError("银行裁剪报告没有银行结果")
    for raw_bank in banks:
        if not isinstance(raw_bank, Mapping):
            raise BankReceiptOcrError("银行裁剪报告中的银行结果格式错误")
        bank_key = str(raw_bank.get("bankKey") or "").strip()
        if raw_bank.get("status") == "no_pdf":
            continue
        output_directory = Path(str(raw_bank.get("outputDirectory") or ""))
        manifest_path = output_directory / "split.manifest.json"
        if not bank_key or not manifest_path.is_file():
            raise BankReceiptOcrError(f"银行裁剪 manifest 不存在：{manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        outputs = manifest.get("outputs") if isinstance(manifest, Mapping) else None
        if not isinstance(outputs, list) or not outputs:
            raise BankReceiptOcrError(f"银行裁剪 manifest 没有输出：{manifest_path}")
        for raw_relative in outputs:
            relative = Path(str(raw_relative))
            pdf_path = _safe_resolve_inside(output_directory / relative, output_directory, "裁剪回单")
            if not pdf_path.is_file():
                raise BankReceiptOcrError(f"裁剪回单不存在：{pdf_path}")
            artifact_relative = (Path(bank_key) / relative).with_suffix("").as_posix()
            receipts.append((bank_key, pdf_path, artifact_relative))
    return receipts


def _write_one_artifact(
    bank_key: str,
    pdf_path: Path,
    artifact_relative: str,
    output_root: Path,
    company: str = "",
    ocr_runner: Callable[[Path], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    artifact_directory = _safe_resolve_inside(
        output_root / Path(artifact_relative), output_root, "银行 OCR 产物"
    )
    artifact_directory.mkdir(parents=True, exist_ok=True)
    text_path = artifact_directory / "ocr.txt"
    metadata_path = artifact_directory / "ocr.json"
    fingerprint = _source_fingerprint(pdf_path)
    if ocr_runner is None and text_path.is_file() and metadata_path.is_file():
        try:
            cached = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
            if (
                cached.get("sourceFingerprint") == fingerprint
                and Path(str(cached.get("sourcePdf") or "")).resolve() == pdf_path.resolve()
                and str(cached.get("configCompany") or "") == company
                and cached.get("status") == "success"
            ):
                cached_text = text_path.read_text(encoding="utf-8")
                return {
                    "bankKey": bank_key,
                    "sourcePdf": str(pdf_path.resolve()),
                    "artifactDirectory": artifact_relative,
                    "metadata": str(metadata_path.resolve()),
                    "status": "success",
                    "engine": str(cached.get("engine") or "cached"),
                    "textLength": len(cached_text),
                    "cacheStatus": "reused",
                }
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    text, engine = (ocr_runner or _extract_text)(pdf_path)
    text_path.write_text(text, encoding="utf-8")
    status = "success" if text else "empty_text"
    metadata = {
        "version": 1,
        "bankKey": bank_key,
        "sourceFolder": "bank",
        "sourceSide": "bank",
        "configCompany": company,
        "partyRule": {
            "configuredCompanyRole": "account_owner",
            "counterpartyRole": "transaction_counterparty",
            "mapSource": "source",
            "allowedTemplateBlocks": ["银行", "费用"],
        },
        "filenameIndex": pdf_path.stem,
        "sourcePdf": str(pdf_path.resolve()),
        "sourceFingerprint": fingerprint,
        "ocrText": str(text_path.resolve()),
        "engine": engine,
        "status": status,
        "textLength": len(text),
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "bankKey": bank_key,
        "sourcePdf": str(pdf_path.resolve()),
        "artifactDirectory": artifact_relative,
        "metadata": str(metadata_path.resolve()),
        "status": status,
        "engine": engine,
        "textLength": len(text),
        "cacheStatus": "generated",
    }


def _remove_stale_artifacts(output_root: Path, previous_report: Mapping[str, Any], keep: set[str]) -> None:
    for raw_relative in previous_report.get("artifactDirectories", []):
        relative = str(raw_relative)
        if not relative or relative in keep:
            continue
        candidate = _safe_resolve_inside(output_root / Path(relative), output_root, "旧银行 OCR 产物")
        if candidate.is_dir():
            shutil.rmtree(candidate)
    directories = sorted(
        (path for path in output_root.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            pass


def run_bank_receipt_ocr(
    split_report: Mapping[str, Any],
    output_root: Path,
    *,
    workers: int = 2,
    company: str = "",
    excluded_indices: Mapping[str, set[str]] | None = None,
    excluded_pdf_paths: Mapping[str, str] | None = None,
    ocr_runner: Callable[[Path], tuple[str, str]] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    discovered_receipts = _discover_split_receipts(split_report)
    normalized_exclusions = {
        str(bank_key): {str(index) for index in indexes}
        for bank_key, indexes in (excluded_indices or {}).items()
    }
    normalized_pdf_exclusions = {
        str(Path(path).resolve()): str(reason or "configured_exception")
        for path, reason in (excluded_pdf_paths or {}).items()
    }
    receipts: list[tuple[str, Path, str]] = []
    excluded_before_ocr: list[dict[str, str]] = []
    for bank_key, pdf_path, artifact_relative in discovered_receipts:
        resolved_pdf = str(pdf_path.resolve())
        if "bank_exception" in Path(artifact_relative).parts:
            excluded_before_ocr.append(
                {
                    "bankKey": bank_key,
                    "index": "",
                    "pdf": resolved_pdf,
                    "reason": "split_bank_exception",
                }
            )
            continue
        if resolved_pdf in normalized_pdf_exclusions:
            excluded_before_ocr.append(
                {
                    "bankKey": bank_key,
                    "index": pdf_path.stem,
                    "pdf": resolved_pdf,
                    "reason": normalized_pdf_exclusions[resolved_pdf],
                }
            )
            continue
        if pdf_path.stem in normalized_exclusions.get(bank_key, set()):
            excluded_before_ocr.append(
                {
                    "bankKey": bank_key,
                    "index": pdf_path.stem,
                    "pdf": str(pdf_path.resolve()),
                    "reason": "person_name",
                }
            )
            continue
        receipts.append((bank_key, pdf_path, artifact_relative))
    output_root.mkdir(parents=True, exist_ok=True)
    report_path = output_root / "ocr_stage.report.json"
    previous_report: Mapping[str, Any] = {}
    if report_path.is_file():
        try:
            loaded = json.loads(report_path.read_text(encoding="utf-8-sig"))
            previous_report = loaded if isinstance(loaded, Mapping) else {}
        except (OSError, json.JSONDecodeError):
            previous_report = {}
    keep = {artifact_relative for _, _, artifact_relative in receipts}
    _remove_stale_artifacts(output_root, previous_report, keep)

    try:
        worker_count = max(1, int(workers))
    except (TypeError, ValueError):
        worker_count = 2
    worker_count = min(worker_count, max(1, len(receipts)))
    if ocr_runner is not None:
        worker_count = 1
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    started = time.time()
    progress = progress or logging.getLogger(__name__).info
    progress(f"银行 OCR 开始：待处理={len(receipts)}，技术异常跳过={len(excluded_before_ocr)}，工作进程={worker_count}")

    def report_progress(detail: str) -> None:
        progress(f"银行 OCR 进度：完成={len(results)+len(errors)}/{len(receipts)}，"
                 f"有文本={sum(item['status']=='success' for item in results)}，"
                 f"失败={len(errors)}，复用={sum(item['cacheStatus']=='reused' for item in results)}，"
                 f"耗时={time.time()-started:.1f}秒；{detail}")

    if worker_count > 1:
        with ProcessPoolExecutor(max_workers=worker_count) as executor:
            pending = [
                (
                    pdf_path,
                    executor.submit(
                        _write_one_artifact,
                        bank_key,
                        pdf_path,
                        artifact_relative,
                        output_root,
                        company,
                        None,
                    ),
                )
                for bank_key, pdf_path, artifact_relative in receipts
            ]
            outstanding = {future: pdf_path for pdf_path, future in pending}
            while outstanding:
                done, _ = wait(outstanding, timeout=15, return_when=FIRST_COMPLETED)
                if not done:
                    report_progress(f"仍在处理，未完成={len(outstanding)}")
                for future in done:
                    pdf_path = outstanding.pop(future)
                    try:
                        results.append(future.result())
                    except Exception as exc:
                        errors.append({"pdf": str(pdf_path), "error": str(exc)})
                        progress(f"银行 OCR 失败：{pdf_path.name}；{exc}")
                    report_progress(pdf_path.name)
    else:
        for bank_key, pdf_path, artifact_relative in receipts:
            try:
                results.append(
                    _write_one_artifact(
                        bank_key,
                        pdf_path,
                        artifact_relative,
                        output_root,
                        company,
                        ocr_runner,
                    )
                )
            except Exception as exc:
                errors.append({"pdf": str(pdf_path), "error": str(exc)})
                progress(f"银行 OCR 失败：{pdf_path.name}；{exc}")
            report_progress(pdf_path.name)

    results.sort(key=lambda item: item['artifactDirectory'])
    errors.sort(key=lambda item: item['pdf'])

    generated_count = sum(item["cacheStatus"] == "generated" for item in results)
    reused_count = sum(item["cacheStatus"] == "reused" for item in results)
    success_count = sum(item["status"] == "success" for item in results)
    report = {
        "version": 1,
        "source": "bank_receipt_outputs",
        "configCompany": company,
        "outputDirectory": str(output_root.resolve()),
        "artifactDirectories": sorted(keep),
        "artifacts": results,
        "excludedBeforeOcr": excluded_before_ocr,
        "errors": errors,
        "summary": {
            "receiptCount": len(discovered_receipts),
            "eligibleReceiptCount": len(receipts),
            "excludedBeforeOcrCount": len(excluded_before_ocr),
            "processedCount": len(results),
            "generatedCount": generated_count,
            "reusedCount": reused_count,
            "successTextCount": success_count,
            "emptyTextCount": len(results) - success_count,
            "errorCount": len(errors),
            "workerCount": worker_count,
            "elapsedSeconds": round(time.time() - started, 3),
        },
    }
    temporary = report_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(report_path)
    return report
