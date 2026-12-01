from unittest.mock import Mock
import pytest

from KingdeeReceiptUploader.account_structure import validate_receivable_payable_accounts
from KingdeeReceiptUploader.models import Receipt, ReceiptError
from KingdeeReceiptUploader.workflow import process_one
from KingdeeReceiptUploader.final_template_sample import validate_filled_entries


def api_for(number="220203", name="上海云上鑫智能科技有限公司", nested=False):
    api = Mock()
    row = {"id": "s", "number": number, "fullName": "应付账款_" + name, "name": name}
    rows = [{"id": "root", "number": number[:4], "child": [row]}] if nested else [row]
    api.get_subject_tree.return_value = {"rows": rows}
    api.get_items_v1.side_effect = lambda cls, **kw: {
        "rows": [{"id": "supplier-1539", "number": "1539", "name": "上海云上鑫智能科技有限公司"}] if cls == 5 else []}
    return api


@pytest.mark.parametrize("number", ["220203", "112203"])
def test_blocks_counterparty_as_level_two_before_any_write(number):
    api = api_for(number)
    receipt = Receipt("test", {"entries": [{"accountId": "s", "accountNumber": number}]})
    with pytest.raises(ReceiptError, match="二级科目"):
        process_one(receipt, api)
    api.save_voucher_v1.assert_not_called()
    api.upload_invoice_pdf_v1.assert_not_called()
    api.get_dynamic_system_params.assert_not_called()


def test_rmb_account_with_itemclass_is_allowed():
    api = api_for("220201", "人民币户")
    validate_receivable_payable_accounts(api, [{
        "accountId": "s", "accountNumber": "220201",
        "auxiliary": {"itemClassId": 5, "id": "supplier-1539", "name": "上海云上鑫智能科技有限公司"}}])


def test_real_parentage_and_id_only_entries_cannot_bypass():
    api = api_for("2202001", nested=True)
    with pytest.raises(ReceiptError, match="二级科目"):
        validate_receivable_payable_accounts(api, [{"accountId": "s"}])


def test_missing_remote_catalog_blocks():
    api = api_for()
    api.get_subject_tree.return_value = {}
    with pytest.raises(ReceiptError, match="目录不可用"):
        validate_receivable_payable_accounts(api, [{"accountNumber": "220203"}])


def test_analysis_validation_also_blocks():
    decision = {"filledEntries": [
        {"accountNumber": "220203", "accountId": "s", "dc": 1, "amount": 1},
        {"accountNumber": "100201", "accountId": "b", "dc": -1, "amount": 1}]}
    context = {
        "dynamicAccountCatalog": {"accounts": [
            {"id": "s", "number": "220203", "fullName": "应付账款_上海云上鑫智能科技有限公司"},
            {"id": "b", "number": "100201", "fullName": "银行存款"}]},
        "dynamicItemClassCatalog": {"classes": [
            {"itemClassId": 5, "items": [{"id": "1539", "name": "上海云上鑫智能科技有限公司"}]}]}}
    assert any("二级科目" in e for e in validate_filled_entries(decision, context))
