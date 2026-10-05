"""Move existing operational files into runtime/ and update stored paths.

Run once from a quiet checkout: python scripts/maintenance/consolidate_runtime.py
The backup contains session data and therefore stays inside ignored runtime/.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from datetime import datetime, timezone
from zipfile import ZIP_DEFLATED, ZipFile


FOLDERS = ("data", "workspaces", "http_sessions", "outputs")
TEXT_SUFFIXES = {".json", ".jsonl", ".txt", ".csv", ".md"}


def _rewrite_string(value: str, root: Path) -> str:
    for name in FOLDERS:
        source = str(root / name)
        destination = str(root / "runtime" / name)
        for old, new in ((source, destination), (source.replace("\\", "/"), destination.replace("\\", "/"))):
            value = value.replace(old + "\\", new + "\\").replace(old + "/", new + "/")
            if value == old:
                value = new
        for separator in ("/", "\\"):
            if value.startswith(name + separator):
                value = "runtime" + separator + value
    return value


def _rewrite_object(value: object, root: Path) -> object:
    if isinstance(value, str):
        return _rewrite_string(value, root)
    if isinstance(value, list):
        return [_rewrite_object(item, root) for item in value]
    if isinstance(value, dict):
        result: dict[str, object] = {}
        for key, item in value.items():
            updated_key = _rewrite_string(key, root)
            if updated_key in result:
                raise ValueError(f"Path migration would duplicate a JSON key: {updated_key}")
            result[updated_key] = _rewrite_object(item, root)
        return result
    return value


def _rewritten_bytes(path: Path, root: Path) -> bytes | None:
    raw = path.read_bytes()
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            if path == root / "runtime" / "registry" / "accountbooks.json":
                raise ValueError(f"Invalid accountbook registry prevents safe migration: {path}") from exc
            return None
        updated = _rewrite_object(data, root)
        return (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8") if updated != data else None
    if path.suffix.lower() == ".jsonl":
        lines = content.splitlines(keepends=True)
        changed = False
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                return None
            updated = _rewrite_object(data, root)
            if updated != data:
                changed = True
                lines[index] = json.dumps(updated, ensure_ascii=False) + "\n"
        return "".join(lines).encode("utf-8") if changed else None
    updated = _rewrite_string(content, root)
    return updated.encode("utf-8") if updated != content else None


def _atomic_write(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".runtime-migration-", delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def migrate(root: Path) -> tuple[int, Path | None]:
    root = root.resolve()
    runtime = root / "runtime"
    if not runtime.is_dir():
        raise RuntimeError(f"Missing runtime directory: {runtime}")
    moves = [(root / name, runtime / name) for name in FOLDERS if (root / name).exists()]
    for source, target in moves:
        if not source.is_dir() or target.exists():
            raise RuntimeError(f"Cannot safely move {source} to {target}: destination exists or source is not a directory")
    if (root / "data" / "README.md").exists():
        raise RuntimeError("Move data/README.md into docs before migrating; runtime/ is ignored by Git")
    scan_roots = [source for source, _ in moves]
    scan_roots.extend(runtime / name for name in FOLDERS if (runtime / name).is_dir())
    candidates = [path for source in scan_roots for path in source.rglob("*") if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES]
    registry = runtime / "registry" / "accountbooks.json"
    if registry.exists():
        candidates.append(registry)
    changes: list[tuple[Path, bytes]] = []
    for path in candidates:
        updated = _rewritten_bytes(path, root)
        if updated is not None:
            changes.append((path, updated))
    if not moves and not changes:
        return 0, None
    backup_dir = runtime / "migrations"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"before-consolidation-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.zip"
    with ZipFile(backup, "x", ZIP_DEFLATED) as archive:
        for path, _ in changes:
            archive.write(path, path.relative_to(root).as_posix())
    for source, target in moves:
        source.rename(target)
    for old_path, content in changes:
        relative = old_path.relative_to(root)
        path = runtime / relative if relative.parts[0] in FOLDERS else old_path
        _atomic_write(path, content)
    return len(changes), backup


if __name__ == "__main__":
    count, backup_path = migrate(Path(__file__).resolve().parents[2])
    print(f"Runtime consolidation complete: updated {count} text files; backup: {backup_path or 'not needed'}")
