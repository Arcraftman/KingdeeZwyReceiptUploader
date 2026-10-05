"""Run one existing OCR artifact through the normal classifier using local Ollama.

This diagnostic never invokes voucher generation or upload. It does not alter
the project's cloud model configuration or the original OCR/analysis files.
"""
from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from KingdeeReceiptUploader.bank_final_receipts import build_bank_ocr_artifacts, load_bank_records
from KingdeeReceiptUploader.bank_final_receipts import source_values as bank_source_values
from KingdeeReceiptUploader.final_template_sample import build_final_template_context, load_final_template_sample
from KingdeeReceiptUploader.ocr.models import OcrArtifact
from KingdeeReceiptUploader.ocr.selector import OpenAICompatibleTemplateSelector
from KingdeeReceiptUploader.ocr.service import analyze_ocr_and_choose_template


class RecordingSelector(OpenAICompatibleTemplateSelector):
    def choose(self, ocr_text, templates, invoice_code="", final_template_context=None,
               business_rules="", verified_memory=None, prompt_path=None):
        self.candidate_paths = [str(row.get("path") or "") for row in templates]
        self.last_decision = super().choose(
            ocr_text, templates, invoice_code,
            final_template_context=final_template_context,
            business_rules=business_rules,
            verified_memory=verified_memory,
            prompt_path=prompt_path,
        )
        return self.last_decision


