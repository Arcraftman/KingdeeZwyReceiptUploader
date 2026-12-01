"""Offline regressions for the user-supplied October 12 screenshots."""
import json
from pathlib import Path

import pytest

from KingdeeReceiptUploader.auxiliary_items import read_item_pages
from KingdeeReceiptUploader.preload_items import preload_items
from KingdeeReceiptUploader.voucher_templates import TemplateContext, VoucherTemplateEngine
from KingdeeReceiptUploader.ocr.rendering import enforce_template_explanation
from KingdeeReceiptUploader.ocr.models import OcrArtifact
from test_weiyu_template_routing import _assert_one, _route

ROOT = Path(__file__).resolve().parents[1]
PURCHASE = ROOT / "templates/company_17867515/purchase"


class CatalogApi:
    def __init__(self):
        self.created = []
        self.pages = []

    def get_items_v1(self, class_id, page_size=500, page=1):
        self.pages.append((class_id, page))
        if class_id != 5:
            return {"rows": [], "records": 0, "totalPage": 1}
        rows = ([{"id": str(i), "number": str(i), "name": f"供应商{i}"} for i in range(500)]
                if page == 1 else [{"id": "old-1539", "number": "1539", "name": "上海云上鑫智能科技有限公司"},
                                   {"id": "old-007", "number": "007", "name": "重庆京东盛际小额贷款有限公司"}])
        return {"rows": rows, "records": 502, "totalPage": 2}

    def get_next_item_number_v1(self, class_id):
        return "2000"

    def create_item_v1(self, class_id, number, name):
        self.created.append(name)
        return {"id": "new", "number": number, "name": name}


def test_preload_reuses_existing_suppliers_beyond_page_one(tmp_path):
    api = CatalogApi()
    names = ["上海云上鑫智能科技有限公司", "重庆京东盛际小额贷款有限公司"]
    result = preload_items(api, tmp_path, None, wanted_items={5: names})
    assert result.resolve(5, names[0])["number"] == "1539"
    assert result.resolve(5, names[1])["number"] == "007"
    assert api.created == []
    assert (5, 2) in api.pages


def test_preload_typography_alias_does_not_create_duplicate(tmp_path):
    api = CatalogApi()
    name = " 上海云上鑫 智能科技有限公司 "
    result = preload_items(api, tmp_path, None, wanted_items={5: [name]})
    assert result.resolve(5, name)["id"] == "old-1539"
    assert api.created == []


def test_repeated_page_fails_before_creation(tmp_path):
    api = CatalogApi()
    original = api.get_items_v1
    api.get_items_v1 = lambda cls, **kw: original(cls, page=1)
    with pytest.raises(ValueError, match="分页重复"):
        preload_items(api, tmp_path, None, wanted_items={5: ["不存在供应商"]})
    assert api.created == []


def test_missing_supplier_created_once(tmp_path):
    api = CatalogApi()
    result = preload_items(api, tmp_path, None, wanted_items={5: ["新供应商", "新 供应商"]})
    assert len(result.created) == 1
    assert len(api.created) == 1


@pytest.mark.parametrize("product", [
    "新能源汽车商业保险示范条款（试行）",
    "机动车交通事故责任强制保险条款（2020版）",
    "附加车主交通不便津贴保险款",
    "附加随车行李物品损失保险",
    "驾乘人员人身意外伤害保险（2022版）",
])
def test_financial_category_vehicle_insurance_routes_to_auto_expense(product):
    _assert_one("purchase", "电子发票 *金融服务* " + product, "expense-21")


def test_generic_finance_and_insurer_do_not_imply_bank_fee():
    assert _route("purchase", "电子发票 *金融服务* 财产保险 中国太平洋财产保险股份有限公司") == []
    _assert_one("purchase", "电子发票 *直接收费金融服务* 结算手续费", "expense-20")


def test_template_summary_amounts_and_rmb_accounts():
    templates = [json.loads(p.read_text(encoding="utf-8")) for p in PURCHASE.glob("*_template.json")]
    fee = next(t for t in templates if t["id"] == "expense-20")
    insurance = next(t for t in templates if t["id"] == "expense-21")
    context = TemplateContext(invoice_code="26317000003363605610", sales_map={}, accountbook={}, source={},
                              purchase_map={"26317000003363605610": {"amount": 5138.37, "taxAmount": 308.30, "totalAmount": 5446.67}})
    assert VoucherTemplateEngine([fee]).render(fee, context)["summary"] == "银行手续费"
    assert VoucherTemplateEngine([insurance]).render(insurance, context)["summary"] == "车辆保险费 26317000003363605610"
    assert [(e["dc"], e["accountSelector"]["number"], e["amountFrom"]) for e in insurance["entries"]] == [
        (1, "560216", "purchase_map.amount"), (1, "22210101", "purchase_map.taxAmount"),
        (-1, "220201", "purchase_map.totalAmount")]
    for template in templates:
        for entry in template["entries"]:
            if entry.get("auxiliary", {}).get("itemClassId") == 5:
                assert entry["accountSelector"]["number"] == "220201"
    sales = next((ROOT / "templates/company_17867515/sales").glob("*_template.json"))
    for entry in json.loads(sales.read_text(encoding="utf-8"))["entries"]:
        if entry.get("auxiliary", {}).get("itemClassId") == 1:
            assert entry["accountSelector"]["number"] == "112201"


def test_insurance_renders_screenshot_amounts_and_existing_supplier(tmp_path):
    metadata = tmp_path / "ocr.json"
    metadata.write_text('{"fields": {}}', encoding="utf-8")
    artifact = OcrArtifact(invoice_code="26317000003363605610", source_pdf=tmp_path / "invoice.pdf",
                           source_folder="purchase", source_side="purchase", output_dir=tmp_path,
                           text_path=tmp_path / "ocr.txt", metadata_path=metadata,
                           text="金融服务 新能源汽车商业保险", engine="fixture", status="success")
    decision = {"templatePath": "purchase/费用_增值税发票_往来结算_车辆保险费_人民币_template.json"}
    context = {
        "businessMapValues": {"amount": 5138.37, "taxAmount": 308.30, "totalAmount": 5446.67,
                              "supplierName": "中国太平洋财产保险股份有限公司上海分公司"},
        "dynamicAccountCatalog": {"accounts": [{"number": n, "id": "account-" + n, "fullName": n}
                                               for n in ["560216", "22210101", "220201"]]},
        "dynamicItemClassCatalog": {"供应商": {"itemClassId": 5, "items": [{"id": "existing-insurer",
                                      "number": "1635", "name": "中国太平洋财产保险股份有限公司上海分公司"}]}},
    }
    enforce_template_explanation(decision, artifact, PURCHASE.parent, context)
    entries = decision["filledEntries"]
    assert [(e["dc"], e["accountNumber"], e["amount"]) for e in entries] == [
        (1, "560216", 5138.37), (1, "22210101", 308.30), (-1, "220201", 5446.67)]
    assert entries[-1]["auxiliary"]["id"] == "existing-insurer"
    assert entries[-1]["auxiliary"]["number"] == "1635"
