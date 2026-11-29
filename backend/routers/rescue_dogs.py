"""구조견 관리 대장 API.

단체 업무 화면이라 전 엔드포인트를 OrgUser로 잠근다(docs/security.md의
"단체 업무 화면은 OrgUser 전용").

조회 범위는 permissions.scope_to_org로 담당 단체(와 admin)로 제한한다. 구조견
정보는 개체 정보·기록·사진·비용을 가릴 것 없이 담당 단체 내부 자료다. 남의
구조견은 403이 아니라 404로 답한다. 403은 "그 id의 개체가 존재한다"는 사실을
알려주므로 공고번호를 넣어 개체 존재 여부를 캐낼 수 있다.

개인정보 마스킹(PRIVATE_FIELDS)과 모니터링 기록 가리기는 범위 제한 아래에서는
걸릴 일이 없지만 2차 방어로 남겨 둔다. 범위를 걸지 않은 조회 경로가 나중에
추가돼도 임보자·입양자 개인정보가 바로 새지 않는다.
"""

import os
import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.responses import Response
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload, selectinload

import models
import permissions
import schemas
from database import get_db
from routers.auth import OrgUser
from services import storage_service

router = APIRouter(prefix="/api/rescue-dogs", tags=["Rescue Dogs"])

# --- Annotated types ---
DBSession = Annotated[Session, Depends(get_db)]

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10MB

VALID_STATUSES = {"protecting", "fostering", "adopted"}
VALID_SEXES = {"male", "female"}

# 범위 제한을 통과한(=담당 단체·admin) 요청만 구조견에 닿으므로 아래 두 목록은
# 2차 방어다. 범위를 걸지 않은 조회 경로가 생겼을 때 접종·검진만 남기고 모니터링
# 기록과 개인정보를 가린다.
SHARED_RECORD_KINDS = {"vaccination", "checkup"}

# 담당 단체·admin만 볼 수 있는 개인정보 필드.
PRIVATE_FIELDS = (
    "foster_name",
    "foster_address",
    "foster_contact",
    "foster_note",
    "adopter_name",
    "adopter_address",
    "adopter_contact",
    "adopter_email",
    "adoption_note",
)


async def _store_photo(photo: UploadFile) -> str:
    """사진을 검증하고 스토리지에 올린 뒤 오브젝트 키를 돌려준다."""
    if photo.content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400, detail="JPG, PNG, WEBP 이미지만 업로드할 수 있습니다."
        )
    contents = await photo.read()
    if len(contents) > MAX_IMAGE_SIZE:
        raise HTTPException(
            status_code=400, detail="이미지 크기는 10MB를 초과할 수 없습니다."
        )
    ext = os.path.splitext(photo.filename or "")[1]
    object_key = f"rescuedog-{uuid.uuid4()}{ext}"
    try:
        storage_service.upload_bytes(object_key, contents, photo.content_type)
    except Exception as e:
        raise HTTPException(
            status_code=502, detail="이미지 저장소 연결에 실패했습니다."
        ) from e
    return object_key


def _clean(value: str | None) -> str | None:
    """폼의 빈 문자열을 None으로 정돈한다."""
    if value is None:
        return None
    value = value.strip()
    return value or None


def _parse_date(value: str | None, label: str) -> date | None:
    """YYYY-MM-DD 폼 값을 date로 바꾼다. 빈 값은 None.

    date 타입 Form으로 직접 받으면 빈 문자열에 422가 떨어진다. 선택 입력이
    많은 화면이라 문자열로 받아 여기서 정돈한다.
    """
    value = _clean(value)
    if value is None:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as e:
        raise HTTPException(
            status_code=400, detail=f"{label}은(는) YYYY-MM-DD 형식이어야 합니다."
        ) from e


def _validate_status(value: str) -> str:
    if value not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="알 수 없는 상태값입니다.")
    return value


def _validate_sex(value: str | None) -> str | None:
    value = _clean(value)
    if value is not None and value not in VALID_SEXES:
        raise HTTPException(status_code=400, detail="알 수 없는 성별값입니다.")
    return value


