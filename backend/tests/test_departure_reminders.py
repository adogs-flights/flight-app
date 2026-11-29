"""출발일 D-7 / D-3 알림의 대상 판정·멱등성·수신자 규칙.

정책: 수신자는 현재 티켓 소유자 1명이다. 신청 확정 시 소유권이 이전되므로
소유자가 항상 출국 책임자이고, 출국 준비 체크리스트 권한과도 범위가 같다.

판정은 "정확히 7일 전"이 아니라 임계값 이하다. 실행이 하루 빠지거나 티켓이
늦게 등록되어도 알림이 유실되지 않게 하려는 의도이며, 대신 한 티켓당 한 번에
한 건만 보내고 본문에는 실제 남은 일수를 쓴다.
"""

from datetime import date, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

import models
from services.departure_reminders import (
    REMINDER_DAYS,
    due_thresholds,
    reminder_message,
    send_departure_reminders,
)
from services.push_provider import DeliveryResult, PushProvider

TODAY = date(2026, 12, 1)


class RecordingProvider(PushProvider):
    """발송을 가로채 기록만 한다. 실제 Push 서비스에 접속하지 않는다."""

    def __init__(self, result=DeliveryResult.SENT):
        self.result = result
        self.calls = []

    def send(self, subscription, message):
        self.calls.append((subscription.user_id, message))
        return self.result


@pytest.fixture
def service():
    from services.notification_service import NotificationService

    provider = RecordingProvider()
    notifier = NotificationService(provider)
    notifier.provider_calls = provider.calls
    return notifier


@pytest.fixture
def org_user(make_user, make_organization):
    counter = {"n": 0}

    def _make(**kwargs):
        counter["n"] += 1
        n = counter["n"]
        org = make_organization(name=f"단체{n}", slug=f"org-{n}")
        return make_user(role="org", organization_id=org.id, **kwargs)

    return _make


def _make_ticket(db_session, owner, days_until, **kwargs):
    fields = {
        "title": "인천-토론토",
        "arrival_airport": "YYZ",
        "departure_date": TODAY + timedelta(days=days_until),
        "arrival_date": TODAY + timedelta(days=days_until),
        "manager_name": "담당",
        "contact": "010-0000-0000",
        "owner_id": owner.id if owner else None,
        "created_by_id": owner.id if owner else None,
    }
    fields.update(kwargs)
    ticket = models.Ticket(**fields)
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def _subscribe(db_session, user, endpoint="https://fcm.googleapis.com/fcm/send/device"):
    subscription = models.PushSubscription(
        user_id=user.id, endpoint=endpoint, p256dh="p" * 20, auth="a" * 16
    )
    db_session.add(subscription)
    db_session.commit()
    return subscription


def _run(db_session, service, today=TODAY):
    return send_departure_reminders(db_session, today=today, service=service)


# --- 임계값 판정 ---


def test_thresholds_are_cumulative_not_exact():
    assert due_thresholds(8) == []
    assert due_thresholds(7) == [7]
    assert due_thresholds(4) == [7]
    assert due_thresholds(3) == [7, 3]
    assert due_thresholds(1) == [7, 3]


@pytest.mark.parametrize("days_until", [8, 30])
def test_far_tickets_are_not_notified(db_session, service, org_user, days_until):
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, days_until)
    assert _run(db_session, service)["tickets"] == 0
    assert service.provider_calls == []


def test_departure_day_is_excluded(db_session, service, org_user):
    """출발 당일은 보내지 않는다. '0일 남았습니다'는 준비 알림으로 의미가 없다."""
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 0)
    assert _run(db_session, service)["tickets"] == 0


def test_past_departure_is_excluded(db_session, service, org_user):
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, -3)
    assert _run(db_session, service)["tickets"] == 0


# --- 발송 ---


def test_seven_day_reminder_records_and_sends(db_session, service, org_user):
    owner = org_user()
    _subscribe(db_session, owner)
    ticket = _make_ticket(db_session, owner, 7)

    totals = _run(db_session, service)

    assert totals["tickets"] == 1 and totals["sent"] == 1
    assert len(service.provider_calls) == 1
    user_id, message = service.provider_calls[0]
    assert user_id == owner.id
    assert message.url == "/mytickets"
    assert "7일" in message.body
    rows = db_session.query(models.TicketDepartureReminder).all()
    assert [row.days_before for row in rows] == [7]
    assert rows[0].ticket_id == ticket.id and rows[0].user_id == owner.id


