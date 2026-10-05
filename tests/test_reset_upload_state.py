import json
from pathlib import Path

import pytest

from KingdeeReceiptUploader.commands.reset_upload_state import reset_workspace_uploads
from KingdeeReceiptUploader.pipeline_state import exclusive_job_lock, PipelineStateError


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def fixture_batch(root):
    for source, layout in [("bank", "manual"), ("purchase", "automatic")]:
        put(root / f"generated/receipts/{source}/{layout}/receipt_one/receipt.json", {
            "receiptId": source + "-one", "uploaded": True,
            "voucher": {"attachmentFiles": [{"path": "original.pdf"}]},
        })
        put(root / f"processing/uploads/{source}.json", {
            "receipt_id": source + "-one", "tenant": "https://host/23354445/db",
            "phase": "verified", "voucher_id": "old-id",
        })
    audit = root / "logs/run.jsonl"
    audit.parent.mkdir(parents=True)
    audit.write_text('\n'.join(json.dumps({"receiptId": s + "-one"}) for s in ("bank", "purchase")), encoding="utf-8")


def test_reset_removes_bank_journal_preserves_other_source_and_pdf(tmp_path):
    fixture_batch(tmp_path)
    result = reset_workspace_uploads(tmp_path, ("bank",), "23354445")
    assert result["cleared_upload_journals"] == 1
    assert not (tmp_path / "processing/uploads/bank.json").exists()
    assert (Path(result["upload_journal_backup"]) / "bank.json").is_file()
    assert (tmp_path / "processing/uploads/purchase.json").is_file()
    receipt = json.loads((tmp_path / "generated/receipts/bank/manual/receipt_one/receipt.json").read_text())
    assert "uploaded" not in receipt
    assert receipt["voucher"]["attachmentFiles"] == [{"path": "original.pdf"}]
    assert result["removed_audit_records"] == 1
    assert reset_workspace_uploads(tmp_path, ("bank",), "23354445")["cleared_upload_journals"] == 0


def test_wrong_target_does_not_mutate(tmp_path):
    fixture_batch(tmp_path)
    with pytest.raises(ValueError, match="target mismatch"):
        reset_workspace_uploads(tmp_path, ("bank",), "different")
    assert (tmp_path / "processing/uploads/bank.json").exists()
    assert json.loads((tmp_path / "generated/receipts/bank/manual/receipt_one/receipt.json").read_text())["uploaded"] is True


def test_running_job_blocks_reset(tmp_path):
    fixture_batch(tmp_path)
    with exclusive_job_lock(tmp_path / "state/bank/job.lock"):
        with pytest.raises(PipelineStateError):
            reset_workspace_uploads(tmp_path, ("bank",), "23354445")
    assert (tmp_path / "processing/uploads/bank.json").exists()
