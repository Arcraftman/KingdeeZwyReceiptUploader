"""Reject customer/supplier auxiliary details modeled as AR/AP level-two accounts."""
from __future__ import annotations

from typing import Any, Mapping

from .auxiliary_items import normalize_item_name, read_item_pages
from .models import ReceiptError

ROOTS = ("1122", "2202")


def account_detail_errors(entries: list, accounts: list, items: list) -> list[str]:
    names = {normalize_item_name(row.get("name", "")) for row in items if isinstance(row, Mapping)}
    names.discard("")
    by_id = {str(row.get("id")): row for row in accounts if isinstance(row, Mapping)}
    by_number = {str(row.get("number")): row for row in accounts if isinstance(row, Mapping)}
    errors = []
    for index, entry in enumerate(entries, 1):
        number = str(entry.get("accountNumber") or "")
        account = by_id.get(str(entry.get("accountId"))) or by_number.get(number)
        if account is None:
            errors.append(f"第{index}行科目不在当前账套目录，无法校验：{number}")
            continue
        actual_number = str(account.get("number") or "")
        if number and actual_number != number:
            errors.append(f"第{index}行科目ID与编码不一致：{number}/{actual_number}")
            continue
        if not actual_number.startswith(ROOTS):
            continue
        # Prefer real tree parentage; flat catalogs use the standard 4+2 code.
        parent_number = str(account.get("_parentNumber") or "")
        parent = by_id.get(str(account.get("parentId") or ""))
        if parent is not None:
            parent_number = str(parent.get("number") or parent_number)
        second_level = parent_number in ROOTS if parent_number else len(actual_number) == 6
        if not second_level:
            continue
        name = str(account.get("name") or account.get("fullName") or account.get("accountName") or "")
        leaf = name.replace("＿", "_").rsplit("_", 1)[-1].strip()
        if normalize_item_name(leaf) in names:
            errors.append(
                f"第{index}行应收应付二级科目包含客户/供应商明细：{actual_number} {name}；"
                "应使用人民币户等结算科目并绑定ItemClass辅助对象，禁止把往来对象作为独立二级科目"
            )
    return errors


def validate_receivable_payable_accounts(api: Any, entries: list) -> None:
    # Entries without a number must be checked by the real account ID.
    if all(str(e.get("accountNumber") or "") and not str(e["accountNumber"]).startswith(ROOTS) for e in entries):
        return
    data = api.get_subject_tree(effective=0, expand=True)
    if not isinstance(data, Mapping) or not isinstance(data.get("rows"), list):
        raise ReceiptError("应收应付强校验失败：当前账套科目目录不可用")
    accounts = []

    def visit(rows, parent_number=""):
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            accounts.append(dict(row, _parentNumber=parent_number))
            for key in ("child", "children"):
                if isinstance(row.get(key), list):
                    visit(row[key], str(row.get("number") or ""))

    visit(data["rows"])
    items = read_item_pages(api, 1) + read_item_pages(api, 5)
    errors = account_detail_errors(entries, accounts, items)
    if errors:
        raise ReceiptError("应收应付科目强校验未通过：" + "；".join(errors))
