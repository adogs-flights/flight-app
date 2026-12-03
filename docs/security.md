# Security & Privacy Specification (Harness)

## 🔐 Authentication & Authorization

### 1. JWT Security
- **Secret Management**: 환경변수 (`SECRET_KEY`) 기반 관리.
- **State Token (OAuth)**: 구글 연동 시 CSRF 공격 및 사용자 오매칭 방지를 위해 서명된 단기 JWT(`state`)를 사용한다.

### 2. 구글 토큰 보안 (NEW)
- **Token Storage**: 구글 Access/Refresh Token은 별도의 `user_google_tokens` 테이블에서 격리하여 관리한다.
- **Scope Restriction**: 사용자의 드라이브 전체 권한 대신, 앱이 생성한 파일 또는 특정 폴더에 한정된 권한(`drive.file`)만 요청한다.

- **State Binding (Kakao)**: 카카오 로그인의 `state`는 서명·만료·용도 검사만으로는 부족하다.
  `GET /api/auth/kakao/login-url`이 비로그인 공개 엔드포인트라 공격자도 유효한 `state`를
  발급받을 수 있고, 자기 계정으로 동의를 마쳐 얻은 `code`와 함께 피해자를 콜백 URL로 유인하면
  피해자를 공격자 계정으로 로그인시킬 수 있다(세션 고정). 이를 막기 위해 `state`의 `nonce`를
  `kakao_oauth_state` 쿠키(HttpOnly, SameSite=Lax, 10분)에도 심고 콜백에서 대조한다.
  불일치·누락은 위조 `state`와 동일하게 400으로 답해 어느 검사에서 걸렸는지 알리지 않으며,
  쿠키는 성공·실패 양쪽에서 즉시 소진한다.

### 3. RBAC (Role-Based Access Control)
- **Google Sync Control**: 본인의 구글 계정 및 동기화 폴더 설정은 본인(`Owner`)만 가능하다.
- **단체 업무 화면은 `OrgUser` 전용**: 카카오 셀프 가입으로 누구나 `general` 계정을 만들 수
  있으므로, 로그인 여부만 보는 `CurrentUser`는 더 이상 "믿을 수 있는 실무자"를 뜻하지 않는다.
  티켓·니드포스트·나눔신청 라우터는 전부 `OrgUser`로 잠근다. `general`이 접근해도 되는 것은
  `/users/me`, 비밀번호 변경, 그리고 본인 제출을 담는 claim뿐이다.
- **구조견 관리 대장은 담당 단체 전용**: 티켓·니드포스트와 달리 구조견은 단체 내부 자료다.
  목록·상세·사진·접종/검진/모니터링 기록·비용 전부를 담당 단체(와 admin)만 본다. 범위는
  `permissions.scope_to_org`를 목록 쿼리와 단건 조회(`_get_dog`)에 걸어 적용하며, 단건을
  거치는 전 엔드포인트가 함께 막힌다. 남의 개체는 **403이 아니라 404**로 답한다. 403은 그
  id의 개체가 존재한다는 사실을 알려주므로 공고번호·개체 보유 여부를 캐낼 수 있다.
  라우터의 개인정보 마스킹(`PRIVATE_FIELDS`)과 모니터링 가리기는 범위를 걸지 않은 조회
  경로가 추가될 때를 대비한 2차 방어로 남겨 둔다.
- **claim은 `general`만**: unclaim 경로가 없어 한 번 잘못 담기면 진짜 제출자가 영구히 막힌다.
  토큰이 새더라도 업무 계정이 남의 제출을 가져가지 못하도록 `org`/`admin`의 claim은 403이다.

## 🛡 Privacy Protection

### 1. External Integration
- **Webhook Validation**: 구글 드라이브로부터 수신되는 웹훅은 헤더(`X-Goog-*`) 정보를 통해 유효성을 1차 검증한다.
- **Sensitive Data**: 구글 API 통신 시 사용자 이메일 등 민감한 개인 정보는 필요한 경우가 아니면 포함하지 않는다.

### 2. 익명 제출 조회 토큰
- **`lookup_token` 최소 노출**: 익명 제출자의 전화번호·e티켓을 지키는 유일한 비밀이므로 공용
  응답 모델(`GuestTicketSubmission`)에 싣지 않는다. 제출 직후 본인에게 돌려주는
  `GuestTicketSubmissionCreated` 응답에만 포함한다.
- **담당 단체의 링크 재안내는 전용 엔드포인트로만**: 제출자가 상태 조회 링크를 잃어버리면
  단체가 카카오로 다시 보내줘야 한다(제출자에게 이메일·SMS 채널이 없다). 이를 위해
  `GET /api/guest-submissions/{id}/status-link`를 `OrgUser` + `scope_to_org`로 열어 담당
  단체·admin이 **요청할 때만** 토큰을 받아가게 한다. 공용 목록·상세 응답에는 계속 싣지
  않는다. 목록을 띄울 때마다 모든 제출의 비밀이 흐르면 노출 면이 화면 수만큼 늘어난다.
  범위 밖 제출은 404로 답해 존재 사실도 알리지 않는다.
- **조회 전용 토큰을 따로 두지 않는 이유**: 승인 후 상태 페이지의 핵심 동작인 출국 준비
  서류 제출(`POST /{id}/departure-info`)이 `lookup_token`만 받으므로, 조회 전용 링크를
  전달하면 제출자가 서류를 낼 수 없다. 따라서 단체가 받아가는 링크는 제출자 본인의 전체
  링크이며, 단체 화면에도 "제출자 본인에게만 전달" 안내를 함께 띄운다. 토큰 재발급(rotate)
  방식은 제출자가 아직 쥐고 있는 링크를 죽이므로 기본 동작으로 쓰지 않는다.

## 🛡 AI Harness: Self-Evolving Rules
- 보안 관련 수정 발생 시 이 문서에 기록하고, OAuth 등 외부 연동 시 보안 취약점(리다이렉트 공격 등) 유무를 최우선으로 검사한다.
