"""Read-only deployment preflight. Runtime mode never calls model providers."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv=None):
    parser = argparse.ArgumentParser(description='检查生产配置、迁移及私有存储/任务运行；不回显密钥')
    parser.add_argument('--env-file', type=Path, default=ROOT / '.env.v2')
    parser.add_argument('--runtime', action='store_true', help='检查数据库和worker；不会调用外部模型')
    parser.add_argument('--worker-only', action='store_true', help='仅检查运行状态，用于worker容器healthcheck')
    args = parser.parse_args(argv)
    from dotenv import dotenv_values
    from pydantic import ValidationError
    from app.v2.core.config import V2Settings
    from app.v2.release.checks import configuration_report, runtime_report

    values = {key[3:].lower(): value for key, value in dotenv_values(args.env_file).items()
              if key.startswith('V2_') and value is not None}
    values.update({key[3:].lower(): value for key, value in os.environ.items() if key.startswith('V2_')})
    declared_env = values.get('env', 'development')
    required = ['database_url', 'jwt_secret']
    if declared_env == 'production':
        required += ['public_api_base_url', 'privacy_operator', 'privacy_contact_email',
                     'wechat_appid', 'wechat_secret', 'qweather_api_host', 'qweather_api_key']
        for provider in (values.get('recognition_provider', 'ark'), values.get('outfit_provider', 'disabled')):
            if provider in ('ark', 'qwen'):
                required.append(provider + '_api_key')
    missing = sorted({'V2_' + name.upper() for name in required if not str(values.get(name, '')).strip()})
    if missing:
        print(json.dumps({'status': 'blocked', 'missing': missing,
                          'message': '请填写缺失的真实配置；不会回显任何配置值'}, ensure_ascii=False, indent=2))
        return 1
    # Parse without the production validator so missing fields can be reported together.
    values['env'] = 'development'
    try:
        settings = V2Settings(_env_file=None, **values)
    except ValidationError:
        print(json.dumps({'status': 'blocked', 'message': '配置格式错误，请检查数据库、额度及存储目录'}, ensure_ascii=False))
        return 1
    settings.env = declared_env
    report = {} if args.worker_only else configuration_report(settings)
    if args.runtime or args.worker_only:
        runtime = runtime_report(settings)
        report = runtime if args.worker_only else {**report, 'runtime': runtime}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    ready = report.get('status') == 'ready'
    if args.runtime and not args.worker_only:
        ready = ready and report['runtime']['status'] == 'ready'
    return 0 if ready else 1


if __name__ == '__main__':
    raise SystemExit(main())
