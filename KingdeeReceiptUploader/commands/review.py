"""Manual review and local results CLI. Only `send --confirm` submits vouchers."""
from __future__ import annotations
import argparse
from pathlib import Path
from ..project_runtime import project_root
from ..manual_review import prepare_review, approve_review, send_review
from ..submission_plan import read_json


def main(argv=None):
    parser = argparse.ArgumentParser(description='人工复核：准备、确认、提交；不修改模型结果')
    sub = parser.add_subparsers(dest='action', required=True)
    prepare = sub.add_parser('prepare')
    prepare.add_argument('--workspace', type=Path, required=True)
    prepare.add_argument('--source', choices=['sales', 'purchase', 'bank'], required=True)
    prepare.add_argument('--receipt', type=Path, action='append', required=True, help='可重复传入完整分录草稿')
    prepare.add_argument('--reason', required=True)
    prepare.add_argument('--evidence', type=Path, action='append', default=[])
    prepare.add_argument('--debit', help='明确指定唯一业务借方科目，例如1405；不推测税额和结算方式')
    approve = sub.add_parser('approve')
    approve.add_argument('review', type=Path)
    approve.add_argument('--actor', required=True)
    send = sub.add_parser('send')
    send.add_argument('review', type=Path)
    send.add_argument('--confirm', action='store_true', required=True)
    show = sub.add_parser('show')
    show.add_argument('review', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == 'approve':
            print(approve_review(args.review, args.actor))
            return 0
        if args.action == 'show':
            import json
            review = read_json(args.review)
            print(json.dumps({'review': review, 'manifest': read_json(review['manifest'])}, ensure_ascii=False, indent=2))
            return 0
        from ..api import KdzwyApi
        from ..config import AppConfig
        root = project_root()
        review = read_json(args.review) if args.action == 'send' else None
        workspace = Path(review['workspace']) if review else args.workspace
        source = review['source'] if review else args.source
        api = KdzwyApi(AppConfig.from_json(workspace / 'state' / source / 'app.json', root))
        try:
            if args.action == 'prepare':
                print(prepare_review(workspace, source, args.receipt, api, args.reason,
                                     evidence=args.evidence, debit=args.debit))
                return 0
            failed, count = send_review(args.review, api, root)
            print(f'人工复核批次完成：成功 {count} 张')
            return int(failed)
        finally:
            if hasattr(api, 'close'):
                api.close()
    except Exception as exc:
        print(f'人工复核未完成：{exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
