"""Inventory split bank PDFs without verified attachment upload evidence."""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


def pdf_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def report_unuploaded_bank_pdfs(split_root: Path, output_root: Path, verified_hashes: set[str]) -> dict:
    """Report PDFs not verified in this run, without saved upload history."""
    output_root.mkdir(parents=True, exist_ok=True)
    previous = output_root / "bank_exception.json"
    if previous.is_file():
        old = json.loads(previous.read_text(encoding="utf-8"))
        for item in old.get("entries", []):
            copy = Path(item.get("copy", "")).resolve()
            if copy.is_relative_to((output_root / "pdf").resolve()) and copy.is_file() and pdf_hash(copy) == item.get("sha256"):
                copy.unlink()
    rows = []
    for pdf in sorted(split_root.rglob("*.pdf")):
        digest = pdf_hash(pdf)
        if digest in verified_hashes:
            continue
        relative = pdf.relative_to(split_root)
        target = output_root / "pdf" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pdf, target)
        rows.append({"pdf": str(pdf.resolve()), "copy": str(target.resolve()),
                     "sha256": digest, "reason": "本次未确认附件上传并绑定成功"})
    report = {"generatedAt": datetime.now(timezone.utc).isoformat(),
              "unuploadedPdfCount": len(rows), "entries": rows}
    # The manifest is authoritative; stale copies are never listed as current exceptions.
    (output_root / "bank_exception.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (output_root / "bank_exception.txt").write_text("未确认上传并绑定成功的PDF：" + str(len(rows)) + "\n" + "\n".join(row["pdf"] for row in rows), encoding="utf-8")
    return report