def _is_manager(dog: models.RescueDog, user: models.User) -> bool:
    """담당 단체 소속이거나 admin인지. 개인정보 열람·수정 권한과 같다."""
    if user.role == "admin":
        return True
    return (
        user.organization_id is not None
        and dog.organization_id == user.organization_id
    )


def _visible_records(
    dog: models.RescueDog, user: models.User
) -> list[models.RescueDogRecord]:
    """사용자가 볼 수 있는 기록만 추린다. 모니터링은 담당 단체 전용."""
    if _is_manager(dog, user):
        return list(dog.records)
    return [r for r in dog.records if r.kind in SHARED_RECORD_KINDS]


def _serialize(dog: models.RescueDog, user: models.User) -> schemas.RescueDog:
    """권한에 맞게 개인정보를 비운 응답을 만든다."""
    out = schemas.RescueDog.model_validate(dog)
    out.can_edit = _is_manager(dog, user)
    # 볼 수 있는 기록 중 예정일이 지났는데 완료되지 않은 건수.
    out.overdue_count = sum(1 for r in _visible_records(dog, user) if r.is_overdue)
    if not out.can_edit:
        # "값이 비었다"와 "볼 권한이 없다"를 프론트가 구분할 수 있게
        # 가린 내용이 실제로 있었는지만 알려준다.
        out.private_hidden = any(getattr(dog, f) for f in PRIVATE_FIELDS)
        for field in PRIVATE_FIELDS:
            setattr(out, field, None)
    return out


def _get_dog(db: Session, dog_id: str, user: models.User) -> models.RescueDog:
    """구조견 한 마리를 담당 단체 범위 안에서 찾는다.

    모든 단건 엔드포인트(상세·사진·기록·비용·수정·삭제)가 이 함수를 거치므로
    여기서 범위를 걸면 전부 함께 막힌다. 남의 구조견은 존재 사실을 알리지 않도록
    404로 답한다.
    """
    query = (
        db.query(models.RescueDog)
        .options(
            joinedload(models.RescueDog.organization),
            selectinload(models.RescueDog.records),
        )
        .filter(models.RescueDog.id == dog_id)
    )
    dog = permissions.scope_to_org(query, user, models.RescueDog).first()
    if not dog:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="구조견을 찾을 수 없습니다."
        )
    return dog


def _require_manager(dog: models.RescueDog, user: models.User) -> None:
    """쓰기 권한 확인. _get_dog의 범위 제한에 이어지는 2차 방어다."""
    if not _is_manager(dog, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="담당 단체만 수정·삭제할 수 있습니다.",
        )


