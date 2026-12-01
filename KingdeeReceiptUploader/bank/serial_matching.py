"""Keep same-serial bank transactions separate; pair only unique amounts."""
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import re


def receipt_amount(receipt):
    path = Path(receipt['receipt']['ocrText'])
    text = path.read_text(encoding='utf-8-sig') if path.is_file() else ''
    # Currency-marked amounts only: never mistake account or serial numbers for money.
    values = {Decimal(v.replace(',', '')) for v in re.findall(
        r'(?:[￥¥]|CNY)\s*([0-9][0-9,]*\.[0-9]{2})(?![0-9])', text, re.I)}
    return next(iter(values)) if len(values) == 1 else None


def separate_same_serials(statements, receipts):
    output_s, output_r = defaultdict(list), defaultdict(list)
    for serial in sorted(set(statements) | set(receipts)):
        rows, pdfs = statements.get(serial, []), receipts.get(serial, [])
        if len(rows) <= 1 and len(pdfs) <= 1:
            output_s[serial].extend(rows)
            output_r[serial].extend(pdfs)
            continue
        amounts = [receipt_amount(pdf) for pdf in pdfs]
        row_amounts = [Decimal(str(row['transactionAmount'])) for row in rows]
        used = set()
        for position, row in enumerate(rows):
            key = f'{serial}__row{position + 1:04d}'
            output_s[key].append({**row, 'index': key, 'transactionSerial': serial})
            amount = row_amounts[position]
            candidates = [i for i, value in enumerate(amounts) if value == amount]
            if row_amounts.count(amount) == 1 and len(candidates) == 1:
                i = candidates[0]
                used.add(i)
                output_r[key].append(pdfs[i])
        for i, pdf in enumerate(pdfs):
            if i not in used:
                output_r[f'{serial}__unbound{i + 1:04d}'].append(pdf)
    return output_s, output_r
