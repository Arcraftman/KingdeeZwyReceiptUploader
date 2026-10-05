from __future__ import annotations

import json
from types import SimpleNamespace

from KingdeeReceiptUploader.bank_receipt_verifier import verify_bank_pdf_links, verify_bank_receipts
from KingdeeReceiptUploader.preupload_review import build_preupload_report
from KingdeeReceiptUploader.upload_eligibility import analysis_rejection_reason, partition_by_analysis


def test_low_confidence_and_missing_analysis_are_not_eligible():
    ready = {"status": "success", "analysisStatus": "ready_for_review", "templatePath": "purchase/item.json", "confidence": 0.95}
    assert analysis_rejection_reason(ready) == ""
    assert analysis_rejection_reason({**ready, "confidence": 0.89})
    assert analysis_rejection_reason({**ready, "confidence": "nan"})
    assert analysis_rejection_reason(None)


def test_partial_batch_preserves_ready_order_and_lists_low_confidence(tmp_path):
    base = {"status": "success", "analysisStatus": "ready_for_review", "templatePath": "purchase/item.json"}
    receipts = [
        (tmp_path / f"receipt_{code}" / "receipt.json", SimpleNamespace(invoice_codes=[code], receipt_id=code))
        for code in ("ready1", "low", "ready2")
    ]
    analyses = {"ready1": {**base, "confidence": 0.95}, "low": {**base, "confidence": 0.59}, "ready2": {**base, "confidence": 0.99}}
    eligible, excluded = partition_by_analysis(receipts, analyses, "purchase")
    assert [receipt.receipt_id for _, receipt in eligible] == ["ready1", "ready2"]
    assert [item["documentId"] for item in excluded] == ["low"]


def test_bank_verification_ignores_held_receipt_but_checks_ready_receipt(tmp_path):
    root = tmp_path / "bank"
    for key in ("held", "ready"):
        folder = root / "automatic" / f"receipt_{key}"
        folder.mkdir(parents=True)
        (folder / "receipt.json").write_text(json.dumps({"receiptId": f"bank-demo-{key}", "draft": False, "voucher": {"attachmentFiles": []}}))
    report = verify_bank_pdf_links(root, excluded_record_keys={"held"})
    assert report["pendingReceiptCount"] == 1
    assert report["missingPdfCount"] == 1
    verification = verify_bank_receipts(root, excluded_record_keys={"held"})
    assert verification["summary"]["receiptCount"] == 1


def test_preupload_report_separates_low_confidence_from_other_receipts(tmp_path):
    root = tmp_path / "generated"
    receipt_root = root / "receipts" / "purchase"
    analysis_root = root / "ocr" / "purchase"
    analysis_root.mkdir(parents=True)
    analyses = {}
    for code, confidence in (("low", 0.6), ("high", 0.95)):
        folder = receipt_root / f"receipt_{code}"
        folder.mkdir(parents=True)
        (folder / "receipt.json").write_text(json.dumps({"receiptId": code, "voucher": {"invoiceCodes": [code], "entries": []}}))
        analyses[code] = {"status": "success", "analysisStatus": "ready_for_review", "templatePath": "purchase/item.json", "confidence": confidence}
    (analysis_root / "template_analysis.json").write_text(json.dumps(analyses))
    report = build_preupload_report(receipt_root, tmp_path / "review.json", exclude_unready=True)
    assert report["summary"]["excludedCount"] == 1
    assert report["excluded"][0]["invoiceCode"] == "low"
    assert report["summary"]["receiptCount"] == 1
    assert report["summary"]["warningCount"] > 0  # High confidence still needs ordinary voucher validation.
