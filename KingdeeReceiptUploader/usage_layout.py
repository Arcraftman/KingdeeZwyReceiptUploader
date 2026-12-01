"""Explicit column mapping for usage-confirmation exports."""
import re

DEFAULT_USAGE_LAYOUT = {
    "sheet": "sheet1", "header_row": 1, "selected_value": "是",
    "columns": {
        "selected": "B", "invoice_number": "C", "invoice_date": "F",
        "net_amount": "G", "invoice_tax": "H", "deductible_tax": "I",
        "supplier_name": "K",
    },
}


def validate_usage_layout(value):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != set(DEFAULT_USAGE_LAYOUT):
        raise ValueError("usage_confirmation_layout必须包含sheet、header_row、selected_value、columns")
    if not isinstance(value["sheet"], str) or not value["sheet"].strip():
        raise ValueError("usage_confirmation_layout.sheet不能为空")
    if type(value["header_row"]) is not int or value["header_row"] < 1:
        raise ValueError("usage_confirmation_layout.header_row必须为正整数")
    if not isinstance(value["selected_value"], str) or not value["selected_value"]:
        raise ValueError("usage_confirmation_layout.selected_value不能为空")
    columns = value["columns"]
    if not isinstance(columns, dict) or set(columns) != set(DEFAULT_USAGE_LAYOUT["columns"]):
        raise ValueError("usage_confirmation_layout.columns字段不完整或包含未知字段")
    if any(not isinstance(v, str) or not re.fullmatch(r"[A-Z]{1,3}", v) for v in columns.values()):
        raise ValueError("用途表列配置必须为大写Excel列字母")
    if len(set(columns.values())) != len(columns):
        raise ValueError("用途表不同字段不能使用同一列")
    return {**value, "columns": dict(columns)}
