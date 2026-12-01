from KingdeeReceiptUploader.bank.serial_matching import separate_same_serials


def test_same_serial_fee_and_payment_pair_by_amount_not_order(tmp_path):
    def pdf(name, text):
        p = tmp_path / name
        p.write_text(text, encoding='utf-8')
        return {'receipt': {'ocrText': str(p)}}
    fee = pdf('fee.txt', '合计金额 ￥4.50')
    payment = pdf('payment.txt', '金额（小写）￥2,280.00')
    rows = {'3107836008YYDB9JRY4': [{'transactionAmount':'4.50'}, {'transactionAmount':'2280.00'}]}
    statements, receipts = separate_same_serials(rows, {'3107836008YYDB9JRY4':[payment, fee]})
    assert len(statements) == 2
    for key, entries in statements.items():
        assert len(entries) == 1
        expected = fee if entries[0]['transactionAmount'] == '4.50' else payment
        assert receipts[key] == [expected]
        assert entries[0]['transactionSerial'] == '3107836008YYDB9JRY4'


def test_ambiguous_equal_amounts_never_reuse_a_pdf(tmp_path):
    p = tmp_path/'pdf.txt'; p.write_text('￥4.50')
    rows, receipts = separate_same_serials({'A12345':[{'transactionAmount':'4.50'}]*2},
        {'A12345':[{'receipt':{'ocrText':str(p)}}]})
    assert len(rows) == 2
    assert all(not receipts.get(key) for key in rows)
    assert sum(len(value) for value in receipts.values()) == 1