def test_body_reports_actual_remaining_days_not_threshold(db_session, service, org_user):
    """출발 5일 전이면 '7일 전' 임계값이 발동하지만 본문은 5일이라고 말한다."""
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 5)

    _run(db_session, service)

    assert "5일" in service.provider_calls[0][1].body


def test_late_registered_ticket_sends_one_notification_for_both_thresholds(
    db_session, service, org_user
):
    """출발 2일 전에 등록된 티켓은 7일·3일 알림을 동시에 받지 않는다."""
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 2)

    totals = _run(db_session, service)

    assert totals["tickets"] == 1
    assert len(service.provider_calls) == 1
    assert "2일" in service.provider_calls[0][1].body
    recorded = {
        row.days_before for row in db_session.query(models.TicketDepartureReminder).all()
    }
    assert recorded == set(REMINDER_DAYS)


def test_three_day_reminder_follows_the_seven_day_one(db_session, service, org_user):
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 7)

    _run(db_session, service, today=TODAY)
    # 나흘 뒤 같은 티켓은 남은 일수가 3일이 되어 두 번째 알림 대상이다.
    totals = _run(db_session, service, today=TODAY + timedelta(days=4))

    assert totals["tickets"] == 1
    assert [call[1].body for call in service.provider_calls] == [
        "담당 티켓 출발이 7일 남았습니다. 출국 준비를 확인해 주세요.",
        "담당 티켓 출발이 3일 남았습니다. 출국 준비를 확인해 주세요.",
    ]


# --- 멱등성 ---


def test_same_day_rerun_does_not_resend(db_session, service, org_user):
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 7)

    first = _run(db_session, service)
    second = _run(db_session, service)

    assert first["tickets"] == 1 and second["tickets"] == 0
    assert len(service.provider_calls) == 1


def test_next_day_does_not_resend_same_threshold(db_session, service, org_user):
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 7)

    _run(db_session, service, today=TODAY)
    totals = _run(db_session, service, today=TODAY + timedelta(days=1))

    assert totals["tickets"] == 0
    assert len(service.provider_calls) == 1


def test_duplicate_record_is_rejected_by_the_database(db_session, service, org_user):
    owner = org_user()
    ticket = _make_ticket(db_session, owner, 7)
    for _ in range(2):
        db_session.add(
            models.TicketDepartureReminder(
                ticket_id=ticket.id, user_id=owner.id, days_before=7
            )
        )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# --- 수신자 ---


def test_owner_is_the_only_recipient(db_session, service, org_user):
    """같은 단체 동료에게는 보내지 않는다. 기존 푸시 정책(열람 권한자에게만)을 따른다."""
    owner = org_user()
    colleague = models.User(
        name="동료",
        role="org",
        email="colleague@example.com",
        hashed_password="x",
        organization_id=owner.organization_id,
    )
    db_session.add(colleague)
    db_session.commit()
    _subscribe(db_session, owner, endpoint="https://fcm.googleapis.com/fcm/send/owner")
    _subscribe(
        db_session, colleague, endpoint="https://fcm.googleapis.com/fcm/send/colleague"
    )
    _make_ticket(db_session, owner, 7)

    _run(db_session, service)

    assert [call[0] for call in service.provider_calls] == [owner.id]


def test_new_owner_gets_their_own_reminder_after_transfer(
    db_session, service, org_user
):
    """소유권이 이전되면 새 소유자는 자기 기준으로 알림을 다시 받는다."""
    first, second = org_user(), org_user()
    _subscribe(db_session, first, endpoint="https://fcm.googleapis.com/fcm/send/first")
    _subscribe(db_session, second, endpoint="https://fcm.googleapis.com/fcm/send/second")
    ticket = _make_ticket(db_session, first, 7)

    _run(db_session, service)
    ticket.owner_id = second.id
    db_session.commit()
    totals = _run(db_session, service)

    assert totals["tickets"] == 1
    assert [call[0] for call in service.provider_calls] == [first.id, second.id]


def test_ticket_without_owner_is_skipped(db_session, service):
    _make_ticket(db_session, None, 7)
    assert _run(db_session, service)["tickets"] == 0


