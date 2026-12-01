from __future__ import annotations

import argparse
import json
import random
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .submission_plan import create_manifest, validate_manifest, read_json
from .upload_audit_report import record_event, safe_export

from .project_runtime import project_root
from .api import KdzwyApi
from .config import AppConfig
from .map_lookup import InvoicePdfMap
from .models import ApiError, ReceiptError
from .paths import ProjectPaths
from .workflow import archive, find_receipts, preview, process_one
from .upload_journal import UploadJournal, UploadInProgress, exclusive_lock
from .responsibility_chain import run_selected_sources_safe
from .source_profile import source_from_folder_name, normalize_source_key
from .simple_logging import configure_pipeline_logger, install_console_transcript
from .bank_receipt_verifier import verify_bank_receipts, verify_bank_pdf_links
from .exception_ledger import append_exception, blocking_document_ids, replace_stage_exceptions, resolve_document_stage
from .upload_eligibility import analysis_rejection_reason, load_template_analysis, partition_by_analysis


def audit(paths: ProjectPaths, result: dict[str, Any]) -> None:
    with (paths.logs / "run.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(result, ensure_ascii=False, default=str) + "\n")


def clear_legacy_completed_upload_state(input_dir: Path, paths: ProjectPaths) -> int:
    """Remove old success checkpoints while preserving unfinished recovery evidence."""
    receipt_ids: set[str] = set()
    removed = 0
    for path in input_dir.rglob("receipt.json"):
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, dict):
            continue
        receipt_id = str(payload.get("receiptId") or "")
        if receipt_id:
            receipt_ids.add(receipt_id)
        if any(key in payload for key in ("uploaded", "upload", "uploadResult")):
            for key in ("uploaded", "upload", "uploadResult"):
                payload.pop(key, None)
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
            removed += 1
    for ledger in input_dir.rglob("bank_attachment_uploads.jsonl"):
        ledger.unlink()
        removed += 1
    for path in (paths.processing / "uploads").glob("*.json"):
        with exclusive_lock(path.with_suffix(".lock")):
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if (isinstance(data, dict) and data.get("phase") == "verified"
                    and str(data.get("receipt_id") or "") in receipt_ids):
                path.unlink()
                removed += 1
    audit_path = paths.logs / "run.jsonl"
    if audit_path.is_file() and receipt_ids:
        kept = []
        audit_changed = False
        for line in audit_path.read_text(encoding="utf-8-sig").splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                kept.append(line)
                continue
            if (isinstance(item, dict) and item.get("status") == "submitted_and_verified"
                    and str(item.get("receiptId") or "") in receipt_ids):
                removed += 1
                audit_changed = True
                continue
            kept.append(line)
        if audit_changed:
            temporary = audit_path.with_suffix(".jsonl.tmp")
            temporary.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
            temporary.replace(audit_path)
    return removed


def receipt_source(path: Path, receipt: Any) -> str:
    """Resolve source from exact sales/purchase/bank/misc folders or receipt metadata."""
    for part in reversed(path.parts):
        inferred = source_from_folder_name(part)
        if inferred:
            return inferred
    source = str(getattr(receipt, "source", "") or "").lower()
    if source in {"sales", "purchase", "bank", "misc"}:
        return source
    analysis = receipt.voucher.get("ocrAnalysis", {}) if isinstance(receipt.voucher, dict) else {}
    folder = source_from_folder_name(str(analysis.get("sourceFolder", "")))
    return folder or ""


def select_random_receipts(valid: list[tuple[Path, Any]], source: str, count: int, seed: int | None = None) -> list[tuple[Path, Any]]:
    """Select deterministic random samples by source folder for test uploads."""
    if count < 1:
        raise ValueError("--random-count 必须是正整数")
    source_prefixes = [source] if source != "all" else ["sales", "purchase", "bank", "misc"]
    candidates = [(path, receipt) for path, receipt in valid if receipt_source(path, receipt) in source_prefixes]
    if not candidates:
        return []
    rng = random.Random(seed)
    rng.shuffle(candidates)
    return candidates[:min(count, len(candidates))]