class CompactLocalSelector(RecordingSelector):
    """Use the same company/rule prompt with template-only candidate payload."""

    cooldown_seconds = 10.0

    def choose(self, ocr_text, templates, invoice_code="", final_template_context=None,
               business_rules="", verified_memory=None, prompt_path=None):
        self.candidate_paths = [str(row.get("path") or "") for row in templates]
        candidates = [{key: row.get(key) for key in
                       ("id", "name", "path", "decisionCode", "businessType", "documentBlock",
                        "documentType", "keywords", "matchRules") if row.get(key) is not None}
                      for row in templates]
        if prompt_path is None:
            raise ValueError("缺少公司分类提示词")
        prompt = prompt_path.read_text(encoding="utf-8").split("# 唯一允许的输出结构", 1)[0]
        replacements = {
            "<<BUSINESS_RULES>>": business_rules,
            "<<VERIFIED_MEMORY>>": "[]",
            "<<INVOICE_CODE>>": invoice_code,
            "<<OCR_TEXT>>": ocr_text[:6000],
            "<<TEMPLATE_CATALOG>>": json.dumps(candidates, ensure_ascii=False),
            "<<FINAL_CONTEXT>>": "{}（本次只测试模板匹配，不生成分录）",
        }
        for key, value in replacements.items():
            prompt = prompt.replace(key, value)
        prompt += ("\n\n# 本机模板匹配输出约束\n"
                   "只判断模板，按候选原文复制 templatePath、templateId、decisionCode。"
                   "如果候选唯一且 OCR 支持该业务，三个字段不得为空；"
                   "若证据不足则三个字段全空且 confidence<=0.60。"
                   "reason 不超过60字。仅输出 templatePath、templateId、decisionCode、confidence、reason 五个 JSON 字段。")
        source = Path(self.candidate_paths[0]).parts[0] if self.candidate_paths else ""
        # Short sales invoices fit the smaller context; longer OCR and the
        # purchase/bank rule sets retain headroom to avoid prompt truncation.
        context_size = 4096 if source == "sales" and len(ocr_text) <= 4000 else 8192
        body = {
            "model": self.model,
            "stream": False,
            "think": False,
            "format": {
                "type": "object",
                "properties": {
                    "templatePath": {"type": "string"},
                    "templateId": {"type": "string"},
                    "decisionCode": {"type": "string"},
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["templatePath", "templateId", "decisionCode", "confidence", "reason"],
            },
            "options": {"temperature": 0, "num_ctx": context_size, "num_predict": 250},
            "messages": [
                {"role": "system", "content": "你只负责从给定候选复制模板标识，不生成会计分录。只返回JSON对象。"},
                {"role": "user", "content": prompt},
            ],
        }
        request = urllib.request.Request(
            "http://127.0.0.1:11434/api/chat",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        # This audit is deliberately sequential; give the small GPU a quiet
        # interval between records without unloading and reloading the model.
        time.sleep(self.cooldown_seconds)
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        parsed = json.loads(payload["message"]["content"])
        if not isinstance(parsed, dict):
            raise ValueError("本机模型未返回JSON对象")
        raw_template_path = str(parsed.get("templatePath") or "")
        try:
            confidence = float(parsed.get("confidence"))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence <= 0.60:
            # The classifier contract reserves this range for ambiguous cases.
            # Preserve the raw answer for audit, but do not treat its conflicting
            # template identifier as an approved selection.
            parsed.update({"templatePath": "", "templateId": "", "decisionCode": ""})
        parsed.update({
            "status": "success" if parsed.get("templatePath") else "blocked",
            "selectionMode": "ollama_native_compact",
            "modelRawTemplatePath": raw_template_path,
            "llmAttempted": True,
            "llmProvider": "Local Ollama",
            "llmModel": self.model,
            "promptEvalCount": payload.get("prompt_eval_count"),
            "evalCount": payload.get("eval_count"),
            "llmDurationSeconds": round(float(payload.get("total_duration") or 0) / 1e9, 2),
        })
        self.last_decision = parsed
        return parsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ocr-json", type=Path, required=True)
    parser.add_argument("--template-root", type=Path, required=True)
    parser.add_argument("--reference-analysis", type=Path)
    parser.add_argument("--source-map", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="qwen3:latest")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434/v1/chat/completions")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--compact", action="store_true", help="Use Ollama native JSON mode with template-only payload")
    parser.add_argument("--cooldown-seconds", type=float, default=10.0,
                        help="Quiet interval before a local model request (default: 10 seconds)")
    args = parser.parse_args()
    if args.cooldown_seconds < 0:
        parser.error("--cooldown-seconds must be nonnegative")
    parsed_url = urlsplit(args.endpoint)
    if parsed_url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("本测试只允许本机 Ollama 接口")
    source_json = args.ocr_json.resolve()
    metadata = json.loads(source_json.read_text(encoding="utf-8"))
    source_txt = source_json.with_name("ocr.txt")
    bank_record = None
    if str(metadata.get("sourceFolder") or "") == "bank":
        if not args.source_map:
            parser.error("银行 OCR 必须指定 --source-map")
        map_path = args.source_map.resolve()
        records, _ = load_bank_records(map_path, map_path.with_name("bank_map.report.json"))
        bank_artifact = next((row for row in build_bank_ocr_artifacts(records)
                              if row.metadata_path.resolve() == source_json), None)
        if bank_artifact is None:
            parser.error(f"bank_map 中没有对应 OCR：{source_json}")
        invoice_code = bank_artifact.invoice_code
        bank_record = records[invoice_code]
    else:
        invoice_code = str(metadata["invoiceCode"])
    reference = {}
    if args.reference_analysis and args.reference_analysis.is_file():
        analysis = json.loads(args.reference_analysis.read_text(encoding="utf-8"))
        reference = analysis.get(invoice_code, {})
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ollama-template-test-") as tmp:
        output_dir = Path(tmp) / "sample"
        output_dir.mkdir()
        metadata_path = output_dir / "ocr.json"
        text_path = output_dir / "ocr.txt"
        shutil.copy2(source_json, metadata_path)
        shutil.copy2(source_txt, text_path)
        artifact = OcrArtifact(
            invoice_code=invoice_code,
            source_pdf=bank_artifact.source_pdf if bank_record is not None else Path(str(metadata.get("sourcePdf") or "")),
            source_folder=str(metadata["sourceFolder"]),
            source_side=str(metadata.get("sourceSide") or metadata["sourceFolder"]),
            output_dir=output_dir,
            text_path=text_path,
            metadata_path=metadata_path,
            text=text_path.read_text(encoding="utf-8"),
            engine=str(metadata.get("engine") or ""),
            status=str(metadata.get("status") or ""),
        )
        selector_class = CompactLocalSelector if args.compact else RecordingSelector
        selector = selector_class(
            api_key="local-ollama", endpoint=args.endpoint, model=args.model,
            timeout=args.timeout, provider_name="Local Ollama", enable_thinking=False,
        )
        if args.compact:
            selector.cooldown_seconds = args.cooldown_seconds
        context = None
        if reference and args.source_map and args.source_map.is_file():
            if bank_record is not None:
                map_values = bank_source_values(bank_record)
            else:
                source_map = json.loads(args.source_map.read_text(encoding="utf-8"))
                map_values = source_map.get(artifact.invoice_code, {})
            account_rows = []
            item_catalog = {}
            for entry in reference.get("filledEntries", []):
                account_rows.append({
                    "id": str(entry.get("accountId") or ""),
                    "number": str(entry.get("accountNumber") or ""),
                    "fullName": str(entry.get("accountName") or ""),
                })
                auxiliary = entry.get("auxiliary")
                if isinstance(auxiliary, dict) and auxiliary.get("id"):
                    label = str(auxiliary.get("itemClass") or "供应商")
                    item_catalog[label] = {
                        "itemClassId": auxiliary.get("itemClassId"),
                        "items": [auxiliary],
                    }
            sample = load_final_template_sample(args.template_root / "final_template_sample.json")
            context = build_final_template_context(sample, account_rows, item_catalog,
                                                   source=artifact.source_folder, map_values=map_values)
            context["businessMapValues"] = map_values
        service_error = ""
        try:
            decision = analyze_ocr_and_choose_template(artifact, args.template_root, selector,
                                                       final_template_context=context)
        except Exception as exc:
            service_error = str(exc)
            decision = getattr(selector, "last_decision", {})
    elapsed = round(time.perf_counter() - start, 2)
    selected_path = str(decision.get("templatePath") or "")
    report = {
        "model": args.model,
        "endpoint": args.endpoint,
        "source": str(source_json),
        "promptFiles": [
            str((args.template_root / "prompts" / "invoice_classifier_prompt.txt").resolve()),
            str((args.template_root / "prompts" / f"{artifact.source_side}.md").resolve()),
        ],
        "elapsedSeconds": elapsed,
        "promptEvalCount": decision.get("promptEvalCount"),
        "evalCount": decision.get("evalCount"),
        "llmDurationSeconds": decision.get("llmDurationSeconds"),
        "testMode": "native_compact" if args.compact else "production_compatible",
        "status": decision.get("status"),
        "analysisStatus": decision.get("analysisStatus"),
        "llmAttempted": decision.get("llmAttempted"),
        "selectionMode": decision.get("selectionMode"),
        "candidateCount": decision.get("templateCandidates"),
        "candidateCountBeforeRules": decision.get("templateCandidatesBeforeRules"),
        "templatePath": selected_path,
        "modelRawTemplatePath": decision.get("modelRawTemplatePath"),
        "templateId": decision.get("templateId"),
        "decisionCode": decision.get("decisionCode"),
        "confidence": decision.get("confidence"),
        "reason": decision.get("reason"),
        "validation": decision.get("validation"),
        "serviceError": service_error,
        "candidatePaths": getattr(selector, "candidate_paths", []),
        "validationContext": "historical validated account/item entries" if context else "none",
        "referenceTemplatePath": reference.get("templatePath", ""),
        "matchesReference": selected_path == str(reference.get("templatePath")) if reference else None,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    expected_block = (report["matchesReference"] is True and not report["referenceTemplatePath"]
                      and report["status"] == "blocked")
    return 0 if (report["matchesReference"] is True and report["status"] == "success") or expected_block else 1


if __name__ == "__main__":
    raise SystemExit(main())
