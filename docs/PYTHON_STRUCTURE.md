# Python package structure

The installable package lives under `KingdeeReceiptUploader`. Keep the
public command entry point in `command_dispatch.py` and the thin executable
wrappers in `commands/`; scripts and Windows launchers invoke these rather
than importing internal implementations.

- `configuration/` owns company/accountbook models, bank schema validation,
  workspace paths, job settings and registry loading. The former
  `company_registry.py` remains a compatibility import only.
- `application/` coordinates invoice and bank workflows and owns stage order.
- `bank/` contains bank rules and receipt layout. `bank_rules.py` and
  `bank_receipt_layout.py` remain import-compatible facades for existing callers.
- `ocr/` contains OCR extraction, analysis, and rendering.
- `integrations/` contains external read clients. Other existing top-level
  modules remain in place until their public imports and test hooks can be
  migrated as a separate change.

The dependency direction is command -> application/configuration -> rules/integrations.
Configuration never imports command handlers or pipeline orchestration.
Pure rules should not import network, workbook, or OCR runtimes. Run `python -m
pytest` from the project root; pytest only collects `tests/`, so generated
workspaces and verification copies are never mistaken for source tests.
`python -m KingdeeReceiptUploader.commands.*` and
`python -m KingdeeReceiptUploader --help` use the same package and dispatcher.
