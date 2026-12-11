# MOMOFORT (momofort.com) 릴리즈 노트 & 운영 가이드

## 최근 버전 변경 이력
- **v80.38 (2026-12-11)**: `worker.js` 핫픽스 — `/api/kiwoom/*` 중복 분기에서 미선언 `adminPin` 참조로 Cloudflare Worker 1101 HTML 에러(`<!DOCTYPE... is not valid JSON`)가 발생하던 버그 수정 및 `/api/visits`의 `managePin` 선언 누락 교정.
- **v80.37 (2026-12-11)**: 종목 카드 반응형 정보 밀도 개선 — PC(640px 이상)에서는 뉴스·AI 요약·매수 밴드·시총·목표가·RS 전체를 기본 펼침으로 표시하고, 모바일에서만 핵심 지표 기본 표시 + `[상세 지표 ▾]` 펼침 적용.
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