@router.post("", response_model=schemas.RescueDog, status_code=status.HTTP_201_CREATED)
async def create_rescue_dog(
    db: DBSession,
    current_user: OrgUser,
    name: Annotated[str, Form()],
    notice_number: Annotated[str | None, Form()] = None,
    rescued_on: Annotated[str | None, Form()] = None,
    birth_on: Annotated[str | None, Form()] = None,
    sex: Annotated[str | None, Form()] = None,
    rescue_place: Annotated[str | None, Form()] = None,
    dog_status: Annotated[str, Form(alias="status")] = "protecting",
    microchip_number: Annotated[str | None, Form()] = None,
    is_neutered: Annotated[bool, Form()] = False,
    note: Annotated[str | None, Form()] = None,
    foster_name: Annotated[str | None, Form()] = None,
    foster_address: Annotated[str | None, Form()] = None,
    foster_contact: Annotated[str | None, Form()] = None,
    foster_note: Annotated[str | None, Form()] = None,
    adopted_on: Annotated[str | None, Form()] = None,
    adopter_name: Annotated[str | None, Form()] = None,
    adopter_address: Annotated[str | None, Form()] = None,
    adopter_contact: Annotated[str | None, Form()] = None,
    adopter_email: Annotated[str | None, Form()] = None,
    adoption_note: Annotated[str | None, Form()] = None,
    photo: Annotated[UploadFile | None, File()] = None,
) -> schemas.RescueDog:
    """구조견을 등록한다. 담당 단체는 등록자의 소속 단체로 고정한다."""
    if not _clean(name):
        raise HTTPException(status_code=400, detail="이름을 입력해주세요.")

    photo_object_key = await _store_photo(photo) if photo else None

    dog = models.RescueDog(
        name=_clean(name),
        notice_number=_clean(notice_number),
        photo_object_key=photo_object_key,
        rescued_on=_parse_date(rescued_on, "구조일"),
        birth_on=_parse_date(birth_on, "생년월일"),
        sex=_validate_sex(sex),
        rescue_place=_clean(rescue_place),
        status=_validate_status(dog_status),
        microchip_number=_clean(microchip_number),
        is_neutered=is_neutered,
        note=_clean(note),
        foster_name=_clean(foster_name),
        foster_address=_clean(foster_address),
        foster_contact=_clean(foster_contact),
        foster_note=_clean(foster_note),
        adopted_on=_parse_date(adopted_on, "입양일"),
        adopter_name=_clean(adopter_name),
        adopter_address=_clean(adopter_address),
        adopter_contact=_clean(adopter_contact),
        adopter_email=_clean(adopter_email),
        adoption_note=_clean(adoption_note),
        organization_id=current_user.organization_id,
        created_by_id=current_user.id,
    )
    db.add(dog)
    db.commit()
    db.refresh(dog)
    return _serialize(dog, current_user)


@router.get("", response_model=list[schemas.RescueDog])
def list_rescue_dogs(
    db: DBSession,
    current_user: OrgUser,
) -> list[schemas.RescueDog]:
    """구조견 목록. 우리 단체가 담당하는 개체만 돌려준다(admin은 전 단체).

    구조일이 최근인 순으로 돌려준다. 구조일이 없는 개체는 맨 뒤로 가도록
    등록 시각을 보조 정렬키로 쓴다.
    """
    query = (
        db.query(models.RescueDog)
        .options(
            joinedload(models.RescueDog.organization),
            # 지연 건수를 세려면 기록이 필요하다. 한 번에 적재해 N+1을 막는다.
            selectinload(models.RescueDog.records),
        )
        .order_by(
            models.RescueDog.rescued_on.desc().nullslast(),
            models.RescueDog.created_at.desc(),
        )
    )
    dogs = permissions.scope_to_org(query, current_user, models.RescueDog).all()
    return [_serialize(dog, current_user) for dog in dogs]


