from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from KingdeeReceiptUploader.cli import run_confirm_sequential
from KingdeeReceiptUploader.models import ApiError, Receipt


class FakeApi:
    def __init__(self) -> None:
        self.dbid = "123"
        self.session_company_id = "1"
        self.accounting_origin = "https://example.test"
        self.calls: list[str] = []
        self.count = 0


class FakePaths:
    def __init__(self, root: Path) -> None:
        self.processing = root / "processing"
        self.logs = root / "logs"
        self.submitted = root / "submitted"
        self.failed = root / "failed"
        self.logs.mkdir()
        self.submitted.mkdir()
        self.failed.mkdir()


def make_receipt(receipt_id: str) -> Receipt:
    return Receipt(
        receipt_id=receipt_id,
        voucher={
            "date": "2026-07-01",
            "groupId": "g1",
            "groupName": "记",
            "summary": receipt_id,
            "attachments": 0,
            "userName": "用户",
            "entries": [
                {"lineNo": 1, "accountId": "a1", "accountNumber": "1122", "accountName": "应收账款", "dc": 1, "amount": 1, "amountFor": 1, "cur": "RMB", "rate": 1},
                {"lineNo": 2, "accountId": "a2", "accountNumber": "5001", "accountName": "销售收入", "dc": -1, "amount": 1, "amountFor": 1, "cur": "RMB", "rate": 1},
            ],
        },
        source=None,
        attachment_files=[],
    )


def test_sequential_upload_stops_after_failure() -> None:
    import KingdeeReceiptUploader.cli as cli

    original = cli.process_one
    calls: list[str] = []

    def fake_process(receipt: Receipt, api: FakeApi, journal=None, **kwargs) -> dict[str, str]:
        calls.append(receipt.receipt_id)
        if receipt.receipt_id == "r2":
            raise ApiError("模拟失败")
        return {"status": "submitted_and_verified", "voucherNo": receipt.receipt_id, "voucherId": receipt.receipt_id}

    cli.process_one = fake_process
    try:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = FakePaths(root)
            valid = [(root / "r1.json", make_receipt("r1")), (root / "r2.json", make_receipt("r2")), (root / "r3.json", make_receipt("r3"))]
            for path, _ in valid:
                path.write_text("{}", encoding="utf-8")
            failed, processed = run_confirm_sequential(valid, FakeApi(), paths, root / "exceptions.json", "sales")
            assert failed is True
            assert processed == 1
            assert calls == ["r1", "r2"]
            assert not (root / "submitted" / "r3.json").exists()
        print("串行上传失败即停测试通过")
    finally:
        cli.process_one = original


if __name__ == "__main__":
    test_sequential_upload_stops_after_failure()


def test_reused_upload_is_not_logged_as_new_submission(tmp_path, monkeypatch, capsys):
    from KingdeeReceiptUploader import cli
    paths = FakePaths(tmp_path)
    path = tmp_path / "receipt.json"
    path.write_text("{}")
    monkeypatch.setattr(cli, "process_one", lambda *a, **kw: {"status":"submitted_and_verified",
        "receiptId":"r1", "voucherNo":"记-1", "voucherId":"1", "uploadAction":"reused_verified",
        "completedAt":"2026-09-22T00:00:00+00:00", "remoteCheckedAt":"2026-09-29T00:00:00+00:00"})
    failed, count = run_confirm_sequential([(path, make_receipt("r1"))], FakeApi(), paths, tmp_path/"exceptions.json", "bank")
    output = capsys.readouterr().out
    assert not failed and count == 1
    assert "历史凭证远端复核通过（本次未新建）" in output
    assert "提交并回查成功" not in output


def test_legacy_success_state_is_removed_without_erasing_failures(tmp_path):
    import json
    from KingdeeReceiptUploader.cli import clear_legacy_completed_upload_state

    paths = FakePaths(tmp_path)
    receipt = tmp_path / "receipts" / "bank" / "automatic" / "receipt_one" / "receipt.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"receiptId": "bank-one", "uploaded": True,
                                   "uploadResult": {"voucherId": "old"}, "voucher": {}}))
    ledger = receipt.parent.parent / "bank_attachment_uploads.jsonl"
    ledger.write_text('{"receiptId":"bank-one"}\n')
    journal = paths.processing / "uploads" / "old.json"
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps({"receipt_id": "bank-one", "phase": "verified"}))
    audit = paths.logs / "run.jsonl"
    audit.write_text('\n'.join((json.dumps({"receiptId": "bank-one", "status": "submitted_and_verified"}),
                                json.dumps({"receiptId": "bank-one", "status": "failed_before_save"}))) + '\n')

    assert clear_legacy_completed_upload_state(tmp_path / "receipts" / "bank", paths) == 4
    data = json.loads(receipt.read_text())
    assert "uploaded" not in data and "uploadResult" not in data
    assert not ledger.exists() and not journal.exists()
    assert "failed_before_save" in audit.read_text()
    assert "submitted_and_verified" not in audit.read_text()
