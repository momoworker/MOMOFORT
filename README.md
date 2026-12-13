## v80.74 (2026-12-13)
- **모바일 검색창 스크롤 접힘 제거 → 돋보기 아이콘 토글 방식 전환 (`index.html`)**: 스크롤 시 헤더 높이가 급하게 바뀌는 흔들림을 완전히 없애고, 모바일 상단바에 돋보기 아이콘을 배치해 평소엔 헤더를 슬림하게 고정·터치 시에만 검색창이 열리도록 개선했습니다.

## v80.73 (2026-12-13)
- **상업용 핀테크 리디자인 (`index.html`)**:
  - 1단 메인 메뉴를 파란 알약 대신 **하단 2px 블루 언더라인 탭 바**(트레이딩뷰·토스증권 스타일)로 전환.
  - 2단 소탭·시장 토글·기간 필터의 과한 파란 강조색을 **모노크롬 슬레이트-화이트 세그먼트**로 절제해 차트와 수익률에 시선이 집중되도록 개선.
  - 이중 테두리(박스-인-박스) 피로감을 줄이고, 모바일 스크롤 다운 시 상단 검색창이 자동으로 접혀 콘텐츠 영역을 극대화하는 스마트 컴팩트 헤더 적용.

## v80.72 (2026-12-13)
- **상단 헤더·메뉴 바 슬림화 (`index.html`)**: 고정 헤더 여백, 검색창, 1단 메인 탭(`.t1-btn`), 2단 소탭(`.t2-btn`), 툴바 버튼(`.hdr-pill`) 높이를 컴팩트하게 줄여 모바일·데스크톱 모두 차트·콘텐츠 영역을 더 넓게 확보했습니다.

## v80.71 (2026-12-13)
- **전 화면 상업용 라인 SVG 아이콘 & 글로우 상태 도트 통일 (`index.html`)**:
  - 주도주 카드, 시장 진단, 수급, 산업 강도, 매크로, 모달, 헤더 전반의 OS 이모지(방패·경고·새로고침·목표·불꽃·번개·차트·은행·해/달·자물쇠 등 30여 종)를 1.9px 단색 라인 SVG 아이콘으로 통일하고, 신호등(`🟢/🟡/🔴/🔵`)을 글로우 상태 도트로 교체했습니다. (`🇰🇷/🇺🇸` 국기와 `<select>` 드롭다운, 데이터 파싱 로직은 100% 보존)

## v80.70 (2026-12-13)
- **Pro Dark 상업용 핀테크 스킨 1차 업그레이드 (`index.html`)**:
  - 딥 옵시디언 캔버스(`#070a10`) + 상단 은은한 블루 앰비언트 글로우 + 반투명 블러 글래스 헤더(`backdrop-blur`) + 3단 표면 깊이감(배경 → 카드 → 리세스드 차트/KPI 웰) 적용 (데이 모드 100% 호환 유지).
  - 모든 표·KPI·수치에 고정폭 숫자(`tabular-nums`) 정렬, 미세한 카드 호버 하이라이트, 그라데이션 활성 탭 인디케이터, 슬림 다크 스크롤바 반영.
  - 산업 강도·AI 모델 점유율 영역의 OS 이모지를 1.5px 단색 라인 SVG 아이콘으로 교체.

## v80.69 (2026-12-13)
- **AI 토큰·점유율 메뉴 중복 제거 통합 (`index.html`)**: `매크로`의 `⚡ AI 토큰` 소탭을 제거하고, 주간/일간 총 토큰 소비량 KPI와 TOP 10 모델 순위표를 `산업 강도 → 🤖 AI 모델 점유율` 소탭 하나로 통합했습니다.

## v80.68 (2026-12-13)
- **AI 모델 점유율 차트 핵심 4사 고정 포함 (`update_data.py`)**: OpenRouter 토큰량 기준 상위 6개 외에 `Google`·`OpenAI`·`Anthropic`·`DeepSeek` 핵심 4사가 7위권 밖으로 밀려도 차트에 항상 포함되도록 보강했습니다.

