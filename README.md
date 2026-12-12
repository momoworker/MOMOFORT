## v80.37 변경 내역 (2026-12-12) — v80.36 회귀 복구 · 중복 핸들러 수정 · 기록·판단 층위 통합

- **v80.36 회귀 복구**: 어제 패치백업 v80.36(`index.html` 969,621B, `worker.js` 201,076B, `_headers`, `.gitignore`)을 정식 베이스로 복원하여 보안·UX 기능(`?pin=` 차단, `MANAGE_PIN` 분리, 공개 API 분당 60회 속도 제한, 전역 잠금 DoS 방지, 제3자 CORS 프록시 제거, CDN SRI 2종, 프라이버시 모드, 약어 사전, `.gitignore` 비밀 패턴)을 100% 유지.
- **`worker.js` 중복 키움 핸들러 수정**: 앞쪽 중복 `/api/kiwoom/` 블록(1240~1332행)을 제거하고 `?pin=` 쿼리 차단(HTTP 400), `verifyScopedPinWithLockout`, `pinPolicyWarning`을 뒤쪽 본 블록에 통합하며 `url.searchParams.get("pin")` 및 구 `kw_pin_fail_global` 전역 잠금 제거.
- **기록·판단 층위 & 모바일 카드 3단 레이아웃 재적용**: 매수 근거 레지스트리(코어/스윙·근거·무효화·목표비중·자동 스냅샷·`근거 미기록` 배지), 근거 점검 나란히 비교, 코어/스윙 차등 경보, 매도 4문항 게이트·감정 매도 경고·쿨링오프 예약/배너, 감정 상태 집계, `⚙️ 규율 설정` 및 변경 이력, `update_data.py`의 `signal_history.json` 일일 등급 B 스냅샷 누적 통합.

---

# MOMOFORT (momofort.com) 릴리즈 노트 & 운영 가이드

## 최근 버전 변경 이력
- **v80.36 (2026-12-11)**: 외부 CDN 스크립트 2종(`lightweight-charts@4.2.1`, `chart.js@4.4.1`)에 실측 SHA-384 SRI(`integrity` + `crossorigin="anonymous"`) 적용.
- **v80.35 (2026-12-11)**: 보안·UX 종합 개선
  - `worker.js`: `?pin=` 쿼리 파라미터 차단(헤더/POST 본문 전용), `ADMIN_PIN`(주문) / `MANAGE_PIN`(방명록·통계) 분리 및 공통 상수시간 비교·IP 5회/30분 잠금 일원화, 전역 잠금 DoS 방지(점진적 지연 + `OWNER_IP_ALLOWLIST` 면제), 공개 API IP당 분당 60회 속도 제한(429), CSP에서 제3자 프록시 도메인 제거.
  - `index.html`: 제3자 CORS 프록시 데드코드 삭제, 댓글 XSS 이스케이프 보강, 프라이버시 모드(금액·수량 가리기 + 10분 미사용 자동 가림) 및 원클릭 이 기기 기록 삭제, 종목 카드 핵심 3지표 기본 표시 + 상세 펼침, `?` 도움말 내 핵심 약어 용어 사전(MTT/RS/Osc/OPM/ATR/VCP) 추가, 키움 매수 장바구니 2단계 확인 패널, 보유 감시 빈 화면 온보딩 안내, 모바일 44px 터치 타겟 보강.
  - `.gitignore`, `_headers`: 비밀 파일 패턴(`.env*`, `*.key`, `*secret*`, `wrangler.toml`, `*.zip`) 추가 및 CSP 정리.
- **v80.34 (2026-12-11)**: 보유 감시판 `전종목 손절 시 예상 총손익` 계산식 교정 (이미 방어선 이탈 종목의 손실 포함 + 추가 위험·이탈 종목 수 병기).
- **v80.33 (2026-12-11)**: 수출 탭 4대 고도화 (수출 사이클 4국면 자동 판별, 수출×주가 RS 2축 매트릭스, 10일 잠정치 전월비 델타, 복합 차트 + 1줄 자동 해석) 및 관세청 HS 4종 추가(바이오·방산·전선·반도체장비 → 총 12대 주도 품목).
- **v80.32 (2026-12-10)**: AI 심층 브리핑 프롬프트 역할 완전 분리 (`상승 재료` vs `실적·수급`).

## 백업 보관 주기 정책
- Google Drive 백업 폴더에는 **최신 메이저/마이너 5개 버전**을 상시 보관하고, 30일 이상 지난 구버전 ZIP은 월 1회 정리하는 것을 권장합니다.

## Cloudflare Worker 권장 Secrets 목록
- `ADMIN_PIN`: 키움 주문 전용 (8자 이상 영문·숫자 혼합 권장)
- `MANAGE_PIN`: 방명록·방문자 통계 관리 전용 (주문 PIN과 별도 설정)
- `OWNER_IP_ALLOWLIST`: 소유자 고정 IP 쉼표 구분 목록 (선택, 전역 지연 면제)
- `GAS_SYNC_URL`, `KIWOOM_RELAY_URL`, `KIWOOM_RELAY_SECRET`, `KIS_APP_KEY`, `KIS_APP_SECRET`
