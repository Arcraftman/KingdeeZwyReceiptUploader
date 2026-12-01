"""Small, explicit Excel workbook loaders."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook


def load_read_only_workbook(path: Path) -> Any:
    """Open a read-only workbook; the caller must close it."""
    if path.suffix.lower() == ".xls":
        return _LegacyWorkbook(path)
    return load_workbook(path.resolve(), read_only=True, data_only=True)


class _LegacySheet:
    def __init__(self, sheet: Any):
        self._sheet = sheet
        self.title = sheet.name

    def iter_rows(self, min_col=1, max_col=None, values_only=False):
        if not values_only:
            raise ValueError("Legacy XLS reader supports values_only=True")
        last = max_col or self._sheet.ncols
        for row in self._sheet.get_rows():
            values = [cell.value for cell in row]
            values.extend([None] * max(0, last - len(values)))
            yield tuple(values[min_col - 1:last])


class _LegacyWorkbook:
    def __init__(self, path: Path):
        import xlrd
        self._book = xlrd.open_workbook(str(path.resolve()), on_demand=True)
        self.worksheets = [_LegacySheet(sheet) for sheet in self._book.sheets()]

    def close(self):
        self._book.release_resources()


def load_value_workbook(path: Path) -> Any:
    """Load export-style workbooks whose merged ranges fail in read-only mode."""
    return load_workbook(path.resolve(), read_only=False, data_only=True)