## v80.67 (2026-12-13)
- **OpenRouter 공식 Data API 안정화 (`update_data.py`)**: `urllib` 대신 `requests` 세션과 기본 30일 윈도우(`/api/v1/datasets/rankings-daily`)로 호출하도록 개선해 시간대 날짜 오류·WAF 차단을 방지하고, 대기 화면에 실시간 API 상태 진단(`apiStatus`)을 표시하도록 보강했습니다.

## v80.66 (2026-12-13)
- **산업 강도 상단 `🤖 AI 모델 점유율` 소탭 분리 & 데이터 덮어쓰기 버그 수정**:
  - `산업 강도` 상단 소탭(`4사분면 로테이션` · `세부 업종 비교` · `트리맵` · **`🤖 AI 모델 점유율`**)에 1-탭 진입 버튼을 배치해 스크롤 없이 바로 AI 점유율 추이 차트를 확인할 수 있게 개편했습니다.
  - 실시간 매크로 갱신(`fetchLiveAiHwMacro`) 시 `AI_TOKEN_INDEX.shareTrend`가 초기화되던 버그를 수정하고, 캐시 우회 **`🔄 새로고침`** 버튼을 추가했습니다.

## v80.65 (2026-12-13)
- **산업 강도 탭 `글로벌 AI 모델 트래픽 점유율 추이 (OpenRouter)` 카드 추가**: OpenRouter 공식 Data API(`/api/v1/datasets/rankings-daily`, CC BY 4.0)를 연동해 최근 30일 개발사별·개별 모델별 일간 토큰 점유율 곡선(7일/30일, 7일 대비 `%p` 변화)을 `산업 강도` 탭 하단에 시각화했습니다. (`OPENROUTER_API_KEY` 미설정 시에도 기존 주간 점유율 스냅샷으로 안전 폴백)

## v80.64 (2026-12-13)
- **카카오톡/SNS 공유 배너(`og-image.png`) 새 로고 교체 & 캐시 갱신**: 기존 `M` 아이콘 대신 새 파란 방패+화살표 로고로 `og-image.png`(1200×630)를 교체하고, `index.html`의 `og:image` / `twitter:image`에 `?v=8064` 버전 쿼리를 추가해 카카오톡 캐시를 즉시 갱신하도록 반영했습니다.

## v80.63 (2026-12-13) — 미국·국내 전체검색 밸류에이션 4지표(Fwd PER·PBR·ROE·배당수익률) 보강
- **미국·국내 실시간 밸류에이션 확장 (`worker.js`)**:
  - `fetchYahooUsFinancials` 단일 호출에 `forwardPeRatio`·`trailingPeRatio`·`trailingPbRatio`·`quarterlyNetIncome`·`quarterlyStockholdersEquity`를 추가해 미국 종목 `12M Fwd PER`, `PBR`, `ROE`(4분기 순이익/자본총계)를 추가 네트워크 지연 없이 산출.
  - `fetchYahooDailyQuote`에 `range=1y&events=div`를 적용해 최근 1년 배당금 기반 `예상 배당수익률(divYield)` 실측 계산.
  - 네이버 `integration.totalInfos` + `basic.stockItemTotalInfos` 통합 탐색 및 `roe`·`divYield` 필드 연결로 국내·미국 전체검색 종목의 컨센서스 4칸 카드가 모두 채워지도록 개선.

## v80.62 (2026-12-13) — 신호 검증 3건 정밀 보완
- **ATR 방어선 근사 표시 (`update_data.py`, `index.html`)**: ATR 방어선 값이 없어 종가의 90%로 대체된 이벤트에 `atrStopApprox: true`, `atrStopSource: "approx_90pct"`를 기록하고, 화면 손절 태그(`손절 D+N (근사)`) 및 상세 행(`근사·종가90%` 배지)에 명시 표시.
- **동일일·동일종목 B/W 충돌 방지 (`update_data.py`)**: 이벤트 고유 키를 `ticker_date`에서 `ticker_date_grade`로 확장하고 중복 판정도 `(ticker, date, grade)` 기준으로 변경해 같은 날 같은 종목의 B·W 이벤트가 누락되지 않도록 수정.
- **일별 로그 3,000건 절단 제거 (`update_data.py`)**: `dailyLog`의 `[-3000:]` 슬라이스를 제거해 활성 2개 연도 기록을 무절단 유지하고, 2년 초과분은 기존 연도별 아카이브 파일(`signal_history_YYYY.json`)에 병합(append-merge) 저장.

