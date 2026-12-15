from pathlib import Path
import json

import pytest
from alembic import command
from alembic.config import Config
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, select


def test_cli_isolated_migration_and_real_request_lifecycle(tmp_path, capsys):
    from app.v2.core.database import load_metadata, session_factory
    from app.v2.identity.models import User
    from app.v2.privacy.models import PrivacyRequest, PrivacyRequestEvent
    from scripts.privacy_requests import main

    url = f"sqlite:///{tmp_path / 'privacy.sqlite'}"
    config = Config(str(Path(__file__).resolve().parents[2] / 'alembic-v2.ini'))
    config.attributes['database_url'] = url
    command.upgrade(config, 'head')
    engine = create_engine(url)
    with engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), load_metadata())
        own_differences = [diff for diff in differences if 'privacy_' in str(diff) or 'closed_at' in str(diff)]
        assert own_differences == []
    assert {'privacy_consents', 'privacy_requests', 'privacy_request_events'} <= set(inspect(engine).get_table_names())
    with session_factory(engine)() as db:
        user = User(openid='private-login-id', nickname='家长')
        db.add(user)
        db.flush()
        row = PrivacyRequest(user_id=user.id, kind='feedback', client_id='feedback-1',
                             request_hash='0' * 64, reason='希望优化反馈')
        db.add(row)
        db.commit()
        request_id = row.id
    assert main(['--database-url', url, 'list', '--status', 'pending']) == 0
    printed = capsys.readouterr().out
    assert json.loads(printed)[0]['status'] == 'pending' and 'private-login-id' not in printed
    assert main(['--database-url', url, 'inspect', str(request_id)]) == 0
    assert json.loads(capsys.readouterr().out)['manual_cleanup']
    for action in ('approve', 'begin', 'complete'):
        assert main(['--database-url', url, action, str(request_id), '--confirm-request-id', str(request_id),
                     '--operator', 'operator-1', '--note', '已核验并处理反馈']) == 0
        result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'completed' and result['resolution']
    assert main(['--database-url', url, 'begin', str(request_id), '--confirm-request-id', str(request_id),
                 '--operator', 'operator-1', '--note', '重复执行']) == 2
    assert 'PRIVACY_REQUEST_STATE' in capsys.readouterr().err
    with session_factory(engine)() as db:
        events = list(db.scalars(select(PrivacyRequestEvent)))
        assert len(events) == 3
        events[0].note = '篡改审计'
        with pytest.raises(ValueError, match='immutable'):
            db.flush()
        db.rollback()
    command.downgrade(config, '0005_personalization_calendar')
    assert not any(name.startswith('privacy_') for name in inspect(engine).get_table_names())
    assert 'closed_at' not in {col['name'] for col in inspect(engine).get_columns('users')}
    engine.dispose()


def test_cli_refuses_old_database_and_mismatched_confirmation_before_connect(tmp_path, capsys):
    from scripts.privacy_requests import main
    with pytest.raises(SystemExit) as error:
        main(['--database-url', 'mysql+pymysql://test:DO_NOT_PRINT@127.0.0.1/zhida_kids', 'list'])
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert 'isolated' in stderr and 'DO_NOT_PRINT' not in stderr
    db_path = tmp_path / 'must-not-be-created.sqlite'
    with pytest.raises(SystemExit) as error:
        main(['--database-url', f'sqlite:///{db_path}', 'approve', '1', '--confirm-request-id', '2',
              '--operator', 'operator-1', '--note', '不应该执行'])
    assert error.value.code == 2 and not db_path.exists()


def test_management_locks_user_before_request_and_completes_closed_account(engine):
    from sqlalchemy import event
    from app.v2.core.database import session_factory
    from app.v2.identity.models import User
    from app.v2.privacy.admin import EVIDENCE_FIELDS, manage_request
    from app.v2.privacy.models import PrivacyRequest

    with session_factory(engine)() as db:
        subject = User(openid='synthetic-management-lock-order', nickname='合成申请人')
        db.add(subject)
        db.flush()
        row = PrivacyRequest(user_id=subject.id, kind='account_deletion', client_id='lock-order',
                             request_hash='0' * 64, reason='合成测试')
        db.add(row)
        db.commit()
        lock_order = []

        def capture_locks(execute_state):
            statement = execute_state.statement
            if getattr(statement, '_for_update_arg', None) is not None:
                for description in statement.column_descriptions:
                    entity = description.get('entity')
                    if entity is not None:
                        lock_order.append(entity.__tablename__)

        event.listen(db, 'do_orm_execute', capture_locks)
        evidence = {name: 'synthetic-case:已复核' for name in EVIDENCE_FIELDS}
        for action in ('approve', 'begin', 'complete'):
            lock_order.clear()
            if action == 'complete':
                assert subject.closed_at is not None
                assert row.status == 'processing'
            result = manage_request(db, row.id, action, 'synthetic-operator', '合成处理说明', evidence=evidence)
            assert lock_order[:2] == ['users', 'privacy_requests'], lock_order
            db.commit()
        assert result['status'] == 'completed'
        assert subject.closed_at is not None
