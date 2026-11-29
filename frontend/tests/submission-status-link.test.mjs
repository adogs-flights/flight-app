import assert from 'node:assert/strict';
import test from 'node:test';
import { createPreviewApi, previewSubmission } from '../src/components/ui/previewData.js';
import { buildSubmissionStatusUrl } from '../src/utils/submissionStatusLink.js';

test('status link carries the submission id and lookup token', () => {
    assert.equal(
        buildSubmissionStatusUrl('sub-1', 'tok-1', 'https://app.example'),
        'https://app.example/submission-status?id=sub-1&token=tok-1',
    );
});

test('status link is empty until both the id and the token are known', () => {
    // 제출 응답이 오기 전/토큰이 없는 제출에서 반쪽 링크를 만들지 않는다.
    assert.equal(buildSubmissionStatusUrl('', 'tok-1', 'https://app.example'), '');
    assert.equal(buildSubmissionStatusUrl('sub-1', '', 'https://app.example'), '');
    assert.equal(buildSubmissionStatusUrl(undefined, undefined, 'https://app.example'), '');
});

test('preview answers the review modal status-link request without a real client', async () => {
    const api = createPreviewApi(() => {});
    const res = await api.get(`/guest-submissions/${previewSubmission.id}/status-link`);

    assert.equal(res.data.submission_id, previewSubmission.id);
    // 미리보기는 실제 lookup_token을 쓰지 않는다.
    assert.equal(res.data.lookup_token, 'ui-preview-lookup-token');
});
