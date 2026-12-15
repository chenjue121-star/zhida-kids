"""Review privacy requests in an explicitly selected isolated v2 database.

This CLI closes access and records independently verified cleanup. It does not
automatically delete family records, storage, backups or provider data.
See app/v2/privacy/README.md for the actual manual deletion procedure.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from app.v2.core.database import load_metadata, session_factory
from app.v2.core.errors import DomainError
from app.v2.core.schema import SCHEMA_REVISION
from app.v2.privacy.admin import inspect_request, manage_request
from app.v2.privacy.models import PrivacyRequest
from app.v2.privacy.service import request_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database-url', default=os.environ.get('V2_PRIVACY_DATABASE_URL'),
                        help='explicit URL or V2_PRIVACY_DATABASE_URL; never reads .env files')
    commands = parser.add_subparsers(dest='action', required=True)
    listing = commands.add_parser('list', help='list requests without login identifiers')
    listing.add_argument('--status', choices=['pending', 'approved', 'processing', 'completed', 'rejected'])
    inspect = commands.add_parser('inspect', help='show FK manifest, review boundaries and audit trail')
    inspect.add_argument('request_id', type=int)
    for action in ('approve', 'reject', 'begin', 'complete'):
        command = commands.add_parser(action)
        command.add_argument('request_id', type=int)
        command.add_argument('--operator', required=True)
        command.add_argument('--note', required=True, help='user-readable resolution on complete/reject; no secrets')
        command.add_argument('--confirm-request-id', type=int, required=True,
                             help='must equal request_id; guard against selecting the wrong case')
        if action == 'complete':
            command.add_argument('--evidence-file', type=Path,
                                 help='UTF-8 JSON: database, storage, backups, shared_boundary, verified_by')
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error('An explicit V2_PRIVACY_DATABASE_URL or --database-url is required')
    try:
        url = make_url(args.database_url)
        if url.get_backend_name() != 'sqlite' and not (url.database or '').startswith('zhida_kids_v2_'):
            parser.error('Only isolated zhida_kids_v2_ databases are permitted')
        if args.action not in ('list', 'inspect') and args.confirm_request_id != args.request_id:
            parser.error('--confirm-request-id must match the selected request')
        engine = create_engine(url, pool_pre_ping=True)
        try:
            with engine.connect() as connection:
                if connection.execute(text('SELECT version_num FROM alembic_version')).scalars().all() != [SCHEMA_REVISION]:
                    raise ValueError('Apply current release migrations before processing requests')
            load_metadata()
            with session_factory(engine)() as db:
                if args.action == 'list':
                    statement = select(PrivacyRequest).order_by(PrivacyRequest.id)
                    if args.status:
                        statement = statement.where(PrivacyRequest.status == args.status)
                    result = [request_json(row) for row in db.scalars(statement)]
                elif args.action == 'inspect':
                    result = inspect_request(db, args.request_id)
                else:
                    evidence = {}
                    if args.action == 'complete' and args.evidence_file:
                        if args.evidence_file.stat().st_size > 64 * 1024:
                            raise ValueError('Evidence file exceeds 64 KiB')
                        evidence = json.loads(args.evidence_file.read_text(encoding='utf-8'))
                    result = manage_request(db, args.request_id, args.action, args.operator, args.note, evidence)
                    db.commit()
                print(json.dumps(result, ensure_ascii=False, indent=2))
        finally:
            engine.dispose()
    except DomainError as error:
        print(f'{error.code}: {error.message}', file=sys.stderr)
        return 2
    except (ValueError, OSError):
        print('Privacy operation failed: check database migration and evidence file.', file=sys.stderr)
        return 2
    except Exception:
        # Connection exceptions can embed credentials; never display them.
        print('Privacy operation failed; no database credentials are displayed.', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
