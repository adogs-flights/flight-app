// 제출자 상태 조회 링크를 만든다.
//
// 제출 완료 화면(제출자 본인)과 단체의 제출 검토 화면(제출자에게 다시 안내)이
// 같은 링크를 쓰므로 조립을 한곳에 둔다. 라우트는 App.jsx의 `/submission-status`이고
// id와 lookup_token을 쿼리로 넘긴다.
export function buildSubmissionStatusUrl(submissionId, lookupToken, origin) {
    if (!submissionId || !lookupToken) return '';
    const base = origin ?? window.location.origin;
    const params = new URLSearchParams({ id: submissionId, token: lookupToken });
    return `${base}/submission-status?${params.toString()}`;
}
