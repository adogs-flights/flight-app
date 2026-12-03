"""단체가 제출자에게 상태 조회 링크를 다시 안내하는 경로.

lookup_token은 공용 응답 모델에 싣지 않는다는 규칙(docs/security.md)을 유지하고,
담당 단체가 전용 엔드포인트로 요청할 때만 받아간다.
"""

from datetime import timedelta

import models
from routers.auth import ACCESS_COOKIE_NAME, create_access_token


def _authenticate(client, user):
    client.cookies.set(
        ACCESS_COOKIE_NAME,
        create_access_token(data={"sub": user.id}, expires_delta=timedelta(minutes=5)),
    )


def _make_submission(db_session, organization_id, token, **kwargs):
    submission = models.GuestTicketSubmission(
        phone="01011112222",
        verification_method="eticket_image",
        organization_id=organization_id,
        lookup_token=token,
        **kwargs,
    )
    db_session.add(submission)
    db_session.commit()
    db_session.refresh(submission)
    return submission


def test_owning_org_gets_status_link_token(
    client, db_session, make_user, make_organization
):
    org = make_organization()
    sub = _make_submission(db_session, org.id, "tok-own")
    user = make_user(role="org", organization_id=org.id, email="a@b.com")

    _authenticate(client, user)
    response = client.get(f"/api/guest-submissions/{sub.id}/status-link")

    assert response.status_code == 200
    assert response.json() == {
        "submission_id": sub.id,
        "lookup_token": "tok-own",
    }


def test_other_org_cannot_get_status_link(
    client, db_session, make_user, make_organization
):
    """남의 제출 토큰을 가져가면 그 제출자의 서류 제출·담기까지 할 수 있다."""
    org_a = make_organization(name="A", slug="a")
    org_b = make_organization(name="B", slug="b")
    sub = _make_submission(db_session, org_b.id, "tok-other")
    user = make_user(role="org", organization_id=org_a.id, email="a@b.com")

    _authenticate(client, user)
    response = client.get(f"/api/guest-submissions/{sub.id}/status-link")

    assert response.status_code == 404
    assert "tok-other" not in response.text


def test_unassigned_submission_is_admin_only(
    client, db_session, make_user, make_organization
):
    """지정 단체가 없는 제출은 목록과 같은 기준으로 admin만 가져간다."""
    org = make_organization()
    sub = _make_submission(db_session, None, "tok-unassigned")
    user = make_user(role="org", organization_id=org.id, email="a@b.com")

    _authenticate(client, user)
    assert client.get(f"/api/guest-submissions/{sub.id}/status-link").status_code == 404

    admin = make_user(role="admin", email="admin@b.com")
    _authenticate(client, admin)
    response = client.get(f"/api/guest-submissions/{sub.id}/status-link")
    assert response.status_code == 200
    assert response.json()["lookup_token"] == "tok-unassigned"


def test_general_and_anonymous_cannot_get_status_link(
    client, db_session, make_user, make_organization
):
    org = make_organization()
    sub = _make_submission(db_session, org.id, "tok-own")

    assert client.get(f"/api/guest-submissions/{sub.id}/status-link").status_code == 401

    general = make_user(role="general")
    _authenticate(client, general)
    assert client.get(f"/api/guest-submissions/{sub.id}/status-link").status_code == 403


def test_list_response_still_hides_lookup_token(
    client, db_session, make_user, make_organization
):
    """공용 목록 응답에는 토큰이 실리지 않는다. 전용 엔드포인트로만 받아간다."""
    org = make_organization()
    _make_submission(db_session, org.id, "tok-own")
    user = make_user(role="org", organization_id=org.id, email="a@b.com")

    _authenticate(client, user)
    response = client.get("/api/guest-submissions")

    assert response.status_code == 200
    assert "tok-own" not in response.text
    (body,) = response.json()
    assert "lookup_token" not in body