## v80.61 (2026-12-13) — 신호 성과 검증 화면(검증 층위) + 미국장 전종목 누락 4건 패치
- **신호 성과 검증 파이프라인 (`update_data.py`)**:
  - 등급 B(초입 8.0점+) 및 등급 W(관찰 비교군) 신규 진입 이벤트 정의(직전 20거래일 미출현 기준, W→B 승격 연결 키 `promotedFromEventKey`, 고유 키 `eventKey = ticker_date`).
  - 스냅샷 필드 보강: `atrStopPrice`·`atrMultiple`(2.2)·`buyBandLow/High`·`cycleStage`(초/중/후반)·`marketTemp`(실제 체온 0~100)·`fearGreedScore`(분리)·`confirmType`(주봉확정/잠정)·`stockFlags`(관리/주의/정지/폐지)·`formulaVersion`·`repeatCount`·`sameDayEventCount`.
  - 사후 60거래일(12주) OHLC 패널 기반 기준 A(신호 종가)·기준 B(익일 시가, 기본) 수익률, 고정/트레일링 ATR 손절선 도달 여부·소요일, MFE/MAE, 보유기간·종료사유, 코스피 4주 벤치마크 수익률 실측 계산(상장폐지·거래정지 종목 생존편향 방지 확정).
  - 영속성: GitHub Actions 환경 초기화 대비 `payload["SIGNAL_VERIFY"]` 임베드 + `signal_history.json` 동기화, 5,000건 절단 제거 및 연도별 아카이브(`signal_history_YYYY.json`) 정책 적용.
  - 초기 구간 소급 시뮬레이션(`retroEvents`)을 실측(`liveEvents`)과 완전 분리 제공.
- **신호 검증 하위 화면 (`index.html`)**:
  - 매매 복기·성적표 영역(`panel-my-journal`) 내 `신호 검증 (B/W)` 하위 화면 추가(신규 최상위 탭 없음).
  - 기준 A/B 전환, 거래비용 차감 토글(기본 0.3%, 조정 가능), 실측/소급 전환 토글, 6대 요약 카드 + 체결 괴리 + 보유분포, 누적 수익 곡선(동일 비중 vs 코스피), 5축 분해 차트/표(등급·점수·사이클·체온·섹터, n<10 표본 부족 표기), 필터·정렬·모바일 펼침 신호 목록 테이블 구현.
  - 매수 근거 레지스트리 `entrySnapshot.signalEventKey` 연결(기존 기록 무손실 호환).
- **미국장·공통 누락 4건 패치 (`worker.js`, `index.html`)**:
  - `openHoldingStockDetail` 미국 보유 종목 클릭 시 실시간 US 상세 연결, `/api/quotes?market=US` 미국 보유 종목 실시간 시세 연동, 실적 미제공 종목 `2026 3Q`/`4Q E` 하드코딩 제거, `/api/krx-search?market=US` 미국 영문 회사명 원격 검색 연동.

## v80.46 핵심 공시 원문 링크 병합·폴백 보강 (2026-12-12)
- `index.html`: 국내 핵심 공시 중복 병합 시 URL이 있는 항목을 우선 채워 넣고, 접수번호가 누락된 공시도 네이버 금융 종목 공시 탭(`공시 ↗`)으로 바로 이동할 수 있도록 폴백 링크 추가.

## v80.45 데이 모드 신호등 근거 바 시인성 수정 (2026-12-12)
- `index.html`: 시장 진단 신호등 카드의 통합 비중 근거 바(`.signal-alloc-line`)가 데이 모드에서 흐리게 보이던 문제 해결 (`#eff6ff` 배경 · `#1e40af` 진한 파랑 텍스트).