@router.get("/{dog_id}/photo")
def get_rescue_dog_photo(dog_id: str, db: DBSession, current_user: OrgUser) -> Response:
    """구조견 사진을 스트리밍한다. 담당 단체(와 admin)만 볼 수 있다."""
    dog = _get_dog(db, dog_id, current_user)
    if not dog.photo_object_key:
        raise HTTPException(status_code=404, detail="사진을 찾을 수 없습니다.")
    try:
        content, content_type = storage_service.get_object(dog.photo_object_key)
    except Exception as e:
        raise HTTPException(status_code=404, detail="사진을 찾을 수 없습니다.") from e
    return Response(
        content=content,
        media_type=content_type,
        # 개인정보는 아니지만 비공개 자료라 공용 캐시에 남기지 않는다.
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/{dog_id}", response_model=schemas.RescueDog)
def get_rescue_dog(
    dog_id: str, db: DBSession, current_user: OrgUser
) -> schemas.RescueDog:
    return _serialize(_get_dog(db, dog_id, current_user), current_user)


@router.put("/{dog_id}", response_model=schemas.RescueDog)
async def update_rescue_dog(
    dog_id: str,
    db: DBSession,
    current_user: OrgUser,
    name: Annotated[str, Form()],
    notice_number: Annotated[str | None, Form()] = None,
    rescued_on: Annotated[str | None, Form()] = None,
    birth_on: Annotated[str | None, Form()] = None,
    sex: Annotated[str | None, Form()] = None,
    rescue_place: Annotated[str | None, Form()] = None,
    dog_status: Annotated[str, Form(alias="status")] = "protecting",
    microchip_number: Annotated[str | None, Form()] = None,
    is_neutered: Annotated[bool, Form()] = False,
    note: Annotated[str | None, Form()] = None,
    foster_name: Annotated[str | None, Form()] = None,
    foster_address: Annotated[str | None, Form()] = None,
    foster_contact: Annotated[str | None, Form()] = None,
    foster_note: Annotated[str | None, Form()] = None,
    adopted_on: Annotated[str | None, Form()] = None,
    adopter_name: Annotated[str | None, Form()] = None,
    adopter_address: Annotated[str | None, Form()] = None,
    adopter_contact: Annotated[str | None, Form()] = None,
    adopter_email: Annotated[str | None, Form()] = None,
    adoption_note: Annotated[str | None, Form()] = None,
    photo: Annotated[UploadFile | None, File()] = None,
) -> schemas.RescueDog:
    """구조견 정보를 수정한다. 담당 단체(또는 admin)만 가능.

    프론트가 폼 전체를 보내므로 텍스트 필드는 전체 치환한다. 새 사진이 오면
    교체하고, 없으면 기존 사진을 유지한다.
    """
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)

    if not _clean(name):
        raise HTTPException(status_code=400, detail="이름을 입력해주세요.")

    dog.name = _clean(name)
    dog.notice_number = _clean(notice_number)
    dog.rescued_on = _parse_date(rescued_on, "구조일")
    dog.birth_on = _parse_date(birth_on, "생년월일")
    dog.sex = _validate_sex(sex)
    dog.rescue_place = _clean(rescue_place)
    dog.status = _validate_status(dog_status)
    dog.microchip_number = _clean(microchip_number)
    dog.is_neutered = is_neutered
    dog.note = _clean(note)
    dog.foster_name = _clean(foster_name)
    dog.foster_address = _clean(foster_address)
    dog.foster_contact = _clean(foster_contact)
    dog.foster_note = _clean(foster_note)
    dog.adopted_on = _parse_date(adopted_on, "입양일")
    dog.adopter_name = _clean(adopter_name)
    dog.adopter_address = _clean(adopter_address)
    dog.adopter_contact = _clean(adopter_contact)
    dog.adopter_email = _clean(adopter_email)
    dog.adoption_note = _clean(adoption_note)

    if photo:
        old_key = dog.photo_object_key
        dog.photo_object_key = await _store_photo(photo)
        if old_key:
            try:
                storage_service.delete_object(old_key)
            except Exception as e:
                # 옛 사진을 못 지워도 수정 자체는 성공시킨다.
                print(f"[rescue dog] 옛 사진 삭제 실패 ({old_key}): {e}")

    db.add(dog)
    db.commit()
    db.refresh(dog)
    return _serialize(dog, current_user)


@router.delete("/{dog_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rescue_dog(dog_id: str, db: DBSession, current_user: OrgUser) -> None:
    """구조견을 삭제한다. 담당 단체(또는 admin)만 가능."""
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)

    photo_key = dog.photo_object_key
    db.delete(dog)
    db.commit()
    if photo_key:
        try:
            storage_service.delete_object(photo_key)
        except Exception as e:
            # 대장에서는 이미 지워졌다. 남은 파일은 로그로만 알린다.
            print(f"[rescue dog] 사진 삭제 실패 ({photo_key}): {e}")


# ======================================================================================
# 접종·검진·모니터링 기록
# ======================================================================================
def _get_record(
    db: Session, dog: models.RescueDog, record_id: str
) -> models.RescueDogRecord:
    """기록을 찾되 반드시 해당 구조견의 것인지 확인한다.

    dog_id를 함께 걸지 않으면 남의 구조견 기록 id를 넘겨 우회할 수 있다.
    """
    record = (
        db.query(models.RescueDogRecord)
        .filter(
            models.RescueDogRecord.id == record_id,
            models.RescueDogRecord.dog_id == dog.id,
        )
        .first()
    )
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="기록을 찾을 수 없습니다."
        )
    return record


