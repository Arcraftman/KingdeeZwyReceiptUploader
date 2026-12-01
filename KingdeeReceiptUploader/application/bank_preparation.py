"""Bank receipt preparation using existing validated analysis."""
from __future__ import annotations

import json
import sys
from dataclasses import replace

from KingdeeReceiptUploader.accountbook_resolver import resolve_defaults
from KingdeeReceiptUploader.api import KdzwyApi
from KingdeeReceiptUploader.bank_final_receipts import BankFinalReceiptError, generate_bank_final_receipts, validate_bank_analysis_rules
from KingdeeReceiptUploader.config import AppConfig
from KingdeeReceiptUploader.pipeline_paths import resolve_config_path
from KingdeeReceiptUploader.user_context import resolve_current_user

from .context import PipelineContext



def run_bank_preparation(context: PipelineContext, bank_matched):
    ROOT = context.root
    analysis_stage = context.analysis_stage
    app_config_path = context.app_config_path
    company = context.company
    expected_company = context.expected_company
    mode = context.mode
    month = context.month
    receipt_dir = context.receipt_dir
    settings = context.settings
    bank_ocr_output = resolve_config_path(str(context.paths_config["receipts_ocr_dir"]), context.root, context.company, context.month, context.pipeline_source_key)
    bank_analysis_path = bank_ocr_output / "template_analysis.json"
    from .bank_pipeline import _verify_pdf_gate, _submit_existing_bank
    if analysis_stage not in {"existing", "all"}:
        print("银行最终 receipt 只能由 stage=prepare、send 或 all 生成。", file=sys.stderr)
        return 2
    try:
        bank_analysis = json.loads(bank_analysis_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"缺少或无法读取已批准银行 LLM 分析：{bank_analysis_path}：{exc}", file=sys.stderr)
        return 2
    if not isinstance(bank_analysis, dict):
        print(f"银行 LLM 分析必须是 JSON 对象：{bank_analysis_path}", file=sys.stderr)
        return 2
    missing_bank_analysis = sorted(set(bank_matched) - set(bank_analysis))
    for key in missing_bank_analysis:
        bank_analysis[key] = {"analysisStatus": "blocked", "reason": "缺少银行模板分析，本次跳过"}
    validation_exceptions = []
    for key, record in bank_matched.items():
        current_analysis = bank_analysis.get(key)
        if isinstance(current_analysis, dict) and current_analysis.get("analysisStatus") == "ready_for_review":
            try:
                validate_bank_analysis_rules(record, current_analysis, template_root=getattr(context, "template_root", None))
            except BankFinalReceiptError as exc:
                validation_exceptions.append({"documentId": key, "errorType": "bank_preparation_validation", "active": True,
                    "reason": str(exc), "statement": record.get("statement"), "receipt": record.get("receipt")})
                current_analysis["preparationValidation"] = {
                    "previousAnalysisStatus": current_analysis["analysisStatus"],
                    "previousReason": current_analysis.get("reason"), "error": str(exc)}
                current_analysis["analysisStatus"] = "blocked"
                current_analysis["reason"] = f"提交前校验未通过，本次跳过：{exc}"
    if validation_exceptions or missing_bank_analysis:
        temporary = bank_analysis_path.with_suffix('.validation.tmp')
        temporary.write_text(json.dumps(bank_analysis, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(bank_analysis_path)
        exception_path = context.map_path.parent / 'preparation_exceptions.json'
        exception_path.write_text(json.dumps({"exceptions": validation_exceptions,
            "missingAnalysis": missing_bank_analysis}, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"银行提交前异常分流：校验未通过 {len(validation_exceptions)} 条，缺少分析 {len(missing_bank_analysis)} 条；已记录并跳过。")
    else:
        exception_path = context.map_path.parent / 'preparation_exceptions.json'
        if exception_path.is_file():
            previous = json.loads(exception_path.read_text(encoding='utf-8'))
            for item in previous.get('exceptions', []):
                if bank_analysis.get(item.get('documentId'), {}).get('analysisStatus') == 'ready_for_review':
                    item['active'] = False
                    item['resolution'] = '当前分析已通过提交前校验，历史异常已解决'
            exception_path.write_text(json.dumps(previous, ensure_ascii=False, indent=2), encoding='utf-8')

    if mode == "analysis-only":
        print("已批准银行 LLM 分析检查完成；analysis-only 不生成 receipt。")
        return 0
    if mode == "prepare" or analysis_stage == "all":
        context.checkpoint("bank_prepare")
        try:
            prepare_config = AppConfig.from_json(app_config_path, ROOT)
            prepare_api = KdzwyApi(replace(prepare_config, expected_company=expected_company))
            prepare_api.get_dynamic_system_params()
            resolved = resolve_defaults(prepare_api, settings)
            voucher_defaults = dict(resolved["voucher_defaults"])
            voucher_defaults["user_name"] = resolve_current_user(prepare_api)["userName"]
            generation = generate_bank_final_receipts(
                bank_matched,
                bank_analysis,
                receipt_dir,
                company,
                month,
                voucher_defaults,
                draft=False,
                overwrite=True,
                template_root=context.template_root,
            )
        except (BankFinalReceiptError, OSError, ValueError) as exc:
            print(f"银行最终 receipt 生成失败：{exc}", file=sys.stderr)
            return 2
        finally:
            if "prepare_api" in locals() and hasattr(prepare_api, "close"):
                prepare_api.close()
        print(
            f"银行 receipt 生成完成：匹配记录={generation['summary']['matchedRecordCount']}，"
            f"有效 receipt={generation['summary']['receiptCount']}，"
            f"新生成={generation['summary']['generatedCount']}，"
            f"已存在未覆盖={generation['summary']['reusedCount']}，"
            f"分析未就绪={generation['summary']['blockedAnalysisCount']}"
        )
        if mode == "prepare":
            print("待上传 receipt 已生成，进入verify检查PDF绑定。")
            return _verify_pdf_gate(context)
        if generation["summary"]["blockedAnalysisCount"]:
            print(
                f"分析未就绪 {generation['summary']['blockedAnalysisCount']} 条，"
                "已记入 bank_receipt_generation.report.json；本次只提交通过分析的 receipt。"
            )

    return _submit_existing_bank(context)



