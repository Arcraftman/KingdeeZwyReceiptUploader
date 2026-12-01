"""Shared command dispatch for source-checkout launchers on all platforms."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from .project_runtime import project_root, using_project

ALIASES = {
    'login': 'login_companies', 'discover': 'discover_companies',
    'month': 'initialize_month', 'bank': 'run_bank', 'run': 'run_company',
    'verify': 'verify_bank', 'exceptions': 'list_bank_exceptions',
    'unmatched': 'list_unmatched_bank', 'report': 'analysis_report',
    'confirm-one': 'confirm_one', 'confirm-all': 'confirm_all',
    'reset-upload-state': 'reset_upload_state', 'create-company': 'create_company_template',
    'test-read-apis': 'test_read_apis',
}


def run(script: str, *args: str) -> None:
    """Invoke a packaged command with explicit arguments; no subprocess for dispatch."""
    import importlib
    module_name = 'commands.' + script.removesuffix('.py')
    module = importlib.import_module('KingdeeReceiptUploader.' + module_name)
    handler = module.entrypoint if module_name == 'commands.login_companies' else module.main
    try:
        result = handler(list(args))
    except SystemExit as exc:
        if exc.code not in (None, 0):
            raise
        return
    if result:
        raise SystemExit(result)


def dispatch(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog='kingdee-receipts',
        description='KingdeeReceiptUploader console. All platforms use the same commands.',
        epilog='Set KDZWY_PROJECT_ROOT when running an installed command outside the checkout.',
    )
    parser.add_argument('command', nargs='?', help='start, login, discover, month, bank, run, verify, exceptions, unmatched, status, report, confirm-one, confirm-all, reset-upload-state, create-company, test-read-apis, receipts, review, results')
    if argv and argv[0] in ('--help', '-h'):
        parser.print_help()
        return 0
    command, *argv = argv or ['start']
    command = ALIASES.get(command, command)
    if command == 'review':
        from .commands.review import main
        return main(argv)
    if command == 'results':
        from .result_bundle import export_results
        p = argparse.ArgumentParser(prog='kingdee-receipts results')
        p.add_argument('workspace', type=Path)
        export_results(p.parse_args(argv).workspace)
        return 0
    allowed = set(ALIASES.values()) | {'start', 'status', 'receipts'}
    # Preserve the original installed receipt CLI for existing option-based calls.
    if command.startswith('-') or command == 'receipts':
        from .cli import main as receipt_main
        return receipt_main(([command] + argv) if command != 'receipts' else argv)
    if command not in allowed:
        parser.error(f'Unknown command: {command}')
    root = project_root()
    if command == 'test_read_apis':
        run('test_read_apis.py', *argv)
        return 0
    if command in ('start', 'discover_companies', 'login_companies'):
        run('login_companies.py', '--mode', command, *argv)
        return 0
    if command == 'create_company_template':
        run('create_company.py', *argv)
        return 0
    p = argparse.ArgumentParser(prog=f'kingdee-receipts {command}')
    if command != 'status':
        p.add_argument('company')
        p.add_argument('month')
    if command == 'initialize_month':
        p.add_argument('target')
    if command in ('analysis_report', 'reset_upload_state'):
        p.add_argument('source', nargs='?', choices=['sales', 'purchase', 'bank', 'misc'] + (['all'] if command == 'reset_upload_state' else []))
    args = p.parse_args(argv)
    if command == 'status':
        run('pipeline_status.py')
        return 0
    if command == 'initialize_month':
        run('initialize_company_month.py', args.company, args.month, args.target)
        return 0
    if command == 'analysis_report':
        run('concise_template_analysis.py', '--company', args.company, '--month', args.month, *(['--source', args.source] if args.source else []))
        return 0
    if command == 'reset_upload_state':
        run('reset_upload_state.py', args.company, args.month, *(['--source', args.source] if args.source else []))
        return 0
    name = args.company.removesuffix('.json')
    if Path(name).name != name:
        p.error('company must be a config filename without directories')
    config = root / 'config/companies' / (name + '.json')
    if not config.is_file():
        p.error(f'Company config not found: {config}')
    common = ['--config', str(config), '--month', args.month]
    reads = {'list_bank_exceptions': 'list_bank_exceptions.py', 'list_unmatched_bank': 'list_unmatched_bank_records.py', 'verify_bank': 'verify_bank_receipts.py'}
    if command in reads:
        run(reads[command], *common)
        return 0
    if command in ('confirm_one', 'confirm_all'):
        expected = f'{name} {args.month}'
        if command == 'confirm_all':
            expected = 'UPLOAD ALL ' + expected
        print(f'WARNING: This will upload real vouchers: {name} / {args.month}.')
        try:
            answer = input(f'Type {expected} to continue: ')
        except EOFError:
            return 2
        if answer.casefold() != expected.casefold():
            print('Cancelled.')
            return 2
    run('prepare_company_workspace.py', *common, *(['--quiet'] if command in {'run_bank', 'run_company'} else []))
    if command == 'run_company':
        run('login_companies.py', '--mode', 'login_companies', '--project-config', str(root / 'runtime/data/inbox' / name / args.month / 'project.json'), '--no-pause', '--quiet')
    extra = {
        'run_company': ['--allow-confirm', '--concise'], 'run_bank': ['--source', 'bank', '--concise'],
        'confirm_one': ['--stage', 'send', '--limit', '1', '--allow-confirm', '--allow-cross-entity-confirm'],
        'confirm_all': ['--allow-confirm', '--allow-cross-entity-confirm'],
    }
    run('run_companies.py', '--jobs-config', str(config), '--month', args.month, *extra[command])
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] in ('--help', '-h'):
        return dispatch(arguments)
    with using_project(project_root()):
        return dispatch(arguments)


if __name__ == '__main__':
    raise SystemExit(main())