def test_owner_without_subscription_is_recorded_but_sends_nothing(
    db_session, service, org_user
):
    """구독이 없어도 기록은 남는다. 나중에 구독해도 지난 알림을 소급 발송하지 않는다."""
    owner = org_user()
    _make_ticket(db_session, owner, 7)

    totals = _run(db_session, service)

    assert totals["tickets"] == 1 and totals["sent"] == 0
    assert db_session.query(models.TicketDepartureReminder).count() == 1


def test_each_ticket_notifies_separately(db_session, service, org_user):
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 7)
    _make_ticket(db_session, owner, 3, title="인천-밴쿠버")

    totals = _run(db_session, service)

    assert totals["tickets"] == 2 and len(service.provider_calls) == 2


# --- 설정 누락 ---


def test_unconfigured_web_push_records_nothing(db_session, org_user, monkeypatch):
    """VAPID 미설정은 정상 상태다. 기록을 남기지 않아 설정 후 알림을 받게 한다."""
    for name in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(name, raising=False)
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 7)

    totals = send_departure_reminders(db_session, today=TODAY)

    assert totals["tickets"] == 0
    assert db_session.query(models.TicketDepartureReminder).count() == 0


def test_provider_failure_does_not_stop_other_recipients(db_session, org_user):
    from services.notification_service import NotificationService

    class FailingOnce(RecordingProvider):
        def send(self, subscription, message):
            super().send(subscription, message)
            if len(self.calls) == 1:
                raise RuntimeError("transport down")
            return DeliveryResult.SENT

    first, second = org_user(), org_user()
    _subscribe(db_session, first, endpoint="https://fcm.googleapis.com/fcm/send/first")
    _subscribe(db_session, second, endpoint="https://fcm.googleapis.com/fcm/send/second")
    _make_ticket(db_session, first, 7)
    _make_ticket(db_session, second, 7)

    provider = FailingOnce()
    totals = send_departure_reminders(
        db_session, today=TODAY, service=NotificationService(provider)
    )

    assert totals["tickets"] == 2
    assert len(provider.calls) == 2
    assert totals["failed"] == 1 and totals["sent"] == 1


def test_message_body_excludes_ticket_title_and_contact(db_session, service, org_user):
    """잠금 화면 노출 금지 규칙: 제목·연락처는 본문에 넣지 않는다."""
    owner = org_user()
    _subscribe(db_session, owner)
    _make_ticket(db_session, owner, 7, title="비밀제목", contact="010-1234-5678")

    _run(db_session, service)

    message = service.provider_calls[0][1]
    assert "비밀제목" not in message.body and "비밀제목" not in message.title
    assert "010-1234-5678" not in message.body


def test_reminder_message_shape():
    message = reminder_message(3)
    assert message.title == "출발일이 다가옵니다"
    assert message.url == "/mytickets"


# --- 스케줄러 시각 계산 ---


def test_next_run_is_today_when_before_nine_kst():
    from datetime import datetime

    from services.departure_reminders import KST
    from services.reminder_scheduler import seconds_until_next_run

    now = datetime(2026, 12, 1, 8, 0, tzinfo=KST)
    assert seconds_until_next_run(now) == 3600


def test_next_run_rolls_to_tomorrow_at_or_after_nine_kst():
    from datetime import datetime

    from services.departure_reminders import KST
    from services.reminder_scheduler import seconds_until_next_run

    assert seconds_until_next_run(datetime(2026, 12, 1, 9, 0, tzinfo=KST)) == 86400
    assert seconds_until_next_run(datetime(2026, 12, 1, 23, 0, tzinfo=KST)) == 36000


def test_loop_runs_the_job_once_on_startup(monkeypatch):
    """기동 직후 1회 실행을 보장한다. 09:00 이후 재기동이 그날을 건너뛰지 않게 한다."""
    import asyncio
    import contextlib

    from services import reminder_scheduler

    calls = []
    monkeypatch.setattr(
        reminder_scheduler, "run_departure_reminders", lambda: calls.append(1)
    )

    async def drive():
        task = asyncio.create_task(reminder_scheduler.reminder_loop(startup_delay=0))
        for _ in range(200):  # 첫 실행이 끝날 틈만 준다. 이후엔 다음 09:00까지 잠든다.
            await asyncio.sleep(0.01)
            if calls:
                break
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(drive())
    assert calls == [1]
