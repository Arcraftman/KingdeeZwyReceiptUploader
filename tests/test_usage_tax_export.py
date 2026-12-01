from openpyxl import Workbook
import pytest

from KingdeeReceiptUploader.purchase_map import build_purchase_map, JMapError


def test_tax_export_selected_rows_and_partial_deduction(tmp_path):
    path = tmp_path / "usage.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "sheet1"
    sheet.append(["是否勾选*", "数电发票号码", "金额*", "票面税额*", "有效抵扣税额*", "开票日期*", "销售方纳税人名称"])
    sheet.append(["是", "26312000000000000001", 100, 13, 10, "2026-09-01 10:00:00", "供应商"])
    sheet.append(["否", "26312000000000000002", 200, 26, 26, "2026-09-01", "供应商"])
    workbook.save(path)
    result = build_purchase_map(path)
    assert len(result["map"]) == 1
    row = result["map"]["26312000000000000001"]
    assert (row["amount"], row["taxAmount"], row["totalAmount"]) == (103, 10, 113)
    assert result["report"]["summary"]["errorCount"] == 0
    sheet.cell(2, 5, 14)
    workbook.save(path)
    with pytest.raises(JMapError, match="超出"):
        build_purchase_map(path)


def test_explicit_layout_overrides_headers_and_skips_unselected(tmp_path):
    from KingdeeReceiptUploader.commands.initialize_company_month import normalize_input_settings
    from KingdeeReceiptUploader.month_config import MonthConfig
    from KingdeeReceiptUploader.matching import match_month_directory
    settings = normalize_input_settings(None)
    layout = settings["usage_confirmation_layout"]
    layout["sheet"] = "自定义"
    layout["header_row"] = 2
    layout["columns"] = dict(zip(layout["columns"], ["A", "B", "C", "D", "E", "F", "G"]))
    path = tmp_path / "usage_confirmation.xlsx"
    w = Workbook()
    s = w.active
    s.title = "自定义"
    s.append(["说明"])
    s.append(["自定义标题"] * 7)
    s.append(["是", "26312000000000000001", "2026-09-01", 100, 13, 13, "甲"])
    s.append(["否", "26312000000000000002", "2026-09-01", 200, 26, 26, "乙"])
    w.save(path)
    config = MonthConfig.from_mapping("company_1", "2026-09", settings)
    mapped = build_purchase_map(path, layout=config.usage_confirmation_layout)
    assert list(mapped["map"]) == ["26312000000000000001"]
    assert mapped["map"]["26312000000000000001"]["supplierName"] == "甲"
    matched = match_month_directory(tmp_path, config, tmp_path / "out")
    assert set(matched["map"]) == set(mapped["map"])
