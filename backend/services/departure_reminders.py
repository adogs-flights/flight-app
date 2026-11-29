"""출발일 임박 알림. 스케줄러와 수동 실행이 공유하는 잡 로직.

"정확히 D-7"이 아니라 임계값으로 판정한다. 남은 일수가 임계값 이하이고 아직
보낸 기록이 없으면 대상이다. 이렇게 하면 컨테이너가 꺼져 있던 날을 건너뛰지
않고, 출발 5일 전에 등록된 티켓도 알림을 받는다.

한 티켓에 대해 한 번에 한 건만 보내고 본문에는 임계값이 아니라 실제 남은
일수를 쓴다. 출발 하루 전에 등록된 티켓이 7일·3일 알림을 동시에 받지 않는다.
"""
import logging
from datetime import datetime, timedelta, timezone

from database import SessionLocal
from models import Ticket, TicketDepartureReminder
from services.notification_service import NotificationService
from services.push_provider import NotificationMessage
from services.web_push_provider import WebPushProvider, WebPushSettings

logger = logging.getLogger(__name__)

# 컨테이너 TZ는 UTC다. date.today()를 쓰면 한국 기준 날짜가 하루 밀린다.
KST = timezone(timedelta(hours=9))

# 큰 값부터. 남은 일수가 임계값 이하이면 그 임계값에 도달한 것으로 본다.
REMINDER_DAYS = (7, 3)


def seoul_today():
    return datetime.now(KST).date()


def due_thresholds(days_until):
    return [days for days in REMINDER_DAYS if days_until <= days]


def reminder_message(days_until):
    # 티켓 제목·연락처는 잠금 화면에 노출되므로 본문에 넣지 않는다.
    return NotificationMessage(
        title="출발일이 다가옵니다",
        body=f"담당 티켓 출발이 {days_until}일 남았습니다. 출국 준비를 확인해 주세요.",
        url="/mytickets",
    )


def _due_tickets(db, today):
    """오늘 알림 대상인 (수신자, 남은 일수, 기록할 임계값들) 목록.

    출발 당일(남은 일수 0)은 제외한다. 임계값 알림은 준비 기간을 알리는 것이고
    "0일 남았습니다"는 알림으로서 의미가 없다.
    """
    horizon = today + timedelta(days=max(REMINDER_DAYS))
    tickets = (
        db.query(Ticket.id, Ticket.owner_id, Ticket.departure_date)
        .filter(
            Ticket.owner_id.isnot(None),
            Ticket.departure_date > today,
            Ticket.departure_date <= horizon,
        )
        .all()
    )
    if not tickets:
        return []

    # 티켓별 조회(N+1)를 피하려고 기존 발송 기록을 한 번에 읽는다.
    already_sent = {
        (row.ticket_id, row.user_id, row.days_before)
        for row in db.query(
            TicketDepartureReminder.ticket_id,
            TicketDepartureReminder.user_id,
            TicketDepartureReminder.days_before,
        )
        .filter(TicketDepartureReminder.ticket_id.in_([t.id for t in tickets]))
        .all()
    }

    due = []
    for ticket in tickets:
        days_until = (ticket.departure_date - today).days
        unsent = [
            days
            for days in due_thresholds(days_until)
            if (ticket.id, ticket.owner_id, days) not in already_sent
        ]
        if unsent:
            due.append((ticket.id, ticket.owner_id, days_until, unsent))
    return due


def send_departure_reminders(db, *, today=None, service=None):
    """대상을 찾아 기록하고 발송한다. 발송 결과 합계를 돌려준다."""
    today = today or seoul_today()
    due = _due_tickets(db, today)
    if not due:
        return {"tickets": 0, "sent": 0, "expired": 0, "failed": 0}

    if service is None:
        settings = WebPushSettings.from_env()
        if not settings.enabled:
            # 미설정은 정상 상태다. 기록을 남기지 않아 설정 후 알림을 받게 한다.
            logger.info("Departure reminders skipped: Web Push is not configured")
            return {"tickets": 0, "sent": 0, "expired": 0, "failed": 0}
        service = NotificationService(WebPushProvider(settings))

    for ticket_id, user_id, _days_until, thresholds in due:
        for days in thresholds:
            db.add(
                TicketDepartureReminder(
                    ticket_id=ticket_id, user_id=user_id, days_before=days
                )
            )
    # 기록을 먼저 확정한다. 재시도·내구성 큐가 없어 발송 실패 시 재발송하지 않는
    # 기존 푸시 성격(docs/pwa-web-push.md)을 그대로 따른다.
    db.commit()

    totals = {"tickets": len(due), "sent": 0, "expired": 0, "failed": 0}
    for _ticket_id, user_id, days_until, _thresholds in due:
        try:
            results = service.send_to_user(
                db=db, user_id=user_id, message=reminder_message(days_until)
            )
        except Exception:  # noqa: BLE001
            # 한 수신자의 실패가 나머지 발송을 막지 않게 한다.
            logger.warning("Departure reminder delivery failed")
            continue
        for key in ("sent", "expired", "failed"):
            totals[key] += results.get(key, 0)
    return totals


def run_departure_reminders():
    """스케줄러·수동 실행 진입점. 요청 세션을 공유하지 않고 자체 세션을 연다."""
    try:
        with SessionLocal() as db:
            totals = send_departure_reminders(db)
        logger.info("Departure reminders processed: %s", totals)
        return totals
    except Exception:  # noqa: BLE001
        # 스케줄러 태스크가 죽지 않도록 어떤 실패도 로그로만 남긴다.
        logger.warning("Departure reminder job failed")
        return None
