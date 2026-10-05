import json
from KingdeeReceiptUploader.bank_upload_report import pdf_hash, report_unuploaded_bank_pdfs


def test_only_verified_attachment_hash_is_excluded(tmp_path):
    split = tmp_path/'split'; split.mkdir()
    sent=split/'sent.pdf';sent.write_bytes(b'sent')
    pending=split/'pending.pdf';pending.write_bytes(b'pending')
    verified={pdf_hash(sent)}
    stale_ledger=tmp_path/'bank_attachment_uploads.jsonl'
    stale_ledger.write_text(json.dumps({'attachmentStatus':'uploaded_linked_and_verified',
                                        'attachmentSha256':[pdf_hash(pending)]})+'\n')
    report=report_unuploaded_bank_pdfs(split,tmp_path/'exception',verified)
    assert [x['pdf'] for x in report['entries']] == [str(pending.resolve())]
    sent.write_bytes(b'changed')
    assert report_unuploaded_bank_pdfs(split,tmp_path/'exception',verified)['unuploadedPdfCount'] == 2
