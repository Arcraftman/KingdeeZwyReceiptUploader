from __future__ import annotations

import json
from pathlib import Path
import runpy


ROOT = Path(__file__).resolve().parents[1]


def test_migration_moves_existing_data_and_rewrites_saved_paths(tmp_path: Path) -> None:
    migration = runpy.run_path(str(ROOT / "scripts" / "maintenance" / "consolidate_runtime.py"))
    (tmp_path / "runtime" / "registry").mkdir(parents=True)
    source = tmp_path / "workspaces" / "account_1"
    source.mkdir(parents=True)
    (source / "receipt.json").write_text(json.dumps({
        "pdf": str(source / "receipt.pdf"),
        "relative": "workspaces/account_1/receipt.pdf",
        "paths": {str(source / "receipt.pdf"): True},
    }), encoding="utf-8")
    (source / "receipt.pdf").write_bytes(b"sample")
    registry = tmp_path / "runtime" / "registry" / "accountbooks.json"
    registry.write_text(json.dumps({"session_file": "http_sessions/account.json"}), encoding="utf-8")
    (tmp_path / "http_sessions").mkdir()
    (tmp_path / "http_sessions" / "account.json").write_text("{}", encoding="utf-8")

    count, backup = migration["migrate"](tmp_path)

    assert count == 2
    assert backup is not None and backup.is_file()
    assert not (tmp_path / "workspaces").exists()
    assert not (tmp_path / "http_sessions").exists()
    receipt = json.loads((tmp_path / "runtime" / "workspaces" / "account_1" / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["pdf"] == str(tmp_path / "runtime" / "workspaces" / "account_1" / "receipt.pdf")
    assert receipt["relative"] == "runtime/workspaces/account_1/receipt.pdf"
    assert str(tmp_path / "runtime" / "workspaces" / "account_1" / "receipt.pdf") in receipt["paths"]
    assert json.loads(registry.read_text(encoding="utf-8"))["session_file"] == "runtime/http_sessions/account.json"
    assert migration["migrate"](tmp_path) == (0, None)
