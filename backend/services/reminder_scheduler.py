"""매일 한 번 출발일 알림 잡을 돌리는 lifespan 태스크.

백엔드는 uvicorn 단일 프로세스(`--workers` 없음)라 프로세스 내 스케줄러로도
중복 실행이 생기지 않는다. 호스트 타이머와 달리 배포만 하면 동작한다.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from services.departure_reminders import KST, run_departure_reminders

logger = logging.getLogger(__name__)

RUN_HOUR_KST = 9
# 기동 직후 바로 돌리지 않는다. 마이그레이션·시딩이 끝나고 DB가 안정된 뒤 돈다.
STARTUP_DELAY_SECONDS = 60.0


def seconds_until_next_run(now=None):
    now = now or datetime.now(KST)
    target = now.replace(hour=RUN_HOUR_KST, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def reminder_loop(*, startup_delay=STARTUP_DELAY_SECONDS):
    """기동 직후 한 번, 이후 매일 09:00 KST에 실행한다.

    기동 시 한 번 도는 이유: 매일 09:00 이후에 재기동되는 운영이면 그날 실행이
    영구히 건너뛰어진다. 중복 실행은 발송 기록 테이블이 막으므로 비용이 없다.
    """
    await asyncio.sleep(startup_delay)
    while True:
        # 동기 SQLAlchemy 잡이라 이벤트 루프를 막지 않게 스레드로 넘긴다.
        await asyncio.to_thread(run_departure_reminders)
        await asyncio.sleep(seconds_until_next_run())
