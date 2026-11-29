"""출발일 알림 기록 테이블의 마이그레이션 왕복과 제약 동작."""

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError

TABLE = "ticket_departure_reminders"


def _insert(connection, row_id, ticket_id, user_id, days_before):
    connection.exec_driver_sql(
        f"INSERT INTO {TABLE} (id, ticket_id, user_id, days_before)"
        " VALUES (?, ?, ?, ?)",
        (row_id, ticket_id, user_id, days_before),
    )


def test_upgrade_downgrade_and_unique_target(tmp_path, monkeypatch):
    url = f'sqlite:///{tmp_path / "migration.db"}'
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr("database.SQLALCHEMY_DATABASE_URL", url)
    config = Config("alembic.ini")

    command.upgrade(config, "022")
    engine = create_engine(url)
    assert TABLE not in inspect(engine).get_table_names()

    command.upgrade(config, "head")
    assert TABLE in inspect(engine).get_table_names()

    # SQLite 반영 결과가 버전마다 달라 제약을 실제 INSERT로 확인한다.
    with engine.begin() as connection:
        _insert(connection, "1", "ticket-1", "user-1", 7)
        # 같은 임계값 재발송은 막는다.
        with pytest.raises(IntegrityError):
            _insert(connection, "2", "ticket-1", "user-1", 7)
    with engine.begin() as connection:
        # 다른 임계값·다른 수신자는 별개 행이다.
        _insert(connection, "3", "ticket-1", "user-1", 3)
        _insert(connection, "4", "ticket-1", "user-2", 7)

    cascades = {
        key["referred_table"]: key["options"].get("ondelete")
        for key in inspect(engine).get_foreign_keys(TABLE)
    }
    assert cascades == {"tickets": "CASCADE", "users": "CASCADE"}

    command.downgrade(config, "022")
    assert TABLE not in inspect(engine).get_table_names()
    command.upgrade(config, "head")
    assert TABLE in inspect(engine).get_table_names()
    engine.dispose()