@router.get("/{dog_id}/records", response_model=list[schemas.RescueDogRecord])
def list_rescue_dog_records(
    dog_id: str, db: DBSession, current_user: OrgUser
) -> list[models.RescueDogRecord]:
    """구조견의 접종·검진·모니터링 기록.

    구조견 자체가 담당 단체 전용이라 기록도 담당 단체만 본다. 예정일이 빠른
    순으로 돌려주고, 예정일이 없는 기록은 뒤로 보낸다.
    """
    dog = _get_dog(db, dog_id, current_user)
    records = _visible_records(dog, current_user)
    return sorted(
        records,
        key=lambda r: (r.scheduled_on is None, r.scheduled_on or date.min),
    )


@router.post(
    "/{dog_id}/records",
    response_model=schemas.RescueDogRecord,
    status_code=status.HTTP_201_CREATED,
)
def create_rescue_dog_record(
    dog_id: str,
    record_in: schemas.RescueDogRecordCreate,
    db: DBSession,
    current_user: OrgUser,
) -> models.RescueDogRecord:
    """기록을 추가한다. 종류와 무관하게 담당 단체만 쓸 수 있다."""
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)

    record = models.RescueDogRecord(
        dog_id=dog.id,
        kind=record_in.kind.value,
        title=record_in.title,
        scheduled_on=record_in.scheduled_on,
        completed_on=record_in.completed_on,
        note=record_in.note,
        created_by_id=current_user.id,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


@router.put(
    "/{dog_id}/records/{record_id}", response_model=schemas.RescueDogRecord
)
def update_rescue_dog_record(
    dog_id: str,
    record_id: str,
    record_in: schemas.RescueDogRecordUpdate,
    db: DBSession,
    current_user: OrgUser,
) -> models.RescueDogRecord:
    """기록을 수정한다. 폼 전체를 받아 치환하되 kind는 바꾸지 않는다."""
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)
    record = _get_record(db, dog, record_id)

    record.title = record_in.title
    record.scheduled_on = record_in.scheduled_on
    record.completed_on = record_in.completed_on
    record.note = record_in.note

    db.add(record)
    db.commit()
    db.refresh(record)
    return record


@router.delete(
    "/{dog_id}/records/{record_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_rescue_dog_record(
    dog_id: str, record_id: str, db: DBSession, current_user: OrgUser
) -> None:
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)
    record = _get_record(db, dog, record_id)

    db.delete(record)
    db.commit()


# ======================================================================================
# 비용 · 정산
# ======================================================================================
# 금액과 부담자 이름은 단체 내부 정산 정보다. 구조견 범위 제한으로 이미 담당
# 단체만 닿지만, 조회 권한 확인을 2차 방어로 남긴다.
def _require_manager_for_money(dog: models.RescueDog, user: models.User) -> None:
    if not _is_manager(dog, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="비용·정산 내역은 담당 단체만 볼 수 있습니다.",
        )


def _expense_summary(
    expenses: list[models.RescueDogExpense],
) -> schemas.RescueDogExpenseSummary:
    """시트 하단의 총 금액 / 정산 금액 / 미정산 금액."""
    settled = sum(e.amount for e in expenses if e.is_settled)
    unsettled = sum(e.amount for e in expenses if not e.is_settled)
    return schemas.RescueDogExpenseSummary(
        total=settled + unsettled, settled=settled, unsettled=unsettled
    )


def _get_expense(
    db: Session, dog: models.RescueDog, expense_id: str
) -> models.RescueDogExpense:
    """기록과 같은 이유로 dog_id를 함께 걸어 조회한다."""
    expense = (
        db.query(models.RescueDogExpense)
        .filter(
            models.RescueDogExpense.id == expense_id,
            models.RescueDogExpense.dog_id == dog.id,
        )
        .first()
    )
    if not expense:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="비용 내역을 찾을 수 없습니다."
        )
    return expense