def run_confirm_sequential(valid, api, paths, exception_ledger_path, source,
                           verified_attachment_hashes=None, *, manifest_path=None):
    """Freeze the exact upload scope before any save, then report even on interruption."""
    workspace = paths.processing.parent
    try:
        if not api.dbid:
            api.get_dynamic_system_params()
        manifest_path = manifest_path or create_manifest(workspace, valid, api, source)
        validate_manifest(manifest_path, valid, api)
    except (OSError, ValueError) as exc:
        print(f'提交清单检查失败，尚未提交凭证：{exc}', file=sys.stderr)
        return True, 0
    try:
        return _run_confirm_sequential(valid, api, paths, exception_ledger_path, source,
                                       verified_attachment_hashes, manifest_path=manifest_path)
    finally:
        try:
            from .result_bundle import export_results
            export_results(workspace, manifest_path)
        except Exception as exc:
            print(f'本批结果报告生成失败：{exc}；请勿因此重传凭证。', file=sys.stderr)


def _run_confirm_sequential(
    valid: list[tuple[Path, Any]],
    api: KdzwyApi,
    paths: ProjectPaths,
    exception_ledger_path: Path,
    source: str,
    verified_attachment_hashes: set[str] | None = None,
    *, manifest_path: Path,
) -> tuple[bool, int]:
    """Process receipts in order; stop only on an API/workflow failure."""
    completed = 0
    batch_id = read_json(manifest_path)["batchId"]
    workspace = paths.processing.parent
    for path, receipt in valid:
        record_event(workspace, {'batchId': batch_id, 'source': source, 'receiptId': receipt.receipt_id,
            'file': str(path), 'status': 'queued', 'reason': '本批已纳入上传队列，尚未执行；前序失败时后续不执行'})
    for index, (path, receipt) in enumerate(valid, start=1):
        journal = None
        confirmed = False
        try:
            try:
                validate_manifest(manifest_path, valid, api, receipt_id=receipt.receipt_id)
            except (OSError, ValueError) as exc:
                raise ReceiptError(f'尚未保存凭证：提交清单校验失败：{exc}') from exc
            print(f"[{index:>3}/{len(valid)}] 处理凭证", flush=True)
            tenant = f"{api.accounting_origin}/{api.session_company_id}/{api.dbid}"
            journal = UploadJournal(paths.processing / "uploads", tenant, receipt.receipt_id)
            record_event(workspace, {'batchId': batch_id, 'source': source, 'receiptId': receipt.receipt_id,
                'file': str(path), 'status': 'processing', 'targetCompanyId': api.session_company_id,
                'targetDbId': api.dbid})
            result = process_one(receipt, api, journal, new_each_run=True)
            record_event(workspace, {**result, 'batchId': batch_id, 'source': source,
                'receiptId': receipt.receipt_id, 'file': str(path), 'targetCompanyId': api.session_company_id,
                'targetDbId': api.dbid, 'reason': '上传处理函数返回；具体保存、回查和附件校验结果见完整依据'})
            confirmed = True
            result["unresolvedInvoiceCodes"] = receipt.unresolved_invoice_codes
            if verified_attachment_hashes is not None and result.get("attachmentStatus") == "uploaded_linked_and_verified":
                from .bank_upload_report import pdf_hash
                verified_attachment_hashes.update(pdf_hash(item.path) for item in receipt.attachment_files)
            resolve_document_stage(
                exception_ledger_path,
                source,
                "upload",
                receipt.invoice_codes or [receipt.receipt_id],
            )
            completed += 1
            if result.get("uploadAction") == "reused_verified":
                print("历史凭证远端复核通过（本次未新建）")
            else:
                print("提交并回查成功")
            if index < len(valid):
                time.sleep(3.0)
        except UploadInProgress as exc:
            record_event(workspace, {'batchId': batch_id, 'source': source, 'receiptId': receipt.receipt_id,
                'file': str(path), 'status': 'locked', 'error': str(exc)})
            print(f"批次停止：{receipt.receipt_id} -> {exc}", file=sys.stderr)
            return True, completed
        except (ApiError, ReceiptError, ValueError, OSError) as exc:
            error_message = str(exc)
            failed_before_save = (
                "尚未保存凭证" in error_message
                or "未调用保存接口" in error_message
            )
            resumable = journal is not None and journal.path.is_file() and journal.state.phase in {"saved", "binding", "verified"}
            result = {
                "status": (
                    "recovery_pending" if resumable else
                    "failed_before_save"
                    if failed_before_save
                    else "failed_or_ambiguous"
                ),
                "receiptId": receipt.receipt_id,
                "file": str(path),
                "error": error_message,
                "completedAt": datetime.now(timezone.utc).isoformat(),
                "stoppedBeforeNext": True,
            }
            audit(paths, result)
            record_event(workspace, {**result, 'source': source, 'batchId': batch_id})
            if not failed_before_save and not resumable:
                append_exception(
                    exception_ledger_path,
                    source,
                    "upload",
                    str((receipt.invoice_codes or [receipt.receipt_id])[0]),
                    "upload_failed_or_ambiguous",
                    error_message,
                    {"receiptId": receipt.receipt_id, "file": str(path)},
                )
                try:
                    archive(path, paths.failed, receipt, result)
                except OSError as archive_error:
                    audit(paths, {**result, "archiveStatus": "failed", "archiveError": str(archive_error)})
            print(f"处理失败，已停止后续上传且不自动重试：{receipt.receipt_id} -> {exc}", file=sys.stderr)
            return True, completed
        except KeyboardInterrupt:
            record_event(workspace, {'batchId': batch_id, 'source': source, 'receiptId': '' if confirmed else receipt.receipt_id,
                'file': str(path), 'status': 'interrupted', 'reason': '用户中断；请依据本批此前回查事件核对，不能推定未保存'})
            raise
    return False, completed


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="账无忧凭证与 PDF 附件批处理")
    parser.add_argument("--project-root", type=Path, default=project_root())
    parser.add_argument("--runtime-root", type=Path, default=None, help="本次账套工作区；日志、失败归档和审计均写入该目录")
    parser.add_argument("--input-dir", type=Path, default=None, help="receipt 输入目录，默认 runtime/data/inbox")
    parser.add_argument("--config", type=Path, default=None, help="配置 JSON，默认 config/app.json")
    parser.add_argument("--expected-company", type=str, default="", help="强制会话公司名与目标公司完全一致")
    parser.add_argument("--confirm", action="store_true", help="确认后真实保存凭证并上传 PDF")
    parser.add_argument(
        "--source",
        choices=["sales", "purchase", "bank", "misc", "all"],
        default="all",
        help="责任链来源：sales 销售, purchase 进项, bank 银行, misc 杂项, all 全部",
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--receipt-id", type=str, default="", help="只处理一个指定 receiptId，用于首次单张验证")
    parser.add_argument("--test-upload", action="store_true", help="测试上传模式：按来源随机选择少量 receipt")
    parser.add_argument("--random-count", type=int, default=1, help="测试上传随机选择数量，默认1")
    parser.add_argument("--random-seed", type=int, default=None, help="测试上传随机种子，便于复现样本")
    parser.add_argument("--pdf-map", type=Path, default=None, help="PDF映射文件；sales/purchase测试默认优先使用 upload_pdf_map.json")
    parser.add_argument("--concise", action="store_true", help="只显示批次摘要和凭证进度；详细信息写入日志")
    args = parser.parse_args(argv)
    root = args.project_root.resolve()
    runtime_root = args.runtime_root or (root / "runtime" / "workspaces" / "_manual")
    if runtime_root is not None and not runtime_root.is_absolute():
        runtime_root = root / runtime_root
    paths = ProjectPaths.from_root(root, runtime_root)
    paths.ensure()
    transcript_path = install_console_transcript(paths.logs, "batch_receipts")
    logger = configure_pipeline_logger(paths.logs, "batch_receipts", concise=args.concise)
    logger.info("完整控制台日志：%s", transcript_path)
    input_dir = args.input_dir or paths.inbox
    if not input_dir.is_absolute():
        input_dir = root / input_dir
    input_dir = input_dir.resolve()
    config_path = args.config or paths.config / "app.json"
    if not config_path.is_absolute():
        config_path = root / config_path
    config = AppConfig.from_json(config_path, root)
    if args.expected_company:
        config = replace(config, expected_company=args.expected_company.strip())
    if args.confirm:
        try:
            cleared = clear_legacy_completed_upload_state(input_dir, paths)
        except (OSError, ValueError, json.JSONDecodeError, UploadInProgress) as exc:
            print(f"清理旧上传状态失败，尚未提交凭证：{exc}", file=sys.stderr)
            return 2
        if cleared:
            print(f"已清除旧的已上传状态 {cleared} 项。")
        print("本次按新凭证提交；成功后不保留本地已上传状态。重复运行可能重复记账。")
    pdf_map = None
    pdf_map_path = args.pdf_map
    source = normalize_source_key(args.source) or "sales"
    exception_ledger_path = runtime_root / "generated" / "maps" / source / "workflow_exceptions.json"
    analysis_by_document = None
    excluded_bank_keys: set[str] = set()
    if args.confirm and source in {"sales", "purchase", "bank"}:
        try:
            analysis_by_document = load_template_analysis(runtime_root, source)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"正式上传已阻断：无法读取 {source} 模板分析，无法核对置信度：{exc}", file=sys.stderr)
            return 3
        if source == "bank":
            excluded_bank_keys = {
                path.parent.name.removeprefix("receipt_")
                for path in input_dir.rglob("receipt_*/receipt.json")
                if analysis_rejection_reason(
                    analysis_by_document.get(path.parent.name.removeprefix("receipt_"))
                )
            }
    if pdf_map_path is None:
        map_names = ["upload_pdf_map.json", "xlsx_pdf_map.json"] if args.test_upload and source in {"sales", "purchase"} else ["xlsx_pdf_map.json"]
        for map_name in map_names:
            candidate = input_dir.parent / "maps" / map_name if input_dir.name.startswith("receipts_") else input_dir / "maps" / map_name
            if candidate.is_file():
                pdf_map_path = candidate
                break
    if pdf_map_path:
        pdf_map_path = pdf_map_path if pdf_map_path.is_absolute() else root / pdf_map_path
        pdf_map = InvoicePdfMap.load(pdf_map_path.resolve())
        if not args.concise:
            print(f"PDF映射：{pdf_map_path.resolve()}")
    if args.confirm and source in {"bank", "all"}:
        pdf_check = verify_bank_pdf_links(input_dir, bank_only=source == "all", excluded_record_keys=excluded_bank_keys)
        if pdf_check["missingPdfCount"]:
            print(f"等待人工绑定PDF：{pdf_check['missingPdfCount']}张；禁止上传。", file=sys.stderr)
            return 4
        bank_verification = verify_bank_receipts(input_dir, excluded_record_keys=excluded_bank_keys)
        bank_summary = bank_verification["summary"]
        print(
            "银行提交前自动检查："
            f"receipt={bank_summary['receiptCount']}，draft=true={bank_summary['draftCount']}，"
            f"可提交={bank_summary['readyCount']}，无效={bank_summary['invalidCount']}"
        )
        if bank_verification["status"] != "ready":
            print(
                "真实上传已停止：银行 receipt 尚未全部变为 draft=false 并通过字段校验；"
                "请先在 start.bat 中运行 verify。",
                file=sys.stderr,
            )
            return 3
    try:
        valid, invalid = find_receipts(input_dir, {}, pdf_map)
    except ReceiptError as exc:
        print(f"初始化失败：{exc}", file=sys.stderr)
        return 2
    if args.confirm and analysis_by_document is not None:
        valid, excluded = partition_by_analysis(valid, analysis_by_document, source)
        exclusion_path = runtime_root / "generated" / "maps" / source / "upload_exclusions.report.json"
        exclusion_path.parent.mkdir(parents=True, exist_ok=True)
        exclusion_path.write_text(json.dumps({"source": source, "excludedCount": len(excluded), "excluded": excluded}, ensure_ascii=False, indent=2), encoding="utf-8")
        if excluded:
            print(f"模板分析已排除 {len(excluded)} 张（含低置信度），其余继续；清单：{exclusion_path}")
    if not args.concise:
        print(f"项目根目录：{root}")
        print(f"输入目录：{input_dir}")
    logger.info("batch start: project=%s input=%s source=%s confirm=%s limit=%s", root, input_dir, source, args.confirm, args.limit)
    chain_contexts = run_selected_sources_safe(input_dir, source, "confirm" if args.confirm else "dry-run")
    blocked_sources = [item.source.value for item in chain_contexts if item.data.get("blocked")]
    if args.receipt_id:
        valid = [(path, receipt) for path, receipt in valid if receipt.receipt_id == args.receipt_id]
        if not valid:
            print(f"未找到指定 receiptId：{args.receipt_id}", file=sys.stderr)
            return 2
    if args.test_upload:
        if source in {"misc", "all"}:
            print("测试上传已阻断：misc 业务规则尚未完成；请先使用 --source sales、purchase 或 bank。", file=sys.stderr)
            return 3
        valid = select_random_receipts(valid, source, args.random_count, args.random_seed)
        print(f"测试上传样本：{[receipt.receipt_id for _, receipt in valid]}，seed={args.random_seed}")
        if not valid:
            print("指定来源下没有可用 receipt。", file=sys.stderr)
            return 2
    logger.info("责任链来源=%s 步骤=%s", source, [(item.source.value, item.steps) for item in chain_contexts])
    if not args.concise:
        print(f"责任链来源：{source}（sales销项/purchase进项/bank银行/misc杂项/all全部）")
        print(f"责任链步骤：{[(item.source.value, item.steps) for item in chain_contexts]}")
    if blocked_sources:
        print(f"责任链阻断来源：{','.join(blocked_sources)}；不会误上传。")
    print(f"有效 receipt：{len(valid)}，无效文件：{len(invalid)}，模式：{'CONFIRM' if args.confirm else 'DRY-RUN'}")
    for item in invalid:
        result = {"status": "validation_failed", **item, "completedAt": datetime.now(timezone.utc).isoformat()}
        print(f"校验失败：{item['file']} -> {item['error']}")
        audit(paths, result)
    replace_stage_exceptions(
        exception_ledger_path,
        source,
        "receipt_validation",
        ({
            "documentId": str(item.get("receiptId") or item.get("file") or "*"),
            "errorType": "receipt_validation_failed",
            "message": str(item.get("error") or "receipt校验失败"),
            "details": item,
        } for item in invalid),
    )
    if args.confirm and source in {"misc", "all"}:
        print("真实上传已阻断：misc/all 责任链尚未完成业务规则封装；请先使用 --source sales、purchase 或 bank。", file=sys.stderr)
        logger.error("阻断：misc/all 不允许真实上传")
        return 3
    if args.limit > 0:
        logger.info("应用 limit=%s", args.limit)
        valid = valid[: args.limit]
    if not valid:
        print("没有可处理的有效 receipt。")
        return 1 if invalid else 0
    if not args.confirm:
        for path, receipt in valid:
            number_preview = {"vchNum": "运行时获取", "year": "运行时获取", "period": "运行时获取"}
            print(f"预览 {path.name}：{json.dumps({'receiptId': receipt.receipt_id, 'number': number_preview, 'attachmentFiles': [{'path': x.relative_path, 'size': x.size} for x in receipt.attachment_files], 'entryIds': [e.get('entryId') for e in receipt.voucher['entries']]}, ensure_ascii=False)}")
        print("DRY-RUN 完成：未调用任何真实接口。")
        logger.info("DRY-RUN 完成: valid=%s invalid=%s", len(valid), len(invalid))
        return 1 if invalid else 0
    blocked_ids = blocking_document_ids(exception_ledger_path, source)
    uploadable: list[tuple[Path, Any]] = []
    excluded_by_ledger: list[str] = []
    for path, receipt in valid:
        document_ids = {str(code) for code in receipt.invoice_codes if str(code)} or {receipt.receipt_id}
        if "*" in blocked_ids or document_ids.intersection(blocked_ids):
            excluded_by_ledger.append(receipt.receipt_id)
            continue
        uploadable.append((path, receipt))
    valid = uploadable
    if excluded_by_ledger:
        print(f"异常台账已排除 {len(excluded_by_ledger)} 张，不会真实上传：{excluded_by_ledger[:5]}")
    if not valid:
        print(f"没有全流程通过的 receipt；真实上传已停止。异常台账：{exception_ledger_path}", file=sys.stderr)
        return 3
    try:
        api = KdzwyApi(config)
    except ApiError as exc:
        print(f"无法加载账簿会话：{exc}", file=sys.stderr)
        return 2
    verified_attachment_hashes: set[str] = set()
    try:
        failed, processed = run_confirm_sequential(
            valid, api, paths, exception_ledger_path, source,
            verified_attachment_hashes if source == "bank" else None,
        )
    finally:
        if hasattr(api, "close"):
            api.close()
    if source == "bank":
        from .bank_upload_report import report_unuploaded_bank_pdfs
        split_root = runtime_root / "generated" / "bank_receipts"
        exception_output = runtime_root / "generated" / "bank_exception"
        try:
            report = report_unuploaded_bank_pdfs(split_root, exception_output, verified_attachment_hashes)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"银行未上传PDF清单生成失败：{exc}；本批提交结果仍以以上逐张回查为准。", file=sys.stderr)
        else:
            print(f"银行本次未确认上传PDF：{report['unuploadedPdfCount']}份；清单及副本：{exception_output}")
    if failed:
        print(f"批次已停止：本批成功 {processed} 张，下一张失败，后续未执行。", file=sys.stderr)
        logger.error("批次中断: 已处理=%s", processed)
    else:
        print(f"批次完成：串行成功处理 {processed} 张。")
        logger.info("批次完成: processed=%s", processed)
    return 1 if (failed or invalid) else 0


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if '--help' in arguments or '-h' in arguments:
        return _main(arguments)
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument('--project-root', type=Path, default=project_root())
    probe.add_argument('--runtime-root', type=Path)
    probe.add_argument('--source', default='all')
    options, _ = probe.parse_known_args(arguments)
    workspace = options.runtime_root or options.project_root / 'runtime/workspaces/_manual'
    if not workspace.is_absolute(): workspace = options.project_root / workspace
    try:
        result = _main(arguments)
        record_event(workspace, {'source': options.source, 'status': 'batch_finished', 'exitCode': result,
            'reason': '批处理结束；退出码0也不等同于每条记录均已上传，逐条见明细'})
        return result
    except BaseException as exc:
        record_event(workspace, {'source': options.source, 'status': 'batch_aborted', 'error': str(exc), 'errorType': type(exc).__name__})
        raise
    finally:
        safe_export(workspace)


if __name__ == "__main__":
    raise SystemExit(main())
