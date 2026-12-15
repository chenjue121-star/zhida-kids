#!/usr/bin/env python3
"""Rehearse orphan recovery; use --apply only after reviewing the counts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    from app.v2.core.config import V2Settings
    from app.v2.core.database import build_engine, load_metadata, session_factory
    from app.v2.media.storage import FileStorage
    from app.v2.operations.gc import collect_orphans
    parser = argparse.ArgumentParser(description='Private media orphan recovery (dry run by default)')
    parser.add_argument('--apply', action='store_true', help='Delete eligible unreferenced files')
    parser.add_argument('--grace-seconds', type=int, default=None)
    parser.add_argument('--family-id', type=int, default=None)
    args = parser.parse_args()
    if args.grace_seconds is not None and args.grace_seconds < 0:
        parser.error('--grace-seconds must not be negative')
    if args.family_id is not None and args.family_id <= 0:
        parser.error('--family-id must be positive')
    settings = V2Settings()
    load_metadata()
    engine = build_engine(settings.database_url)
    try:
        result = collect_orphans(session_factory(engine), FileStorage(settings.private_storage_dir),
            grace_seconds=args.grace_seconds if args.grace_seconds is not None else settings.media_gc_grace_seconds,
            apply=args.apply, family_id=args.family_id)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:
        # Database URLs, exception text and object paths remain private.
        print(json.dumps({'status': 'failed', 'code': 'MEDIA_GC_FAILED'}))
        return 1
    finally:
        engine.dispose()


if __name__ == '__main__':
    raise SystemExit(main())