## v80.44 긴급 수정 — 홈 종목 리스트 미표시(`krFg` 미정의) 해결 (2026-12-12)
- `index.html`: `v80.40` 통합 비중 리팩토링 시 `renderExposureGauge()`에서 `krFg` 변수 반환·구조분해가 누락되어 `renderScreenerList()`가 중단되던 `ReferenceError` 수정 및 Node.js 실행 검증 완료.

## v80.43 종목 상세 내부 빠른 종목 전환 바 (2026-12-12)
- `index.html`: 종목 상세 화면 상단에 `◀ 이전` / `종목 빠른 전환 드롭다운(현재/전체)` / `다음 ▶` 컨트롤과 1줄 가로 종목 칩 스트립을 추가해 목록으로 나가지 않고 다른 종목으로 즉시 이동 가능.
- PC 키보드 단축키(`←` 이전 종목, `→` 다음 종목, `Esc` 목록 복귀) 및 `history.replaceState` 연동(여러 종목을 연속 탐색해도 `< 목록` 한 번에 복귀).

## v80.42 숫자 중심 트레이더 UX 전면 개편 (2026-12-12)
- `index.html`: Finviz·TradingView·MarketSurge 스타일의 숫자 중심 배치로 개편 — 카드 뷰에 4칸 핵심 숫자 KPI 그리드(`종합점수·RS` / `매수밴드·1·2차` / `방어선·손절폭%` / `실적·수급`)와 `tabular-nums` 정렬 적용, 카드 폭을 `max-w-[1080px]`로 압축해 PC 와이드 공백 해소.
- `▦ 카드` / `≡ 표` 원클릭 전환 버튼 추가 (컴팩트 표 뷰에서 18종목 숫자를 세로 정렬 비교 가능).
- 중복 `이격과대` 배지 제거, 점수 표기(`/12` 불일치) 통일, `👑 최선호 #1` 조건 정교화(B등급+비과열), 데이 모드 파스텔 배지 고대비 색상 보강.

## v80.41 초입 카드 매수 밴드·방어선 상시 통합 표시 (2026-12-12)
- `index.html`: 초입 종목 카드의 `밴드 적정권 · 매수 밴드 · 1차/2차눌림 · 방어선(손절)` 라인을 `상세 지표` 밖으로 꺼내 상시 표시하고, 기존 하단 방어선 중복 표기를 제거.

## v80.40 통합 권장 주식 비중 단일화 (2026-12-12)
- `index.html`: 홈 KPI와 시장 진단 신호등 카드의 권장 주식 비중 충돌 해소 — `computeUnifiedEquityAllocation()` 단일 공식(`min(시장 폭 비중, 지수 신호등 허용 상한)`) 적용.
- 지수 신호등 카드에 최종 통합 권장 비중 배지와 2축 근거 라인(지수 허용 상한 vs 시장 폭 적용 여부)을 함께 표시.

## v80.39 긴급 버그 수정 (2026-12-12)
- `worker.js`: `POST /api/visits` 핸들러에서 `managePin` 변수가 선언되지 않은 채 `verifyScopedPinWithLockout(..., managePin, pin)`을 호출해 `Error 1101 (ReferenceError)`이 발생하던 버그 수정 (`MANAGE_PIN` 우선, 미설정 시 `ADMIN_PIN` 폴백).

## v80.38 긴급 버그 수정 (2026-12-12)
- `index.html`: 보유 감시 렌더링 시 `_totEvalForWt` 및 `_dCfg` 변수가 `if (riskBox)` 블록 안에 선언되어 `holdBox.innerHTML` 렌더링 시 `ReferenceError: Can't find variable: _totEvalForWt`가 발생하던 스코프 버그 수정 (변수를 `if (holdBox)` 상위 스코프로 이동).
- `update_data.py`: `save_grade_b_signal_snapshots` 함수 정의를 `if __name__ == "__main__":` 위로 이동하여 한국장 워크플로우 `NameError` 해결.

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