@router.get("/expenses/summary", response_model=schemas.RescueDogExpenseSummary)
def get_org_expense_summary(
    db: DBSession, current_user: OrgUser
) -> schemas.RescueDogExpenseSummary:
    """우리 단체 구조견 전체의 비용 합계. admin은 전 단체를 합산한다.

    구조견 목록 화면 상단에 미정산 금액을 띄우는 데 쓴다. 경로가 '/{dog_id}'
    보다 깊어 충돌하지 않지만, 읽기 쉽도록 개별 비용 경로보다 위에 둔다.
    """
    query = (
        db.query(
            models.RescueDogExpense.is_settled,
            func.coalesce(func.sum(models.RescueDogExpense.amount), 0),
        )
        .join(models.RescueDog, models.RescueDogExpense.dog_id == models.RescueDog.id)
        .group_by(models.RescueDogExpense.is_settled)
    )
    # 단체 격리 규칙은 permissions에 모여 있다. 구조견의 소속으로 범위를 좁힌다.
    query = permissions.scope_to_org(query, current_user, models.RescueDog)

    settled = unsettled = 0
    for is_settled, total in query.all():
        if is_settled:
            settled = int(total)
        else:
            unsettled = int(total)
    return schemas.RescueDogExpenseSummary(
        total=settled + unsettled, settled=settled, unsettled=unsettled
    )


@router.get("/{dog_id}/expenses", response_model=schemas.RescueDogExpenseList)
def list_rescue_dog_expenses(
    dog_id: str, db: DBSession, current_user: OrgUser
) -> schemas.RescueDogExpenseList:
    """구조견 한 마리의 비용 내역과 합계. 최근 지출이 위로 온다."""
    dog = _get_dog(db, dog_id, current_user)
    _require_manager_for_money(dog, current_user)

    expenses = (
        db.query(models.RescueDogExpense)
        .filter(models.RescueDogExpense.dog_id == dog.id)
        .order_by(
            models.RescueDogExpense.spent_on.desc().nullslast(),
            models.RescueDogExpense.created_at.desc(),
        )
        .all()
    )
    return schemas.RescueDogExpenseList(
        items=[schemas.RescueDogExpense.model_validate(e) for e in expenses],
        summary=_expense_summary(expenses),
    )


@router.post(
    "/{dog_id}/expenses",
    response_model=schemas.RescueDogExpense,
    status_code=status.HTTP_201_CREATED,
)
def create_rescue_dog_expense(
    dog_id: str,
    expense_in: schemas.RescueDogExpenseCreate,
    db: DBSession,
    current_user: OrgUser,
) -> models.RescueDogExpense:
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)

    expense = models.RescueDogExpense(
        dog_id=dog.id,
        spent_on=expense_in.spent_on,
        payer_name=expense_in.payer_name,
        category=expense_in.category,
        amount=expense_in.amount,
        is_settled=expense_in.is_settled,
        note=expense_in.note,
        created_by_id=current_user.id,
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return expense


@router.put(
    "/{dog_id}/expenses/{expense_id}", response_model=schemas.RescueDogExpense
)
def update_rescue_dog_expense(
    dog_id: str,
    expense_id: str,
    expense_in: schemas.RescueDogExpenseUpdate,
    db: DBSession,
    current_user: OrgUser,
) -> models.RescueDogExpense:
    """비용 내역을 수정한다. 폼 전체를 받아 치환한다."""
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)
    expense = _get_expense(db, dog, expense_id)

    expense.spent_on = expense_in.spent_on
    expense.payer_name = expense_in.payer_name
    expense.category = expense_in.category
    expense.amount = expense_in.amount
    expense.is_settled = expense_in.is_settled
    expense.note = expense_in.note

    db.add(expense)
    db.commit()
    db.refresh(expense)
    return expense


@router.delete(
    "/{dog_id}/expenses/{expense_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_rescue_dog_expense(
    dog_id: str, expense_id: str, db: DBSession, current_user: OrgUser
) -> None:
    dog = _get_dog(db, dog_id, current_user)
    _require_manager(dog, current_user)
    expense = _get_expense(db, dog, expense_id)

    db.delete(expense)
    db.commit()
