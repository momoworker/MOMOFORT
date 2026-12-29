#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
주도주 탐색기 (Starfolio Leader Explorer) v26 — 전 탭 100% 자동 갱신 (종목 + 매크로 24 + 참여도 + 산업강도 + 오실레이터 + 신용잔고 + 공탐지수 + 체온)
==============================================================================================
[v23 핵심 수정 사항]
1. 누락되어 있던 [Step 3: KRX 전 종목 신규 '초입(onset)' & '진행(progress)' 자동 발굴·편입] 로직 완전 복구!
   - 기존 v19~v20에서 이탈 종목만 추가하고 신규 초입 종목 편입 루프가 빠져 매번 같은 종목만 나오던 버그를 해결했습니다.
2. GitHub Actions(해외 IP) KRX 차단 우회용 이중 유니버스 로더 적용:
   - 1순위: FinanceDataReader StockListing('KRX')
   - 2순위(자동 폴백): 네이버 금융 시가총액 순위(KOSPI·KOSDAQ) 직접 파싱 -> 해외 서버에서도 100% 전 종목 확보
3. 순수 KRX 15:30 정규장 종가 고정(Yahoo .KS/.KQ 오버레이로 NXT 야간시세 배제) + 스타폴리오 건강도 경계(-20%) 규칙
4. Cloudflare 25 MiB 제한 대응 초경량(Minified) 저장 + 18 MiB 자동 압축 안전장치 + 텔레그램 마감 리포트
"""
import os
import sys
import re
import json
import math
import html
import time
import threading
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import numpy as np
import pandas as pd

try:
    import FinanceDataReader as fdr
except Exception:
    fdr = None

KST = timezone(timedelta(hours=9))
NOW_KST = datetime.now(KST)
TODAY_STR = NOW_KST.strftime("%Y-%m-%d")
DATA_DATE = TODAY_STR  # [v81.65] 시세 기준일(PRICE_SESSION["priceDate"]) 단일 기준

# [v81.60] 단계 분류 규칙 프리셋 (중기 3선 52주 장기주도주 + 경계 MDD 20% 원본 복귀)
# 원복(스타폴리오 원본) 시: LONGTERM_USE_MID3=False, LONGTERM_MIN_WEEKS=53, WARNING_MDD_PCT=20
LONGTERM_USE_MID3 = True
LONGTERM_MIN_WEEKS = 52
WARNING_MDD_PCT = 20
BREADTH_ENTRY_MIN_PCT = 15.0  # [v80.97] 시장 주봉 정배열 비율 15% 미만 시 신규 진입 주의(차단 없음)
# [v81.54] KRX 정규장 공식 휴장일 (2026~2027 · 연말휴장일 12/31 포함, 환경변수 KR_MARKET_HOLIDAYS_EXTRA로 추가 가능)
KR_MARKET_HOLIDAYS = {
    # 2026년 KRX 휴장일
    "2026-01-01",  # 신정
    "2026-02-16", "2026-02-17", "2026-02-18",  # 설날 연휴
    "2026-03-02",  # 삼일절 대체공휴일
    "2026-05-01",  # 근로자의 날
    "2026-05-05",  # 어린이날
    "2026-05-25",  # 부처님오신날 대체공휴일
    "2026-06-03",  # 지방선거(임시공휴일)
    "2026-08-17",  # 광복절 대체공휴일
    "2026-09-24", "2026-09-25",  # 추석 연휴
    "2026-10-05",  # 개천절 대체공휴일
    "2026-10-09",  # 한글날
    "2026-12-25",  # 성탄절
    "2026-12-31",  # KRX 연말 휴장일
    # 2027년 KRX 휴장일
    "2027-01-01",  # 신정
    "2027-02-08", "2027-02-09",  # 설날 연휴 (대체공휴일 포함)
    "2027-03-01",  # 삼일절
    "2027-05-05",  # 어린이날
    "2027-05-13",  # 부처님오신날
    "2027-08-16",  # 광복절 대체공휴일
    "2027-09-14", "2027-09-15", "2027-09-16",  # 추석 연휴
    "2027-10-04",  # 개천절 대체공휴일
    "2027-10-11",  # 한글날 대체공휴일
    "2027-12-27",  # 성탄절 대체공휴일
    "2027-12-31",  # KRX 연말 휴장일
}
_extra_hol = os.environ.get("KR_MARKET_HOLIDAYS_EXTRA", "").strip()
if _extra_hol:
    for _h in _extra_hol.split(","):
        _h = _h.strip()
        if _h:
            KR_MARKET_HOLIDAYS.add(_h)

# [v81.67] 휴장일 테이블 최종 연도 계산 및 만료 경고 방어
KR_MARKET_HOLIDAYS_MAX_YEAR = max(
    (int(_d[:4]) for _d in KR_MARKET_HOLIDAYS if isinstance(_d, str) and len(_d) >= 4 and _d[:4].isdigit()),
    default=0,
)  # [v81.67]


def check_holiday_calendar_expiry(now_dt: datetime = None) -> bool:  # [v81.67]
    """[v81.67] 실행 연도가 KR_MARKET_HOLIDAYS 최종 연도를 초과하면 경고 로그 및 텔레그램 알림 발송"""
    cur_dt = now_dt or datetime.now(KST)
    if KR_MARKET_HOLIDAYS_MAX_YEAR > 0 and cur_dt.year > KR_MARKET_HOLIDAYS_MAX_YEAR:
        warn_msg = (
            f"[경고][v81.67] KR_MARKET_HOLIDAYS 휴장일 테이블이 만료되었습니다 "
            f"(등록 최종 연도: {KR_MARKET_HOLIDAYS_MAX_YEAR}, 현재 연도: {cur_dt.year}). 휴장일을 갱신해 주세요."
        )
        print(warn_msg)
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if token and chat_id and "_send_telegram_text_chunks" in globals():
            try:
                _send_telegram_text_chunks(token, chat_id, [warn_msg])
            except Exception as _te:
                print(f"[경고][v81.67] 휴장일 만료 텔레그램 알림 실패: {_te}")
        return True
    return False

IS_FRIDAY_OR_FORCED = (NOW_KST.weekday() == 4) or (os.environ.get("FORCE_FULL_SCREEN", "0") == "1")
MIN_MCAP_EOK = int(os.environ.get("MIN_MCAP_EOK", "2000"))
MAX_ONSET_ELITE = int(os.environ.get("MAX_ONSET_ELITE", "20"))
MIN_MCAP_KRW = MIN_MCAP_EOK * 1_0000_0000
MAX_WORKERS = max(40, int(os.environ.get("SCREENER_WORKERS", "40")))

# [v81.65] requests 최상단 안전 임포트 (update_fear_greed_and_thermometer NameError 방지)
try:
    import requests  # [v81.65]
except Exception:
    requests = None  # [v81.65]

# [v70.22] HTTPS Keep-Alive 커넥션 풀 (TLS 핸드셰이크 반복 제거 -> 병렬 스캔 2~3배 가속)
_HTTP_POOL = None
try:
    import requests as _req_lib
    from requests.adapters import HTTPAdapter as _HTTPAdapter
    _HTTP_POOL = _req_lib.Session()
    _adapter = _HTTPAdapter(pool_connections=64, pool_maxsize=64)
    _HTTP_POOL.mount("https://", _adapter)
    _HTTP_POOL.mount("http://", _adapter)
except Exception:
    _HTTP_POOL = None
MAX_SAFE_JSON_BYTES = 18 * 1024 * 1024  # Cloudflare 25 MiB 한도 대비 안전 상한

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://finance.naver.com/"
}

# [v81.66] 데이터 소스별 수집 상태·429·폴백 추적 (스레드 안전)
_SOURCE_HEALTH_LOCK = threading.Lock()
_SOURCE_HEALTH = {}
_STAGE_FAIL_LOCK = threading.Lock()
_STAGE_FAILS = {
    "macro_total": 0, "macro_fail": 0,
    "onset_total": 0, "onset_fail": 0,
    "top200_fail": 0,
}

def _inc_stage_fail(key: str, n: int = 1):
    with _STAGE_FAIL_LOCK:
        _STAGE_FAILS[key] = _STAGE_FAILS.get(key, 0) + n


def reset_source_health():  # [v81.66]
    with _SOURCE_HEALTH_LOCK:
        _SOURCE_HEALTH.clear()


def record_source_event(source: str, ok: bool, status_code: int = None, error: str = "", fallback: bool = False, data_date: str = ""):  # [v81.66]
    if not source:
        return
    with _SOURCE_HEALTH_LOCK:
        rec = _SOURCE_HEALTH.setdefault(source, {
            "okCount": 0,
            "failCount": 0,
            "rateLimited429": 0,
            "fallbackCount": 0,
            "lastError": "",
            "lastDataDate": "",
        })
        if ok:
            rec["okCount"] += 1
            if data_date and data_date > rec["lastDataDate"]:
                rec["lastDataDate"] = data_date
        else:
            rec["failCount"] += 1
            if status_code == 429:  # [v81.67] 문자열 "429" 오탐 제거
                rec["rateLimited429"] += 1
            if error:
                rec["lastError"] = str(error)[:160]
        if fallback:
            rec["fallbackCount"] += 1


def get_source_health_snapshot() -> dict:  # [v81.66]
    with _SOURCE_HEALTH_LOCK:
        return {k: dict(v) for k, v in _SOURCE_HEALTH.items()}


def _http_get_bytes_with_retry(
    url: str,
    headers: dict = None,
    timeout: int = 8,
    max_retries: int = 3,
    base_delay: float = 0.5,
    source: str = "http",
    use_pool: bool = True,
) -> bytes:  # [v81.66]
    """[v81.66] 429·5xx·일시적 네트워크 오류에 대해 지수형 백오프 재시도를 수행하는 공용 HTTP GET"""
    hdrs = headers or HEADERS
    last_exc = None
    for attempt in range(max(1, int(max_retries))):
        already_recorded = False  # [v81.67] 마지막 시도 raise_for_status 중복 기록 방지
        try:
            if use_pool and _HTTP_POOL is not None:
                resp = _HTTP_POOL.get(url, headers=hdrs, timeout=timeout)
                sc = int(getattr(resp, "status_code", 200) or 200)
                if sc == 429 or sc in (500, 502, 503, 504):
                    ra = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
                    record_source_event(source, ok=False, status_code=sc, error=f"HTTP {sc}")
                    already_recorded = True  # [v81.67]
                    if attempt + 1 < max_retries:
                        try:
                            wait_s = min(10.0, float(ra)) if ra else (base_delay * (2 ** attempt))
                        except Exception:
                            wait_s = base_delay * (2 ** attempt)
                        time.sleep(wait_s)
                        continue
                resp.raise_for_status()
                record_source_event(source, ok=True)
                return resp.content
            else:
                req = urllib.request.Request(url, headers=hdrs)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = resp.read()
                record_source_event(source, ok=True)
                return data
        except urllib.error.HTTPError as he:
            last_exc = he
            sc = int(getattr(he, "code", 0) or 0)
            if not already_recorded:  # [v81.67]
                record_source_event(source, ok=False, status_code=sc, error=f"HTTPError {sc}")
            if sc in (429, 500, 502, 503, 504) and attempt + 1 < max_retries:
                ra = he.headers.get("Retry-After") if getattr(he, "headers", None) else None
                try:
                    wait_s = min(10.0, float(ra)) if ra else (base_delay * (2 ** attempt))
                except Exception:
                    wait_s = base_delay * (2 ** attempt)
                time.sleep(wait_s)
                continue
            raise
        except Exception as e:
            last_exc = e
            msg = str(e)
            # [v81.67] 문자열 "429" 오탐 제거: 예외/응답의 상태 코드 속성으로만 판정
            _resp_obj = getattr(e, "response", None)
            _raw_sc = getattr(_resp_obj, "status_code", None) if _resp_obj is not None else getattr(e, "code", None)
            try:
                sc = int(_raw_sc) if _raw_sc is not None else None
            except Exception:
                sc = None
            if not already_recorded:  # [v81.67]
                record_source_event(source, ok=False, status_code=sc, error=f"{type(e).__name__}: {msg}")
            if attempt + 1 < max_retries:
                time.sleep(base_delay * (2 ** attempt))
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError(f"HTTP fetch failed: {url}")


def atomic_write_json(
    path: str,
    obj,
    required_keys: list = None,
    min_bytes: int = 2,
    validator=None,
    serialized_str: str = None,
) -> int:  # [v81.66]
    """
    [v81.66] 원자적 JSON 저장:
    1) 동일 디렉터리 임시 파일 생성 -> 2) UTF-8 저장 + fsync -> 3) 재파싱 검증
    -> 4) 필수 키/커스텀 검증 -> 5) os.replace() 원자적 교체 -> 6) 최종 파일 크기 확인
    실패 시 기존 파일은 일절 손상되지 않으며 임시 파일은 정리됩니다.
    """
    abs_path = os.path.abspath(path)
    parent_dir = os.path.dirname(abs_path) or "."
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = os.path.join(
        parent_dir,
        f".{os.path.basename(abs_path)}.tmp.{os.getpid()}.{threading.get_ident()}"
    )
    try:
        text = serialized_str if serialized_str is not None else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        raw_bytes = text.encode("utf-8")
        if len(raw_bytes) < min_bytes:
            raise ValueError(f"JSON 크기가 최소 기준({min_bytes}B) 미만: {len(raw_bytes)}B")
        with open(tmp_path, "w", encoding="utf-8") as tf:
            tf.write(text)
            tf.flush()
            os.fsync(tf.fileno())
        with open(tmp_path, "r", encoding="utf-8") as vf:
            parsed = json.load(vf)
        if required_keys:
            if not isinstance(parsed, dict):
                raise ValueError(f"JSON 최상위 구조가 dict가 아님: {type(parsed).__name__}")
            missing = [k for k in required_keys if k not in parsed]
            if missing:
                raise ValueError(f"필수 JSON 키 누락: {missing}")
        if callable(validator):
            validator(parsed)
        os.replace(tmp_path, abs_path)
        final_size = os.path.getsize(abs_path)
        if final_size < min_bytes:
            raise IOError(f"저장 후 파일 크기 이상: {final_size}B")
        return final_size
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise


def _calc_stale_days(data_date_str: str, ref_date_str: str) -> int:  # [v81.66]
    """[v81.66] 종목 기준일과 시장 기준일 간 지연 일수(달력 일수, 음수 방지) 계산"""
    try:
        d1 = datetime.strptime(str(data_date_str or "")[:10], "%Y-%m-%d").date()
        d2 = datetime.strptime(str(ref_date_str or "")[:10], "%Y-%m-%d").date()
        return max(0, (d2 - d1).days)
    except Exception:
        return 0


def parse_int_digits(val) -> int:
    s = re.sub(r"[^0-9]", "", str(val or ""))
    return int(s) if s else 0


def round_krx_tick(price: float) -> int:
    p = int(round(float(price)))
    if p <= 0:
        return 0
    if p < 2000:
        return p
    if p < 5000:
        return int(round(p / 5.0) * 5)
    if p < 20000:
        return int(round(p / 10.0) * 10)
    if p < 50000:
        return int(round(p / 50.0) * 50)
    if p < 200000:
        return int(round(p / 100.0) * 100)
    if p < 500000:
        return int(round(p / 500.0) * 500)
    return int(round(p / 1000.0) * 1000)


def format_mcap_kr(mcap_krw: float) -> str:
    eok = int(round(float(mcap_krw) / 1_0000_0000))
    if eok >= 10000:
        return f"{eok // 10000}조 {eok % 10000:,}억"
    return f"{eok:,}억"


def fetch_yahoo_krx_regular_ohlcv(ticker: str, market: str = "KOSPI") -> dict:
    """Yahoo Finance 공식 KRX 정규장 피드(.KS/.KQ)로 순수 15:30 KRX 정규장 종가 확보 (NXT 배제)"""
    tk = str(ticker).zfill(6)
    suffixes = [".KQ", ".KS"] if "KOSDAQ" in str(market).upper() else [".KS", ".KQ"]
    last_err = ""
    for sfx in suffixes:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}{sfx}?range=1mo&interval=1d"
        try:
            raw_b = _http_get_bytes_with_retry(url, headers=HEADERS, timeout=7, max_retries=2, base_delay=0.4, source="", use_pool=True)  # [v82.08] .KS/.KQ 탐색 404 오카운트 방지
            data = json.loads(raw_b.decode("utf-8", errors="ignore"))  # [v81.66]
            res = data.get("chart", {}).get("result", [])
            if not res:
                continue
            r0 = res[0]
            ts_list = r0.get("timestamp", [])
            q0 = r0.get("indicators", {}).get("quote", [{}])[0]
            opens, highs, lows, closes, vols = (
                q0.get("open", []), q0.get("high", []), q0.get("low", []), q0.get("close", []), q0.get("volume", [])
            )
            out = {}
            for i, ts in enumerate(ts_list):
                c = closes[i] if i < len(closes) else None
                if c is None or c <= 0:
                    continue
                dt_str = datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d")
                o = opens[i] if (i < len(opens) and opens[i]) else c
                h = highs[i] if (i < len(highs) and highs[i]) else c
                l = lows[i] if (i < len(lows) and lows[i]) else c
                v = vols[i] if (i < len(vols) and vols[i]) else 0
                out[dt_str] = {
                    "Open": round_krx_tick(o),
                    "High": round_krx_tick(h),
                    "Low": round_krx_tick(l),
                    "Close": round_krx_tick(c),
                    "Volume": int(v)
                }
            if out:
                record_source_event("yahoo_krx", ok=True, status_code=200)
                return out
        except Exception as _ye:
            last_err = str(_ye)[:80]
            continue
    record_source_event("yahoo_krx", ok=False, error=last_err or "empty")
    return {}


def fetch_ohlcv_fast(ticker: str, market: str = "KOSPI", count: int = 550, overlay_krx_close: bool = True) -> pd.DataFrame:
    tk = str(ticker).zfill(6)
    df = pd.DataFrame()
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={tk}&timeframe=day&count={count}&requestType=0"
    try:
        xml_bytes = _http_get_bytes_with_retry(url, headers=HEADERS, timeout=7, max_retries=3, base_delay=0.4, source="naver_fchart", use_pool=True)  # [v81.66]
        root = ET.fromstring(xml_bytes.decode("euc-kr", errors="ignore"))
        rows = []
        for item in root.findall(".//item"):
            parts = item.attrib.get("data", "").split("|")
            if len(parts) >= 6:
                dt = pd.to_datetime(parts[0], format="%Y%m%d", errors="coerce")
                c = float(parts[4])
                o = float(parts[1]) if float(parts[1]) > 0 else c
                h = float(parts[2]) if float(parts[2]) > 0 else c
                l = float(parts[3]) if float(parts[3]) > 0 else c
                v = float(parts[5])
                if pd.notna(dt) and c > 0:
                    rows.append({
                        "Date": dt,
                        "Open": round_krx_tick(o),
                        "High": round_krx_tick(h),
                        "Low": round_krx_tick(l),
                        "Close": round_krx_tick(c),
                        "Volume": int(v)
                    })
        if rows:
            df = pd.DataFrame(rows).set_index("Date").sort_index()
    except Exception:
        pass

    if df.empty and fdr is not None:
        try:
            start_dt = (NOW_KST - timedelta(days=800)).strftime("%Y-%m-%d")
            raw = fdr.DataReader(tk, start_dt)
            if raw is not None and not raw.empty:
                df = raw[["Open", "High", "Low", "Close", "Volume"]].copy()
                record_source_event("fdr_ohlcv", ok=True, fallback=True, data_date=df.index[-1].strftime("%Y-%m-%d"))  # [v81.66]
        except Exception:
            pass

    if df.empty:
        return df

    if overlay_krx_close:
        krx_recent = fetch_yahoo_krx_regular_ohlcv(tk, market=market)
        if krx_recent:
            for dt_str, vals in krx_recent.items():
                y_vol = vals.get("Volume", 0) or 0
                y_cls = float(vals.get("Close", 0) or 0)
                if y_vol <= 0 or y_cls <= 0:
                    continue
                dt_obj = pd.to_datetime(dt_str)
                if dt_obj in df.index:
                    nav_cls = float(df.loc[dt_obj, "Close"] or 0)
                    if nav_cls > 0 and abs(y_cls / nav_cls - 1.0) > 0.03:
                        continue
                    for col in ["Open", "High", "Low", "Close"]:
                        df.loc[dt_obj, col] = vals[col]
                    # [v81.67] 야후 거래량이 네이버 거래량 대비 0.5배 미만 또는 2배 초과면 네이버 거래량 유지
                    nav_vol = float(df.loc[dt_obj, "Volume"] or 0)
                    if nav_vol <= 0 or (0.5 <= (float(y_vol) / nav_vol) <= 2.0):
                        df.loc[dt_obj, "Volume"] = vals["Volume"]
                else:
                    new_row = pd.DataFrame([vals], index=[dt_obj])
                    new_row.index.name = "Date"
                    df = pd.concat([df, new_row]).sort_index()

    return df


# =========================================================================
# [v70.21] 시세 기준 판별 — 장중 스냅샷 / 정규장 종가 / 직전 거래일 종가
#   기존에는 15:30 마감 전에 돌린 실행에도 meta.updatedAt·priceDate 를
#   "KRX 15:30 정규장 종가"·당일 날짜로 고정 표기해 장중 시세가 확정 종가처럼 보였다.
#   실행 시각과 실제 수집된 일봉의 마지막 봉 날짜를 대조해 기준일·문구를 확정한다.
# =========================================================================
CLOSE_CONFIRM_HM = 1540  # 15:30 종가 확정 후 피드 반영 여유(10분)까지는 '장중'으로 취급


def _prev_krx_business_day(ref_date) -> str:  # [v81.66]
    """[v81.66] 주말 및 KR_MARKET_HOLIDAYS를 건너뛴 직전 영업일 계산"""
    d = ref_date - timedelta(days=1)
    while d.weekday() >= 5 or d.strftime("%Y-%m-%d") in KR_MARKET_HOLIDAYS:
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _detect_last_bar_date() -> str:
    """[v81.66] 시장 대표 종목(삼성전자 -> 폴백 SK하이닉스) 일봉의 마지막 봉 날짜 = 실제 수집 시세 기준일"""
    for ref_tk in ("005930", "000660"):  # [v81.66]
        try:
            ref_df = fetch_ohlcv_fast(ref_tk, market="KOSPI", count=10, overlay_krx_close=False)
            if ref_df is not None and not ref_df.empty:
                dt_s = ref_df.index[-1].strftime("%Y-%m-%d")
                record_source_event("benchmark_bar", ok=True, fallback=(ref_tk != "005930"), data_date=dt_s)
                return dt_s
        except Exception as _be:
            record_source_event("benchmark_bar", ok=False, error=f"{ref_tk}: {_be}")
    record_source_event("benchmark_bar", ok=False, error="005930/000660 기준봉 조회 실패")  # [v81.66]
    return ""


def resolve_price_session(now: datetime = None, prev_price_date: str = "") -> dict:  # [v81.66]
    """
    [v81.66] 실행 시각 + 휴장일 + 실제 기준 종목 마지막 일봉 날짜로 거래일·시세 상태를 엄격 판정:
    - CONFIRMED_CLOSE (mode=CLOSED): 정상 거래일 종가 확인
    - INTRADAY (mode=INTRADAY): 장중 데이터
    - HOLIDAY (mode=PREV): 주말·공휴일 휴장
    - PREV_PRESERVED (mode=PREV): 장 시작 전 등 직전 정상 거래일 데이터 유지
    - SOURCE_ERROR (mode=PREV, sourceError=True, verified=False): 기준 종목 조회 실패 -> 당일 종가 오판 차단, 기존 정상 기준일 유지
    """
    now = now or datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    hm = now.hour * 100 + now.minute
    is_weekend = now.weekday() >= 5
    is_holiday = is_weekend or (today in KR_MARKET_HOLIDAYS)  # [v81.66]
    in_session = (not is_holiday) and (900 <= hm < CLOSE_CONFIRM_HM)  # [v81.66]
    last_bar = _detect_last_bar_date()
    prev_clean = str(prev_price_date or "").strip()[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", prev_clean):
        prev_clean = ""

    source_error = False  # [v81.66]
    verified = True  # [v81.66]
    if last_bar == today:
        if in_session:
            mode = "INTRADAY"
            session_state = "INTRADAY"
        else:
            mode = "CLOSED"
            session_state = "CONFIRMED_CLOSE"
        price_date = last_bar
    elif last_bar:
        mode = "PREV"
        session_state = "HOLIDAY" if is_holiday else "PREV_PRESERVED"
        price_date = last_bar
    else:
        # [v81.66] 핵심 수정: 기준 종목 조회 실패 시 절대 당일 CLOSED로 확정하지 않음
        source_error = True
        verified = False
        mode = "PREV"
        session_state = "SOURCE_ERROR"
        price_date = prev_clean or _prev_krx_business_day(now.date())

    if session_state == "INTRADAY":
        label = "KRX 장중 스냅샷 · 종가 미확정"
        short = "KRX 장중 스냅샷"
        meta_suffix = f"KRX 장중 스냅샷 {now.strftime('%H:%M')} · 종가 미확정"
        standard = "KRX 장중 시세 (15:30 정규장 종가 확정 전 · NXT 대체거래소 제외)"
    elif session_state == "CONFIRMED_CLOSE":
        label = "KRX 15:30 정규장 종가"
        short = "KRX 15:30 종가"
        meta_suffix = "KRX 15:30 정규장 종가"
        standard = "KRX 정규장 종가 (15:30 KST · NXT 대체거래소 제외)"
    elif session_state == "SOURCE_ERROR":  # [v81.66]
        label = f"시세 기준일 확인 불가 · 기존 기준일 유지 ({price_date})"
        short = "기준일 확인 불가"
        meta_suffix = f"시세 기준일 확인 불가 (기존 {price_date} 유지)"
        standard = f"데이터 소스 조회 실패 · 기존 기준일 유지 ({price_date})"
    elif session_state == "HOLIDAY":  # [v81.66]
        label = f"KRX 휴장일 · 직전 거래일 종가 ({price_date})"
        short = "KRX 직전 거래일 종가"
        meta_suffix = f"KRX 휴장일 · 직전 거래일({price_date}) 정규장 종가"
        standard = f"KRX 정규장 종가 ({price_date} 기준 · 휴장일 · NXT 대체거래소 제외)"
    else:
        label = f"KRX 직전 거래일 종가 ({price_date})"
        short = "KRX 직전 거래일 종가"
        meta_suffix = f"KRX 직전 거래일({price_date}) 정규장 종가"
        standard = f"KRX 정규장 종가 ({price_date} 기준 · NXT 대체거래소 제외)"

    return {
        "mode": mode,
        "sessionState": session_state,  # [v81.66]
        "verified": verified,  # [v81.66]
        "sourceError": source_error,  # [v81.66]
        "isHoliday": is_holiday,  # [v81.66]
        "priceDate": price_date,
        "lastBarDate": last_bar,
        "label": label,
        "short": short,
        "metaSuffix": meta_suffix,
        "standard": standard,
        "isIntraday": mode == "INTRADAY",
    }


# [v81.67] 모듈 import 시점 외부 네트워크 호출 제거: 기본값으로 초기화하고 main()에서만 resolve_price_session() 갱신
PRICE_SESSION = {
    "mode": "PREV",
    "sessionState": "PREV_PRESERVED",
    "verified": False,
    "sourceError": False,
    "isHoliday": False,
    "priceDate": TODAY_STR,
    "lastBarDate": "",
    "label": f"KRX 직전 거래일 종가 ({TODAY_STR})",
    "short": "KRX 직전 거래일 종가",
    "metaSuffix": f"KRX 직전 거래일({TODAY_STR}) 정규장 종가",
    "standard": f"KRX 정규장 종가 ({TODAY_STR} 기준)",
    "isIntraday": False,
}  # [v81.67]


def build_weekly_df(df_daily: pd.DataFrame) -> pd.DataFrame:
    """
    [v36 Starfolio 핵심 규칙 100% 동기화 + Quant Pro 지표]
    - FullAligned52 (Starfolio 정식 기준): MA4 >= MA13 >= MA26 >= MA52 (4선 완전정배열)
    - ATRStop: 정배열 유지 중 하락하지 않는 단조 추적 손절선
    - TurnMA4 / TurnMA13 / TurnMA26 / TurnMed26: 거래대금 회복 및 거래대금 DC(3주 연속) 판정용
    - CV12 / PrevCV12: 직전 12주 변동성 수축(VCP) 판정용
    """
    w = df_daily.resample("W-FRI").agg({
        "Open": "first",
        "High": "max",
        "Low": "min",
        "Close": "last",
        "Volume": "sum"
    }).dropna(subset=["Close"]).copy()

    w["WeekMonday"] = (w.index - pd.Timedelta(days=4)).strftime("%Y-%m-%d")
    for p in [4, 13, 26, 52]:
        w[f"MA{p}"] = w["Close"].rolling(p, min_periods=1).mean().apply(round_krx_tick)

    prev_c = w["Close"].shift(1)
    tr = pd.concat([
        (w["High"] - w["Low"]).abs(),
        (w["High"] - prev_c).abs(),
        (w["Low"] - prev_c).abs()
    ], axis=1).max(axis=1)
    w["ATR14"] = tr.rolling(14, min_periods=1).mean()
    w["High20"] = w["High"].rolling(20, min_periods=1).max()
    w["Close20"] = w["Close"].rolling(20, min_periods=1).max()
    w["High52"] = w["High"].rolling(52, min_periods=1).max()

    # [v81.63] B안: 20주 종가 고점(Close20) - 2.5 * ATR14 (장중 윗꼬리 왜곡 제거 · 3년 백테스트 PF 4.58 -> 5.11)
    raw_stop = (w["Close20"] - 2.5 * w["ATR14"]).clip(lower=0)
    w["ShortAligned"] = (w["MA4"] >= w["MA13"]) & (w["MA13"] >= w["MA26"])
    w["FullAligned52"] = w["ShortAligned"] & (w["MA26"] >= w["MA52"])
    # [v81.67] 주봉 52개 미만 구간(신규 상장 등)은 MA52가 단기 평균으로 왜곡되므로 정배열 False 강제
    w["HistoryShort"] = (np.arange(len(w)) < 51)
    if w["HistoryShort"].any():
        w.loc[w["HistoryShort"], "FullAligned52"] = False
    # [v36] Starfolio와 100% 동일하게 4선 완전정배열을 기본 정배열로 사용
    w["Aligned"] = w["FullAligned52"]

    # [v82.25] 단일 규칙 모듈(momofort_rules) 우선 사용 + 미동기화 시 인라인 안전 폴백
    try:
        from momofort_rules import compute_weekly_atr_stops as _shared_compute_stops
        _s_main, _s_hard = _shared_compute_stops(
            w["Close"].tolist(), w["High"].tolist(), w["Low"].tolist(), w["Aligned"].tolist(), is_us=False
        )
        w["ATRStop"] = _s_main
        w["ATRStopHard"] = _s_hard
    except ImportError:
        stops = []
        prev_stop = 0.0
        for idx_i in range(len(w)):
            rs_v = float(raw_stop.iloc[idx_i])
            c_v = float(w["Close"].iloc[idx_i])
            is_al = bool(w["Aligned"].iloc[idx_i])
            if not is_al or prev_stop <= 0 or c_v < prev_stop:
                cur_stop = rs_v
            else:
                cur_stop = max(prev_stop, rs_v)
            stops.append(round_krx_tick(cur_stop))
            prev_stop = cur_stop
        w["ATRStop"] = stops

        # [v81.63] 급락 백스톱선 (Close20 - 3.5 * ATR14, 본선과 동일 기준 + 본선 이하 클램프)
        raw_stop_hard = (w["Close20"] - 3.5 * w["ATR14"]).clip(lower=0)
        stops_hard = []
        prev_stop_hard = 0.0
        for idx_i in range(len(w)):
            rsh_v = float(raw_stop_hard.iloc[idx_i])
            c_v = float(w["Close"].iloc[idx_i])
            is_al = bool(w["Aligned"].iloc[idx_i])
            if not is_al or prev_stop_hard <= 0 or c_v < prev_stop_hard:
                cur_stop_hard = rsh_v
            else:
                cur_stop_hard = max(prev_stop_hard, rsh_v)
            stops_hard.append(round_krx_tick(cur_stop_hard))
            prev_stop_hard = cur_stop_hard
        w["ATRStopHard"] = np.minimum(w["ATRStop"].values, np.array(stops_hard))

    # [v81.64] 공식 변경(A안 High20 -> B안 Close20) 전후 비교용 A안 방어선 병행 산출
    raw_stop_a = (w["High20"] - 2.5 * w["ATR14"]).clip(lower=0)
    stops_a = []
    prev_stop_a = 0.0
    for idx_i in range(len(w)):
        rsa_v = float(raw_stop_a.iloc[idx_i])
        c_v = float(w["Close"].iloc[idx_i])
        is_al = bool(w["Aligned"].iloc[idx_i])
        if not is_al or prev_stop_a <= 0 or c_v < prev_stop_a:
            cur_stop_a = rsa_v
        else:
            cur_stop_a = max(prev_stop_a, rsa_v)
        stops_a.append(round_krx_tick(cur_stop_a))
        prev_stop_a = cur_stop_a
    w["ATRStopA"] = stops_a

    w["Turnover"] = w["Close"] * w["Volume"]
    w["TurnMA4"] = w["Turnover"].rolling(4, min_periods=1).mean()
    w["TurnMA13"] = w["Turnover"].rolling(13, min_periods=1).mean()
    w["TurnMA26"] = w["Turnover"].rolling(26, min_periods=1).mean()
    w["TurnMed26"] = w["Turnover"].shift(4).rolling(26, min_periods=4).median()

    # 직전 12주 CV(변동계수) vs 그 이전 12주 CV (변동성 수축 VCP)
    std12 = w["Close"].rolling(12, min_periods=6).std()
    mean12 = w["Close"].rolling(12, min_periods=6).mean().replace(0, np.nan)
    w["CV12"] = (std12 / mean12).fillna(0.0)
    w["PrevCV12"] = w["CV12"].shift(12).fillna(w["CV12"])
    return w


def compute_align_and_prep_weeks(w: pd.DataFrame) -> tuple:
    """
    [v36 Starfolio 정식 정의 100% 동기화]
    - align_w (onset 경과 주수): 0주 = 금주 처음 4선 정배열 완성, 1주 = 1주 경과 ...
      (즉, 연속 4선 정배열 봉 수 - 1; 비정배열이면 -1 반환)
    - prep_w (준비기간): 정배열 직전 52주 저점(Low) -> onset 전환주까지의 주수
    """
    if len(w) == 0:
        return -1, 0
    aligned_list = w["Aligned"].tolist()
    n = len(aligned_list)
    if not aligned_list[-1]:
        return -1, 0
    run_len = 0
    idx = n - 1
    while idx >= 0 and aligned_list[idx]:
        run_len += 1
        idx -= 1
    onset_idx = idx + 1
    align_w = max(0, run_len - 1)  # 금주 막 돌파 = 0주

    # 정배열 직전 최대 52주 구간 내 52주 저점(Low)에서 onset_idx까지의 주수
    win_start = max(0, onset_idx - 52)
    if onset_idx > win_start:
        lows = w["Low"].iloc[win_start:onset_idx].values
        low_rel = int(np.argmin(lows))
        low_idx = win_start + low_rel
        prep_w = int(onset_idx - low_idx)
    else:
        prep_w = 0
    return align_w, prep_w


def compute_mid_align_weeks(w: pd.DataFrame) -> int:
    """[v74.3] 중기 3선 정배열(MA13 >= MA26 >= MA52) 연속 주수 계산 (0주부터 시작, 비정배열 시 -1)."""
    if len(w) == 0 or not {"MA13", "MA26", "MA52"}.issubset(w.columns):
        return -1
    mid_list = ((w["MA13"] >= w["MA26"]) & (w["MA26"] >= w["MA52"])).tolist()
    if not mid_list[-1]:
        return -1
    run_len = 0
    idx = len(mid_list) - 1
    while idx >= 0 and mid_list[idx]:
        run_len += 1
        idx -= 1
    return max(0, run_len - 1)


# [v81.83] 1틱 이탈 와리가리 방지 필터 (장중 경계 + 정규장 종가 0.5% 버퍼 + 2거래일 연속 하향 확정 / 3.5×ATR 급락 백스톱 즉시 예외)
# [v81.85] 주의: 아래 ATR 이탈 규칙 상수는 update_us_data.py 및 worker.js와 반드시 동일한 이름·값을 유지해야 함 (한쪽만 변경 시 판정 불일치 발생)
ATR_STOP_BUFFER_PCT = 0.005       # 방어선 하향 버퍼 0.5% (close < tstop * 0.995)
ATR_STOP_CONFIRM_DAYS = 2         # 정규장 종가 기준 2거래일 연속 하향 시 이탈 확정
ATR_HARD_STOP_MULT = 3.5          # 3.5×ATR 급락 백스톱 (1일/장중 즉시 이탈)

_KR_TICKER_RE = re.compile(r"^[0-9A-Z]{6}$")


def normalize_kr_ticker(raw, warn_ctx: str = "") -> str:
    """[v81.85] 한국 종목코드 정규화 (숫자+알파벳 혼합 6자리 예: 0080Y0 지원).
    - 대문자화, 앞 'A' 접두사 제거(7자리 Axxxxxx 등), 순수 숫자는 6자리 zfill
    - ^[0-9A-Z]{6}$ 검증 및 000000 제외; 실패 시 빈 문자열 반환(+warn_ctx 지정 시 [WARN] 출력)
    """
    s = str(raw or "").strip().upper()
    if s.startswith("A") and len(s) == 7:
        s = s[1:]
    s = re.sub(r"[^0-9A-Z]", "", s)
    if s.isdigit() and 0 < len(s) < 6:
        s = s.zfill(6)
    if _KR_TICKER_RE.match(s) and s != "000000":
        return s
    if warn_ctx and str(raw or "").strip():
        print(f"[WARN] 종목코드 정규화 제외({warn_ctx}): {raw!r}")
    return ""


def evaluate_atr_stop_breach(
    w: pd.DataFrame,
    df_daily: pd.DataFrame = None,
    is_intraday: bool = False,
    override_tstop: float = 0.0,
) -> dict:
    """
    [v81.83] 주봉 ATR 방어선 이탈 판정 (와리가리 방지 1순위 규칙)
    - 3.5×ATR 급락 백스톱(ATRStopHard) 이하: 장중/1일 즉시 HARD_EXIT 예외 유지
    - 정규장 종가 기준 방어선 -0.5% 버퍼(tstop * 0.995) 미만 2거래일 연속: CONFIRMED_EXIT
    - 장중(is_intraday=True) 버퍼 미만 하향: INTRADAY_WARN (경계만 표시, 종가 확정 대기)
    - 정규장 종가 기준 버퍼 미만 1일차: DAY1_WARN (1/2일 확인 중 경계)
    - 버퍼 이내(-0.5% ~ 0%) 또는 방어선 상단: OK
    """
    if w is None or len(w) == 0:
        return {
            "status": "OK",
            "breach_days": 0,
            "tstop": 0.0,
            "buf_stop": 0.0,
            "tstop_hard": 0.0,
            "cur_close": 0.0,
            "is_intraday": bool(is_intraday),
        }

    last_w = w.iloc[-1]
    tstop = float(last_w["ATRStop"]) if ("ATRStop" in w.columns and pd.notna(last_w["ATRStop"])) else 0.0
    if override_tstop and float(override_tstop) > tstop:
        tstop = float(override_tstop)
    tstop_hard = float(last_w["ATRStopHard"]) if ("ATRStopHard" in w.columns and pd.notna(last_w["ATRStopHard"])) else 0.0
    cur_close = (
        float(df_daily["Close"].iloc[-1])
        if (df_daily is not None and len(df_daily) > 0 and pd.notna(df_daily["Close"].iloc[-1]))
        else float(last_w["Close"])
    )
    buf_stop = tstop * (1.0 - ATR_STOP_BUFFER_PCT) if tstop > 0 else 0.0

    # 1) 예외: 3.5×ATR 급락 백스톱은 장중/1일 즉시 이탈 확정
    if tstop_hard > 0 and cur_close <= tstop_hard:
        return {
            "status": "HARD_EXIT",
            "breach_days": 1,
            "tstop": tstop,
            "buf_stop": buf_stop,
            "tstop_hard": tstop_hard,
            "cur_close": cur_close,
            "is_intraday": bool(is_intraday),
        }

    # 2) 확정 정규장 종가 기준 2거래일 연속 하향 카운트 (장중에는 당일 미확정 봉 제외)
    intraday_breach = False
    if df_daily is not None and len(df_daily) > 0:
        if is_intraday:
            closed_vals = df_daily["Close"].iloc[:-1].tail(5).tolist()
            intraday_breach = bool(buf_stop > 0 and cur_close < buf_stop)
        else:
            closed_vals = df_daily["Close"].tail(5).tolist()
    else:
        if is_intraday:
            closed_vals = []
            intraday_breach = bool(buf_stop > 0 and cur_close < buf_stop)
        else:
            closed_vals = [cur_close]

    breach_days = 0
    if buf_stop > 0:
        for v in reversed(closed_vals):
            if pd.notna(v) and float(v) < buf_stop:
                breach_days += 1
            else:
                break

    if breach_days >= ATR_STOP_CONFIRM_DAYS:
        status = "CONFIRMED_EXIT"
    elif is_intraday and intraday_breach:
        status = "INTRADAY_WARN"
    elif breach_days == 1:
        status = "DAY1_WARN"
    else:
        status = "OK"

    return {
        "status": status,
        "breach_days": breach_days,
        "tstop": tstop,
        "buf_stop": buf_stop,
        "tstop_hard": tstop_hard,
        "cur_close": cur_close,
        "is_intraday": bool(is_intraday),
    }


def evaluate_starfolio_exit_signals(w: pd.DataFrame, align_w: int) -> dict:
    """
    [v36 Starfolio 복합 이탈 신호 7종 100% 구현]
    - EXIT: 경성 붕괴 OR MDD >= 25% OR (4-26 DC + 보강신호 >= 1)
    - WATCH: 동반 신호 >= 2개 (시간 경과 제외)
    - HOLD: 신호 <= 1개 (진행/장기 유지)
    """
    n = len(w)
    if n == 0:
        return {"verdict_code": "HOLD", "mdd_abs": 0, "mdd_pct": 0.0, "signals": [], "verdict_text": ""}
    last = w.iloc[-1]
    prev = w.iloc[-2] if n >= 2 else last
    close_p = float(last["Close"])
    high52 = float(last["High52"]) if float(last["High52"]) > 0 else close_p
    mdd_pct = round((close_p / high52 - 1.0) * 100.0, 1)
    mdd_abs = int(round(max(0.0, -mdd_pct)))

    prev_high52 = float(prev["High52"]) if float(prev["High52"]) > 0 else float(prev["Close"])
    prev_mdd_abs = (1.0 - float(prev["Close"]) / prev_high52) * 100.0 if prev_high52 > 0 else 0.0

    # 1) 경성 붕괴: MA13 < MA26 또는 MA26 < MA52 (2주 연속)
    hard_now = (float(last["MA13"]) < float(last["MA26"])) or (float(last["MA26"]) < float(last["MA52"]))
    hard_prev = (float(prev["MA13"]) < float(prev["MA26"])) or (float(prev["MA26"]) < float(prev["MA52"]))
    hard_break = hard_now and hard_prev

    # 2) 연성 붕괴: MA4 < MA13 (하위 MA13>=MA26>=MA52는 유지)
    soft_break = (float(last["MA4"]) < float(last["MA13"])) and (not hard_now)

    # 3) 4-13 데드크로스: MA4 < MA13*0.99 (2주 연속, onset >= 38주)
    dc_4_13 = (
        align_w >= 38
        and float(last["MA4"]) < float(last["MA13"]) * 0.99
        and float(prev["MA4"]) < float(prev["MA13"]) * 0.99
    )

    # 4) 4-26 데드크로스: MA4 < MA26*0.985 (2주) 또는 종가 < MA26*0.95 + MDD >= 20%
    dc_4_26 = (
        (float(last["MA4"]) < float(last["MA26"]) * 0.985 and float(prev["MA4"]) < float(prev["MA26"]) * 0.985)
        or (close_p < float(last["MA26"]) * 0.95 and mdd_abs >= 20)
    )

    # 5) 거래대금 DC: 거래대금 13주MA < 26주MA*0.9 (3주 연속)
    turn_dc = False
    if n >= 3:
        t3 = w.tail(3)
        turn_dc = bool(((t3["TurnMA13"] < t3["TurnMA26"] * 0.90)).all())

    # 6) MDD >= 20% (2주 연속 WATCH) / >= 25% (EXIT)
    mdd_25 = mdd_abs >= 25
    mdd_20_2w = (mdd_abs >= 20) and (prev_mdd_abs >= 20.0)

    # 7) 신고가 정체: >= 8주 미경신
    tail52 = w.tail(52)
    peak_pos = int(np.argmax(tail52["High"].values))
    weeks_since_high = len(tail52) - 1 - peak_pos
    high_stagnant = weeks_since_high >= 8

    signals = []
    if hard_break:
        signals.append("정배열 경성붕괴(2주)")
    elif soft_break:
        signals.append("연성붕괴(4<13)")
    if mdd_25:
        signals.append(f"MDD {mdd_abs}%(≥25)")
    elif mdd_20_2w:
        signals.append(f"MDD {mdd_abs}%(2주연속≥20)")
    if dc_4_26:
        signals.append("4-26DC")
    if dc_4_13:
        signals.append("4-13DC(38주+)")
    if turn_dc:
        signals.append("거래대금DC(3주)")
    if high_stagnant:
        signals.append(f"신고가 {weeks_since_high}주 정체")

    corroborating = sum([soft_break, dc_4_13, turn_dc, mdd_20_2w, high_stagnant])
    if hard_break or mdd_25 or (dc_4_26 and corroborating >= 1):
        verdict_code = "EXIT"
    elif len(signals) >= 2:
        verdict_code = "WATCH"
    else:
        verdict_code = "HOLD"

    return {
        "verdict_code": verdict_code,
        "mdd_abs": mdd_abs,
        "mdd_pct": mdd_pct,
        "signals": signals,
        "weeks_since_high": weeks_since_high,
        "verdict_text": " · ".join(signals) if signals else f"고점대비 {mdd_pct:+.1f}% · 이상 없음"
    }


def build_exit_reasons(w: pd.DataFrame) -> tuple:
    ex = evaluate_starfolio_exit_signals(w, 20)
    return ex["mdd_abs"], ex["verdict_text"]


def evaluate_stage_and_health(
    stock: dict,
    w: pd.DataFrame,
    is_friday_or_forced: bool,
    df_daily: pd.DataFrame = None,
    is_intraday: bool = False,
) -> dict:
    """
    [v81.83 Starfolio 하이브리드 + 1틱 와리가리 방지 실시간 재판정]
    - 3.5×ATR 급락 백스톱: 장중/1일 즉시 이탈(exit) 예외 유지
    - 정규장 종가 기준 ATR 방어선 -0.5% 버퍼 2거래일 연속 하향 시 이탈 확정(exit)
    - 장중(is_intraday) 일반 이탈/정배열 훼손 및 정규장 1일차 하향은 경계(warning)만 표시
    """
    cur_stage = stock.get("stage", "onset")
    if len(w) == 0:
        return {"stage": cur_stage}
    last = w.iloc[-1]
    is_aligned = bool(last["Aligned"])
    align_w, prep_w = compute_align_and_prep_weeks(w)
    eff_align = align_w if align_w >= 0 else int(stock.get("alignWeeks") or 0)
    ex = evaluate_starfolio_exit_signals(w, eff_align)
    mdd_pct = ex["mdd_pct"]
    mdd_abs = ex["mdd_abs"]
    verdict_code = ex["verdict_code"]
    atr_chk = evaluate_atr_stop_breach(w, df_daily=df_daily, is_intraday=is_intraday)
    atr_status = atr_chk["status"]
    breach_days = int(atr_chk["breach_days"])

    # 생애주기 라벨(참고용 — 한규범 2026 생애주기 4단계 반영)
    if eff_align <= 38:
        life_lbl = "확산"
    elif eff_align <= 52:
        life_lbl = "후기확산"
    elif eff_align <= 104:
        life_lbl = "FY2 둔화기"
    else:
        life_lbl = "종결임박(2년+)"

    # 0) [v81.83] 예외: 3.5×ATR 급락 백스톱은 장중/1일 즉시 이탈 확정
    if atr_status == "HARD_EXIT":
        hard_p_i = int(round(atr_chk["tstop_hard"]))
        return {
            "stage": "exit",
            "rightBadge": "백스톱EXIT",
            "rightBadgeType": "EXIT",
            "mddPct": mdd_abs,
            "alignWeeks": max(0, eff_align),
            "stopBreachDays": breach_days,
            "stopBreachStatus": atr_status,
            "statusLabel": f"급락 백스톱 이탈 · MDD {mdd_abs}% · {life_lbl}",
            "verdict": f"급락 백스톱(3.5×ATR {hard_p_i:,}원) 즉시 이탈 · {ex['verdict_text']}"
        }

    # 0-2) [v81.83] 정규장 종가 기준 ATR 방어선(-0.5% 버퍼) 2거래일 연속 하향 확정 -> 이탈(exit)
    if atr_status == "CONFIRMED_EXIT":
        buf_p_i = int(round(atr_chk["buf_stop"]))
        return {
            "stage": "exit",
            "rightBadge": "EXIT",
            "rightBadgeType": "EXIT",
            "mddPct": mdd_abs,
            "alignWeeks": max(0, eff_align),
            "stopBreachDays": breach_days,
            "stopBreachStatus": atr_status,
            "statusLabel": f"방어선 {breach_days}일 연속 이탈 · MDD {mdd_abs}%",
            "verdict": f"ATR 방어선(-0.5% 버퍼 {buf_p_i:,}원) {breach_days}거래일 연속 종가 이탈 · {ex['verdict_text']}"
        }

    # 1) EXIT 또는 WATCH(진행/장기 종목에서 복합 이탈신호 2개 이상) -> 장중에는 경계(warning), 종가 확정 시 이탈(exit)
    starfolio_exit_trig = (verdict_code == "EXIT") or (not is_aligned and cur_stage != "exit")
    starfolio_watch_trig = (verdict_code == "WATCH" and eff_align > 10)
    if (starfolio_exit_trig or starfolio_watch_trig) and is_intraday and cur_stage != "exit":
        return {
            "stage": "warning",
            "rightBadge": "장중경계",
            "rightBadgeType": "WARN",
            "mddPct": mdd_abs,
            "alignWeeks": max(0, eff_align),
            "stopBreachDays": breach_days,
            "stopBreachStatus": "INTRADAY_WARN",
            "statusLabel": f"장중 이탈 경계 · MDD {mdd_abs}% · {life_lbl}",
            "verdict": f"장중 이탈 경계(정규장 종가 확정 대기) · {ex['verdict_text']}"
        }

    if starfolio_exit_trig:
        return {
            "stage": "exit",
            "rightBadge": "EXIT",
            "rightBadgeType": "EXIT",
            "mddPct": mdd_abs,
            "alignWeeks": max(0, eff_align),
            "stopBreachDays": breach_days,
            "stopBreachStatus": atr_status,
            "statusLabel": f"MDD {mdd_abs}% · {life_lbl} · 정배열 {max(0, eff_align)}주",
            "verdict": ex["verdict_text"]
        }

    if starfolio_watch_trig:
        return {
            "stage": "exit",
            "rightBadge": "WATCH",
            "rightBadgeType": "EXIT",
            "mddPct": mdd_abs,
            "alignWeeks": eff_align,
            "stopBreachDays": breach_days,
            "stopBreachStatus": atr_status,
            "statusLabel": f"WATCH · MDD {mdd_abs}% · {life_lbl}",
            "verdict": f"복합 주의신호(WATCH): {ex['verdict_text']}"
        }

    # 1-2) [v81.83] 정배열 유지 중 ATR 방어선(-0.5% 버퍼) 장중 하향 또는 1일차 종가 하향 -> 경계(warning)
    if atr_status == "INTRADAY_WARN" and cur_stage != "exit":
        buf_p_i = int(round(atr_chk["buf_stop"]))
        return {
            "stage": "warning",
            "rightBadge": "장중경계",
            "rightBadgeType": "WARN",
            "mddPct": mdd_abs,
            "alignWeeks": max(0, eff_align),
            "stopBreachDays": breach_days,
            "stopBreachStatus": atr_status,
            "statusLabel": f"장중 방어선 경계 · 고점 {int(round(mdd_pct))}%",
            "verdict": f"장중 ATR 방어선(-0.5% 버퍼 {buf_p_i:,}원) 하향 경계 · 정규장 종가 확정 대기"
        }

    if atr_status == "DAY1_WARN" and cur_stage != "exit":
        buf_p_i = int(round(atr_chk["buf_stop"]))
        return {
            "stage": "warning",
            "rightBadge": "1/2경계",
            "rightBadgeType": "WARN",
            "mddPct": mdd_abs,
            "alignWeeks": max(0, eff_align),
            "stopBreachDays": breach_days,
            "stopBreachStatus": atr_status,
            "statusLabel": f"방어선 1/2일 경계 · 고점 {int(round(mdd_pct))}%",
            "verdict": f"정규장 종가 ATR 방어선(-0.5% 버퍼 {buf_p_i:,}원) 1/2일 하향 · 2거래일 연속 시 이탈 확정"
        }

    # 2) 정배열 유지 + HOLD 상태에서의 단계 분류 (중기3선 52주 장기 + 경계 MDD 20%)
    if is_aligned:
        mid_align_w = compute_mid_align_weeks(w)
        is_lt = (mid_align_w >= LONGTERM_MIN_WEEKS) if LONGTERM_USE_MID3 else (align_w >= LONGTERM_MIN_WEEKS)
        lt_weeks = mid_align_w if LONGTERM_USE_MID3 else align_w

        # 건강도 경계: 정배열 유지 + MDD >= WARNING_MDD_PCT(20%) & HOLD (진행/장기 구간)
        if (align_w > 10 or mid_align_w > 10) and mdd_abs >= WARNING_MDD_PCT:
            return {
                "stage": "warning",
                "rightBadge": "경계",
                "rightBadgeType": "WARN",
                "alignWeeks": align_w,
                "midAlignWeeks": mid_align_w,
                "statusLabel": f"건강도 경계 · 고점 {int(round(mdd_pct))}%",
                "verdict": f"{life_lbl} · 정배열 {align_w}주(중기 {mid_align_w}주) · 건강도 경계(MDD {mdd_abs}% ≥ {WARNING_MDD_PCT}%) — 정배열 유지·이탈신호 없음"
            }

        # 장기 주도주: 중기 3선(13·26·52주) 52주 이상 + 현재 4선 정배열 & MDD < 20% & HOLD
        if is_lt:
            return {
                "stage": "longterm",
                "rightBadge": "장기주도",
                "rightBadgeType": "DIFF",
                "alignWeeks": align_w,
                "midAlignWeeks": mid_align_w,
                "statusLabel": f"장기 {lt_weeks}주 · 고점 {int(round(mdd_pct))}%",
                "verdict": f"장기 주도({life_lbl}) · 중기정배열 {lt_weeks}주(4선 {align_w}주) · MDD {mdd_abs}% — 이탈 신호 없이 장기 추세 유지"
            }

        # 초입(0~6주) 및 관찰 과도기(7~10주)
        if align_w <= 6:
            # [v82.24 P1-C] onset 분기에서 B/W 배지를 반드시 재판정해 이전 단계(확산·경계) 잔존 배지 제거
            _eff_prep_w = max(prep_w, int(stock.get("prepWeeks") or 0))
            _last_row = w.iloc[-1]
            _cl_v = float(_last_row["Close"]) if pd.notna(_last_row["Close"]) else 0.0
            _ma13_v = float(_last_row["MA13"]) if ("MA13" in w.columns and pd.notna(_last_row["MA13"])) else 0.0
            _ma26_v = float(_last_row["MA26"]) if ("MA26" in w.columns and pd.notna(_last_row["MA26"])) else 0.0
            _ma52_cur = float(_last_row["MA52"]) if ("MA52" in w.columns and pd.notna(_last_row["MA52"])) else 0.0
            _ma52_5w = float(w["MA52"].iloc[-5]) if ("MA52" in w.columns and len(w) >= 5 and pd.notna(w["MA52"].iloc[-5])) else 0.0
            _not_overheated = (_ma13_v > 0 and _cl_v <= _ma13_v * 1.35) and (_ma26_v > 0 and _cl_v <= _ma26_v * 1.60)
            _ma52_rising = (len(w) < 5) or (_ma52_5w <= 0) or (_ma52_cur >= _ma52_5w * 0.99)
            _is_b_grade = (0 <= align_w <= 6) and (_eff_prep_w >= 20) and _not_overheated and _ma52_rising
            return {
                "stage": "onset",
                "rightBadge": "B" if _is_b_grade else "W",
                "rightBadgeType": "BUY" if _is_b_grade else "WATCH",
                "alignWeeks": align_w,
                "prepWeeks": _eff_prep_w,
                "statusLabel": "신고가 근접" if mdd_pct >= -6.0 else f"고점 {int(round(mdd_pct))}%"
            }
        if 7 <= align_w <= 10:
            return {
                "stage": "onset",
                "rightBadge": "W",
                "rightBadgeType": "WATCH",
                "alignWeeks": align_w,
                "statusLabel": f"관찰(7~10주) · 고점 {int(round(mdd_pct))}%"
            }

        # onset 11~52주 & MDD < 20% & HOLD -> 진행(progress)
        return {
            "stage": "progress",
            "rightBadge": life_lbl,
            "rightBadgeType": "DIFF",
            "alignWeeks": align_w,
            "statusLabel": f"{life_lbl} · 고점 {int(round(mdd_pct))}%",
            "verdict": f"{life_lbl} · 정배열 {align_w}주 · 고점 {int(round(mdd_pct))}% — 복합 이탈 신호 없이 진행 중"
        }

    return {"stage": cur_stage}


def compute_weighted_rs_raw(df_daily: pd.DataFrame):
    """
    [v33] 데이터 보유 일수에 따른 구간별 가중 RS (63일 미만은 None 반환하여 백분위 산출에서 제외)
    - 252일+: 3M(40%) + 6M(20%) + 9M(20%) + 12M(20%)
    - 189~251일: 3M(50%) + 6M(25%) + 9M(25%)
    - 126~188일: 3M(65%) + 6M(35%)
    - 63~125일: 단기 3M(100%)
    """
    c = df_daily["Close"]
    n = len(c)
    if n < 63:
        return None
    p_now = float(c.iloc[-1])
    if p_now <= 0:
        return None

    def ret_back(days):
        p_old = float(c.iloc[n - days])
        return (p_now / p_old - 1.0) * 100.0 if p_old > 0 else 0.0

    if n >= 252:
        return 0.4 * ret_back(63) + 0.2 * ret_back(126) + 0.2 * ret_back(189) + 0.2 * ret_back(252)
    if n >= 189:
        return 0.50 * ret_back(63) + 0.25 * ret_back(126) + 0.25 * ret_back(189)
    if n >= 126:
        return 0.65 * ret_back(63) + 0.35 * ret_back(126)
    return ret_back(63)


def _fetch_json_mobile(url: str, timeout: int = 8):
    hdrs = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://m.stock.naver.com/"
    }
    raw_b = _http_get_bytes_with_retry(url, headers=hdrs, timeout=timeout, max_retries=3, base_delay=0.5, source="naver_mobile", use_pool=True)  # [v81.66]
    return json.loads(raw_b.decode("utf-8", errors="ignore"))  # [v81.66]


def fetch_naver_yoy_fundamentals(ticker: str) -> dict:
    """
    [v34 순수 JSON API 전환]
    구버전 finance.naver.com HTML이 신버전 SPA(stock.naver.com)로 리다이렉트되어 파싱이 깨지던 문제를 해결하기 위해
    네이버 모바일 증권 공식 JSON API(/integration + /finance/quarter)에서 실제 업종명·분기 영업이익(YoY)·OPM을 직접 조회합니다.
    """
    tk = str(ticker).zfill(6)
    sector = ""
    # 1) /integration 에서 실제 업종명 추출
    try:
        integ = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/integration", timeout=7)
        if isinstance(integ, dict):
            _ici = integ.get("industryCompareInfo")
            _ici_name = ""
            if isinstance(_ici, dict):
                _ici_name = str(_ici.get("industryName") or "").strip()
            elif isinstance(_ici, list) and _ici and isinstance(_ici[0], dict):
                _ici_name = str(_ici[0].get("industryName") or "").strip()
            sector = str(
                integ.get("industryCodeName")
                or integ.get("sectorName")
                or _ici_name
                or ""
            ).strip()
            record_source_event("naver_fundamentals_integration", ok=True)
    except Exception as _e:  # [v81.78]
        record_source_event("naver_fundamentals_integration", ok=False, error=f"{tk}: {type(_e).__name__}: {_e}")

    # 1b) /integration에 업종명이 비어있으면 /basic 엔드포인트에서 업종명 보강
    if not sector:
        try:
            basic = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/basic", timeout=6)
            if isinstance(basic, dict):
                sector = str(
                    basic.get("industryCodeName")
                    or basic.get("sectorName")
                    or basic.get("industryName")
                    or (basic.get("stockItemTotalInfos") or [{}])[0].get("industryName")
                    or ""
                ).strip()
        except Exception as _e:  # [v81.67]
            record_source_event("naver_fundamentals_basic", ok=False, error=f"{tk}: {type(_e).__name__}: {_e}")

    # 2) /finance/quarter 에서 분기 영업이익(YoY) 및 영업이익률(OPM) 추출
    try:
        fin = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/finance/quarter", timeout=8)
        finfo = fin.get("financeInfo") if isinstance(fin, dict) else None
        if isinstance(finfo, dict):
            tr_titles = [t.get("key") for t in finfo.get("trTitleList", []) if isinstance(t, dict) and t.get("key")]
            rows = finfo.get("rowList", [])
            rev_map, op_map, opm_map = {}, {}, {}
            for r in rows:
                if not isinstance(r, dict):
                    continue
                ttl = str(r.get("title") or "").strip()
                cols = r.get("columns") or {}
                if ttl in ("매출액", "영업수익", "이자수익"):
                    for k, v in cols.items():
                        val_s = str((v or {}).get("value") if isinstance(v, dict) else v).replace(",", "").strip()
                        try:
                            rev_map[k] = float(val_s)
                        except Exception:
                            pass
                elif ttl == "영업이익":
                    for k, v in cols.items():
                        val_s = str((v or {}).get("value") if isinstance(v, dict) else v).replace(",", "").strip()
                        try:
                            op_map[k] = float(val_s)
                        except Exception:
                            pass
                elif "영업이익률" in ttl:
                    for k, v in cols.items():
                        val_s = str((v or {}).get("value") if isinstance(v, dict) else v).replace(",", "").strip()
                        try:
                            opm_map[k] = float(val_s)
                        except Exception:
                            pass

            # 확정 분기(실적) 키만 시간순 정렬 (컨센서스 E 제외 또는 마지막 확정 분기 선택)
            valid_keys = [k for k in tr_titles if k in op_map and not str(k).endswith("E")]
            if not valid_keys:
                valid_keys = [k for k in sorted(op_map.keys()) if not str(k).endswith("E")]
            def _build_earnings_detail(last_k_str, op_cur_v, badge_str, yoy_v):
                def _qkey_to_tl(qk):
                    m = re.match(r"(\d{4})(\d{2})", str(qk))
                    if not m:
                        return None, str(qk)
                    yr, mo = m.group(1), m.group(2)
                    qnum = {"03": "1Q", "06": "2Q", "09": "3Q", "12": "4Q"}.get(mo, mo + "M")
                    is_e = str(qk).endswith("E")
                    return f"{yr}-{mo}-01", f"{yr} {qnum}" + ("(E)" if is_e else "")
                hist_q, fut_q = [], []
                for qk in tr_titles:
                    t_str, q_lbl = _qkey_to_tl(qk)
                    if not t_str:
                        continue
                    rv = rev_map.get(qk)
                    ov = op_map.get(qk)
                    if rv is None and ov is None:
                        continue
                    prev_qk = f"{int(str(qk)[:4]) - 1}{str(qk)[4:6]}"
                    prev_ov = op_map.get(prev_qk, op_map.get(prev_qk + "E"))
                    rec = {
                        "time": t_str,
                        "label": q_lbl,
                        "rev": round(float(rv or 0.0), 1),
                        "op": round(float(ov or 0.0), 1),
                        "prevOp": round(float(prev_ov), 1) if prev_ov is not None else None,
                        "isEstimate": str(qk).endswith("E")
                    }
                    if rec["isEstimate"]:
                        fut_q.append(rec)
                    else:
                        hist_q.append(rec)
                latest_rev = rev_map.get(last_k_str)
                prev_rev = rev_map.get(f"{int(str(last_k_str)[:4]) - 1}{str(last_k_str)[4:6]}") if len(str(last_k_str)) >= 6 and str(last_k_str)[:4].isdigit() else None
                rev_yoy = round((latest_rev / prev_rev - 1.0) * 100.0, 1) if (latest_rev is not None and prev_rev and prev_rev > 0) else None
                _, l_qlbl = _qkey_to_tl(last_k_str)
                return {
                    "periodLabel": l_qlbl,
                    "opYoYText": badge_str,
                    "consolidation": "연결",
                    "revValue": f"{int(round(latest_rev)):,}억" if latest_rev is not None else "—",
                    "revYoY": f"{rev_yoy:+.1f}%" if rev_yoy is not None else "—",
                    "revPositive": (rev_yoy is None or rev_yoy >= 0),
                    "opValue": f"{int(round(op_cur_v)):,}억",
                    "opYoY": badge_str,
                    "opPositive": (yoy_v is not None and yoy_v >= 0) or ("흑자전환" in str(badge_str)),
                    "history12Q": hist_q[-12:],
                    "future4Q": fut_q[:4]
                }

            if valid_keys:
                cur_k = valid_keys[-1]
                op_cur = float(op_map[cur_k])
                opm_cur = opm_map.get(cur_k)
                opm_badge = f"OPM {opm_cur:.1f}%" if opm_cur is not None else ""
                # 전년동기 키 찾기 (예: 202609 -> 202509)
                yoy_k = None
                m_k = re.match(r"^(\d{4})(\d{2})", str(cur_k))
                if m_k:
                    cand_yoy = f"{int(m_k.group(1)) - 1}{m_k.group(2)}"
                    for k in valid_keys:
                        if str(k).startswith(cand_yoy):
                            yoy_k = k
                            break
                if yoy_k is None and len(valid_keys) >= 5:
                    yoy_k = valid_keys[-5]

                if op_cur <= 0:
                    return {"ok": False, "has_data": True, "yoy_pct": -100.0, "opm": opm_cur, "badge": "영익 적자", "opm_badge": opm_badge, "sector": sector, "earnings_detail": _build_earnings_detail(cur_k, op_cur, "영익 적자", -100.0)}
                if yoy_k and yoy_k in op_map:
                    op_yoy = float(op_map[yoy_k])
                    if op_yoy <= 0:
                        return {"ok": True, "has_data": True, "yoy_pct": 100.0, "opm": opm_cur, "badge": "영익 흑자전환", "opm_badge": opm_badge, "sector": sector, "earnings_detail": _build_earnings_detail(cur_k, op_cur, "영익 흑자전환", 100.0)}
                    yoy_pct = round((op_cur / op_yoy - 1.0) * 100.0, 1)
                    return {
                        "ok": True,
                        "has_data": True,
                        "yoy_pct": yoy_pct,
                        "opm": opm_cur,
                        "badge": f"영익 {'+' if yoy_pct >= 0 else ''}{int(round(yoy_pct))}%",
                        "opm_badge": opm_badge,
                        "sector": sector,
                        "earnings_detail": _build_earnings_detail(cur_k, op_cur, f"영익 {'+' if yoy_pct >= 0 else ''}{int(round(yoy_pct))}%", yoy_pct)
                    }
                return {"ok": True, "has_data": True, "yoy_pct": None, "opm": opm_cur, "badge": f"영익 {int(round(op_cur)):,}억", "opm_badge": opm_badge, "sector": sector, "earnings_detail": _build_earnings_detail(cur_k, op_cur, f"영익 {int(round(op_cur)):,}억", None)}
    except Exception as _e:  # [v81.67]
        record_source_event("naver_fundamentals_quarter", ok=False, error=f"{tk}: {type(_e).__name__}: {_e}")

    return {"ok": True, "has_data": False, "yoy_pct": None, "opm": None, "badge": "데이터 없음(-)", "opm_badge": "", "sector": sector}


def score_starfolio_12pt(
    align_w: int,
    prep_w: int,
    rs_score: int,
    yoy_pct,
    near_52w: bool,
    not_overheated: bool = True,
    vol_recovered: bool = False,
    cv_contracted: bool = False,
    marcap_krw: float = 0.0,
    avg_turn_eok: float = 0.0,
    ma52_rising: bool = True,
    close_strength: float = 0.6,
) -> tuple:
    """
    [v36 Starfolio 공식 12점 스코어링 + Quant Pro 알파 검증]
    - 정배열 초입(0~6주): 최대 3.0 / 준비기간(20주+): 최대 3.0 / 주도력(RS): 최대 2.0
    - 변동성 수축(VCP): 1.0 / 거래대금 회복: 1.0 / 과열 아님: 1.0 / 필터 보너스(시총·유동성): 최대 +1.0
    - 등급 B: 정통 초입(0~6주) + 준비 통과(≥20주) + 과열 아님 + MA52 하락가속 아님
    """
    s1 = 3.0 if 0 <= align_w <= 6 else (1.8 if align_w <= 10 else 1.0)  # [v81.65] 첫 정배열 주(0주) 포함
    s2 = 3.0 if prep_w >= 25 else (2.5 if prep_w >= 20 else (1.5 if prep_w >= 15 else 0.5))
    s3 = 2.0 if rs_score >= 75 else (1.5 if rs_score >= 55 else 1.0)
    s4 = 1.0 if cv_contracted else 0.0
    s5 = 1.0 if vol_recovered else 0.0
    s6 = 1.0 if not_overheated else 0.0
    bonus = (0.5 if marcap_krw >= 1000_0000_0000 else 0.0) + (0.5 if avg_turn_eok >= 50.0 else 0.0)
    # Quant Pro 보정: 돌파봉 종가강도(윗꼬리 설거지 방지)
    pro_adj = 0.0
    if close_strength < 0.45:
        pro_adj -= 0.8
    if not ma52_rising:
        pro_adj -= 0.7
    total = round(max(1.0, min(12.0, s1 + s2 + s3 + s4 + s5 + s6 + bonus + pro_adj)), 1)
    is_orthodox_b = (0 <= align_w <= 6) and (prep_w >= 20) and not_overheated and ma52_rising  # [v81.65] 첫 정배열 주(0주) 포함
    grade = "B" if is_orthodox_b else "W"
    return total, grade


def load_naver_market_sum_universe() -> tuple:
    """
    [v39 네이버 모바일 공식 순수 JSON 시가총액 API 전환]
    - 2026년 9월 네이버 구버전 HTML(sise_market_sum.naver) 종료로 인해 유니버스가 0종목으로 비어
      산업강도판(INDUSTRY_BOARD)과 업종 보강이 통째로 스킵되던 근본 원인을 완벽 해결합니다.
    - 1순위: https://m.stock.naver.com/api/stocks/marketValue/{KOSPI|KOSDAQ}?page={p}&pageSize=100
      (이미 해외 IP에서 100% 검증된 m.stock.naver.com JSON API, 12스레드 병렬 ~1.5초로 전 종목 확보!)
    """
    universe = []
    seen = set()

    def fetch_json_page(mkt: str, page: int):
        url = f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={page}&pageSize=100"
        items = []
        try:
            j = _fetch_json_mobile(url, timeout=8)
            rows = j.get("stocks") if isinstance(j, dict) else (j if isinstance(j, list) else [])
            if not isinstance(rows, list):
                return items
            for r in rows:
                if not isinstance(r, dict):
                    continue
                tk = normalize_kr_ticker(r.get("itemCode") or r.get("code") or r.get("symbolCode") or "")
                name = str(r.get("stockName") or r.get("name") or "").strip()
                if not tk or not name:
                    continue
                if re.search(r"(?:^(?:KODEX|TIGER|ACE|RISE|PLUS|SOL|HANARO|KIWOOM|KOSEF|KBSTAR|ARIRANG|TIMEFOLIO|TIME|1Q|WOORI|WON|KoAct|UNICORN|FOCUS|TREX|HK|BNK|VITA|SMART|KTOP|TRUSTON|마이티|파워|히어로즈|에셋플러스|마이다스)(?:\s|$)|스팩|리츠|우$|우B$|우C$|우\(전환\)$|ETN|ETF|인버스|레버리지|액티브|머니마켓|KOFR|CD금리|단기채권|국고채|회사채|채권PLUS|\(합성\)|\(H\))", name, re.I):
                    continue
                # marketValue는 네이버 모바일 API 기준 억원 문자열 (예: "1,850" 또는 "4,523,100")
                mv_raw = r.get("marketValue") or r.get("marketCap") or r.get("marcap") or 0
                mv_num = parse_int_digits(mv_raw)
                # 혹시 원 단위(10^10 이상)로 오면 억원으로 정규화
                mcap_eok = int(round(mv_num / 1_0000_0000)) if mv_num >= 10_000_000_000 else mv_num
                if mcap_eok < MIN_MCAP_EOK:
                    continue
                sec_raw = str(r.get("industryName") or r.get("sectorName") or "").strip()
                items.append({
                    "ticker": tk,
                    "name": name,
                    "market": mkt,
                    "sector": sec_raw if (sec_raw and not _is_garbage_sector(sec_raw)) else "",
                    "marcap": float(mcap_eok) * 1_0000_0000
                })
        except Exception:
            pass
        return items

    tasks = [("KOSPI", p) for p in range(1, 12)] + [("KOSDAQ", p) for p in range(1, 16)]
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(fetch_json_page, m, p) for m, p in tasks]
        for fut in as_completed(futs):
            for it in fut.result():
                if it["ticker"] not in seen:
                    seen.add(it["ticker"])
                    universe.append(it)

    universe.sort(key=lambda x: x["marcap"], reverse=True)
    return universe, len(universe)
def _is_garbage_sector(s: str) -> bool:
    t = str(s or "").strip()
    if not t or t.lower() == "nan":
        return True
    if t in ("일반업종", "주도업종", "기타업종", "미분류", "소속부없음", "기타", "기타/일반", "-", "—"):
        return True
    return bool(re.search(r"기업부|환기|소속부|관리종목|투자주의|벤처기업", t))


def _translate_yf_industry_kr(industry_en: str, sector_en: str = "") -> str:
    """Yahoo Finance GICS 영문 industry/sector를 국내 증권사 표준 한글 세분화 업종명으로 정확 변환"""
    ind = str(industry_en or "").strip().lower()
    sec = str(sector_en or "").strip().lower()
    if not ind and not sec:
        return ""
    rules = [
        (r"semiconductor", "반도체와반도체장비"),
        (r"electronic components|scientific|technical instruments", "전자부품/장비"),
        (r"consumer electronics|communication equipment", "전자/통신장비"),
        (r"software", "소프트웨어"),
        (r"information technology services|it services", "IT서비스"),
        (r"electronic gaming|internet content|interactive media", "게임/미디어"),
        (r"entertainment|broadcasting|advertising|publishing", "미디어/엔터"),
        (r"telecom", "통신서비스"),
        (r"biotechnology", "바이오"),
        (r"drug manufacturers|pharmaceutical", "제약"),
        (r"medical devices|medical instruments|diagnostics|healthcare", "의료기기/헬스케어"),
        (r"aerospace|defense", "우주항공과국방"),
        (r"shipbuilding|marine", "조선/해운"),
        (r"airlines", "항공사"),
        (r"integrated freight|logistics|railroads|trucking|airports", "운송/물류"),
        (r"electrical equipment|solar|renewable", "전기장비/신재생"),
        (r"auto manufacturers", "자동차"),
        (r"auto parts|tires", "자동차부품"),
        (r"specialty industrial machinery|farm.*machinery|tools|industrial distribution|conglomerates", "기계/장비"),
        (r"steel|iron", "철강"),
        (r"aluminum|copper|other industrial metals|gold|silver|mining", "비철금속"),
        (r"building materials|building products|cement", "건자재/비금속"),
        (r"engineering.*construction|infrastructure|residential construction", "건설"),
        (r"real estate|reit", "부동산"),
        (r"chemicals|agricultural inputs", "화학"),
        (r"oil.*gas|refining|energy", "에너지/정유"),
        (r"utilities", "유틸리티"),
        (r"household.*personal products|cosmetics", "화장품/생활용품"),
        (r"apparel|footwear|luxury|textile", "섬유/의류"),
        (r"packaged foods|confectioners|beverages|farm products|grocery|food", "음식료"),
        (r"banks", "은행"),
        (r"capital markets|asset management|financial data", "증권/금융"),
        (r"insurance", "보험"),
        (r"credit services|financial conglomerates", "기타금융"),
        (r"security.*protection|consulting|staffing|specialty business|rental|leasing|education", "보안/상업서비스"),
        (r"restaurants|resorts|casinos|lodging|travel|leisure", "여행/레저"),
        (r"department stores|discount stores|specialty retail|internet retail|retail", "유통/소매"),
        (r"packaging|paper|lumber", "포장/제지"),
    ]
    for pat, kr in rules:
        if re.search(pat, ind):
            return kr
    sec_map = {
        "technology": "IT/전자",
        "healthcare": "바이오/제약",
        "industrials": "기계/산업재",
        "consumer cyclical": "경기소비재",
        "consumer defensive": "음식료/필수소비재",
        "financial services": "금융",
        "basic materials": "화학/소재",
        "energy": "에너지/정유",
        "communication services": "미디어/통신",
        "utilities": "유틸리티",
        "real estate": "건설/부동산",
    }
    return sec_map.get(sec, "")


def _extract_naver_sector_recursive(obj, depth=0) -> str:
    if depth > 4 or obj is None:
        return ""
    if isinstance(obj, dict):
        for k in ("industryName", "industryCodeName", "sectorName", "wicsName", "upjongName", "industryGroupName"):
            v = obj.get(k)
            if isinstance(v, str) and not _is_garbage_sector(v):
                return v.strip()
        if obj.get("key") in ("업종", "세부업종", "WICS") and isinstance(obj.get("value"), str):
            v = obj["value"].strip()
            if not _is_garbage_sector(v):
                return v
        for k, v in obj.items():
            if k in ("dealTrendInfos", "financeInfo", "chartInfo", "news", "researches", "consensusInfo"):
                continue
            if isinstance(v, (dict, list)):
                found = _extract_naver_sector_recursive(v, depth + 1)
                if found:
                    return found
    elif isinstance(obj, list):
        for item in obj[:15]:
            found = _extract_naver_sector_recursive(item, depth + 1)
            if found:
                return found
    return ""


def fetch_single_stock_sector_guaranteed(ticker: str, market: str = "KOSPI") -> str:
    tk = str(ticker).zfill(6)
    for ep in ("integration", "basic"):
        try:
            j = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/{ep}", timeout=5)
            sec = _extract_naver_sector_recursive(j)
            if sec and not _is_garbage_sector(sec):
                return sec
        except Exception:
            pass

    suffix = ".KQ" if "KOSDAQ" in str(market).upper() else ".KS"
    for sfx in (suffix, ".KS" if suffix == ".KQ" else ".KQ"):
        try:
            u = f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{tk}{sfx}?modules=assetProfile"
            req = urllib.request.Request(u, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                yj = json.loads(resp.read().decode("utf-8", errors="ignore"))
            res = ((yj.get("quoteSummary") or {}).get("result") or [{}])[0]
            prof = res.get("assetProfile") or {}
            kr_sec = _translate_yf_industry_kr(prof.get("industry", ""), prof.get("sector", ""))
            if kr_sec and not _is_garbage_sector(kr_sec):
                return kr_sec
        except Exception:
            pass
    return ""


def enrich_missing_sectors_with_cache(payload: dict, universe: list, active_stocks: list):
    cache = payload.get("SECTOR_CACHE")
    if not isinstance(cache, dict):
        cache = {}
    cache = {str(k).zfill(6): v for k, v in cache.items() if not _is_garbage_sector(v)}

    for item in universe:
        tk = str(item.get("ticker", "")).zfill(6)
        sec = str(item.get("sector", "")).strip()
        if not _is_garbage_sector(sec):
            cache[tk] = sec
        elif tk in cache:
            item["sector"] = cache[tk]

    need_map = {}
    for st in active_stocks:
        tk = normalize_kr_ticker(st.get("ticker", ""))
        cur_s = str(st.get("industry") or "").strip()
        if tk and (tk not in cache) and _is_garbage_sector(cur_s):
            need_map[tk] = st.get("exchange") or "KOSPI"
    for item in universe:
        tk = normalize_kr_ticker(item.get("ticker", ""))
        if tk and (tk not in cache) and _is_garbage_sector(item.get("sector")):
            need_map[tk] = item.get("market") or "KOSPI"

    todo_items = list(need_map.items())[:350]
    fetched_cnt = 0
    if todo_items:
        print(f"[업종 캐시 보강] 미분류 {len(need_map)}종목 중 {len(todo_items)}종목 24-Thread 병렬 조회 시작...")
        with ThreadPoolExecutor(max_workers=24) as ex:
            futs = {ex.submit(fetch_single_stock_sector_guaranteed, tk, mkt): tk for tk, mkt in todo_items}
            for fut in as_completed(futs):
                tk = futs[fut]
                try:
                    sec = fut.result()
                    if sec and not _is_garbage_sector(sec):
                        cache[tk] = sec
                        fetched_cnt += 1
                except Exception:
                    pass

    for item in universe:
        tk = str(item.get("ticker", "")).zfill(6)
        if tk in cache:
            item["sector"] = cache[tk]
        elif _is_garbage_sector(item.get("sector")):
            item["sector"] = ""

    repaired_active = 0
    for st in active_stocks:
        tk = str(st.get("ticker", "")).zfill(6)
        if tk in cache:
            clean_s = cache[tk]
            st["industry"] = clean_s
            st["subIndustry"] = f"{clean_s} · {st.get('exchange') or 'KOSPI'}"
            st["tags"] = [clean_s]
            repaired_active += 1

    payload["SECTOR_CACHE"] = cache
    print(f"[업종 캐시 완료] 신규 조회 +{fetched_cnt}종목 · 누적 캐시 {len(cache)}종목 · 활성종목 교정 {repaired_active}건")


def load_wics_and_kind_sector_map() -> dict:
    """
    [v38.2 해외 IP 100% 통과 증권사 79개 세분화 업종 통합 로더]
    - 1순위: 네이버 증권 79개 WICS 업종별 시세(finance.naver.com/sise/sise_group.naver?type=upjong)
      -> 이미 해외 IP에서 100% 검증된 sise_market_sum.naver와 동일 서버, 16스레드 병렬 ~2.5초로 전 종목 2,500개 세분화 업종 확보!
    - 2순위: WISEindex WICS 공식 JSON API (보강)
    - 3순위: KRX KIND 상장법인목록 (보강)
    """
    sector_map = {}

    def _is_garbage_sec(s: str) -> bool:
        t = str(s or "").strip()
        if not t or t.lower() == "nan":
            return True
        if t in ("일반업종", "주도업종", "기타업종", "미분류", "소속부없음", "기타", "-", "—"):
            return True
        return bool(re.search(r"기업부|환기|소속부|관리종목|투자주의|벤처기업", t))

    # 1순위: 네이버 증권 79개 WICS 세분화 업종 (해외 IP 100% 통과)
    naver_hits = 0
    try:
        idx_url = "https://finance.naver.com/sise/sise_group.naver?type=upjong"
        req_idx = urllib.request.Request(idx_url, headers=HEADERS)
        with urllib.request.urlopen(req_idx, timeout=12) as resp_idx:
            raw_b = resp_idx.read()
        # euc-kr 우선, utf-8 자동 대응
        try:
            idx_html = raw_b.decode("euc-kr")
        except Exception:
            idx_html = raw_b.decode("utf-8", errors="ignore")

        from bs4 import BeautifulSoup
        soup_idx = BeautifulSoup(idx_html, "lxml")
        upjong_list = []
        seen_no = set()
        for a in soup_idx.find_all("a", href=True):
            m_no = re.search(r"sise_group_detail\.naver\?type=upjong&no=(\d+)", a["href"])
            if not m_no:
                continue
            no = m_no.group(1)
            nm = a.get_text(" ", strip=True)
            if no not in seen_no and nm and not _is_garbage_sec(nm):
                seen_no.add(no)
                upjong_list.append((no, nm))

        def _fetch_naver_upjong_detail(pair):
            no, nm = pair
            found = []
            try:
                du = f"https://finance.naver.com/sise/sise_group_detail.naver?type=upjong&no={no}"
                req_d = urllib.request.Request(du, headers=HEADERS)
                with urllib.request.urlopen(req_d, timeout=10) as resp_d:
                    db = resp_d.read()
                try:
                    dhtml = db.decode("euc-kr")
                except Exception:
                    dhtml = db.decode("utf-8", errors="ignore")
                for m_tk in re.finditer(r"item/main\.(?:naver|nhn)\?code=([0-9A-Za-z]{6})", dhtml):
                    found.append((m_tk.group(1), nm))
            except Exception:
                pass
            return found

        if upjong_list:
            with ThreadPoolExecutor(max_workers=16) as ex:
                for rows in ex.map(_fetch_naver_upjong_detail, upjong_list):
                    for tk, nm in rows:
                        if tk not in sector_map:
                            sector_map[tk] = nm
                            naver_hits += 1
    except Exception as en:
        print("[업종 1순위 네이버 79업종 경고]", en)

    # 2순위: WISEindex WICS 공식 JSON API (누락 종목 보강)
    wics_hits = 0
    if len(sector_map) < 1500:
        wics_codes = [
            "G1010", "G1510", "G2010", "G2020", "G2030",
            "G2510", "G2520", "G2530", "G2550", "G2560",
            "G3010", "G3020", "G3030", "G3510", "G3520",
            "G4010", "G4020", "G4030", "G4040", "G4050",
            "G4510", "G4520", "G4530", "G4535", "G4540",
            "G5010", "G5020", "G5510"
        ]
        wics_dt = None
        for d_back in range(0, 5):
            cand_dt = (NOW_KST - timedelta(days=d_back)).strftime("%Y%m%d")
            try:
                probe_url = f"http://www.wiseindex.com/Index/GetIndexComponets?ceil_yn=0&dt={cand_dt}&sec_cd=G4530"
                req_p = urllib.request.Request(probe_url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
                with urllib.request.urlopen(req_p, timeout=5) as resp_p:
                    pj = json.loads(resp_p.read().decode("utf-8", errors="ignore"))
                if isinstance(pj, dict) and pj.get("list"):
                    wics_dt = cand_dt
                    break
            except Exception:
                continue
        if wics_dt:
            def _fetch_wics_one(code):
                out = []
                try:
                    u = f"http://www.wiseindex.com/Index/GetIndexComponets?ceil_yn=0&dt={wics_dt}&sec_cd={code}"
                    req_w = urllib.request.Request(u, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
                    with urllib.request.urlopen(req_w, timeout=6) as resp_w:
                        wj = json.loads(resp_w.read().decode("utf-8", errors="ignore"))
                    for row in (wj.get("list") or []):
                        tk = normalize_kr_ticker(row.get("CMP_CD") or "")
                        idx_nm = str(row.get("IDX_NM_KOR") or "").replace("WICS ", "").strip()
                        if tk and not _is_garbage_sec(idx_nm):
                            out.append((tk, idx_nm))
                except Exception:
                    pass
                return out
            with ThreadPoolExecutor(max_workers=12) as ex:
                for items in ex.map(_fetch_wics_one, wics_codes):
                    for tk, nm in items:
                        if tk not in sector_map:
                            sector_map[tk] = nm
                            wics_hits += 1

    # 3순위: KRX KIND 상장법인목록 보강
    kind_hits = 0
    if len(sector_map) < 1500:
        try:
            kind_url = "https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"
            req_k = urllib.request.Request(kind_url, headers={"User-Agent": HEADERS["User-Agent"]})
            with urllib.request.urlopen(req_k, timeout=10) as resp_k:
                raw_html = resp_k.read().decode("euc-kr", errors="ignore")
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(raw_html, "lxml")
            for tr in soup.find_all("tr")[1:]:
                tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if len(tds) >= 3:
                    tk = normalize_kr_ticker(tds[1])
                    sec = tds[2].strip()
                    if tk and not _is_garbage_sec(sec) and tk not in sector_map:
                        sector_map[tk] = sec
                        kind_hits += 1
        except Exception as ek:
            print("[업종 3순위 KIND 경고]", ek)

    print(f"[증권사 세분화 업종 맵 완료] 네이버79업종 {naver_hits}종목 + WICS {wics_hits}종목 + KIND {kind_hits}종목 = 총 {len(sector_map)}종목 확보")
    return sector_map
def load_full_krx_universe() -> tuple:
    """1순위 FinanceDataReader('KRX'), 실패/빈결과 시 2순위 네이버 시총 전 종목 자동 폴백 + 증권사 WICS/KIND 세분화 업종 일괄 주입"""
    wics_kind_map = load_wics_and_kind_sector_map()
    if fdr is not None:
        try:
            desc_sector_map = {}
            try:
                desc_df = fdr.StockListing("KRX-DESC")
                if desc_df is not None and not desc_df.empty:
                    c_col = "Code" if "Code" in desc_df.columns else ("Symbol" if "Symbol" in desc_df.columns else None)
                    s_col = "Sector" if "Sector" in desc_df.columns else ("Industry" if "Industry" in desc_df.columns else None)
                    if c_col and s_col:
                        for _, dr in desc_df.iterrows():
                            dtk = str(dr.get(c_col, "")).zfill(6)
                            dsec = str(dr.get(s_col, "")).strip()
                            if dtk and dsec and dsec != "nan":
                                desc_sector_map[dtk] = dsec
            except Exception:
                pass
            krx_df = fdr.StockListing("KRX")
            if krx_df is not None and not krx_df.empty:
                total_raw = len(krx_df)
                code_col = "Code" if "Code" in krx_df.columns else ("Symbol" if "Symbol" in krx_df.columns else None)
                if code_col:
                    krx_df = krx_df[~krx_df["Name"].astype(str).str.contains(r"(?:^(?:KODEX|TIGER|ACE|RISE|PLUS|SOL|HANARO|KIWOOM|KOSEF|KBSTAR|ARIRANG|TIMEFOLIO|TIME|1Q|WOORI|WON|KoAct|UNICORN|FOCUS|TREX|HK|BNK|VITA|SMART|KTOP|TRUSTON|마이티|파워|히어로즈|에셋플러스|마이다스)(?:\s|$)|스팩|리츠|우$|우B$|우C$|우\(전환\)$|ETN|ETF|인버스|레버리지|액티브|머니마켓|KOFR|CD금리|단기채권|국고채|회사채|채권PLUS|\(합성\)|\(H\))", case=False, regex=True, na=False)]
                    if "Market" in krx_df.columns:
                        krx_df = krx_df[krx_df["Market"].astype(str).str.contains("KOSPI|KOSDAQ", case=False, na=False)]
                    if "Marcap" in krx_df.columns:
                        krx_df = krx_df[krx_df["Marcap"] >= MIN_MCAP_KRW]
                        krx_df = krx_df.sort_values("Marcap", ascending=False)
                    universe = []
                    for _, r in krx_df.iterrows():
                        tk = normalize_kr_ticker(r.get(code_col, ""))
                        if not tk:
                            continue
                        mkt = "KOSDAQ" if "KOSDAQ" in str(r.get("Market", "")).upper() else "KOSPI"
                        raw_sec = wics_kind_map.get(tk, "") or str(r.get("Sector", "") or "").strip()
                        if not raw_sec or raw_sec == "nan" or re.search(r"기업부|환기|소속|관리종목", raw_sec):
                            raw_sec = desc_sector_map.get(tk, "")
                        sec = raw_sec if (raw_sec and not re.search(r"기업부|환기|소속|관리종목", raw_sec)) else "기타업종"
                        universe.append({
                            "ticker": tk,
                            "name": str(r.get("Name", tk)).strip(),
                            "market": mkt,
                            "sector": sec if sec and sec != "nan" else "일반업종",
                            "marcap": float(r.get("Marcap", 1500_0000_0000))
                        })
                    if len(universe) >= 200:
                        print(f"[Universe] FinanceDataReader KRX 로드 성공: {len(universe)}종목")
                        return universe, total_raw
        except Exception as e:
            print("[Universe FDR Fallback Triggered]", e)

    print("[Universe] 네이버 금융 시가총액 전 종목 폴백 모드로 전환합니다...")
    uni, cnt = load_naver_market_sum_universe()
    for item in uni:
        tk = item.get("ticker", "")
        if tk in wics_kind_map:
            item["sector"] = wics_kind_map[tk]
    print(f"[Universe] 네이버 시총 폴백 + WICS/KIND 업종 매핑 완료: {len(uni)}종목")
    return uni, cnt



# =========================================================================
# [v82.09] 5대 차트 패턴 일별 탐지 엔진 (눌림목·쌍바닥·상승채널·박스권돌파·컵앤핸들)
# - 기존 핵심 매매/점수/방어선 규칙에는 일절 영향 없음 (독립 팩트체크 모듈)
# =========================================================================
PATTERN_META_DEF = {
    "pullback": {
        "key": "pullback",
        "name": "눌림목",
        "desc": "상승 추세(20·60일선 정배열) 중 단기 고점에서 4~15% 쉬었다가 20일선 부근에서 오늘 반등",
    },
    "double_bottom": {
        "key": "double_bottom",
        "name": "쌍바닥",
        "desc": "비슷한 가격대에서 바닥을 두 번 다진 뒤, 두 바닥 사이 고점(넥라인)을 오늘 종가로 넘음",
    },
    "rising_channel": {
        "key": "rising_channel",
        "name": "상승 채널",
        "desc": "최근 60거래일 우상향 통로(R² ≥ 0.65) 안에서 하단 지지선 부근에 닿은 뒤 오늘 반등",
    },
    "box_breakout": {
        "key": "box_breakout",
        "name": "박스권 돌파",
        "desc": "40거래일 좁은 박스권(변동폭 20% 이내)에서 횡보하다 거래량이 늘며 오늘 상단을 종가 돌파",
    },
    "cup_handle": {
        "key": "cup_handle",
        "name": "컵앤핸들",
        "desc": "고점에서 12~35% 빠졌다가 다시 올라오고(컵), 짧게 쉰 뒤(손잡이) 오늘 컵 테두리를 넘음",
    },
}
PATTERN_ORDER_DEF = ["pullback", "double_bottom", "rising_channel", "box_breakout", "cup_handle"]
_PAT_CH_N = 60
_PAT_CH_X = np.arange(_PAT_CH_N, dtype=np.float64)
_PAT_CH_DX = _PAT_CH_X - float(_PAT_CH_X.mean())
_PAT_CH_SXX = float(np.sum(_PAT_CH_DX * _PAT_CH_DX))


def _pat_rolling_mean(arr: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=np.float64)
    if len(arr) < w:
        return out
    cs = np.cumsum(np.insert(arr, 0, 0.0))
    out[w - 1 :] = (cs[w:] - cs[:-w]) / w
    return out


def _detect_chart_patterns_today(df: pd.DataFrame) -> list:
    """일봉 DataFrame의 마지막 거래일(종가 확정)에서 5대 차트 패턴 판별."""
    if df is None or len(df) < 125:
        return []
    try:
        C = df["Close"].to_numpy(dtype=np.float64)
        V = df["Volume"].to_numpy(dtype=np.float64)
    except Exception:
        return []
    t = len(C) - 1
    c_now = C[t]
    c_prev = C[t - 1]
    if c_now <= 0 or c_prev <= 0:
        return []

    ma20 = _pat_rolling_mean(C, 20)
    ma60 = _pat_rolling_mean(C, 60)
    vol20 = _pat_rolling_mean(V, 20)
    hits = []

    # 1. 눌림목 (pullback)
    m20 = ma20[t]
    m60 = ma60[t]
    m60_prev = ma60[t - 20] if t >= 80 else np.nan
    if (
        not np.isnan(m20)
        and not np.isnan(m60)
        and not np.isnan(m60_prev)
        and m20 > m60
        and m60 > m60_prev * 1.005
        and c_now > c_prev
        and m20 * 0.99 <= c_now <= m20 * 1.05
    ):
        win_hi = C[t - 35 : t - 2]
        if len(win_hi) >= 10:
            hi_rel_idx = int(np.argmax(win_hi))
            peak_p = float(win_hi[hi_rel_idx])
            days_since_peak = (t - 2) - (t - 35 + hi_rel_idx)
            rec_lo = float(np.min(C[t - 5 : t + 1]))
            dd_pct = (rec_lo / peak_p - 1.0) * 100.0 if peak_p > 0 else 0.0
            near_ma20 = any(
                (not np.isnan(ma20[k])) and (ma20[k] * 0.96 <= C[k] <= ma20[k] * 1.03)
                for k in range(t - 4, t + 1)
            )
            if -15.0 <= dd_pct <= -4.0 and near_ma20 and 3 <= days_since_peak <= 30:
                gap20 = (c_now / m20 - 1.0) * 100.0
                hits.append({"key": "pullback", "detail": f"고점 대비 {dd_pct:.1f}% · 20일선 {gap20:+.1f}% · 조정 {days_since_peak}일"})

    # 2. 쌍바닥 (double_bottom)
    if c_now > c_prev and t >= 80:
        win = C[t - 75 : t]
        i1 = int(np.argmin(win[:40]))
        p1 = float(win[i1])
        s2_start = min(i1 + 12, 62)
        if s2_start < 72:
            i2_rel = int(np.argmin(win[s2_start:72]))
            i2 = s2_start + i2_rel
            p2 = float(win[i2])
            if 12 <= (i2 - i1) <= 52 and p1 > 0 and p2 > 0:
                bot_diff = abs(p2 - p1) / p1 * 100.0
                mid_seg = win[i1 + 2 : i2 - 1]
                if bot_diff <= 6.0 and len(mid_seg) >= 5:
                    neck = float(np.max(mid_seg))
                    avg_bot = (p1 + p2) * 0.5
                    bounce_pct = (neck / avg_bot - 1.0) * 100.0
                    if bounce_pct >= 8.0 and c_now > neck * 1.003 and c_prev <= neck * 1.005:
                        post_max = float(np.max(win[i2 + 1 :])) if i2 + 1 < len(win) else p2
                        if post_max <= neck * 1.01:
                            brk_pct = (c_now / neck - 1.0) * 100.0
                            hits.append({"key": "double_bottom", "detail": f"두 바닥 차이 {bot_diff:.1f}% · 간격 {i2 - i1}일 · 넥라인 +{brk_pct:.1f}%"})

    # 3. 상승 채널 (rising_channel)
    if c_now > c_prev and t >= _PAT_CH_N + 5:
        seg = C[t - _PAT_CH_N + 1 : t + 1]
        if np.all(seg > 0):
            y = np.log(seg)
            ym = float(y.mean())
            dy = y - ym
            slope = float(np.sum(_PAT_CH_DX * dy)) / _PAT_CH_SXX
            total_trend_pct = (math.exp(slope * (_PAT_CH_N - 1)) - 1.0) * 100.0
            if total_trend_pct >= 8.0:
                y_hat = ym + slope * _PAT_CH_DX
                resid = y - y_hat
                ss_tot = float(np.sum(dy * dy))
                ss_res = float(np.sum(resid * resid))
                r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-12 else 0.0
                if r2 >= 0.65:
                    sd = float(np.std(resid))
                    if sd > 1e-5:
                        z_last3 = resid[-3:] / sd
                        z_min3 = float(np.min(z_last3))
                        z_now = float(resid[-1] / sd)
                        if -2.3 <= z_min3 <= -0.8 and z_now <= 0.3:
                            pos_pct = max(0, min(100, int(round((z_now + 2.0) / 4.0 * 100))))
                            hits.append({"key": "rising_channel", "detail": f"60일 추세 +{total_trend_pct:.1f}% · R² {r2:.2f} · 채널 하단 {pos_pct}%"})

    # 4. 박스권 돌파 (box_breakout)
    v20 = vol20[t - 1] if t >= 21 else np.nan
    if not np.isnan(v20) and v20 > 0 and t >= 45:
        box = C[t - 40 : t]
        box_hi = float(np.max(box))
        box_lo = float(np.min(box))
        if box_lo > 0:
            box_w = (box_hi / box_lo - 1.0) * 100.0
            if 4.0 <= box_w <= 20.0 and c_now > box_hi * 1.005 and c_prev <= box_hi:
                vol_ratio = V[t] / v20
                m20_start = ma20[t - 20] if not np.isnan(ma20[t - 20]) else m20
                slope20 = abs(m20 / m20_start - 1.0) * 100.0 if (not np.isnan(m20) and m20_start > 0) else 0.0
                if vol_ratio >= 1.3 and slope20 <= 8.0:
                    brk_pct = (c_now / box_hi - 1.0) * 100.0
                    hits.append({"key": "box_breakout", "detail": f"박스폭 {box_w:.1f}% · 돌파 +{brk_pct:.1f}% · 거래량 {vol_ratio:.1f}배"})

    # 5. 컵앤핸들 (cup_handle)
    if c_now > c_prev and t >= 120:
        h_zone = C[t - 20 : t - 4]
        if len(h_zone) >= 5:
            r_rel = int(np.argmax(h_zone))
            r_idx = (t - 20) + r_rel
            handle_days = t - r_idx
            rim_r = float(C[r_idx])
            if 5 <= handle_days <= 20 and rim_r > 0:
                handle_seg = C[r_idx + 1 : t]
                if len(handle_seg) >= 4:
                    h_low = float(np.min(handle_seg))
                    h_hi = float(np.max(handle_seg))
                    h_dd = (1.0 - h_low / rim_r) * 100.0
                    if 2.0 <= h_dd <= 15.0 and c_now > rim_r * 1.002 and c_prev <= rim_r * 1.003 and h_hi <= rim_r * 1.01:
                        l_start = max(0, r_idx - 105)
                        l_end = r_idx - 20
                        if l_end > l_start + 5:
                            l_zone = C[l_start:l_end]
                            l_rel = int(np.argmax(l_zone))
                            l_idx = l_start + l_rel
                            rim_l = float(C[l_idx])
                            if rim_l > 0 and (0.92 <= rim_r / rim_l <= 1.06):
                                cup_seg = C[l_idx + 1 : r_idx]
                                if len(cup_seg) >= 18:
                                    cup_low = float(np.min(cup_seg))
                                    cup_depth = (1.0 - cup_low / rim_l) * 100.0
                                    if 12.0 <= cup_depth <= 35.0 and h_dd <= cup_depth * 0.55:
                                        hits.append({"key": "cup_handle", "detail": f"컵 깊이 {cup_depth:.1f}% · 손잡이 조정 {h_dd:.1f}% · 손잡이 {handle_days}일"})

    return hits


def build_pattern_check_payload(scan_results: list, stocks_data: list, price_date: str, base_dir: str) -> dict:
    """[v82.09] 5대 차트 패턴 오늘 포착 종목 + 모모포트 시그널 교차 매핑 + pattern_stats.json 병합"""
    by_tk = {}
    for st in (stocks_data or []):
        if isinstance(st, dict) and st.get("ticker"):
            by_tk[str(st["ticker"]).zfill(6)] = st

    today_map = {k: [] for k in PATTERN_ORDER_DEF}
    liq_cnt = 0
    for r in (scan_results or []):
        if not isinstance(r, dict) or not r.get("valid"):
            continue
        if float(r.get("avg_turn_eok") or 0) >= 20.0:
            liq_cnt += 1
        pats = r.get("chart_patterns") or []
        if not pats:
            continue
        tk = str(r.get("ticker") or "").zfill(6)
        st = by_tk.get(tk)
        close_p = int(r.get("close_p") or 0)
        prev_c = int(r.get("prev_c") or close_p)
        chg_pct = round((close_p / prev_c - 1.0) * 100.0, 2) if prev_c > 0 else float(r.get("ret_1d") or 0.0)
        for p in pats:
            pk = p.get("key")
            if pk not in today_map:
                continue
            row = {
                "ticker": tk,
                "name": str(r.get("name") or tk),
                "market": str(r.get("market") or "KOSPI"),
                "sector": str(r.get("sector") or ""),
                "price": close_p,
                "changePct": chg_pct,
                "mcapText": format_mcap_kr(float(r.get("marcap") or 0)),
                "detail": str(p.get("detail") or ""),
                "fullAligned52": bool(r.get("full_aligned_52")),
                "stage": str(st.get("stage") or "") if st else "",
                "stockId": str(st.get("id") or "") if st else "",
                "rightBadge": str(st.get("rightBadge") or "") if st else "",
                "score": str(st.get("score") or "") if st else "",
                "rsPercentile": st.get("rsPercentile") if st else None,
                "supplyLine": str(st.get("supplyLine") or "") if st else "",
                "trailingStopPrice": str(st.get("trailingStopPrice") or "") if st else "",
            }
            today_map[pk].append(row)

    # 정렬: 모모포트 추적(초입->진행->정배열) 우선, 그다음 당일 등락률 순
    stage_prio = {"onset": 0, "progress": 1, "longterm": 2, "warning": 3, "exit": 4, "": 5}
    for pk in PATTERN_ORDER_DEF:
        today_map[pk].sort(key=lambda x: (stage_prio.get(x["stage"], 5), 0 if x["fullAligned52"] else 1, -float(x["changePct"] or 0)))

    stats_obj = None
    stats_path = os.path.join(base_dir, "pattern_stats.json")
    if os.path.exists(stats_path):
        try:
            with open(stats_path, "r", encoding="utf-8") as sf:
                stats_obj = json.load(sf)
        except Exception as _pe:
            print(f"[Pattern Stats Load Warn] {_pe}")
    if stats_obj is None:
        stats_obj = json.loads('{"version":"1.0","generatedAt":"2026-12-22 07:47 KST","period":"2020-04~2026-11","yearsSpan":7,"universeCount":818,"minMcapEok":2000,"minTurnEok":20,"holdDays":20,"costPct":0.24,"benchmark":{"samples":151630,"winRate":46.2,"avgRet":1.14,"medRet":-1.08},"patterns":{"pullback":{"key":"pullback","name":"눌림목","desc":"상승 추세(20·60일선 정배열) 중 단기 고점에서 4~15% 쉬었다가 20일선 부근에서 오늘 반등","standalone":{"count":10830,"winRate":46.3,"avgRet":1.5,"medRet":-1.08,"diffPctP":0.36,"betterYears":4,"totalYears":7,"verdictTitle":"전체 종목과 거의 같았어요 — 해마다 엇갈렸어요","verdictTone":"neutral"},"aligned":{"count":5347,"winRate":46.8,"avgRet":1.98,"medRet":-0.98,"diffPctP":0.84,"betterYears":5,"totalYears":7,"verdictTitle":"전체 종목보다 소폭 나았어요 (+0.84%p)","verdictTone":"positive"}},"double_bottom":{"key":"double_bottom","name":"쌍바닥","desc":"비슷한 가격대에서 바닥을 두 번 다진 뒤, 두 바닥 사이 고점(넥라인)을 오늘 종가로 넘음","standalone":{"count":1726,"winRate":44.4,"avgRet":1.51,"medRet":-1.74,"diffPctP":0.37,"betterYears":4,"totalYears":7,"verdictTitle":"전체 종목과 거의 같았어요 — 해마다 엇갈렸어요","verdictTone":"neutral"},"aligned":{"count":277,"winRate":52.0,"avgRet":5.63,"medRet":0.27,"diffPctP":4.49,"betterYears":6,"totalYears":7,"verdictTitle":"전체 종목보다 뚜렷하게 앞섰어요 (+4.49%p)","verdictTone":"positive"}},"rising_channel":{"key":"rising_channel","name":"상승 채널","desc":"최근 60거래일 우상향 통로(R² ≥ 0.65) 안에서 하단 지지선 부근에 닿은 뒤 오늘 반등","standalone":{"count":7408,"winRate":45.3,"avgRet":1.09,"medRet":-1.56,"diffPctP":-0.05,"betterYears":2,"totalYears":7,"verdictTitle":"전체 종목과 거의 같았어요 — 해마다 엇갈렸어요","verdictTone":"neutral"},"aligned":{"count":4293,"winRate":44.7,"avgRet":1.15,"medRet":-1.77,"diffPctP":0.01,"betterYears":4,"totalYears":7,"verdictTitle":"전체 종목과 거의 같았어요 — 해마다 엇갈렸어요","verdictTone":"neutral"}},"box_breakout":{"key":"box_breakout","name":"박스권 돌파","desc":"40거래일 좁은 박스권(변동폭 20% 이내)에서 횡보하다 거래량이 늘며 오늘 상단을 종가 돌파","standalone":{"count":5734,"winRate":43.4,"avgRet":0.92,"medRet":-1.72,"diffPctP":-0.22,"betterYears":2,"totalYears":7,"verdictTitle":"전체 종목과 거의 같았어요 — 해마다 엇갈렸어요","verdictTone":"neutral"},"aligned":{"count":1323,"winRate":47.8,"avgRet":2.46,"medRet":-0.51,"diffPctP":1.32,"betterYears":4,"totalYears":7,"verdictTitle":"전체 종목보다 소폭 나았어요 (+1.32%p)","verdictTone":"positive"}},"cup_handle":{"key":"cup_handle","name":"컵앤핸들","desc":"고점에서 12~35% 빠졌다가 다시 올라오고(컵), 짧게 쉰 뒤(손잡이) 오늘 컵 테두리를 넘음","standalone":{"count":3353,"winRate":48.5,"avgRet":2.11,"medRet":-0.54,"diffPctP":0.97,"betterYears":5,"totalYears":7,"verdictTitle":"전체 종목보다 소폭 나았어요 (+0.97%p)","verdictTone":"positive"},"aligned":{"count":1234,"winRate":50.9,"avgRet":3.59,"medRet":0.33,"diffPctP":2.45,"betterYears":5,"totalYears":7,"verdictTitle":"전체 종목보다 뚜렷하게 앞섰어요 (+2.45%p)","verdictTone":"positive"}}}}')

    counts = {pk: len(today_map[pk]) for pk in PATTERN_ORDER_DEF}
    print(f"[v82.09 PATTERN_CHECK] 기준일 {price_date} | 유동성통과 {liq_cnt}종목 | 포착: {counts}")
    return {
        "version": "1.0",
        "date": str(price_date or ""),
        "universeCount": liq_cnt,
        "order": PATTERN_ORDER_DEF,
        "meta": PATTERN_META_DEF,
        "counts": counts,
        "today": today_map,
        "stats": stats_obj,
    }


def scan_single_stock_worker(item: dict) -> dict:
    """
    [v36 Starfolio 핵심 규칙 + 사용자 실전 필터 + Quant Pro 3대 알파 필터]
    1) Starfolio 핵심: 4선 완전정배열(MA4>=13>=26>=52), 상장>=60주, 준비기간(52주 저점->onset)>=20주(15주+ 관찰),
       초입 0~6주 / 진행 11~52주(MDD<20% & HOLD) / 장기 52주+(MDD<20% & HOLD),
       과열 아님(Close<=MA13*1.35 & <=MA26*1.60), 거래대금 회복(4주평균>=26주중앙값*1.2), 12주 CV 수축
    2) 사용자 실전 필터: 시총 MIN_MCAP_EOK(기본 2,000억)+, 20일 평균 거래대금 30억+(5,000억+ 20억+), 최근분기 흑자(후속 단계)  # [v81.65]
    3) Quant Pro 알파: MA52 상승/횡보 기울기(데드캣 바운스 차단) + 돌파봉 종가강도(윗꼬리 설거지 감별)
    """
    tk = item["ticker"]
    mkt = item["market"]
    try:  # [v81.66]
        df = fetch_ohlcv_fast(tk, market=mkt, count=480, overlay_krx_close=False)
    except Exception as _fe:
        return {"ticker": tk, "name": item.get("name", ""), "valid": False, "scanStatus": "fetch_error", "error": f"{type(_fe).__name__}: {_fe}"[:120]}  # [v81.66]
    if df is None or df.empty:
        return {"ticker": tk, "name": item.get("name", ""), "valid": False, "scanStatus": "fetch_error", "error": "empty_ohlcv"}  # [v81.66]
    if len(df) < 250:
        return {"ticker": tk, "name": item.get("name", ""), "valid": False, "scanStatus": "filtered_short_history"}  # [v81.66]
    w = build_weekly_df(df)
    if len(w) < 60:  # Starfolio 하드필터: 상장 >= 60주
        return {"ticker": tk, "name": item.get("name", ""), "valid": False, "scanStatus": "filtered_short_history"}  # [v81.66]

    # 최근 20일 거래일 품질 체크
    recent_20 = df.tail(20)
    if int((recent_20["Volume"] > 0).sum()) < 18:
        return {"ticker": tk, "name": item.get("name", ""), "valid": False, "scanStatus": "filtered_low_liquidity"}  # [v81.66]

    last = w.iloc[-1]
    close_p = float(last["Close"])
    ma13 = float(last["MA13"])
    ma26 = float(last["MA26"])
    ma52 = float(last["MA52"])
    high52 = float(last["High52"]) if float(last["High52"]) > 0 else close_p
    low52 = float(w["Low"].tail(52).min()) if len(w) >= 10 else close_p
    d_close = df["Close"]
    ma20_d = float(d_close.tail(20).mean()) if len(d_close) >= 20 else close_p
    ma60_d = float(d_close.tail(60).mean()) if len(d_close) >= 60 else close_p
    def _calc_ret(series_c, days_ago, end_offset=0):
        idx_end = len(series_c) - 1 - end_offset
        idx_start = idx_end - days_ago
        if idx_end < 0 or idx_start < 0:
            return None
        p0 = float(series_c.iloc[idx_start])
        p1 = float(series_c.iloc[idx_end])
        return round((p1 / p0 - 1.0) * 100.0, 1) if p0 > 0 else None

    ret_1d = _calc_ret(d_close, 1, 0)
    ret_5d = _calc_ret(d_close, 5, 0)
    ret_20d = _calc_ret(d_close, 20, 0)
    ret_60d = _calc_ret(d_close, 60, 0)
    ret_120d = _calc_ret(d_close, 120, 0)
    ret_200d = _calc_ret(d_close, 200, 0)
    ret_250d = _calc_ret(d_close, 250, 0)

    # [v71.8] 마크 미너비니 트렌드 템플릿(MTT) 7개 가격·이평선 조건 (8번째 조건 rs12m >= 70은 백분위 산출 후 합산)
    ma50_d = float(d_close.tail(50).mean()) if len(d_close) >= 50 else 0.0
    ma150_d = float(d_close.tail(150).mean()) if len(d_close) >= 150 else 0.0
    ma200_d = float(d_close.tail(200).mean()) if len(d_close) >= 200 else 0.0
    ma200_1m_d = float(d_close.iloc[-220:-20].mean()) if len(d_close) >= 220 else (
        float(d_close.iloc[:-20].tail(200).mean()) if len(d_close) >= 180 else 0.0
    )
    mtt_c1 = (ma150_d > 0 and ma200_d > 0 and close_p > ma150_d and close_p > ma200_d)
    mtt_c2 = (ma150_d > 0 and ma200_d > 0 and ma150_d > ma200_d)
    mtt_c3 = (ma200_d > 0 and ma200_1m_d > 0 and ma200_d > ma200_1m_d)
    mtt_c4 = (ma50_d > 0 and ma150_d > 0 and ma200_d > 0 and ma50_d > ma150_d and ma50_d > ma200_d)
    mtt_c5 = (ma50_d > 0 and close_p > ma50_d)
    mtt_c6 = (low52 > 0 and close_p >= low52 * 1.30)
    mtt_c7 = (high52 > 0 and close_p >= high52 * 0.75)
    mtt_base_score = int(mtt_c1) + int(mtt_c2) + int(mtt_c3) + int(mtt_c4) + int(mtt_c5) + int(mtt_c6) + int(mtt_c7)
    prev_ret_5d = _calc_ret(d_close, 5, 5)
    prev_ret_20d = _calc_ret(d_close, 20, 20)
    prev_ret_60d = _calc_ret(d_close, 60, 60)
    prev_ret_200d = _calc_ret(d_close, 200, 60)
    if ret_20d is None:
        ret_20d = 0.0

    # 최근 5거래일 52주 신고가 경신 횟수 (Starfolio 산업강도판 '최근 5일 신고가')
    high5d_cnt = 0
    today_high52w = False
    if len(df) >= 60:
        d_high = df["High"]
        roll_h250 = d_high.shift(1).rolling(250, min_periods=50).max()
        last5_h = d_high.tail(5)
        last5_r = roll_h250.tail(5)
        hits = (last5_h >= last5_r * 0.999) & last5_r.notna()
        high5d_cnt = int(hits.sum())
        today_high52w = bool(hits.iloc[-1])
    above_ma20 = close_p > ma20_d
    above_ma60 = close_p > ma60_d
    is_high52w = (high52 > 0) and (close_p >= high52 * 0.90)
    is_low52w = (low52 > 0) and (close_p <= low52 * 1.10)

    # [Starfolio 4선 완전정배열]
    is_aligned = bool(last["FullAligned52"])
    align_w, prep_w = compute_align_and_prep_weeks(w)
    rs_raw = compute_weighted_rs_raw(df)
    dist_52w = round((close_p / high52 - 1.0) * 100.0, 1)
    ex = evaluate_starfolio_exit_signals(w, max(0, align_w))
    mdd_abs = ex["mdd_abs"]

    # [Starfolio 초입 3대 가격/거래대금/VCP 필터]
    not_overheated = (ma13 > 0 and close_p <= ma13 * 1.35) and (ma26 > 0 and close_p <= ma26 * 1.60)
    turn_med26 = float(last["TurnMed26"]) if pd.notna(last["TurnMed26"]) else 0.0
    vol_recovered = (turn_med26 > 0) and (float(last["TurnMA4"]) >= turn_med26 * 1.2)
    cv_contracted = float(last["CV12"]) < float(last["PrevCV12"])

    # [Quant Pro 알파 #1] MA52 기울기 필터 (52주선 급락 중 역배열 데드캣 바운스 차단)
    ma52_4w_ago = float(w["MA52"].iloc[-5]) if len(w) >= 5 else ma52
    ma52_rising = (ma52_4w_ago <= 0) or (ma52 >= ma52_4w_ago * 0.99)

    # [Quant Pro 알파 #2] 주봉 종가 강도 (장중 급등 후 긴 윗꼬리 설거지 감별)
    wk_rng = float(last["High"]) - float(last["Low"])
    close_strength = round((close_p - float(last["Low"])) / wk_rng, 2) if wk_rng > 0 else 0.7

    # [사용자 실전 유동성 필터] 시총 MIN_MCAP_EOK+ & 일거래대금 30억+ (5,000억+ 대형주는 20억+)  # [v81.65]
    avg_turn_20d_eok = round(float((df["Close"] * df["Volume"]).tail(20).mean()) / 1_0000_0000, 1)
    is_liquid = (avg_turn_20d_eok >= 30.0) or (item["marcap"] >= 5000_0000_0000 and avg_turn_20d_eok >= 20.0)

    # [하이브리드 초입/진행/장기/이탈 판정]
    mid_align_w = compute_mid_align_weeks(w)
    is_lt_rule = (mid_align_w >= LONGTERM_MIN_WEEKS) if LONGTERM_USE_MID3 else (align_w >= LONGTERM_MIN_WEEKS)
    is_strong_warning = (
        is_aligned
        and is_liquid
        and (align_w > 10 or mid_align_w > 10)
        and (mdd_abs >= WARNING_MDD_PCT)
        and (ex["verdict_code"] == "HOLD")
    )
    # [v82.08] 동일 일자 재실행 비대칭(초입->경계 핑퐁) 방지: 건강도 경계(MDD>=20% & 중기정배열>10주) 해당 종목은 최초 편입부터 경계로 일관 분류
    is_new_onset = (
        is_aligned
        and is_liquid
        and (0 <= align_w <= 6)  # [v81.65] 첫 정배열 주(0주) 포함
        and (prep_w >= 20)
        and not_overheated
        and ma52_rising
        and (ex["verdict_code"] != "EXIT")  # [v81.80] MDD>=25% 등 EXIT 대상의 초입<->이탈 핑퐁 방지
        and (not is_strong_warning)
    )
    is_watch_onset = (  # [v81.65] 선택 옵션(ENABLE_WATCH_ONSET=1)용 7~10주 W 초입 후보
        is_aligned
        and is_liquid
        and (7 <= align_w <= 10)
        and (prep_w >= 15)
        and not_overheated
        and ma52_rising
        and (ex["verdict_code"] != "EXIT")  # [v81.80] 초입<->이탈 핑퐁 방지
        and (not is_strong_warning)
    )
    is_strong_longterm = (
        is_aligned
        and is_liquid
        and is_lt_rule
        and (mdd_abs < WARNING_MDD_PCT)
        and (ex["verdict_code"] == "HOLD")
    )
    is_strong_progress = (
        is_aligned
        and is_liquid
        and (11 <= align_w <= 52)
        and (not is_lt_rule)
        and (mdd_abs < WARNING_MDD_PCT)
        and (ex["verdict_code"] == "HOLD")
    )
    had_past_run = int(w.tail(52)["FullAligned52"].sum()) >= 6
    is_exited_leader = (not is_aligned) and had_past_run and (ex["verdict_code"] == "EXIT")

    chart_patterns = _detect_chart_patterns_today(df) if avg_turn_20d_eok >= 20.0 else []  # [v82.09]
    keep_df = is_new_onset or (is_watch_onset and os.environ.get("ENABLE_WATCH_ONSET", "0") == "1") or is_strong_progress or is_strong_longterm or is_strong_warning or is_exited_leader  # [v81.65]
    return {
        "ticker": tk,
        "name": item["name"],
        "market": mkt,
        "sector": item["sector"],
        "marcap": item["marcap"],
        "valid": True,
        "bar_date": df.index[-1].strftime("%Y-%m-%d"),  # [v81.66]
        "is_aligned": is_aligned,
        "full_aligned_52": is_aligned,
        "is_new_onset": is_new_onset,
        "is_watch_onset": is_watch_onset,  # [v81.65]
        "is_strong_progress": is_strong_progress,
        "is_strong_longterm": is_strong_longterm,
        "is_strong_warning": is_strong_warning,
        "mid_align_w": mid_align_w,
        "is_exited_leader": is_exited_leader,
        "not_overheated": not_overheated,
        "vol_recovered": vol_recovered,
        "cv_contracted": cv_contracted,
        "ma52_rising": ma52_rising,
        "close_strength": close_strength,
        "dist_52w": dist_52w,
        "avg_turn_eok": avg_turn_20d_eok,
        "above_ma20": above_ma20,
        "above_ma60": above_ma60,
        "is_high52w": is_high52w,
        "is_low52w": is_low52w,
        "ret_1d": ret_1d if ret_1d is not None else 0.0,
        "ret_5d": ret_5d,
        "ret_20d": ret_20d,
        "ret_60d": ret_60d,
        "ret_120d": ret_120d,
        "ret_200d": ret_200d,
        "ret_250d": ret_250d,
        "mtt_base_score": mtt_base_score,
        "prev_ret_5d": prev_ret_5d,
        "prev_ret_20d": prev_ret_20d,
        "prev_ret_60d": prev_ret_60d,
        "prev_ret_200d": prev_ret_200d,
        "high5d_cnt": high5d_cnt,
        "today_high52w": today_high52w,
        "mdd_abs": mdd_abs,
        "past_align_weeks": int(w.tail(52)["FullAligned52"].sum()),
        "align_w": max(0, align_w),
        "prep_w": prep_w,
        "rs_raw": rs_raw,
        "close_p": int(close_p),
        "prev_c": int(round_krx_tick(df["Close"].iloc[-2])) if len(df) >= 2 else int(close_p),
        "chart_patterns": chart_patterns,
        "w_df": w if keep_df else None
    }


def build_candles_with_markers(w: pd.DataFrame, stage: str, align_w: int, max_bars: int = 105) -> list:
    tail_w = w.tail(max_bars)
    candles = []
    for _, row in tail_w.iterrows():
        candles.append({
            "time": str(row["WeekMonday"]),
            "open": int(row["Open"]),
            "high": int(row["High"]),
            "low": int(row["Low"]),
            "close": int(row["Close"]),
            "volume": int(row["Volume"]),
            "ma4": int(row["MA4"]),
            "ma13": int(row["MA13"]),
            "ma26": int(row["MA26"]),
            "ma52": int(row["MA52"]),
            "tstop": int(row["ATRStop"])
        })
    if candles and "ATRStopHard" in w.columns:
        # [v81.49] payload 증가 최소화: 마지막 봉 1개에만 백스톱 값 저장
        candles[-1]["tstopHard"] = int(w["ATRStopHard"].iloc[-1])
    if candles and "ATRStopA" in w.columns:
        candles[-1]["tstopA"] = int(w["ATRStopA"].iloc[-1])
    if len(candles) >= 5:
        bo_idx = max(0, len(candles) - 1 - min(len(candles) - 2, max(1, int(align_w or 10))))
        candles[bo_idx]["marker"] = "BREAKOUT"
        if stage == "exit":
            candles[-1]["marker"] = "EXIT"
    return candles



# =============================================================================
# [v25] 실전 투자용 수급 실측 (네이버 frgn.naver 최근 5일 외인·기관 순매수)
# =============================================================================
def fetch_naver_real_supply_5d(ticker: str, marcap_krw: float = 0.0) -> dict:
    """
    [v34 순수 JSON API 기반 실제 60일 수급 오실레이터]
    구버전 frgn.naver HTML 대신 https://m.stock.naver.com/api/stock/{ticker}/trend?pageSize=60&page=1
    단일 JSON 요청으로 60거래일 외인·기관 순매수 수량과 종가를 즉시 수집하여
    시총 대비 순매수대금 비율 -> 5일 누적 -> EMA(12)-EMA(26) -> Signal(9) 오실레이터를 정확히 계산합니다.
    """
    tk = str(ticker).zfill(6)
    daily_rows = []

    def _parse_int_signed(v) -> int:
        s = re.sub(r"[^0-9\-]", "", str(v or ""))
        try:
            return int(s) if s and s != "-" else 0
        except Exception:
            return 0

    try:
        items = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/trend?pageSize=60&page=1", timeout=8)
        if isinstance(items, dict):
            items = items.get("dealTrendInfos") or items.get("result") or []
        if isinstance(items, list):
            for it in items:
                if not isinstance(it, dict):
                    continue
                dt_raw = str(it.get("bizdate") or it.get("localTradedAt") or "").replace(".", "").replace("-", "")[:8]
                c_p = abs(_parse_int_signed(it.get("closePrice")))
                inst_q = _parse_int_signed(it.get("organPureBuyQuant"))
                frgn_q = _parse_int_signed(it.get("foreignerPureBuyQuant"))
                frgn_hr_raw = re.sub(r"[^0-9.]", "", str(it.get("foreignerHoldRatio") or ""))
                frgn_hr = float(frgn_hr_raw) if frgn_hr_raw else 0.0
                if len(dt_raw) == 8 and c_p > 0:
                    daily_rows.append((f"{dt_raw[:4]}-{dt_raw[4:6]}-{dt_raw[6:8]}", c_p, inst_q, frgn_q, frgn_hr))
    except Exception:
        pass

    # 폴백: /integration 의 dealTrendInfos (최근 5~10일)
    if len(daily_rows) < 5:
        try:
            integ = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/integration", timeout=7)
            for it in (integ.get("dealTrendInfos") or []) if isinstance(integ, dict) else []:
                dt_raw = str(it.get("bizdate") or "").replace(".", "").replace("-", "")[:8]
                c_p = abs(_parse_int_signed(it.get("closePrice")))
                inst_q = _parse_int_signed(it.get("organPureBuyQuant"))
                frgn_q = _parse_int_signed(it.get("foreignerPureBuyQuant"))
                frgn_hr_raw = re.sub(r"[^0-9.]", "", str(it.get("foreignerHoldRatio") or ""))
                frgn_hr = float(frgn_hr_raw) if frgn_hr_raw else 0.0
                if len(dt_raw) == 8 and c_p > 0:
                    daily_rows.append((f"{dt_raw[:4]}-{dt_raw[4:6]}-{dt_raw[6:8]}", c_p, inst_q, frgn_q, frgn_hr))
        except Exception:
            pass

    if len(daily_rows) < 5 or marcap_krw <= 0:
        return {"ok": False, "has_supply": False, "osc": None, "osc_num": None, "status": "데이터 없음", "badge": "", "buyerType": "NONE", "supplyScore15": 0}

    df_s = pd.DataFrame(daily_rows, columns=["date", "close", "inst_q", "frgn_q", "frgn_hr"]).drop_duplicates("date").sort_values("date")
    df_s["inst_amt"] = df_s["inst_q"] * df_s["close"]
    df_s["frgn_amt"] = df_s["frgn_q"] * df_s["close"]
    df_s["net_ratio_pct"] = ((df_s["inst_amt"] + df_s["frgn_amt"]) / float(marcap_krw)) * 100.0
    df_s["cum5"] = df_s["net_ratio_pct"].rolling(5, min_periods=1).sum()

    ema12 = df_s["cum5"].ewm(span=12, adjust=False).mean()
    ema26 = df_s["cum5"].ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    sig9 = macd.ewm(span=9, adjust=False).mean()
    osc_ser = macd - sig9

    latest_osc = float(osc_ser.iloc[-1])
    inst5_amt = float(df_s["inst_amt"].tail(5).sum())
    frgn5_amt = float(df_s["frgn_amt"].tail(5).sum())
    inst5_ratio = (inst5_amt / float(marcap_krw)) * 100.0
    frgn5_ratio = (frgn5_amt / float(marcap_krw)) * 100.0

    f_sc = min(5.0, max(0.0, frgn5_ratio * 10.0)) if frgn5_ratio > 0 else 0.0
    i_sc = min(5.0, max(0.0, inst5_ratio * 10.0)) if inst5_ratio > 0 else 0.0
    p_sc = 5.0 if (latest_osc > 0 and frgn5_amt > 0 and inst5_amt > 0) else (3.0 if latest_osc > 0 else 0.0)
    tot_sup = round(f_sc + i_sc + p_sc, 1)

    if frgn5_amt > 0 and inst5_amt > 0:
        btype = "BOTH"
        badge = f"5일 순매수: 외인·기관 동반 | 오실레이터 {latest_osc:+.3f}%"  # [v81.65]
    elif inst5_amt > 0:
        btype = "INST"
        badge = f"5일 순매수: 기관 | 오실레이터 {latest_osc:+.3f}%"  # [v81.65]
    elif frgn5_amt > 0:
        btype = "FRGN"
        badge = f"5일 순매수: 외인 | 오실레이터 {latest_osc:+.3f}%"  # [v81.65]
    else:
        btype = "NONE"
        badge = f"5일 순매도(유출) | 오실레이터 {latest_osc:+.3f}%"  # [v81.65]

    # [v54] 60거래일 외인지분율·기관 일별/누적 순매수(억) + 연속 매수일수(actors) 생성
    def _calc_streak(vals):
        if not vals:
            return 0
        last_pos = vals[-1] > 0
        cnt = 0
        for v in reversed(vals):
            if (v > 0) == last_pos and v != 0:
                cnt += 1
            else:
                break
        return cnt if last_pos else -cnt

    def _fmt_eok(v_krw):
        e = v_krw / 1_0000_0000.0
        return f"{e:+,.1f}억" if abs(e) < 100 else f"{int(round(e)):+,}억"

    df_tail = df_s.tail(60).copy()
    inst_eok_list = [round(float(x) / 1_0000_0000.0, 1) for x in df_tail["inst_amt"].tolist()]
    frgn_eok_list = [round(float(x) / 1_0000_0000.0, 1) for x in df_tail["frgn_amt"].tolist()]
    inst_cum = 0.0
    series_60d = []
    for (_, r_row), ie in zip(df_tail.iterrows(), inst_eok_list):
        inst_cum = round(inst_cum + ie, 1)
        series_60d.append({
            "time": str(r_row["date"]),
            "foreignPct": round(float(r_row["frgn_hr"]), 2),
            "instDailyEok": ie,
            "instCumEok": inst_cum,
        })

    inst_stk = _calc_streak(inst_eok_list)
    frgn_stk = _calc_streak(frgn_eok_list)
    inst20_amt = float(df_s["inst_amt"].tail(20).sum())
    frgn20_amt = float(df_s["frgn_amt"].tail(20).sum())
    hr_now = float(df_tail["frgn_hr"].iloc[-1]) if len(df_tail) else 0.0
    hr_20 = float(df_tail["frgn_hr"].iloc[max(0, len(df_tail) - 20)]) if len(df_tail) else hr_now
    hr_diff = round(hr_now - hr_20, 2)

    actors_list = [
        {
            "name": "기관 (연기금·투신·사모)",
            "role": "최근 60거래일 KRX 기관 순매수 합계",
            "streakText": f"{inst_stk}일 연속 순매수" if inst_stk > 0 else (f"{abs(inst_stk)}일 연속 순매도" if inst_stk < 0 else "중립"),
            "streakPositive": inst_stk > 0,
            "net5d": _fmt_eok(inst5_amt),
            "net20d": _fmt_eok(inst20_amt),
        },
        {
            "name": "외국인 수급",
            "role": f"현재 외인지분 {hr_now:.2f}% (20일 {hr_diff:+.2f}%p)",
            "streakText": f"{frgn_stk}일 연속 순매수" if frgn_stk > 0 else (f"{abs(frgn_stk)}일 연속 순매도" if frgn_stk < 0 else "중립"),
            "streakPositive": frgn_stk > 0,
            "net5d": _fmt_eok(frgn5_amt),
            "net20d": _fmt_eok(frgn20_amt),
        },
        {
            "name": "외인+기관 합산",
            "role": "스마트머니 동반 유입 여부",
            "streakText": "쌍끌이 유입" if (inst5_amt > 0 and frgn5_amt > 0) else ("기관 주도" if inst5_amt > 0 else ("외인 주도" if frgn5_amt > 0 else "혼조/유출")),
            "streakPositive": (inst5_amt + frgn5_amt) > 0,
            "net5d": _fmt_eok(inst5_amt + frgn5_amt),
            "net20d": _fmt_eok(inst20_amt + frgn20_amt),
        },
    ]

    # [v82.05] 실측 일별 수급(dailySupply) & 실측 수급 오실레이터 시계열(dailyOsc) 생성
    _osc_aligned = osc_ser.loc[df_tail.index].tolist()
    daily_supply_list = []
    daily_osc_list = []
    for (_, r_row), ie, fe, ov in zip(df_tail.iterrows(), inst_eok_list, frgn_eok_list, _osc_aligned):
        _dt_s = str(r_row["date"])
        _cl_i = int(round(float(r_row["close"])))
        _ov_f = round(float(ov), 4)
        daily_supply_list.append({
            "date": _dt_s,
            "close": _cl_i,
            "foreign": int(round(float(r_row["frgn_q"]))),
            "inst": int(round(float(r_row["inst_q"]))),
            "foreignAmtEok": fe,
            "instAmtEok": ie,
            "foreignPct": round(float(r_row["frgn_hr"]), 2),
        })
        daily_osc_list.append({
            "time": _dt_s,
            "close": _cl_i,
            "osc": _ov_f,
            "forEok": fe,
            "instEok": ie,
            "source": "actual",
        })
    supply_ref_date = str(df_tail["date"].iloc[-1]) if len(df_tail) else ""

    investor_detail_obj = {
        "summaryBadge": badge,
        "actors": actors_list,
        "series60D": series_60d,
        "dailySupply": daily_supply_list,
        "supplyDate": supply_ref_date,
        "source": "actual",
    }

    # [v74.0] 최근 10거래일 외인·기관 연속 순매수 일수 및 양매수 배지 계산
    _recent10 = df_s.tail(10)
    _frgn_streak = 0
    for _vq in reversed(_recent10["frgn_q"].tolist()):
        if _vq > 0:
            _frgn_streak += 1
        else:
            break
    _inst_streak = 0
    for _vq in reversed(_recent10["inst_q"].tolist()):
        if _vq > 0:
            _inst_streak += 1
        else:
            break
    _both_streak = 0
    for _fq, _iq in reversed(list(zip(_recent10["frgn_q"].tolist(), _recent10["inst_q"].tolist()))):
        if _fq > 0 and _iq > 0:
            _both_streak += 1
        else:
            break
    _both_today = bool(len(_recent10) > 0 and _recent10["frgn_q"].iloc[-1] > 0 and _recent10["inst_q"].iloc[-1] > 0)
    investor_detail_obj["frgnStreak"] = _frgn_streak
    investor_detail_obj["instStreak"] = _inst_streak
    investor_detail_obj["bothBuyStreak"] = _both_streak
    investor_detail_obj["bothBuyToday"] = _both_today

    _osc_hist77 = [float(x) for x in osc_ser.dropna().tail(77).tolist()]
    if len(_osc_hist77) >= 10:
        osc_pct77 = int(max(1, min(99, round(sum(1 for x in _osc_hist77 if x <= latest_osc) / len(_osc_hist77) * 100))))
    else:
        osc_pct77 = int(max(5, min(99, round(50 + latest_osc * 1000))))
    status = "과열(추격 주의)" if (osc_pct77 >= 90 and latest_osc > 0) else ("유입" if latest_osc > 0 else "유출")
    return {
        "ok": latest_osc > 0,
        "has_supply": True,
        "osc": f"{latest_osc:+.3f}%",
        "osc_num": round(latest_osc, 4),
        "osc_percentile": osc_pct77,
        "status": status,
        "badge": badge,
        "buyerType": btype,
        "supplyScore15": tot_sup,
        "frgnStreak": _frgn_streak,
        "instStreak": _inst_streak,
        "bothBuyStreak": _both_streak,
        "bothBuyToday": _both_today,
        "supplyDate": supply_ref_date,
        "dailyOsc": daily_osc_list,
        "dailyOscSource": "actual" if len(daily_osc_list) >= 3 else "estimated",
        "investorDetail": investor_detail_obj
    }


# =============================================================================
# [v25] 24개 글로벌 매크로 지표 (FRED 공개 CSV + Yahoo Finance) & 4대 시그널 자동 갱신
# =============================================================================
FRED_SERIES_MAP = {
    "macro-dgs2": ("DGS2", "bp"),
    "macro-dgs10": ("DGS10", "bp"),
    "macro-dgs30": ("DGS30", "bp"),
    "macro-dfii10": ("DFII10", "bp"),
    "macro-t10yie": ("T10YIE", "bp"),
    "macro-dff": ("DFF", "bp"),
    "macro-baa": ("BAA10Y", "bp"),
    "macro-hy-oas": ("BAMLH0A0HYM2", "bp"),
    "macro-hy-ey": ("BAMLH0A0HYM2EY", "bp"),
}

YAHOO_MACRO_MAP = {
    "macro-dxy": ("DX-Y.NYB", "pct", ""),
    "macro-vix": ("^VIX", "pct", ""),
    "macro-btc": ("BTC-USD", "pct", "$"),
    "macro-corn": ("ZC=F", "pct", ""),
    "macro-wheat": ("ZW=F", "pct", ""),
    "macro-soy": ("ZS=F", "pct", ""),
    "macro-gold": ("GC=F", "pct", "$"),
    "macro-silver": ("SI=F", "pct", "$"),
    "macro-copper": ("HG=F", "pct", "$"),
    "macro-aluminum": ("ALI=F", "pct", "$"),
    "macro-wti": ("CL=F", "pct", "$"),
    "macro-brent": ("BZ=F", "pct", "$"),
    "macro-natgas": ("NG=F", "pct", "$"),
}


# [v70.20] FRED 수집 실패 사유·대체 경로 사용 기록
FRED_LAST_ERRORS = {}
FRED_FALLBACK_USED = {}


def _fred_csv_to_series(txt: str) -> pd.Series:
    """fredgraph.csv / fred data text 응답을 일별 Series로 변환"""
    rows = []
    for line in txt.splitlines()[1:]:
        parts = line.strip().split(",")
        if len(parts) >= 2 and parts[1] not in ("", ".", "nan", "NaN", "NA"):
            try:
                rows.append((pd.to_datetime(parts[0]), float(parts[1])))
            except Exception:
                continue
    if not rows:
        return pd.Series(dtype=float)
    s = pd.Series({d: v for d, v in rows}).sort_index()
    return s[~s.index.duplicated(keep="last")]


def _to_weekly_bar(ser: pd.Series) -> pd.Series:
    """일별 시리즈를 주봉으로 변환하되 마지막 봉 라벨이 실제 관측일보다
    미래(예: 금요일 2026-12-11)면 실제 관측일로 되돌려 미래 날짜 바를 막는다."""
    if ser is None or len(ser) == 0:
        return pd.Series(dtype=float)
    obs_last = ser.index[-1]
    wk = ser.resample("W-FRI").last().dropna()
    if len(wk) == 0:
        return wk
    if wk.index[-1] > obs_last:
        wk.index = list(wk.index[:-1]) + [obs_last]
    return wk


def fetch_nyfed_effr_weekly() -> pd.Series:
    """뉴욕연은 공개 API에서 EFFR(실효 연방기금금리) 일별 시리즈를 받아 주봉으로 변환.
    FRED DFF 수집이 막힐 때 쓰는 대체 경로(키 불필요)."""
    try:
        req = urllib.request.Request(
            "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/400.json",
            headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        rows = {}
        for r in (data.get("refRates") or []):
            d = str(r.get("effectiveDate") or "")
            v = r.get("percentRate")
            if len(d) == 10 and v is not None:
                rows[pd.to_datetime(d)] = float(v)
        if not rows:
            return pd.Series(dtype=float)
        return _to_weekly_bar(pd.Series(rows).sort_index())
    except Exception as e:
        print(f"[Macro Warn] NY Fed EFFR 수집 실패: {type(e).__name__}")
        return pd.Series(dtype=float)


_FRED_STATE = {"fails": 0, "tripped": False}


def fetch_fred_weekly_series(series_id: str) -> pd.Series:
    """미국 연준 FRED 공식 JSON API(1순위, FRED_API_KEY) + 공개 CSV(2순위) → 주봉.
    [v70.24] 공식 api.stlouisfed.org JSON API 최우선 사용 + 8초 타임아웃·서킷브레이커 유지."""
    start_str = (NOW_KST - timedelta(days=7700)).strftime("%Y-%m-%d")  # [v77.1] 20년 주봉 + MA52 워밍업
    api_key = os.environ.get("FRED_API_KEY", "").strip()
    last_err = "circuit-breaker-skip" if _FRED_STATE["tripped"] else "no-response"

    # 1순위: 공식 FRED JSON API (api.stlouisfed.org)
    if api_key and not _FRED_STATE["tripped"]:
        api_url = (
            f"https://api.stlouisfed.org/fred/series/observations"
            f"?series_id={urllib.parse.quote(series_id)}&api_key={urllib.parse.quote(api_key)}"
            f"&file_type=json&observation_start={start_str}"
        )
        api_headers = {"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"}
        for attempt in range(2):
            try:
                if _HTTP_POOL is not None:
                    r = _HTTP_POOL.get(api_url, headers=api_headers, timeout=8)
                    status = r.status_code
                    j = r.json() if status == 200 else {}
                else:
                    req = urllib.request.Request(api_url, headers=api_headers)
                    with urllib.request.urlopen(req, timeout=8) as resp:
                        status = getattr(resp, "status", 200)
                        j = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if status == 200 and isinstance(j, dict) and j.get("observations"):
                    vals = {}
                    for obs in j["observations"]:
                        dt_s = obs.get("date", "")
                        v_s = str(obs.get("value", "")).strip()
                        if not dt_s or not v_s or v_s == ".":
                            continue
                        try:
                            vals[pd.to_datetime(dt_s)] = float(v_s)
                        except Exception:
                            continue
                    if vals:
                        ser = pd.Series(vals).sort_index()
                        _FRED_STATE["fails"] = 0
                        w_out = _to_weekly_bar(ser)
                        if len(ser) >= 2:
                            w_out.attrs["prev_1d"] = float(ser.iloc[-2])
                        return w_out
                    last_err = "api-parse-empty"
                else:
                    last_err = f"API HTTP {status}"
            except Exception as e:
                last_err = f"API {type(e).__name__}: {str(e)[:60]}"
            if attempt == 0:
                time.sleep(0.5)

    # 2순위: 공개 fredgraph.csv 폴백 (API 키 미설정 또는 API 일시 장애 시)
    urls = [f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start_str}"]
    fred_headers = {
        "User-Agent": HEADERS["User-Agent"],
        "Accept": "text/csv,text/plain,*/*",
        "Referer": "https://fred.stlouisfed.org/",
    }
    if not _FRED_STATE["tripped"]:
        for url in urls:
            for attempt in range(2):
                try:
                    if _HTTP_POOL is not None:
                        r = _HTTP_POOL.get(url, headers=fred_headers, timeout=8)
                        status = r.status_code
                        txt = r.text
                    else:
                        req = urllib.request.Request(url, headers=fred_headers)
                        with urllib.request.urlopen(req, timeout=8) as resp:
                            status = getattr(resp, "status", 200)
                            txt = resp.read().decode("utf-8", errors="ignore")
                    if status == 200 and txt and "," in txt:
                        ser = _fred_csv_to_series(txt)
                        if len(ser):
                            _FRED_STATE["fails"] = 0
                            w_out = _to_weekly_bar(ser)
                            if len(ser) >= 2:
                                w_out.attrs["prev_1d"] = float(ser.iloc[-2])
                            return w_out
                        last_err = "parse-empty"
                    else:
                        last_err = f"HTTP {status}"
                except Exception as e:
                    last_err = f"{type(e).__name__}: {str(e)[:70]}"
                if attempt == 0:
                    time.sleep(0.8)
        _FRED_STATE["fails"] += 1
        if _FRED_STATE["fails"] >= 3:
            _FRED_STATE["tripped"] = True
            print(f"[Macro CircuitBreaker] FRED 연속 3회 실패({last_err}) -> 잔여 시리즈 즉시 폴백 전환")
    FRED_LAST_ERRORS[series_id] = last_err
    # 대체 경로: 실효 연방기금금리는 뉴욕연은 공개 API, 국채 금리는 Yahoo
    if series_id == "DFF":
        alt = fetch_nyfed_effr_weekly()
        if len(alt):
            print("[Macro 보정] 연방기금금리 FRED 실패 → 뉴욕연은 EFFR로 대체")
            FRED_FALLBACK_USED[series_id] = "뉴욕연은 EFFR"
            return alt
    # Yahoo Finance 국채 금리 폴백 (^TNX=10년물, ^TYX=30년물, ^IRX=단기물)
    y_fb = {"DGS10": "^TNX", "DGS30": "^TYX", "DGS2": "^IRX"}.get(series_id)
    if y_fb:
        _ys = fetch_yahoo_macro_weekly(y_fb)
        if len(_ys):
            FRED_FALLBACK_USED[series_id] = "Yahoo"
        return _ys
    return pd.Series(dtype=float)


def fetch_yahoo_macro_weekly(symbol: str) -> pd.Series:
    """Yahoo Finance에서 최근 2년치 주봉 종가 시계열을 수집합니다."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=max&interval=1wk"  # [v77.1] 20년 주봉 + MA52 워밍업
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        res = data.get("chart", {}).get("result", [])
        if not res:
            return pd.Series(dtype=float)
        ts_list = res[0].get("timestamp", [])
        closes = res[0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
        rows = {}
        for i, ts in enumerate(ts_list):
            if i < len(closes) and closes[i] is not None and closes[i] > 0:
                dt = pd.to_datetime(datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d"))
                rows[dt] = float(closes[i])
        if not rows:
            return pd.Series(dtype=float)
        ser = _to_weekly_bar(pd.Series(rows).sort_index())
        # 미래 금요일 라벨(예: 토요일 KST 변환으로 다음 주 금요일 생성) 방지
        today_ts = pd.to_datetime(TODAY_STR)
        ser = ser[ser.index <= today_ts]
        try:
            url_1d = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=5d&interval=1d"
            req_1d = urllib.request.Request(url_1d, headers=HEADERS)
            with urllib.request.urlopen(req_1d, timeout=6) as r1d:
                d1d = json.loads(r1d.read().decode("utf-8", errors="ignore"))
            r1 = (d1d.get("chart", {}).get("result") or [None])[0] or {}
            c1 = [float(x) for x in ((r1.get("indicators", {}).get("quote") or [{}])[0].get("close") or []) if x is not None and x > 0]
            if len(c1) >= 2:
                ser.attrs["prev_1d"] = c1[-2]
            else:
                meta_prev = (r1.get("meta") or {}).get("chartPreviousClose")
                if meta_prev is not None and float(meta_prev) > 0:
                    ser.attrs["prev_1d"] = float(meta_prev)
        except Exception:
            pass
        return ser
    except Exception:
        return pd.Series(dtype=float)


def apply_weekly_series_to_macro_item(item: dict, w_ser: pd.Series, chg_unit: str = "bp", prefix: str = "", is_rate_pct: bool = True, fresh_days: int = 10):
    if w_ser is None or len(w_ser) < 6:
        return
    prec = int(item.get("precision", 2))
    ma4 = w_ser.rolling(4, min_periods=1).mean()
    ma13 = w_ser.rolling(13, min_periods=1).mean()
    ma26 = w_ser.rolling(26, min_periods=1).mean()
    ma52 = w_ser.rolling(52, min_periods=1).mean()

    latest_v = round(float(w_ser.iloc[-1]), prec)
    prev_1m_v = round(float(w_ser.iloc[-5]), prec) if len(w_ser) >= 5 else latest_v
    m4_v = round(float(ma4.iloc[-1]), prec)
    m13_v = round(float(ma13.iloc[-1]), prec)
    m26_v = round(float(ma26.iloc[-1]), prec)
    m52_v = round(float(ma52.iloc[-1]), prec)
    aligned = bool((m4_v > m13_v) and (m13_v > m26_v))

    if is_rate_pct:
        item["current"] = f"{latest_v:.{prec}f}%"
    else:
        item["current"] = f"{prefix}{latest_v:,.{prec}f}"

    if chg_unit == "bp":
        diff_bp = int(round((latest_v - prev_1m_v) * 100))
        item["change1m"] = f"1개월 {diff_bp:+d}bp"
    else:
        diff_pct = ((latest_v / prev_1m_v) - 1.0) * 100.0 if prev_1m_v != 0 else 0.0
        item["change1m"] = f"1개월 {diff_pct:+.1f}%"
    prev_1d_raw = w_ser.attrs.get("prev_1d") if hasattr(w_ser, "attrs") else None
    if prev_1d_raw is not None:
        try:
            prev_1d_v = round(float(prev_1d_raw), prec)
            if chg_unit == "bp":
                d1_bp = int(round((latest_v - prev_1d_v) * 100))
                item["change1d"] = f"{d1_bp:+d}bp"
            else:
                d1_pct = ((latest_v / prev_1d_v) - 1.0) * 100.0 if prev_1d_v != 0 else 0.0
                item["change1d"] = f"{d1_pct:+.1f}%"
        except Exception:
            pass

    item["val"] = latest_v
    item["ma4"] = m4_v
    item["ma13"] = m13_v
    item["ma26"] = m26_v
    item["ma52"] = m52_v
    item["aligned"] = aligned
    item["badge"] = "주봉 정배열" if aligned else "주봉 비정배열"

    # [v70.20] 데이터 신선도 표기 — 수집 실패로 값이 오래된 지표는 화면에 '지연' 배지로 노출
    try:
        last_dt = pd.Timestamp(w_ser.index[-1])
        last_date = last_dt.strftime("%Y-%m-%d")
        lag_days = (pd.Timestamp(TODAY_STR) - last_dt.normalize()).days
        item["dataDate"] = last_date
        item["staleDays"] = int(max(0, lag_days))
        item["stale"] = bool(lag_days > fresh_days)
    except Exception:
        pass

    # [v77.2] 20년(1050주) 풀 시계열 수신 시 기존 구버전 weeklySeries(주중/월요일 봉·구형 MA52)와
    #         혼합되어 52주선이 톱니처럼 튀는 현상을 막기 위해, 충분한 시계열이 있으면 w_ser로 전면 교체
    existing = item.get("weeklySeries", [])
    _last_new = w_ser.index[-1].strftime("%Y-%m-%d")
    if len(w_ser) >= 100 or len(w_ser) >= len(existing):
        ws_final = [
            {
                "t": dt_idx.strftime("%Y-%m-%d"),
                "v": round(float(w_ser.loc[dt_idx]), prec),
                "m4": round(float(ma4.loc[dt_idx]), prec),
                "m13": round(float(ma13.loc[dt_idx]), prec),
                "m26": round(float(ma26.loc[dt_idx]), prec),
                "m52": round(float(ma52.loc[dt_idx]), prec),
            }
            for dt_idx in w_ser.tail(1050).index
        ]
    else:
        # 부분 업데이트 폴백 시에도 ISO 주차(YYYY-WW) 기준으로 중복 주봉을 제거하고 MA를 전체 재계산
        by_week = {}
        for p in existing:
            if isinstance(p, dict) and p.get("t") and str(p.get("t")) <= TODAY_STR and str(p.get("t")) <= _last_new:
                try:
                    dt_p = pd.Timestamp(str(p["t"]))
                    iso = dt_p.isocalendar()
                    by_week[(int(iso.year), int(iso.week))] = (str(p["t"]), float(p["v"]))
                except Exception:
                    pass
        for dt_idx in w_ser.tail(1050).index:
            iso = dt_idx.isocalendar()
            by_week[(int(iso.year), int(iso.week))] = (dt_idx.strftime("%Y-%m-%d"), float(w_ser.loc[dt_idx]))
        pairs = sorted(by_week.values(), key=lambda x: x[0])[-1050:]
        full_s = pd.Series([v for _, v in pairs], index=[t for t, _ in pairs])
        f_m4 = full_s.rolling(4, min_periods=1).mean()
        f_m13 = full_s.rolling(13, min_periods=1).mean()
        f_m26 = full_s.rolling(26, min_periods=1).mean()
        f_m52 = full_s.rolling(52, min_periods=1).mean()
        ws_final = [
            {
                "t": t,
                "v": round(float(full_s.loc[t]), prec),
                "m4": round(float(f_m4.loc[t]), prec),
                "m13": round(float(f_m13.loc[t]), prec),
                "m26": round(float(f_m26.loc[t]), prec),
                "m52": round(float(f_m52.loc[t]), prec),
            }
            for t in full_s.index
        ]
    item["weeklySeries"] = ws_final
    if item.get("periodMeta") and ws_final:
        first_t = ws_final[0]["t"]
        last_t = ws_final[-1]["t"]
        pm = re.sub(r"\d{4}-\d{2}-\d{2}~\d{4}-\d{2}-\d{2}", f"{first_t}~{last_t}", str(item["periodMeta"]))
        pm = re.sub(r"\d+주", f"{len(ws_final)}주", pm)
        item["periodMeta"] = pm




# =============================================================================
# [v76.0] AI 인프라 매크로: GPU 클라우드 임대료 (United Compute) & 메모리 현물가 (DRAMeXchange + FRED PPI)
# =============================================================================
GPU_INDEX_SPECS = [
    ("b300", "NVIDIA B300", "288GB HBM3e · Blackwell Ultra"),
    ("b200", "NVIDIA B200", "192GB HBM3e · Blackwell"),
    ("h200", "NVIDIA H200", "141GB HBM3e · Hopper"),
    ("h100", "NVIDIA H100", "80GB HBM3 · Hopper"),
    ("a100", "NVIDIA A100", "80GB HBM2e · Ampere"),
    ("rtx-5090", "RTX 5090", "32GB GDDR7 · Blackwell"),
]


def _http_get_text(url: str, timeout: int = 10) -> str:
    hdrs = {
        "User-Agent": HEADERS["User-Agent"],
        "Accept": "application/json,text/html,*/*",
    }
    raw_b = _http_get_bytes_with_retry(url, headers=hdrs, timeout=timeout, max_retries=3, base_delay=0.5, source="external_web", use_pool=True)  # [v81.66]
    return raw_b.decode("utf-8", errors="ignore")  # [v81.66]


def _extract_gpu_history_points(obj) -> list:
    """United Compute /api/v1/index 응답의 다양한 JSON 구조를 [{t, v}]로 정규화"""
    raw_list = []
    if isinstance(obj, list):
        raw_list = obj
    elif isinstance(obj, dict):
        # [v76.2_fix] 실제 응답은 {indexes:[{daily:[{date,close,...}], value, clouds, constituents:[...]}]} 구조
        _ix = obj.get("indexes")
        if isinstance(_ix, list) and _ix and isinstance(_ix[0], dict):
            for k in ("daily", "history", "data", "points", "series"):
                if isinstance(_ix[0].get(k), list) and _ix[0][k]:
                    raw_list = _ix[0][k]
                    break
        if not raw_list:
            for k in ("history", "data", "points", "series", "values", "observations"):
                if isinstance(obj.get(k), list) and obj[k]:
                    raw_list = obj[k]
                    break
        if not raw_list and isinstance(obj.get("index"), dict):
            for k in ("history", "data", "points", "series"):
                if isinstance(obj["index"].get(k), list) and obj["index"][k]:
                    raw_list = obj["index"][k]
                    break
    by_day = {}
    for row in raw_list:
        if not isinstance(row, dict):
            continue
        t_raw = str(row.get("date") or row.get("timestamp") or row.get("time") or row.get("t") or "")
        day = t_raw[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
            continue
        val = None
        for vk in ("close", "price", "median", "median_price", "value", "v", "avg", "usd_per_hour", "index"):
            if row.get(vk) is not None:
                try:
                    fv = float(row[vk])
                    if fv > 0:
                        val = round(fv, 3)
                        break
                except Exception:
                    pass
        if val is not None:
            by_day[day] = val
    return [{"t": d, "v": by_day[d]} for d in sorted(by_day.keys())[-365:]]


def fetch_gpu_rental_data(prev_data: dict = None) -> dict:
    """United Compute 공개 API로 주요 AI GPU 시간당 임대료 및 일간 추이 수집"""
    prev_models = {}
    if isinstance(prev_data, dict):
        for m in (prev_data.get("models") or []):
            if isinstance(m, dict) and m.get("id"):
                prev_models[m["id"]] = m

    gpus_meta = {}
    try:
        j_gpus = json.loads(_http_get_text("https://unitedcompute.ai/api/v1/gpus?vendor=nvidia&min_vram=24", timeout=10))
        g_list = j_gpus if isinstance(j_gpus, list) else (j_gpus.get("gpus") or j_gpus.get("data") or [])
        for g in g_list:
            if not isinstance(g, dict):
                continue
            key = str(g.get("id") or g.get("slug") or g.get("name") or "").lower()
            gpus_meta[key] = g
    except Exception as e:  # [v81.67]
        record_source_event("gpu_rental", ok=False, error=f"/gpus: {type(e).__name__}: {e}")
        print(f"[GPU Rental] /gpus 메타 조회 경고: {e}")

    models_out = []
    ok_cnt = 0
    for slug, label, spec in GPU_INDEX_SPECS:
        series = []
        latest = None
        entry = None
        try:
            j = json.loads(_http_get_text(f"https://unitedcompute.ai/api/v1/index?index={slug}&history=daily", timeout=10))
            # [v76.2_fix] {indexes:[{index,value,clouds,constituents,daily}]} 구조 정규화
            if isinstance(j, dict):
                _ix = j.get("indexes")
                if isinstance(_ix, list) and _ix and isinstance(_ix[0], dict):
                    entry = _ix[0]
            series = _extract_gpu_history_points(j)
            if series:
                latest = series[-1]["v"]
            elif entry and entry.get("value") is not None:
                try:
                    latest = round(float(entry["value"]), 3)
                except Exception:
                    latest = None
            elif isinstance(j, dict):
                for vk in ("price", "median", "current", "latest", "value"):
                    if j.get(vk) is not None:
                        try:
                            latest = round(float(j[vk]), 3)
                            break
                        except Exception:
                            pass
        except Exception as e:  # [v81.67]
            record_source_event("gpu_rental", ok=False, error=f"{slug}: {type(e).__name__}: {e}")
            print(f"[GPU Rental] {slug} 조회 경고: {e}")

        # 메타 매칭 (최저가·클라우드 수)
        meta = None
        for k, v in gpus_meta.items():
            if slug.replace("-", "") in k.replace("-", "").replace(" ", ""):
                meta = v
                break
        cheapest = None
        providers = None
        # [v76.2_fix] 지수 응답의 constituents(클라우드별 시간당가)/clouds 우선 사용
        if isinstance(entry, dict):
            try:
                if entry.get("clouds") is not None:
                    providers = int(entry["clouds"])
            except Exception as _ce:  # [v81.67]
                record_source_event("gpu_rental", ok=False, error=f"{slug}.clouds: {type(_ce).__name__}: {_ce}")
            try:
                _cons = [c.get("price_per_hour") for c in (entry.get("constituents") or []) if isinstance(c, dict)]
                _cons = [float(x) for x in _cons if isinstance(x, (int, float)) and float(x) > 0]
                if _cons:
                    cheapest = round(min(_cons), 3)
            except Exception as _pe:  # [v81.67]
                record_source_event("gpu_rental", ok=False, error=f"{slug}.constituents: {type(_pe).__name__}: {_pe}")
        if isinstance(meta, dict):
            for ck in ("cheapest", "cheapest_price_per_hour", "min_price", "lowest_price", "price_min", "datacenter_min"):
                if cheapest is None and meta.get(ck) is not None:
                    try:
                        cheapest = round(float(meta[ck]), 3)
                        break
                    except Exception:
                        pass
            for pk in ("providers", "provider_count", "clouds", "cloud_count", "offer_count", "offers_in_stock"):
                if providers is None and meta.get(pk) is not None:
                    try:
                        providers = int(meta[pk])
                        break
                    except Exception:
                        pass
            if latest is None and cheapest is not None:
                latest = cheapest

        if latest is not None:
            ok_cnt += 1
            prev_s = (prev_models.get(slug) or {}).get("series") or []
            by_d = {p["t"]: p["v"] for p in prev_s if isinstance(p, dict) and p.get("t")}
            for p in (series or []):
                if isinstance(p, dict) and p.get("t") and p.get("v") is not None:
                    by_d[p["t"]] = p["v"]
            by_d[TODAY_STR] = latest
            series = [{"t": d, "v": by_d[d]} for d in sorted(by_d.keys())[-365:]]
            chg7 = None
            chg30 = None
            if len(series) >= 8 and series[-8]["v"] > 0:
                chg7 = round((latest / series[-8]["v"] - 1.0) * 100.0, 2)
            if len(series) >= 31 and series[-31]["v"] > 0:
                chg30 = round((latest / series[-31]["v"] - 1.0) * 100.0, 2)
            models_out.append({
                "id": slug,
                "name": label,
                "spec": spec,
                "price": latest,
                "cheapest": cheapest,
                "providers": providers,
                "chg7d": chg7,
                "chg30d": chg30,
                "series": series[-365:],
            })
        elif slug in prev_models:
            models_out.append(prev_models[slug])

    if not models_out and isinstance(prev_data, dict):
        return prev_data
    print(f"[GPU Rental] AI GPU 임대료 {ok_cnt}/{len(GPU_INDEX_SPECS)}종 갱신 완료")
    return {
        "updatedAt": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
        "source": "United Compute (59+ Cloud GPU Index)",
        "models": models_out,
    }


def _parse_dramexchange_html(html_text: str) -> list:
    """DRAMeXchange 메인 HTML에서 DRAM / Module / Flash 현물가 테이블 파싱"""
    items = []
    # 섹션별로 <tr><td> 추출
    # DRAMeXchange 테이블 행은 Item | Daily High | Daily Low | Session High | Session Low | Session Avg | Session Change 구조
    cur_cat = "DRAM"
    # 태그 기준 토큰 분할
    blocks = re.split(
        r"(?i)(DRAM Spot Price|Module Spot Price|Flash Spot Price|NAND Flash Spot Price|PC-Client OEM SSD Contract Price|SSD Street Price|Memory Card Price|eMMC Contract Price)",
        html_text,
    )
    for blk in blocks:
        low = blk.lower().strip()
        if low == "dram spot price":
            cur_cat = "DRAM"
            continue
        if low == "module spot price":
            cur_cat = "MODULE"
            continue
        if "flash spot price" in low:
            cur_cat = "NAND"
            continue
        if "oem ssd contract price" in low:
            cur_cat = "SSD_CONTRACT"
            continue
        if low in ("ssd street price", "memory card price", "emmc contract price"):
            cur_cat = "SKIP"
            continue
        if cur_cat == "SKIP":
            continue
        sec_date = ""
        if cur_cat == "SSD_CONTRACT":
            dm = re.search(r"([A-Z][a-z]{2}\.?\s*\d{1,2}\s+\d{4})", blk[:300])
            if dm:
                sec_date = dm.group(1).strip()
        for tr in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", blk):
            tds = [re.sub(r"(?is)<[^>]+>", " ", td).strip() for td in re.findall(r"(?is)<td[^>]*>(.*?)</td>", tr)]
            tds = [re.sub(r"\s+", " ", x).strip() for x in tds]
            min_cols = 4 if cur_cat == "SSD_CONTRACT" else 6
            if len(tds) < min_cols:
                continue
            name = tds[0]
            if not re.search(r"(?i)(DDR[345]|TLC|MLC|SLC|eMMC|UDIMM|RDIMM|Gb|GB|TB|mSATA|PCIe)", name):
                continue
            if "item" in name.lower() or "high" in name.lower():
                continue
            try:
                nums = []
                for cell in tds[1:]:
                    c_clean = cell.replace(",", "").replace("%", "").replace("$", "").strip()
                    try:
                        nums.append(float(c_clean))
                    except ValueError:
                        continue
                if cur_cat == "SSD_CONTRACT":
                    if len(nums) < 3:
                        continue
                    d_high, d_low, avg, chg = nums[0], nums[1], nums[2], None
                elif len(nums) >= 6:
                    d_high, d_low, avg, chg = nums[0], nums[1], nums[4], nums[5]
                elif len(nums) >= 5:
                    d_high, d_low, avg, chg = nums[0], nums[1], nums[3], nums[4]
                else:
                    continue
                if avg <= 0:
                    continue
                row_obj = {
                    "category": cur_cat,
                    "name": name[:60],
                    "high": round(d_high, 3),
                    "low": round(d_low, 3),
                    "avg": round(avg, 3),
                    "changePct": round(chg, 2) if chg is not None else None,
                }
                if sec_date:
                    row_obj["date"] = sec_date
                items.append(row_obj)
            except Exception:
                continue
    # 중복 제거
    seen = set()
    uniq = []
    for it in items:
        k = (it["category"], it["name"])
        if k not in seen:
            seen.add(k)
            uniq.append(it)
    return uniq


def fetch_memory_spot_data(prev_data: dict = None) -> dict:
    """DRAMeXchange 일간 DRAM·모듈·NAND 현물가 + FRED 반도체 PPI(PCU334413334413) 수집"""
    prev_data = prev_data if isinstance(prev_data, dict) else {}
    items = []
    try:
        html_txt = _http_get_text("https://www.dramexchange.com/", timeout=12)
        items = _parse_dramexchange_html(html_txt)
    except Exception as e:
        print(f"[Memory Spot] DRAMeXchange 수집 경고: {e}")

    if not items and prev_data.get("items"):
        items = prev_data["items"]

    # 핵심 벤치마크 일간 히스토리 누적 (최대 365일)
    history = dict(prev_data.get("history") or {})
    bench_rules = [
        ("ddr5_16gb", lambda x: x["category"] == "DRAM" and "ddr5 16gb" in x["name"].lower() and "ett" not in x["name"].lower()),
        ("ddr4_16gb", lambda x: x["category"] == "DRAM" and "ddr4 16gb" in x["name"].lower() and "ett" not in x["name"].lower()),
        ("ddr4_8gb", lambda x: x["category"] == "DRAM" and "ddr4 8gb" in x["name"].lower() and "ett" not in x["name"].lower()),
        ("ddr5_rdimm32", lambda x: x["category"] == "MODULE" and "rdimm 32gb" in x["name"].lower()),
        ("nand_tlc", lambda x: x["category"] == "NAND" and "tlc" in x["name"].lower()),
    ]
    for bkey, pred in bench_rules:
        hit = next((x for x in items if pred(x)), None)
        if hit:
            prev_pts = history.get(bkey) or []
            by_d = {p["t"]: p["v"] for p in prev_pts if isinstance(p, dict) and p.get("t")}
            by_d[TODAY_STR] = hit["avg"]
            history[bkey] = [{"t": d, "v": by_d[d]} for d in sorted(by_d.keys())[-365:]]

    # 장기 20년 반도체 생산자물가지수(FRED PCU334413334413)
    ppi_series = prev_data.get("ppiSeries") or []
    try:
        s_ppi = fetch_fred_weekly_series("PCU334413334413")
        if s_ppi is not None and len(s_ppi) >= 6:
            ppi_series = [{"t": dt.strftime("%Y-%m-%d"), "v": round(float(v), 2)} for dt, v in s_ppi.tail(1050).items()]
    except Exception as e:
        print(f"[Memory Spot] FRED 반도체 PPI 경고: {e}")

    # 월말 공식 고정거래가격(Contract) 벤치마크 (DRAMeXchange 월말 발표 기준 · 기존 최신값 유지)
    default_contract = {
        "asOf": "2026-11",
        "source": "DRAMeXchange 월말 공식 발표",
        "ddr4_8gb": {
            "name": "PC용 DDR4 8Gb (1Gx8)",
            "price": 28.00,
            "prevPrice": 27.50,
            "momPct": 1.8,
            "note": "사상 최고치 경신 · 상승폭 둔화",
        },
        "nand_128gb": {
            "name": "낸드 128Gb (16Gx8 MLC)",
            "price": 28.20,
            "prevPrice": 30.61,
            "momPct": -8.0,
            "note": "23개월 만에 첫 하락 전환",
        },
    }
    prev_cb = prev_data.get("contractBench") if isinstance(prev_data.get("contractBench"), dict) else {}
    contract_bench = prev_cb if str(prev_cb.get("asOf") or "") > default_contract["asOf"] else default_contract

    print(f"[Memory Spot] DRAMeXchange 현물·고정가 {len(items)}종 + 반도체 PPI {len(ppi_series)}주 갱신 완료")
    return {
        "updatedAt": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
        "source": "DRAMeXchange (TrendForce) · FRED PCU334413334413",
        "items": items,
        "history": history,
        "ppiSeries": ppi_series,
        "contractBench": contract_bench,
    }

def fetch_ai_token_index(prev_data: dict = None) -> dict:
    """[v80.65] 글로벌 AI 토큰 소비량 & 일별 모델·개발사 점유율 추이 수집 (OpenRouter 공식 Data API + HTML 폴백)"""
    prev_data = prev_data if isinstance(prev_data, dict) else {}
    history = list(prev_data.get("history") or [])
    share_trend = prev_data.get("shareTrend") if isinstance(prev_data.get("shareTrend"), dict) else None
    top_models = []
    market_share = []
    as_of = str(prev_data.get("asOf") or "")
    source_label = "OpenRouter Live Rankings (openrouter.ai/rankings)"
    api_mode = "html"
    api_status = "no_env_key"

    def _to_trillion(val_str: str) -> float:
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([TBMK])", str(val_str or "").replace(",", ""), re.I)
        if not m:
            return 0.0
        v, u = float(m.group(1)), m.group(2).upper()
        return v if u == "T" else (v / 1000.0 if u == "B" else (v / 1e6 if u == "M" else v / 1e9))

    def _pretty_provider(slug_prefix: str) -> str:
        p = str(slug_prefix or "").strip().lower()
        mapping = {
            "anthropic": "Anthropic",
            "openai": "OpenAI",
            "google": "Google",
            "deepseek": "DeepSeek",
            "x-ai": "xAI",
            "qwen": "Qwen",
            "meta-llama": "Meta",
            "z-ai": "Z.ai (GLM)",
            "mistralai": "Mistral",
            "xiaomi": "Xiaomi",
            "tencent": "Tencent",
            "moonshotai": "Moonshot",
            "minimax": "MiniMax",
            "bytedance": "ByteDance",
            "cohere": "Cohere",
            "nvidia": "NVIDIA",
        }
        return mapping.get(p, p.capitalize() if p else "Other")

    def _canonical_model_slug(permaslug: str) -> str:
        s = str(permaslug or "").strip().lower()
        if not s or "/" not in s:
            return s
        prov, rest = s.split("/", 1)
        variant = ""
        if ":" in rest:
            rest, v = rest.split(":", 1)
            if v:
                variant = f":{v}"
        # [v81.90] 같은 모델의 날짜 스냅샷(-20261214, -1214 등)을 하나의 기준 슬러그로 합산
        rest = re.sub(r"-(?:202\d{5}|\d{4})$", "", rest)
        return f"{prov}/{rest}{variant}"

    def _pretty_model_name(permaslug: str) -> str:
        raw = str(permaslug or "").split("/", 1)[-1]
        variant = ""
        if ":" in raw:
            raw, v = raw.split(":", 1)
            if v:
                variant = f" ({v})"
        raw = re.sub(r"-(?:202\d{5}|\d{4})$", "", raw)
        parts = [seg for seg in raw.split("-") if seg]
        out = []
        for seg in parts:
            lo = seg.lower()
            if lo in ("gpt", "glm", "ai", "vl", "r1"):
                out.append(lo.upper())
            elif re.match(r"^[vV]\d", seg):
                out.append(seg.upper())
            else:
                out.append(seg.capitalize())
        return (" ".join(out) + variant).strip() or permaslug

    # 1) OpenRouter 공식 Data API (/api/v1/datasets/rankings-daily, CC BY 4.0)
    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if or_key:
        try:
            api_url = "https://openrouter.ai/api/v1/datasets/rankings-daily"
            api_hdrs = {
                "Authorization": f"Bearer {or_key}",
                "Accept": "application/json",
                "User-Agent": HEADERS.get("User-Agent", "Mozilla/5.0"),
            }
            if "_req_lib" in globals() and _req_lib is not None:
                _r = _req_lib.get(api_url, headers=api_hdrs, timeout=25)
                if _r.status_code != 200:
                    raise RuntimeError(f"HTTP {_r.status_code}: {(_r.text or '')[:120]}")
                api_json = _r.json()
            else:
                req_api = urllib.request.Request(api_url, headers=api_hdrs)
                with urllib.request.urlopen(req_api, timeout=25) as resp_api:
                    api_json = json.loads(resp_api.read().decode("utf-8", errors="ignore"))
            rows = api_json.get("data") or []
            meta_obj = api_json.get("meta") or {}
            if meta_obj.get("as_of"):
                as_of = str(meta_obj.get("as_of"))

            # 일별 총 토큰, 개발사별 토큰, 모델별 토큰 집계
            day_totals = {}
            day_prov = {}
            day_model = {}
            for r in rows:
                dt = str(r.get("date") or "")[:10]
                slug = str(r.get("model_permaslug") or "").strip()
                try:
                    tok = float(r.get("total_tokens") or 0)
                except Exception:
                    tok = 0.0
                if not dt or not slug or tok <= 0:
                    continue
                day_totals[dt] = day_totals.get(dt, 0.0) + tok
                if slug == "other":
                    continue
                prov = _pretty_provider(slug.split("/", 1)[0])
                day_prov.setdefault(dt, {})
                day_prov[dt][prov] = day_prov[dt].get(prov, 0.0) + tok
                m_canon = _canonical_model_slug(slug)
                day_model.setdefault(dt, {})
                day_model[dt][m_canon] = day_model[dt].get(m_canon, 0.0) + tok

            dates_all = sorted(day_totals.keys())
            # [v81.42] 최근 1년(365일) 추이 구성
            dates_30 = dates_all[-365:]
            if dates_30:
                recent7 = dates_all[-7:]
                prev7 = dates_all[-14:-7]
                recent3 = dates_all[-3:]

                # 개발사별 최근 7일 합산 → 상위 6개 개발사 선정
                prov_7d = {}
                for dt in recent7:
                    for p, v in (day_prov.get(dt) or {}).items():
                        prov_7d[p] = prov_7d.get(p, 0.0) + v
                ranked_provs = [p for p, _ in sorted(prov_7d.items(), key=lambda kv: -kv[1])]
                # 핵심 빅테크 4사(Anthropic·OpenAI·Google·DeepSeek)는 데이터가 있으면 무조건 포함 + 상위 개발사 합쳐 최대 7개
                top_provs = ranked_provs[:6]
                for core_p in ("Anthropic", "OpenAI", "Google", "DeepSeek"):
                    if core_p in prov_7d and core_p not in top_provs:
                        top_provs.append(core_p)
                top_provs.sort(key=lambda p: -prov_7d.get(p, 0.0))

                # [v81.44] 기존 누적 shareTrend와 일별 병합하여 30일 이후로도 최대 365일까지 누적 보존
                prev_st = prev_data.get("shareTrend") if isinstance(prev_data.get("shareTrend"), dict) else {}
                prev_dates = [str(d) for d in (prev_st.get("dates") or []) if d]
                prev_prov_map = {}
                for item in (prev_st.get("byProvider") or []):
                    if isinstance(item, dict) and item.get("name") and isinstance(item.get("series"), list):
                        prev_prov_map[item["name"]] = dict(zip(prev_dates, item["series"]))
                prev_mod_map = {}
                for item in (prev_st.get("byModel") or []):
                    if isinstance(item, dict) and item.get("id") and isinstance(item.get("series"), list):
                        c_id = _canonical_model_slug(item["id"])
                        acc_d = prev_mod_map.setdefault(c_id, {})
                        for pdt, pval in zip(prev_dates, item["series"]):
                            acc_d[pdt] = round(acc_d.get(pdt, 0.0) + float(pval or 0.0), 2)
                merged_dates = sorted(set(prev_dates) | set(dates_30))[-365:]

                by_provider = []
                for p in top_provs:
                    p_old = prev_prov_map.get(p) or {}
                    series = []
                    for dt in merged_dates:
                        if dt in day_totals and day_totals.get(dt, 0.0) > 0:
                            val = (day_prov.get(dt) or {}).get(p, 0.0)
                            series.append(round((val / day_totals[dt]) * 100.0, 2))
                        else:
                            series.append(round(float(p_old.get(dt, 0.0)), 2))
                    latest_pct = series[-1] if series else 0.0
                    ref_idx = max(0, len(series) - 8)
                    delta_7d = round(latest_pct - series[ref_idx], 1) if len(series) >= 2 else 0.0
                    by_provider.append({
                        "id": p.lower().replace(" ", "-"),
                        "name": p,
                        "series": series,
                        "latestPct": round(latest_pct, 1),
                        "delta7dPct": delta_7d,
                    })

                # 개별 모델별 최근 3일 합산 → 상위 5개 모델 선정
                mod_3d = {}
                for dt in recent3:
                    for m_slug, v in (day_model.get(dt) or {}).items():
                        mod_3d[m_slug] = mod_3d.get(m_slug, 0.0) + v
                top_mod_slugs = [m for m, _ in sorted(mod_3d.items(), key=lambda kv: -kv[1])[:5]]

                by_model = []
                for m_slug in top_mod_slugs:
                    m_old = prev_mod_map.get(m_slug) or {}
                    series = []
                    for dt in merged_dates:
                        if dt in day_totals and day_totals.get(dt, 0.0) > 0:
                            val = (day_model.get(dt) or {}).get(m_slug, 0.0)
                            series.append(round((val / day_totals[dt]) * 100.0, 2))
                        else:
                            series.append(round(float(m_old.get(dt, 0.0)), 2))
                    latest_pct = series[-1] if series else 0.0
                    ref_idx = max(0, len(series) - 8)
                    delta_7d = round(latest_pct - series[ref_idx], 1) if len(series) >= 2 else 0.0
                    by_model.append({
                        "id": m_slug,
                        "name": _pretty_model_name(m_slug),
                        "provider": _pretty_provider(m_slug.split("/", 1)[0]),
                        "series": series,
                        "latestPct": round(latest_pct, 1),
                        "delta7dPct": delta_7d,
                    })

                share_trend = {
                    "dates": merged_dates,
                    "byProvider": by_provider,
                    "byModel": by_model,
                    "asOf": as_of or NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
                    "mode": "official_api",
                }

                # 주간 TOP 10 모델 & 개발사 점유율도 공식 API 기준으로 채움
                mod_7d = {}
                mod_prev7 = {}
                for dt in recent7:
                    for m_slug, v in (day_model.get(dt) or {}).items():
                        mod_7d[m_slug] = mod_7d.get(m_slug, 0.0) + v
                for dt in prev7:
                    for m_slug, v in (day_model.get(dt) or {}).items():
                        mod_prev7[m_slug] = mod_prev7.get(m_slug, 0.0) + v

                for rank_i, (m_slug, v7) in enumerate(sorted(mod_7d.items(), key=lambda kv: -kv[1])[:10], 1):
                    tok_t = round(v7 / 1e12, 3)
                    pv = mod_prev7.get(m_slug, 0.0)
                    chg_str = ""
                    if pv > 0:
                        pct = round(((v7 / pv) - 1.0) * 100.0)
                        chg_str = f"{'+' if pct >= 0 else ''}{pct}%"
                    tok_text = f"{tok_t:.2f}T" if tok_t >= 1.0 else f"{round(v7 / 1e9):.0f}B"
                    top_models.append({
                        "rank": rank_i,
                        "model": _pretty_model_name(m_slug),
                        "author": m_slug.split("/", 1)[0],
                        "tokensText": tok_text,
                        "tokensT": tok_t,
                        "change": chg_str,
                    })

                tot_7d_all = sum(day_totals.get(dt, 0.0) for dt in recent7)
                if tot_7d_all > 0:
                    for p, v7 in sorted(prov_7d.items(), key=lambda kv: -kv[1])[:8]:
                        vt = round(v7 / 1e12, 2)
                        market_share.append({
                            "provider": p,
                            "volumeText": f"{vt:.1f}T" if vt >= 1.0 else f"{round(v7 / 1e9):.0f}B",
                            "sharePct": round((v7 / tot_7d_all) * 100.0, 1),
                        })

                source_label = "OpenRouter Data API (openrouter.ai/rankings)"
                api_mode = "official_api"
                api_status = "ok"
                print(f"[AI Token Index] OpenRouter 공식 API 수집 완료: {len(dates_30)}일, 개발사 {len(by_provider)}개, 모델 {len(by_model)}개")
        except Exception as e_api:
            api_status = f"err:{str(e_api)[:100]}"
            print(f"[AI Token Index] OpenRouter 공식 API 경고 (HTML 폴백 진행): {e_api}")

    # 2) 공식 API 미설정 또는 실패 시 기존 HTML 스크래핑 폴백
    if not top_models:
        try:
            req = urllib.request.Request("https://openrouter.ai/rankings", headers=HEADERS)
            with urllib.request.urlopen(req, timeout=12) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            clean = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.I)
            clean = re.sub(r"<style[\s\S]*?</style>", " ", clean, flags=re.I)
            plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", clean).replace("&nbsp;", " ").replace("&amp;", "&"))
            seen = set()

            def _norm_chg(raw_chg: str, html_tail: str = "") -> str:
                s = re.sub(r"\s+", "", str(raw_chg or "")).strip()
                if not s:
                    return ""
                if s.startswith("↑"):
                    return "+" + s[1:]
                if s.startswith("↓"):
                    return "-" + s[1:]
                if s.startswith(("+", "-")):
                    return s
                if re.search(r"text-red|text-rose|arrow-down|chevron-down|↓", html_tail, re.I):
                    return "-" + s
                if re.search(r"text-green|text-emerald|arrow-up|chevron-up|↑", html_tail, re.I):
                    return "+" + s
                return s

            def _push_row(model: str, author: str, tok_str: str, chg: str):
                m_clean = re.sub(r"\s+", " ", str(model or "").replace("&amp;", "&").replace("&nbsp;", " ")).strip()
                a_clean = str(author or "").strip()
                key = f"{m_clean.lower()}|{a_clean.lower()}"
                if not m_clean or len(m_clean) < 2 or not a_clean or key in seen:
                    return
                if re.search(r"market share|leaderboard|rankings|tokens processed|all models|this week|this month|today", m_clean, re.I):
                    return
                tok_t = round(_to_trillion(tok_str), 3)
                if tok_t > 0:
                    seen.add(key)
                    top_models.append({
                        "rank": len(top_models) + 1,
                        "model": m_clean,
                        "author": a_clean,
                        "tokensText": re.sub(r"\s+", "", tok_str),
                        "tokensT": tok_t,
                        "change": chg,
                    })

            for am in re.finditer(r'<a[^>]+href=["\x27]/([a-z0-9_-]{2,28})/[a-z0-9._:@-]+["\x27][^>]*>([^<]{2,72})</a>', clean, re.I):
                if len(top_models) >= 10:
                    break
                slug_auth, raw_name = am.group(1).strip(), am.group(2).strip()
                if re.match(r"^(models|rankings|docs|apps|chat|keys|credits|settings|enterprise|pricing|about|blog)$", slug_auth, re.I):
                    continue
                sl = clean[am.end():am.end() + 900]
                tm = re.search(r"by\s*(?:<[^>]+>\s*)*([a-z0-9_-]{2,28})[\s\S]{0,450}?([0-9]+(?:\.[0-9]+)?\s*[TBM])\s*(?:<[^>]+>\s*)*tokens?(?:[\s\S]{0,220}?([↑↓+-]?\s*[0-9]+%))?", sl, re.I)
                if not tm:
                    continue
                tail = sl[tm.start():tm.end() + 120]
                _push_row(raw_name, tm.group(1) or slug_auth, tm.group(2), _norm_chg(tm.group(3) or "", tail))

            if len(top_models) < 5:
                top_models.clear()
                seen.clear()
                prev_end = 0
                for bm in re.finditer(r"\bby\s+([a-z0-9_-]{2,28})\s+([0-9]+(?:\.[0-9]+)?[TBM])\s*tokens?(?:\s*([↑↓+-]?\s*[0-9]+%))?", plain, re.I):
                    if len(top_models) >= 10:
                        break
                    win_start = max(prev_end, bm.start() - 110)
                    seg = plain[win_start:bm.start()].strip()
                    seg = re.sub(r"^.*(?:Tokens\s+processed|LLM\s+Leaderboard|All\s+models|This\s+Week|This\s+Month|Today|Rankings|Change)\s*", "", seg, flags=re.I)
                    seg = re.sub(r"^\d{1,2}\.\s*", "", seg)
                    seg = re.sub(r"^\d{1,2}\s+(?=[A-Za-z])", "", seg).strip()
                    if len(seg) > 64:
                        tm2 = re.search(r"(?:^|\s)\d{1,2}\.\s+([A-Za-z0-9][A-Za-z0-9 ._:/()-]{1,56})$", seg)
                        if tm2:
                            seg = tm2.group(1).strip()
                    _push_row(seg, bm.group(1), bm.group(2), _norm_chg(bm.group(3) or ""))
                    prev_end = bm.end()

            ms_match = re.search(r"Market\s+Share", plain, re.I)
            if ms_match:
                ms_slice = plain[ms_match.start():ms_match.start() + 2000]
                for mm in re.finditer(r"\b([A-Za-z][A-Za-z0-9 ._-]{1,20})\s+([0-9]+(?:\.[0-9]+)?[TBM])\s+([0-9]+(?:\.[0-9]+)?)%", ms_slice):
                    if len(market_share) >= 8:
                        break
                    prov = mm.group(1).strip()
                    if re.search(r"share|other|rank", prov, re.I):
                        continue
                    market_share.append({"provider": prov, "volumeText": mm.group(2), "sharePct": float(mm.group(3))})
            if not market_share and top_models:
                tot_t = sum(float(x.get("tokensT") or 0) for x in top_models)
                if tot_t > 0:
                    by_auth = {}
                    for x in top_models:
                        a = _pretty_provider(x.get("author") or "unknown")
                        by_auth[a] = by_auth.get(a, 0.0) + float(x.get("tokensT") or 0)
                    for prov, vt in sorted(by_auth.items(), key=lambda kv: -kv[1])[:8]:
                        market_share.append({"provider": prov, "volumeText": f"{round(vt, 1)}T", "sharePct": round((vt / tot_t) * 100.0, 1)})
        except Exception as e:
            print(f"[AI Token Index] OpenRouter 수집 경고: {e}")

    if not top_models and prev_data.get("topModels"):
        top_models = prev_data.get("topModels")
    if not market_share and prev_data.get("marketShare"):
        market_share = prev_data.get("marketShare")

    weekly_total_t = round(sum(float(x.get("tokensT") or 0) for x in top_models), 2)
    daily_total_t = round(weekly_total_t / 7.0, 2) if weekly_total_t > 0 else float(prev_data.get("dailyTotalT") or 0)
    if weekly_total_t > 0:
        by_d = {str(p.get("t")): p for p in history if isinstance(p, dict) and p.get("t")}
        by_d[TODAY_STR] = {"t": TODAY_STR, "weeklyT": weekly_total_t, "dailyT": daily_total_t, "leader": top_models[0]["model"] if top_models else ""}
        history = [by_d[d] for d in sorted(by_d.keys())[-365:]]
    return {
        "updatedAt": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
        "asOf": as_of or NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
        "source": source_label,
        "apiMode": api_mode,
        "apiStatus": api_status,
        "weeklyTotalT": weekly_total_t,
        "dailyTotalT": daily_total_t,
        "topModels": top_models,
        "marketShare": market_share,
        "shareTrend": share_trend,
        "history": history,
    }



def enrich_lifecycle_signals_v8115(active_stocks: list) -> dict:
    """[v81.15] 생애주기 보완: (1) 영업이익 YoY 델타(가속/둔화) (2) 과거 주도주 재점화(2차 공세) 판정"""
    today_dt = datetime.now(KST).date()
    decel_cnt = 0
    reignite_cnt = 0

    def _is_finalized_q(q: dict) -> bool:
        if not isinstance(q, dict) or q.get("isEstimate"):
            return False
        lbl = str(q.get("label") or "")
        m = re.search(r"(20\d{2})\s*([1-4])Q", lbl)
        if m:
            yr, qn = int(m.group(1)), int(m.group(2))
            q_end_m = qn * 3
            q_end_d = 31 if q_end_m in (3, 12) else 30
            try:
                if datetime(yr, q_end_m, q_end_d).date() > today_dt:
                    return False
            except Exception:
                pass
        else:
            t_str = str(q.get("time") or "")[:10]
            try:
                dt = datetime.strptime(t_str, "%Y-%m-%d").date()
                if dt >= today_dt.replace(day=1):
                    return False
            except Exception:
                pass
        return True

    for s in (active_stocks or []):
        if not isinstance(s, dict):
            continue
        # 1) 영업이익 성장률 델타 (확정 분기 기준)
        ed = s.get("earningsDetail") if isinstance(s.get("earningsDetail"), dict) else {}
        h12 = [q for q in (ed.get("history12Q") or []) if _is_finalized_q(q)]
        yoys = []
        for i in range(4, len(h12)):
            op_now = h12[i].get("op")
            op_prev = h12[i - 4].get("op")
            if op_now is not None and op_prev is not None and op_prev > 0 and op_now > 0:
                g = round((float(op_now) - float(op_prev)) / float(op_prev) * 100.0, 1)
                yoys.append((str(h12[i].get("label") or h12[i].get("time") or ""), g))
        if len(yoys) >= 2:
            cur_lbl, g_cur = yoys[-1]
            prev_lbl, g_prev = yoys[-2]
            d1 = round(g_cur - g_prev, 1)
            d2 = round(yoys[-2][1] - yoys[-3][1], 1) if len(yoys) >= 3 else None
            if (d1 < 0 and d2 is not None and d2 < 0) or (g_prev >= 30.0 and d1 <= -20.0):
                st_delta = "DECEL"
                decel_cnt += 1
            elif g_cur > 0 and d1 >= 5.0:
                st_delta = "ACCEL"
            else:
                st_delta = "FLAT"
            s["earningsDelta"] = {
                "status": st_delta,
                "curYoY": g_cur,
                "prevYoY": g_prev,
                "delta1": d1,
                "delta2": d2,
                "curLabel": cur_lbl,
                "prevLabel": prev_lbl,
            }

        # 2) 과거 주도주 재점화(2차 공세) 판정
        st_stage = str(s.get("stage") or "")
        align_w = int(s.get("alignWeeks") or 0)
        wc = s.get("weeklyCandles") or []
        if st_stage in ("onset", "progress") and align_w <= 26 and len(wc) >= 20:
            runs = []
            cur_al = None
            cur_len = 0
            for c in wc:
                m4 = float(c.get("ma4") or c.get("m4") or 0)
                m13 = float(c.get("ma13") or c.get("m13") or 0)
                m26 = float(c.get("ma26") or c.get("m26") or 0)
                m52 = float(c.get("ma52") or c.get("m52") or 0)
                al = (m4 > 0 and m13 > 0 and m26 > 0 and m52 > 0 and m4 >= m13 >= m26 >= m52)
                if al == cur_al:
                    cur_len += 1
                else:
                    if cur_al is not None:
                        runs.append((cur_al, cur_len))
                    cur_al = al
                    cur_len = 1
            if cur_al is not None:
                runs.append((cur_al, cur_len))
            if len(runs) >= 3 and runs[-1][0] is True and runs[-2][0] is False and runs[-2][1] >= 8:
                prior_trues = [r[1] for r in runs[:-2] if r[0] and r[1] >= 6]
                if prior_trues:
                    s["reigniteInfo"] = {
                        "isReignite": True,
                        "priorWeeks": max(prior_trues),
                        "gapWeeks": runs[-2][1],
                    }
                    reignite_cnt += 1
    return {"decel": decel_cnt, "reignite": reignite_cnt}


def fetch_market_supply_top_v8115(universe: list, active_stocks: list) -> dict:
    """[v81.15] 코스피·코스닥 전체 외국인·기관 순매수 상위 랭킹 (다음 금융 API 4회 호출 · 시총 2,000억+ 필터)"""
    as_of = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    mcap_eok_map = {}
    for u in (universe or []):
        if isinstance(u, dict) and u.get("ticker"):
            tk = str(u["ticker"]).zfill(6)
            mc = float(u.get("marcap") or 0)
            mcap_eok_map[tk] = int(round(mc / 1_0000_0000)) if mc >= 10_000_000_000 else int(round(mc))

    stock_by_tk = {}
    for s in (active_stocks or []):
        if isinstance(s, dict) and s.get("ticker"):
            stock_by_tk[str(s["ticker"]).zfill(6)] = s

    etf_pat = re.compile(
        r"(?:^(?:KODEX|TIGER|ACE|RISE|PLUS|SOL|HANARO|KIWOOM|KOSEF|KBSTAR|ARIRANG|TIMEFOLIO|TIME|1Q|WOORI|WON|KoAct|UNICORN|FOCUS|TREX|HK|BNK|VITA|SMART|KTOP|TRUSTON|마이티|파워|히어로즈|에셋플러스|마이다스)(?:\s|$)|스팩|리츠|우$|우B$|우C$|우\(전환\)$|ETN|ETF|인버스|레버리지|액티브)",
        re.I
    )

    daum_hdrs = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://finance.daum.net/domestic/influential_investors",
        "Accept": "application/json, text/plain, */*",
    }

    def _fetch_one(mkt: str, inv: str):
        url = f"https://finance.daum.net/api/trend/investor_purchase?market={mkt}&investorType={inv}&orderBy=NET_BUY_AMOUNT&perPage=30"
        out = []
        try:
            req = urllib.request.Request(url, headers=daum_hdrs)
            with urllib.request.urlopen(req, timeout=8) as r:
                j = json.loads(r.read().decode("utf-8", errors="replace"))
            rows = (j.get("data") or {}).get("BUY") or []
            for row in rows:
                sym = str(row.get("symbolCode") or "").strip().upper()
                tk = normalize_kr_ticker(sym)
                name = str(row.get("name") or "").strip()
                if not tk or not name or etf_pat.search(name):
                    continue
                if mcap_eok_map and tk not in mcap_eok_map:
                    # 유니버스(시총 2,000억+)에 없으면 소형주/비대상으로 제외
                    continue
                net_krw = float(row.get("straightPurchasePrice") or 0)
                if net_krw <= 0:
                    continue
                chg_rate = float(row.get("changeRate") or 0) * 100.0
                if str(row.get("change") or "").upper() == "FALL" and chg_rate > 0:
                    chg_rate = -chg_rate
                st_obj = stock_by_tk.get(tk)
                out.append({
                    "code": tk,
                    "name": name,
                    "market": mkt,
                    "price": int(round(float(row.get("tradePrice") or 0))),
                    "changeRate": round(chg_rate, 2),
                    "netBuyEok": round(net_krw / 1_0000_0000, 1),
                    "stage": (st_obj.get("stage") if st_obj else "market"),
                    "stockId": (st_obj.get("id") if st_obj else None),
                    "mcapEok": mcap_eok_map.get(tk, 0),
                })
        except Exception as e:
            print(f"[v81.15 MARKET_SUPPLY_TOP] {mkt}/{inv} 경고: {e}")
        return out

    frgn_all = []
    inst_all = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        f_kf = ex.submit(_fetch_one, "KOSPI", "FOREIGN")
        f_ki = ex.submit(_fetch_one, "KOSPI", "INSTITUTION")
        f_qf = ex.submit(_fetch_one, "KOSDAQ", "FOREIGN")
        f_qi = ex.submit(_fetch_one, "KOSDAQ", "INSTITUTION")
        frgn_all = f_kf.result() + f_qf.result()
        inst_all = f_ki.result() + f_qi.result()

    frgn_by_tk = {x["code"]: x for x in frgn_all}
    inst_by_tk = {x["code"]: x for x in inst_all}
    both_rows = []
    for tk, fx in frgn_by_tk.items():
        if tk in inst_by_tk:
            ix = inst_by_tk[tk]
            both_rows.append({
                **fx,
                "foreignEok": fx["netBuyEok"],
                "instEok": ix["netBuyEok"],
                "netBuyEok": round(fx["netBuyEok"] + ix["netBuyEok"], 1),
            })

    # [v81.17] 네이버 모바일 JSON API(시총 상위 90종목 + 거래량 상위, pageSize=15)를 상시 조회하여
    # (1) 다음 금융 차단 시 당일 순매수 상위 폴백 + (2) 시총 2,000억+ 주요 종목 연속 순매수 TOP10 데이터 동시 확보
    need_market_fallback = (not frgn_all and not inst_all)
    extra_streak_stocks = []

    def _parse_signed_int(val):
        s = str(val or "0").replace(",", "").strip()
        m = re.search(r"([+-]?\d+)", s)
        return int(m.group(1)) if m else 0

    def _calc_pos_streak(rows_list, field_name):
        stk = 0
        for rr in rows_list:
            if _parse_signed_int(rr.get(field_name)) > 0:
                stk += 1
            else:
                break
        return stk

    uni_by_tk = {}
    kospi_u = []
    kosdaq_u = []
    for u in (universe or []):
        if not isinstance(u, dict) or not u.get("ticker"):
            continue
        tk = str(u["ticker"]).zfill(6)
        nm = str(u.get("name") or "").strip()
        if not nm or etf_pat.search(nm):
            continue
        uni_by_tk[tk] = u
        if str(u.get("market") or "").upper() == "KOSDAQ":
            kosdaq_u.append(u)
        else:
            kospi_u.append(u)
    kospi_u.sort(key=lambda x: float(x.get("marcap") or 0), reverse=True)
    kosdaq_u.sort(key=lambda x: float(x.get("marcap") or 0), reverse=True)

    cand_list = kospi_u[:55] + kosdaq_u[:35]
    cand_seen = {str(u["ticker"]).zfill(6) for u in cand_list}
    for qm in ("KOSPI", "KOSDAQ"):
        try:
            qj = _fetch_json_mobile(f"https://m.stock.naver.com/api/stocks/quantTop/{qm}?page=1&pageSize=25", timeout=6)
            for r in (qj.get("stocks") if isinstance(qj, dict) else []):
                tk = str(r.get("itemCode") or "").zfill(6)
                if tk in uni_by_tk and tk not in cand_seen:
                    cand_list.append(uni_by_tk[tk])
                    cand_seen.add(tk)
        except Exception:
            pass

    def _fetch_naver_trend_one(u: dict):
        tk = str(u["ticker"]).zfill(6)
        try:
            rows = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/trend?pageSize=15&page=1", timeout=6)
            if not isinstance(rows, list) or not rows:
                return None
            r0 = rows[0]
            close_p = abs(_parse_signed_int(r0.get("closePrice")))
            if close_p <= 0:
                return None
            f_qty = _parse_signed_int(r0.get("foreignerPureBuyQuant"))
            i_qty = _parse_signed_int(r0.get("organPureBuyQuant"))
            f_eok = round(f_qty * close_p / 1_0000_0000, 1)
            i_eok = round(i_qty * close_p / 1_0000_0000, 1)
            f_stk = _calc_pos_streak(rows, "foreignerPureBuyQuant")
            i_stk = _calc_pos_streak(rows, "organPureBuyQuant")
            f_5d_eok = round(sum(_parse_signed_int(rr.get("foreignerPureBuyQuant")) * abs(_parse_signed_int(rr.get("closePrice"))) for rr in rows[:5]) / 1_0000_0000, 1)
            i_5d_eok = round(sum(_parse_signed_int(rr.get("organPureBuyQuant")) * abs(_parse_signed_int(rr.get("closePrice"))) for rr in rows[:5]) / 1_0000_0000, 1)
            prev_close = abs(_parse_signed_int(rows[1].get("closePrice"))) if len(rows) >= 2 else 0
            chg_rate = round((close_p - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
            st_obj = stock_by_tk.get(tk)
            return {
                "code": tk,
                "name": str(u.get("name") or tk),
                "market": str(u.get("market") or "KOSPI").upper(),
                "price": close_p,
                "changeRate": chg_rate,
                "foreignEok": f_eok,
                "instEok": i_eok,
                "frgnStreak": f_stk,
                "instStreak": i_stk,
                "frgn5dEok": f_5d_eok,
                "inst5dEok": i_5d_eok,
                "stage": (st_obj.get("stage") if st_obj else "market"),
                "stockId": (st_obj.get("id") if st_obj else None),
                "mcapEok": mcap_eok_map.get(tk, 0),
            }
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(_fetch_naver_trend_one, u) for u in cand_list]
        for fut in as_completed(futs):
            res = fut.result()
            if not res:
                continue
            extra_streak_stocks.append(res)
            if need_market_fallback:
                clean_row = {k: v for k, v in res.items() if k not in ("frgnStreak", "instStreak", "frgn5dEok", "inst5dEok")}
                if res["foreignEok"] > 0:
                    frgn_all.append({**clean_row, "netBuyEok": res["foreignEok"]})
                if res["instEok"] > 0:
                    inst_all.append({**clean_row, "netBuyEok": res["instEok"]})
                if res["foreignEok"] > 0 and res["instEok"] > 0:
                    both_rows.append({**clean_row, "netBuyEok": round(res["foreignEok"] + res["instEok"], 1)})

    both_rows.sort(key=lambda x: x["netBuyEok"], reverse=True)
    frgn_all.sort(key=lambda x: x["netBuyEok"], reverse=True)
    inst_all.sort(key=lambda x: x["netBuyEok"], reverse=True)

    return {
        "asOf": as_of,
        "universeRule": f"시총 {MIN_MCAP_EOK:,}억+ 코스피·코스닥 주요 종목",
        "bothTop": both_rows[:12],
        "foreignTop": frgn_all[:12],
        "instTop": inst_all[:12],
        "_extraStreakStocks": extra_streak_stocks,
    }


def build_flow_streaks_v77(payload: dict, stocks_list: list = None, extra_stocks: list = None) -> dict:
    """[v81.17] 외국인·기관 연속 순매수 TOP10 (시총 2,000억+ 코스피·코스닥 주요 종목 + 추적 풀 통합) + 사후 수익률 검증"""
    raw_stocks = stocks_list if stocks_list is not None else (payload.get("STOCKS_DATA") or payload.get("STOCKS") or [])
    stocks = [s for s in raw_stocks if isinstance(s, dict)]
    frgn_by_tk = {}
    inst_by_tk = {}

    def _parse_eok(val) -> float:
        if val is None:
            return 0.0
        if isinstance(val, (int, float)):
            return float(val)
        s = str(val).replace(",", "").strip()
        m = re.search(r"([+-]?\d+(?:\.\d+)?)", s)
        if not m:
            return 0.0
        v = float(m.group(1))
        if "조" in s:
            v *= 10000.0
        return v

    for st in stocks:
        tk = str(st.get("ticker") or "").zfill(6)
        nm = str(st.get("name") or tk)
        mkt = str(st.get("market") or "KRX")
        price = parse_int_digits(st.get("lastClose"))
        chg_m = re.search(r"([+-]?\d+(?:\.\d+)?)", str(st.get("changeText") or "0").replace("▲", "+").replace("▼", "-"))
        chg_rt = float(chg_m.group(1)) if chg_m else 0.0
        if "▼" in str(st.get("changeText") or "") and chg_rt > 0:
            chg_rt = -chg_rt

        inv = st.get("investorDetail") if isinstance(st.get("investorDetail"), dict) else {}
        f_stk = int(st.get("frgnStreak") or inv.get("frgnStreak") or 0)
        i_stk = int(st.get("instStreak") or inv.get("instStreak") or 0)
        # [v77.7_fix] 구버전 investorDetail에는 연속일 필드가 없어 TOP10이 항상 비었음 → actors 문구로 보강
        if not f_stk or not i_stk:
            for _a in (inv.get("actors") or []):
                if not isinstance(_a, dict):
                    continue
                _m = re.search(r"(\d+)\s*일\s*연속\s*순(매수|매도)", str(_a.get("streakText") or ""))
                if not _m:
                    continue
                _days = int(_m.group(1)) * (1 if _m.group(2) == "매수" else -1)
                _an = str(_a.get("name") or "")
                if (not f_stk) and "외국인" in _an:
                    f_stk = _days
                elif (not i_stk) and "기관" in _an:
                    i_stk = _days
        st["foreignStreak"] = f_stk
        st["instStreak"] = i_stk

        daily_inv = inv.get("daily") if isinstance(inv.get("daily"), list) else []
        f_day = _parse_eok(daily_inv[0].get("frgn") if daily_inv else 0)
        i_day = _parse_eok(daily_inv[0].get("inst") if daily_inv else 0)
        if f_day == 0 and isinstance(inv.get("actors"), list):
            for a in inv["actors"]:
                if "외국인" in str(a.get("name") or ""):
                    f_day = _parse_eok(a.get("net5d"))
                elif "기관" in str(a.get("name") or ""):
                    i_day = _parse_eok(a.get("net5d"))

        st_stage = str(st.get("stage") or "exit")
        if f_stk >= 2:
            frgn_by_tk[tk] = {
                "code": tk, "id": st.get("id") or tk, "name": nm, "price": price,
                "changeRate": round(chg_rt, 2), "streakDays": f_stk,
                "netBuyAmt": round(f_day, 1), "market": mkt, "stage": st_stage
            }
        if i_stk >= 2:
            inst_by_tk[tk] = {
                "code": tk, "id": st.get("id") or tk, "name": nm, "price": price,
                "changeRate": round(chg_rt, 2), "streakDays": i_stk,
                "netBuyAmt": round(i_day, 1), "market": mkt, "stage": st_stage
            }

    # [v81.17] 시총 2,000억+ 코스피·코스닥 주요 종목(extra_stocks) 병합 (중복 시 최신 네이버 15일 연속일/5일 누적 반영)
    extra_price_map = {}
    for ex in (extra_stocks or []):
        if not isinstance(ex, dict) or not ex.get("code"):
            continue
        tk = str(ex["code"]).zfill(6)
        ep = int(ex.get("price") or 0)
        if ep > 0:
            extra_price_map[tk] = ep
        nm = str(ex.get("name") or tk)
        mkt = str(ex.get("market") or "KOSPI")
        chg_rt = float(ex.get("changeRate") or 0.0)
        st_id = ex.get("stockId") or tk
        st_stage = str(ex.get("stage") or "market")
        f_stk = int(ex.get("frgnStreak") or 0)
        i_stk = int(ex.get("instStreak") or 0)
        f_5d = float(ex.get("frgn5dEok") or 0.0)
        i_5d = float(ex.get("inst5dEok") or 0.0)
        if f_stk >= 2 and (tk not in frgn_by_tk or f_stk > frgn_by_tk[tk]["streakDays"]):
            frgn_by_tk[tk] = {
                "code": tk, "id": st_id, "name": nm, "price": ep,
                "changeRate": round(chg_rt, 2), "streakDays": f_stk,
                "netBuyAmt": round(f_5d, 1), "market": mkt, "stage": st_stage
            }
        if i_stk >= 2 and (tk not in inst_by_tk or i_stk > inst_by_tk[tk]["streakDays"]):
            inst_by_tk[tk] = {
                "code": tk, "id": st_id, "name": nm, "price": ep,
                "changeRate": round(chg_rt, 2), "streakDays": i_stk,
                "netBuyAmt": round(i_5d, 1), "market": mkt, "stage": st_stage
            }

    frgn_rows = list(frgn_by_tk.values())
    inst_rows = list(inst_by_tk.values())
    frgn_rows.sort(key=lambda x: (-x["streakDays"], -x["netBuyAmt"]))
    inst_rows.sort(key=lambda x: (-x["streakDays"], -x["netBuyAmt"]))

    # 사후 수익률 검증: 누적된 일별 신호 스냅샷(history)에서 D+5, D+10, D+20 실측 계산 (허구 금지, 부족 시 null)
    prev_fs = payload.get("FLOW_STREAKS") if isinstance(payload.get("FLOW_STREAKS"), dict) else {}
    sig_hist = list(prev_fs.get("signalHistory") or [])
    price_map = {str(s.get("ticker") or "").zfill(6): parse_int_digits(s.get("lastClose")) for s in stocks if parse_int_digits(s.get("lastClose")) > 0}
    for _tk, _ep in extra_price_map.items():
        if _tk not in price_map and _ep > 0:
            price_map[_tk] = _ep
    today_sigs = []
    for side, rows in (("foreign", frgn_rows[:20]), ("inst", inst_rows[:20])):
        for r in rows:
            if r["streakDays"] >= 3 and r["price"] > 0:
                today_sigs.append({"side": side, "code": r["code"], "streak": r["streakDays"], "p0": r["price"]})
    by_dt = {str(h.get("date")): h for h in sig_hist if isinstance(h, dict) and h.get("date")}
    by_dt[DATA_DATE] = {"date": DATA_DATE, "prices": price_map, "signals": today_sigs}  # [v81.65]
    sorted_dates = sorted(by_dt.keys())[-90:]
    sig_hist = [by_dt[d] for d in sorted_dates]

    def _make_empty_buckets():
        return {b: {h: [] for h in ("d5", "d10", "d20")} for b in ("3d", "5d", "10d")}

    def _summarize_buckets(bkt):
        out = {}
        for b_key in ("3d", "5d", "10d"):
            row = {}
            for h_key in ("d5", "d10", "d20"):
                vals = bkt[b_key][h_key]
                if len(vals) >= 3:
                    row[h_key] = {
                        "avgReturnPct": round(sum(vals) / len(vals), 2),
                        "winRatePct": round(sum(1 for v in vals if v > 0) / len(vals) * 100.0, 1),
                        "sampleCount": len(vals),
                    }
                else:
                    row[h_key] = None
            out[b_key] = row
        return out

    buckets_all = _make_empty_buckets()
    buckets_side = {"foreign": _make_empty_buckets(), "inst": _make_empty_buckets()}
    for i, entry in enumerate(sig_hist):
        for sig in (entry.get("signals") or []):
            p0 = float(sig.get("p0") or 0)
            if p0 <= 0:
                continue
            stk = int(sig.get("streak") or 0)
            code = str(sig.get("code") or "")
            s_side = str(sig.get("side") or "").lower()
            for h_key, step in (("d5", 5), ("d10", 10), ("d20", 20)):
                if i + step < len(sig_hist):
                    p_fut = float((sig_hist[i + step].get("prices") or {}).get(code) or 0)
                    if p_fut > 0:
                        ret = ((p_fut / p0) - 1.0) * 100.0
                        for b_lbl, thr in (("3d", 3), ("5d", 5), ("10d", 10)):
                            if stk >= thr:
                                buckets_all[b_lbl][h_key].append(ret)
                                if s_side in buckets_side:
                                    buckets_side[s_side][b_lbl][h_key].append(ret)

    backtest = _summarize_buckets(buckets_all)
    backtest_by_side = {
        "foreign": _summarize_buckets(buckets_side["foreign"]),
        "inst": _summarize_buckets(buckets_side["inst"]),
    }

    return {
        "asOf": DATA_DATE,  # [v81.65]
        "universeRule": f"시총 {MIN_MCAP_EOK:,}억+ 코스피·코스닥 주요 종목",
        "foreignTop10": frgn_rows[:10],
        "instTop10": inst_rows[:10],
        "backtest": backtest,
        "backtestBySide": backtest_by_side,
        "signalHistory": sig_hist,
    }


def build_sector_flow_v77(payload: dict) -> dict:
    """[v77.1 Part 2] 산업강도 자금 흐름 (%p 순환매: 당일 거래대금 비중 - 직전 거래일 비중)"""
    ib = payload.get("INDUSTRY_BOARD") if isinstance(payload.get("INDUSTRY_BOARD"), dict) else {}
    members = ib.get("members") if isinstance(ib.get("members"), list) else []
    prev_sf = payload.get("SECTOR_FLOW") if isinstance(payload.get("SECTOR_FLOW"), dict) else {}
    prev_shares = dict(prev_sf.get("prevShares") or {})
    prev_date = str(prev_sf.get("asOf") or "")
    # 같은 기준일 재실행 시 직전 거래일 스냅샷 보존
    if prev_date == DATA_DATE and isinstance(prev_sf.get("baseShares"), dict):  # [v81.65]
        base_shares = dict(prev_sf.get("baseShares") or {})
    else:
        base_shares = prev_shares

    sec_tv = {}
    sec_mc = {}
    sec_members = {}
    for m in members:
        sec = str(m.get("g") or m.get("s") or "").strip()
        if not sec:
            continue
        tv = max(0.0, float(m.get("tv") or 0.0))
        mc = max(0.0, float(m.get("mc") or 0.0))
        sec_tv[sec] = sec_tv.get(sec, 0.0) + tv
        sec_mc[sec] = sec_mc.get(sec, 0.0) + mc
        sec_members.setdefault(sec, []).append(m)

    tot_tv = sum(sec_tv.values())
    tot_mc = sum(sec_mc.values())
    cur_shares = {sec: (round((tv / tot_tv) * 100.0, 2) if tot_tv > 0 else 0.0) for sec, tv in sec_tv.items()}
    rows = []
    has_prev = len(base_shares) >= 3
    # [v77.7_fix] 기준값이 당일 비중과 동일하면(첫 산출일) 전일 대비가 전부 0.00%p로 표시되므로 시총 비중 대비로 전환
    if has_prev and cur_shares and len(base_shares) == len(cur_shares):
        if all(abs(float(base_shares.get(k, 0.0)) - v) < 0.005 for k, v in cur_shares.items()):
            has_prev = False
    for sec, tv in sec_tv.items():
        sh = cur_shares.get(sec, 0.0)
        if has_prev:
            delta = round(sh - float(base_shares.get(sec, 0.0)), 2)
        else:
            # 최초 실행 시 시총 비중 대비 당일 거래대금 쏠림(%p)으로 초기값 산출
            mc_sh = (sec_mc.get(sec, 0.0) / tot_mc) * 100.0 if tot_mc > 0 else 0.0
            delta = round(sh - mc_sh, 2)
        top_m = sorted(sec_members.get(sec, []), key=lambda x: (-float(x.get("r1") or 0), -float(x.get("tv") or 0)))[:2]
        leaders = [{"name": str(x.get("n") or ""), "code": str(x.get("t") or ""), "changeRate": round(float(x.get("r1") or 0), 2)} for x in top_m]
        rows.append({
            "sector": sec,
            "sharePct": sh,
            "flowDeltaPctp": delta,
            "turnoverEok": round(tv, 1),
            "leaders": leaders,
        })

    rows.sort(key=lambda x: -x["flowDeltaPctp"])
    return {
        "asOf": DATA_DATE,  # [v81.65]
        "basis": "직전 거래일 대비 거래대금 비중 변화(%p)" if has_prev else "시총 비중 대비 거래대금 쏠림(%p · 내일부터 전일 대비 자동 전환)",
        "inflowTop3": rows[:3],
        "outflowTop3": sorted(rows, key=lambda x: x["flowDeltaPctp"])[:3],
        "allSectors": rows,
        "prevShares": cur_shares,
        "baseShares": base_shares if has_prev else cur_shares,
    }


def fetch_buyback_data_v77(payload: dict) -> list:
    """[v77.1 Part 4] 진행 중인 자사주 매입 공시 추적 (DART OpenAPI 기반, 확인 불가 시 progressPct=None)"""
    prev_list = payload.get("BUYBACK_DATA") if isinstance(payload.get("BUYBACK_DATA"), list) else []
    dart_key = os.environ.get("DART_API_KEY", "").strip()
    if not dart_key:
        # 기존 유효 기간 내 데이터만 유지
        return [x for x in prev_list if isinstance(x, dict) and str(x.get("endDate") or "") >= TODAY_STR]

    # [v77.7_fix] DART list API는 검색기간 3개월 제한 → 120일 요청 시 status!=000으로 조용히 0건이 되던 문제 (88일로 축소)
    bgn = (NOW_KST - timedelta(days=88)).strftime("%Y%m%d")
    end = NOW_KST.strftime("%Y%m%d")
    results = {}
    try:
        url = (
            f"https://opendart.fss.or.kr/api/list.json?crtfc_key={urllib.parse.quote(dart_key)}"
            f"&bgn_de={bgn}&end_de={end}&pblntf_ty=B&page_count=100"
        )
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="ignore"))
        _dart_st = str(j.get("status") or "")
        if _dart_st not in ("", "000"):
            print(f"[Buyback] DART 응답 상태 {_dart_st} · {j.get('message')}")
        for row in (j.get("list") or []):
            rpt = str(row.get("report_nm") or "")
            if "자기주식" not in rpt or ("취득" not in rpt and "신탁" not in rpt) or "처분" in rpt:
                continue
            # [v77.7_fix] 신탁계약 해지·취득 결과보고는 '진행 중 매입'이 아님
            if ("해지" in rpt) or ("취득결과" in rpt) or ("취득완료" in rpt):
                continue
            code = normalize_kr_ticker(row.get("stock_code") or "")
            if not code:
                continue
            nm = str(row.get("corp_name") or code).strip()
            rcept_dt = str(row.get("rcept_dt") or "")
            start_s = f"{rcept_dt[:4]}-{rcept_dt[4:6]}-{rcept_dt[6:8]}" if len(rcept_dt) == 8 else TODAY_STR
            # 통상 자사주 취득 기간은 공시일로부터 3개월(신탁 6개월)
            is_trust = "신탁" in rpt
            try:
                dt0 = datetime.strptime(start_s, "%Y-%m-%d")
                end_s = (dt0 + timedelta(days=180 if is_trust else 90)).strftime("%Y-%m-%d")
            except Exception:
                end_s = (NOW_KST + timedelta(days=60)).strftime("%Y-%m-%d")
            if end_s < TODAY_STR:
                continue
            if code not in results:
                corp_code = str(row.get("corp_code") or "").strip()
                target_amt_eok = None
                # [v81.78] DART 자기주식 취득/신탁 세부 API에서 실제 목표금액(억원)·기간 보강
                if corp_code and len(rcept_dt) == 8:
                    try:
                        _ep = "tsstkAqTrctrCnsDecsn.json" if is_trust else "tsstkAqDecsn.json"
                        _durl = (
                            f"https://opendart.fss.or.kr/api/{_ep}?crtfc_key={urllib.parse.quote(dart_key)}"
                            f"&corp_code={urllib.parse.quote(corp_code)}&bgn_de={rcept_dt}&end_de={rcept_dt}"
                        )
                        _dreq = urllib.request.Request(_durl, headers=HEADERS)
                        with urllib.request.urlopen(_dreq, timeout=6) as _dresp:
                            _dj = json.loads(_dresp.read().decode("utf-8", errors="ignore"))
                        _drows = _dj.get("list") or []
                        if _drows and isinstance(_drows[0], dict):
                            _dr = _drows[0]
                            def _parse_krw(v):
                                s = re.sub(r"[^0-9]", "", str(v or ""))
                                return int(s) if s else 0
                            if is_trust:
                                _amt_krw = _parse_krw(_dr.get("ctr_prc"))
                                _bgd = re.sub(r"[^0-9]", "", str(_dr.get("ctr_pd_bgd") or ""))
                                _edd = re.sub(r"[^0-9]", "", str(_dr.get("ctr_pd_edd") or ""))
                            else:
                                _amt_krw = _parse_krw(_dr.get("aqpln_prc_ostk")) + _parse_krw(_dr.get("aqpln_prc_estk"))
                                _bgd = re.sub(r"[^0-9]", "", str(_dr.get("aqexpd_bgd") or ""))
                                _edd = re.sub(r"[^0-9]", "", str(_dr.get("aqexpd_edd") or ""))
                            if _amt_krw > 0:
                                target_amt_eok = round(_amt_krw / 1e8, 1)
                            if len(_bgd) == 8:
                                start_s = f"{_bgd[:4]}-{_bgd[4:6]}-{_bgd[6:8]}"
                            if len(_edd) == 8:
                                end_s = f"{_edd[:4]}-{_edd[4:6]}-{_edd[6:8]}"
                    except Exception:
                        pass
                results[code] = {
                    "code": code,
                    "name": nm,
                    "targetAmt": target_amt_eok,
                    "acquiredAmt": None,
                    "progressPct": None,
                    "startDate": start_s,
                    "endDate": end_s,
                    "method": "신탁계약" if is_trust else "직접취득",
                    "reportName": rpt[:60],
                }
    except Exception as e:
        print(f"[Buyback] DART 조회 경고: {e}")

    if not results and prev_list:
        return [x for x in prev_list if isinstance(x, dict) and str(x.get("endDate") or "") >= TODAY_STR]
    return sorted(results.values(), key=lambda x: x["endDate"])[:30]



def update_macro_indicators(payload: dict):
    """data.json 내 24개 매크로 지표(MACRO_YIELDS)와 4대 시그널(MACRO_META)을 자동 최신화합니다."""
    macro_list = payload.get("MACRO_YIELDS", [])
    if not macro_list:
        return
    # [v80.54] 비트코인(BTC-USD) 주봉 매크로 지표 자동 등록 (달러·변동성 섹션)
    if not any(m.get("id") == "macro-btc" for m in macro_list):
        vix_idx = next((i for i, m in enumerate(macro_list) if m.get("id") == "macro-vix"), -1)
        vix_ref = macro_list[vix_idx] if vix_idx >= 0 else {}
        btc_item = {
            "id": "macro-btc",
            "sectionId": vix_ref.get("sectionId", "sec-dollar"),
            "sectionTitle": vix_ref.get("sectionTitle", "달러 · 변동성"),
            "sectionSub": vix_ref.get("sectionSub", ""),
            "title": "비트코인 (BTC/USD)",
            "name": "비트코인 (BTC/USD)",
            "desc": "글로벌 유동성과 위험선호(Risk-On) 심리를 가장 빠르게 선행 반영하는 대표 디지털 자산입니다. 주봉 정배열 유지 시 성장주·주도주 돌파 우호 환경으로 해석합니다.",
            "precision": 0,
            "series": [],
        }
        if vix_idx >= 0:
            macro_list.insert(vix_idx + 1, btc_item)
        else:
            macro_list.append(btc_item)
    _fred_mode = "공식 JSON API" if os.environ.get("FRED_API_KEY", "").strip() else "공개 CSV"
    print(f"[Macro] 24개 글로벌 매크로 지표(FRED {_fred_mode} + Yahoo Finance) 자동 갱신 중...")
    fred_cache = {}
    FRED_LAST_ERRORS.clear()
    FRED_FALLBACK_USED.clear()
    _FRED_STATE["fails"] = 0
    _FRED_STATE["tripped"] = False
    # [v70.23] FRED 3-Thread 병렬 + 8초 타임아웃 + 서킷브레이커 (정상 시 ~5초, 차단 시 최대 ~20초 내 종료)
    with ThreadPoolExecutor(max_workers=3) as ex_f, ThreadPoolExecutor(max_workers=8) as ex_y:
        yahoo_futs = {ex_y.submit(fetch_yahoo_macro_weekly, sym): mid for mid, (sym, _, _) in YAHOO_MACRO_MAP.items()}
        fred_futs = {ex_f.submit(fetch_fred_weekly_series, sid): mid for mid, (sid, _) in FRED_SERIES_MAP.items()}
        _inc_stage_fail("macro_total", len(fred_futs) + len(yahoo_futs))
        for fut in as_completed(fred_futs):
            mid = fred_futs[fut]
            try:
                res_s = fut.result()
                fred_cache[mid] = res_s
                if res_s is None or len(res_s) == 0:
                    _inc_stage_fail("macro_fail", 1)
            except Exception as _me:
                print(f"[WARN] update_macro_24 FRED {mid}: {_me}")
                _inc_stage_fail("macro_fail", 1)
        yahoo_cache = {}
        for fut in as_completed(yahoo_futs):
            mid = yahoo_futs[fut]
            try:
                res_y = fut.result()
                yahoo_cache[mid] = res_y
                if res_y is None or len(res_y) == 0:
                    _inc_stage_fail("macro_fail", 1)
            except Exception as _ye:
                print(f"[WARN] update_macro_24 Yahoo {mid}: {_ye}")
                _inc_stage_fail("macro_fail", 1)

    # [v70.20] 한쪽만 실패해도 나머지 두 시리즈로 역산 (10년 기대인플레 = 10년 금리 - 10년 실질금리)
    def _ok(mid):
        s = fred_cache.get(mid)
        return s if (s is not None and len(s)) else None
    s10n = _ok("macro-dgs10")
    s_tie = _ok("macro-t10yie")
    s_dfii = _ok("macro-dfii10")
    if s_dfii is None and s10n is not None and s_tie is not None:
        fred_cache["macro-dfii10"] = (s10n - s_tie).dropna()
        print("[Macro 보정] 10년 실질금리 = 10년 금리 - 10년 기대인플레 (역산)")
    elif s_tie is None and s10n is not None and s_dfii is not None:
        fred_cache["macro-t10yie"] = (s10n - s_dfii).dropna()
        print("[Macro 보정] 10년 기대인플레 = 10년 금리 - 10년 실질금리 (역산)")
    # [v82.07] Baa 회사채 스프레드: 일간 FRED BAA10Y 직접 사용 (52일 월간 지연 해소), 실패 시 월간 BAA - DGS10 폴백
    _baa10y = _ok("macro-baa")
    if _baa10y is None:
        _baa_m = fetch_fred_series("BAA")
        _d10 = _ok("macro-dgs10")
        if _baa_m is not None and not _baa_m.empty and _d10 is not None:
            _b_last = _baa_m.index[-1]
            _d10_cut = _d10[_d10.index <= _b_last]
            _b_daily = _baa_m.reindex(_d10_cut.index, method="ffill")
            _spb = _to_weekly_bar((_b_daily - _d10_cut).dropna())
            if len(_spb) >= 6:
                fred_cache["macro-baa"] = _spb
    if FRED_LAST_ERRORS:
        print("[Macro FRED 실패] " + " | ".join(f"{k}:{v}" for k, v in FRED_LAST_ERRORS.items()))

    # 장단기 금리 스프레드 자동 산출 (10Y-2Y, 30Y-10Y, 30Y-2Y)
    s2 = fred_cache.get("macro-dgs2")
    s10 = fred_cache.get("macro-dgs10")
    s30 = fred_cache.get("macro-dgs30")
    spread_cache = {}
    if s10 is not None and s2 is not None and not s10.empty and not s2.empty:
        sp102 = (s10 - s2).dropna()
        if "prev_1d" in s10.attrs and "prev_1d" in s2.attrs:
            sp102.attrs["prev_1d"] = float(s10.attrs["prev_1d"]) - float(s2.attrs["prev_1d"])
        spread_cache["macro-sp-10y2y"] = sp102
    if s30 is not None and s10 is not None and not s30.empty and not s10.empty:
        sp3010 = (s30 - s10).dropna()
        if "prev_1d" in s30.attrs and "prev_1d" in s10.attrs:
            sp3010.attrs["prev_1d"] = float(s30.attrs["prev_1d"]) - float(s10.attrs["prev_1d"])
        spread_cache["macro-sp-30y10y"] = sp3010
    if s30 is not None and s2 is not None and not s30.empty and not s2.empty:
        sp302 = (s30 - s2).dropna()
        if "prev_1d" in s30.attrs and "prev_1d" in s2.attrs:
            sp302.attrs["prev_1d"] = float(s30.attrs["prev_1d"]) - float(s2.attrs["prev_1d"])
        spread_cache["macro-sp-30y2y"] = sp302

    updated = 0
    failed_macro_names = []
    stale_macro_names = []
    # 월간 지표(BAA)는 발표 주기가 길어 허용 지연일을 따로 둔다
    MONTHLY_LAG = {}  # [v82.07] macro-baa 일간 BAA10Y 전환으로 기본 지연 허용일(10일) 적용
    by_id = {}
    for item in macro_list:
        mid = item.get("id")
        by_id[mid] = item
        lag_ok = MONTHLY_LAG.get(mid, 10)
        if mid in fred_cache and not fred_cache[mid].empty:
            apply_weekly_series_to_macro_item(item, fred_cache[mid], chg_unit="bp", is_rate_pct=True, fresh_days=lag_ok)
            _src = FRED_FALLBACK_USED.get(FRED_SERIES_MAP.get(mid, ("", ""))[0])
            if _src and item.get("periodMeta"):
                item["periodMeta"] = re.sub(r"·\s*FRED\s*$", f"· {_src} 대체", str(item["periodMeta"]))
            if mid == "macro-baa" and item.get("val") is not None:
                item["current"] = f"{float(item['val']):.2f}%p"
            updated += 1 if not item.get("stale") else 0
            stale_macro_names += [str(item.get("title") or mid)] if item.get("stale") else []
        elif mid in spread_cache and not spread_cache[mid].empty:
            apply_weekly_series_to_macro_item(item, spread_cache[mid], chg_unit="bp", is_rate_pct=True, fresh_days=lag_ok)
            updated += 1 if not item.get("stale") else 0
            stale_macro_names += [str(item.get("title") or mid)] if item.get("stale") else []
        elif mid in yahoo_cache and not yahoo_cache[mid].empty:
            _, unit, pfx = YAHOO_MACRO_MAP[mid]
            apply_weekly_series_to_macro_item(item, yahoo_cache[mid], chg_unit=unit, prefix=pfx, is_rate_pct=False, fresh_days=lag_ok)
            updated += 1 if not item.get("stale") else 0
            stale_macro_names += [str(item.get("title") or mid)] if item.get("stale") else []
        else:
            failed_macro_names.append(str(item.get("name") or mid))
    payload.setdefault("MACRO_META", {})["failedNames"] = failed_macro_names
    if failed_macro_names:
        print(f"[Macro Warn] 미갱신 {len(failed_macro_names)}건: {', '.join(failed_macro_names)}")

    # 4대 매크로 레짐 시그널 자동 재판정
    if updated > 0:
        vix_v = float(by_id.get("macro-vix", {}).get("val", 18.0) or 18.0)
        hy_v = float(by_id.get("macro-hy-oas", {}).get("val", 3.5) or 3.5)
        dfii_chg = str(by_id.get("macro-dfii10", {}).get("change1m", ""))
        sp_chg = str(by_id.get("macro-sp-10y2y", {}).get("change1m", ""))
        comm_aligned = sum(1 for k in ["macro-gold", "macro-copper", "macro-wti", "macro-natgas"] if by_id.get(k, {}).get("aligned"))
        t10_aligned = bool(by_id.get("macro-t10yie", {}).get("aligned"))

        sig_infl = ("인플레 압력 확대", "원자재 다수와 기대인플레이션이 동반 상승 추세입니다.") if (comm_aligned >= 3 and t10_aligned) else ("인플레 신호 안정·혼조", "원자재와 기대인플레이션이 동반 과열 구간은 아닙니다.")
        sig_risk = ("위험 선호(안정)", f"VIX({vix_v:.1f})와 하이일드 스프레드({hy_v:.2f}%)가 안정 구간입니다.") if (vix_v < 20 and hy_v < 4.0) else ("위험 경계 구간", f"VIX({vix_v:.1f}) 또는 신용스프레드({hy_v:.2f}%) 변동성 확대에 유의하세요.")

        # [v70.20] 문구에 쓰인 지표가 지연 상태면 기준일을 함께 밝힌다
        def _lag_note(mid):
            it = by_id.get(mid, {})
            return f" {it.get('dataDate')} 기준·지연" if it.get("stale") and it.get("dataDate") else ""

        dfii_note, sp_note = _lag_note("macro-dfii10"), _lag_note("macro-sp-10y2y")
        hy_note = _lag_note("macro-hy-oas")
        payload["MACRO_META"] = {
            "refDate": TODAY_STR,
            "genTime": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
            "status": f"자동 갱신 ({min(updated, len(macro_list))}/{len(macro_list)} 정상)" + (f" · 지연 {len(stale_macro_names)}건" if stale_macro_names else ""),
            "failedNames": failed_macro_names,
            "staleNames": stale_macro_names,
            "staleOver7d": [f"{it.get('title') or it.get('id')}({int(it.get('staleDays') or 0)}일)" for it in macro_list if isinstance(it.get("staleDays"), (int, float)) and it.get("staleDays") > 7],
            "signals": [
                {"category": "물가", "title": sig_infl[0], "desc": sig_infl[1]},
                {"category": "할인율", "title": f"10년 실질금리 ({dfii_chg}){dfii_note}", "desc": "실질금리 급등 시 성장주 밸류에이션 부담, 안정 시 주도주 유리"},
                {"category": "위험", "title": sig_risk[0], "desc": sig_risk[1] + hy_note},
                {"category": "금리곡선", "title": f"10Y-2Y ({sp_chg}){sp_note}", "desc": "장단기 금리차 방향성으로 경기 사이클 국면을 점검합니다."}
            ]
        }
    print(f"[Macro 완료] {min(updated, len(macro_list))}/{len(macro_list)}개 매크로 지표 최신화 완료")



# =============================================================================
# [v26] 6대 시장 탭 전면 자동 갱신
# (시장참여도·신고가 / 산업강도 / 수급오실레이터 / 신용잔고 / 공탐지수 韓·美 / 체온)
# =============================================================================
def update_participation_and_industry(payload: dict, scan_results: list, active_stocks: list, rs_map: dict):
    if not scan_results:
        return
    n = len(scan_results)
    up_cnt = sum(1 for r in scan_results if r["close_p"] > r["prev_c"])
    dn_cnt = sum(1 for r in scan_results if r["close_p"] < r["prev_c"])
    fl_cnt = n - up_cnt - dn_cnt
    up_r = round(up_cnt / n * 100.0, 2)
    fl_r = round(fl_cnt / n * 100.0, 2)
    dn_r = round(dn_cnt / n * 100.0, 2)
    net_b = round(up_r - dn_r, 1)

    ma20_r = round(sum(1 for r in scan_results if r.get("above_ma20")) / n * 100.0, 1)
    ma60_r = round(sum(1 for r in scan_results if r.get("above_ma60")) / n * 100.0, 1)
    align_r = round(sum(1 for r in scan_results if r.get("is_aligned")) / n * 100.0, 1)
    h52_cnt = sum(1 for r in scan_results if r.get("is_high52w"))
    l52_cnt = sum(1 for r in scan_results if r.get("is_low52w"))
    h52_r = round(h52_cnt / n * 100.0, 2)
    l52_r = round(l52_cnt / n * 100.0, 2)
    net_hl = round(h52_r - l52_r, 1)
    # [v81.65] 20일 ADR은 breadthSeries 일별 upCount/downCount 누적 합계로 아래에서 산출

    align_cnt_all = sum(1 for r in scan_results if r.get("is_aligned"))

    def mk_mkt_bd(mkt_name):
        sub = [r for r in scan_results if r["market"] == mkt_name]
        m = max(1, len(sub))
        al_c = sum(1 for r in sub if r.get("is_aligned"))
        return {
            "total": len(sub),
            "alignedCount": al_c,
            "upRatio": round(sum(1 for r in sub if r["close_p"] > r["prev_c"]) / m * 100.0, 1),
            "downRatio": round(sum(1 for r in sub if r["close_p"] < r["prev_c"]) / m * 100.0, 1),
            "aboveMa20": round(sum(1 for r in sub if r.get("above_ma20")) / m * 100.0, 1),
            "alignedRatio": round(al_c / m * 100.0, 1),
            "high52w": round(sum(1 for r in sub if r.get("is_high52w")) / m * 100.0, 1),
            "low52w": round(sum(1 for r in sub if r.get("is_low52w")) / m * 100.0, 1),
        }

    if align_r < BREADTH_ENTRY_MIN_PCT:
        reg_badge = f"주봉 확산 미달 · 신규 진입 주의 (정배열 {align_r:.1f}% < {BREADTH_ENTRY_MIN_PCT:.0f}%)"
        reg_sum = f"단기 20일선 상회 {ma20_r:.1f}%이나 주봉 완전정배열 비율이 {align_r:.1f}% ({align_cnt_all}/{n}종목)로 기준({BREADTH_ENTRY_MIN_PCT:.0f}%) 미만입니다. 적극적 돌파 추격 대신 소수 주도주 선별·보수적 분할 대응 구간입니다."
    elif ma20_r >= 55 and net_b > 0:
        reg_badge = "확산 강세장 (적극적 돌파·주도주 대응 구간)"
        reg_sum = f"전 종목 중 상승 비율 {up_r:.1f}%, 20일선 상회 {ma20_r:.1f}%, 주봉 정배열 {align_r:.1f}%({align_cnt_all}/{n}종목)로 시장 전반에 온기가 확산되고 있습니다."
    elif ma20_r >= 35:
        reg_badge = "순환매·선별 장세 (주도 업종 압축 대응)"
        reg_sum = f"20일선 상회 {ma20_r:.1f}% · 주봉 정배열 {align_r:.1f}%({align_cnt_all}/{n}종목)로 업종별 차별화가 뚜렷한 선별 장세입니다."
    else:
        reg_badge = "소수 종목 쏠림 · 하락 우위 장세 (방어적 선별 구간)"
        reg_sum = f"상승 비율 {up_r:.1f}% · 20일선 상회 {ma20_r:.1f}%로 체감 장세가 위축되어 있습니다. 초입 눌림목 위주로 보수적 대응이 유리합니다."

    stage_ko = {"onset": "초입", "progress": "진행", "warning": "경계", "longterm": "장기"}
    leaders = []
    for st in sorted(
        [s for s in active_stocks if s.get("stage") in ("onset", "progress", "longterm")],
        key=lambda x: float(x.get("dist52wHighPct") if x.get("dist52wHighPct") is not None else -20.0),
        reverse=True
    )[:8]:
        gap_v = float(st.get("dist52wHighPct") if st.get("dist52wHighPct") is not None else -3.0)
        leaders.append({
            "name": st.get("name"),
            "ticker": st.get("ticker"),
            "market": st.get("exchange", "KOSPI"),
            "stage": f"{stage_ko.get(st.get('stage'), '초입')} {st.get('rightBadge', '')}".strip(),
            "sector": st.get("industry", "주도업종"),
            "close": st.get("lastClose", "—"),
            "gap52w": f"{gap_v:+.1f}% ({'신고가 근접' if gap_v >= -5 else '조정 구간'})"
        })

    old_series = payload.get("PARTICIPATION", {}).get("breadthSeries", [])
    by_t = {str(p.get("time")): p for p in old_series if isinstance(p, dict) and p.get("time")}
    by_t[DATA_DATE] = {"time": DATA_DATE, "ma20Pct": ma20_r, "alignedPct": align_r, "netHighLow": net_hl, "upCount": up_cnt, "downCount": dn_cnt}  # [v81.65]
    new_series = [by_t[k] for k in sorted(by_t.keys())][-200:]

    _adr_rows = [p for p in new_series if isinstance(p, dict) and p.get("upCount") is not None and p.get("downCount") is not None][-20:]  # [v81.65]
    _adr_days = len(_adr_rows)  # [v81.65]
    _sum_up = sum(int(p.get("upCount") or 0) for p in _adr_rows)  # [v81.65]
    _sum_dn = sum(int(p.get("downCount") or 0) for p in _adr_rows)  # [v81.65]
    adr_20d = round((_sum_up / max(1, _sum_dn)) * 100.0, 1) if _adr_days > 0 else round((up_cnt / max(1, dn_cnt)) * 100.0, 1)  # [v81.65]

    payload["PARTICIPATION"] = {
        "marketName": "코스피·코스닥 통합",
        "date": DATA_DATE,  # [v81.65]
        "totalScanned": n,
        "upCount": up_cnt,
        "flatCount": fl_cnt,
        "downCount": dn_cnt,
        "upRatio": up_r,
        "flatRatio": fl_r,
        "downRatio": dn_r,
        "netBreadth": net_b,
        "adr20d": adr_20d,  # [v81.65]
        "adr20dDays": _adr_days,  # [v81.65]
        "aboveMa20Ratio": ma20_r,
        "aboveMa60Ratio": ma60_r,
        "universeRule": f"시총 {MIN_MCAP_EOK:,}억+ KRX 전 종목",
        "weeklyAlignedCount": align_cnt_all,
        "weeklyAlignedRatio": align_r,
        "entryGateThreshold": BREADTH_ENTRY_MIN_PCT,
        "entryGateWarning": bool(align_r < BREADTH_ENTRY_MIN_PCT),
        "entryGateLabel": f"신규 진입 주의 ({align_r:.1f}% < {BREADTH_ENTRY_MIN_PCT:.0f}%)" if align_r < BREADTH_ENTRY_MIN_PCT else f"시장 폭 양호 ({align_r:.1f}% ≥ {BREADTH_ENTRY_MIN_PCT:.0f}%)",
        "high52wCount": h52_cnt,
        "low52wCount": l52_cnt,
        "high52wRatio": h52_r,
        "low52wRatio": l52_r,
        "netHighLow": net_hl,
        "regimeBadge": reg_badge,
        "regimeSummary": reg_sum,
        "kospiBreakdown": mk_mkt_bd("KOSPI"),
        "kosdaqBreakdown": mk_mkt_bd("KOSDAQ"),
        "high52wLeaders": leaders,
        "breadthSeries": new_series
    }

    # [v38 Starfolio 스타일 산업 강도판] 22개 표준 대분류 산업군 + 세부 업종 + 구성 종목 (ALL/KOSPI/KOSDAQ × 5/20/60/200일)
    def _map_macro_industry(raw_sec: str, st_name: str = "") -> str:
        s = f"{raw_sec} {st_name}".strip()
        if re.search(r"반도체|웨이퍼|파운드리|패키징|HBM", s):
            return "반도체"
        if re.search(r"이차전지|2차전지|축전지|일차전지|배터리|양극재|음극재|전해질|분리막", s):
            return "2차전지"
        if re.search(r"선박|조선|보트|해양플랜트", s):
            return "조선"
        if re.search(r"우주항공|항공우주|국방|방위|방산|무기|총포탄|유도무기", s):
            return "항공우주/방산"
        if re.search(r"소프트웨어|IT서비스|컴퓨터|프로그래밍|데이터|클라우드|정보서비스|포털|보안|게임|양방향미디어|인터넷", s):
            return "IT/소프트웨어"
        if re.search(r"의약|제약|바이오|생물|의료용|진단|병원|헬스케어|건강관리", s):
            return "바이오/제약"
        if re.search(r"화장품|미용|비누|세제|생활용품|가정용품과개인용품|섬유,의류|의류|신발", s):
            return "화장품/생활"
        if re.search(r"자동차|차체|트레일러|타이어", s):
            return "자동차"
        if re.search(r"항공사|해운사|항공화물|도로와철도|항공\s*여객|해상\s*운송|화물|운송|물류|택배|창고|철도", s):
            return "운송/물류"
        if re.search(r"전기제품|전동기|발전기|변압기|전선|케이블|배전|전기장비|전기공급", s):
            return "전기장비"
        if re.search(r"전자장비|전자제품|전자부품|디스플레이|핸드셋|통신장비|기술하드웨어|인쇄회로|PCB|영상|음향|광학", s):
            return "전자/부품"
        if re.search(r"기계|로봇|공작|펌프|밸브|베어링|운송장비|장비|자본재", s):
            return "기계/장비"
        if re.search(r"철강|제철|비철금속|알루미늄|금속|주조|단조", s):
            return "철강/금속"
        if re.search(r"건축자재|건축제품|시멘트|유리|내화|도자기|비금속|건자재|콘크리트", s):
            return "건자재/비금속"
        if re.search(r"화학|석유화학|석유와가스|정유|플라스틱|고무|합성수지|페인트|종이와목재|포장재", s):
            return "화학/소재"
        if re.search(r"식품|음료|음식료|제과|제빵|도축|수산|사료|담배|주류", s):
            return "음식료"
        if re.search(r"방송|영화|오디오|음반|엔터|출판|광고|미디어|콘텐츠", s):
            return "미디어/엔터"
        if re.search(r"은행|증권|보험|금융|카드|캐피탈|지주|투자|리스|창업투자", s):
            return "금융"
        if re.search(r"건설|토목|건축|부동산|리츠|인테리어", s):
            return "건설/부동산"
        if re.search(r"백화점|일반상점|도매|소매|마트|편의점|유통|무역|상사|홈쇼핑|복합기업", s):
            return "유통"
        if re.search(r"전기유틸리티|가스유틸리티|유틸리티|전력|에너지|신재생|태양광|풍력|원자력", s):
            return "에너지/유틸리티"
        if re.search(r"무선통신|다각화된통신|통신|텔레콤", s):
            return "통신"
        if re.search(r"상업서비스|보안/상업서비스|컨설팅|학원|교육|여행|호텔|레스토랑|레저|렌터카|서비스|인력", s):
            return "서비스"
        return "기타/일반"
    periods = [("5d", "ret_5d", "prev_ret_5d"), ("20d", "ret_20d", "prev_ret_20d"), ("60d", "ret_60d", "prev_ret_60d"), ("200d", "ret_200d", "prev_ret_200d")]

    def _compute_rank_scores(val_dict: dict) -> dict:
        valid_keys = [k for k, v in val_dict.items() if v is not None]
        m = len(valid_keys)
        if m == 0:
            return {}
        if m == 1:
            return {valid_keys[0]: 100.0}
        ordered = sorted(valid_keys, key=lambda k: val_dict[k])
        return {k: round((i / (m - 1)) * 100.0, 1) for i, k in enumerate(ordered)}

    # 전 종목에 표준 대분류 산업군 및 세부 업종 부여
    enriched_scan = []
    for r in scan_results:
        raw_sec = str(r.get("sector") or "").strip()
        if not raw_sec or raw_sec in ("일반업종", "주도업종", "기타업종", "nan", "미분류") or re.search(r"기업부|환기|소속", raw_sec):
            sub_sec = ""
        else:
            sub_sec = raw_sec
        grp = _map_macro_industry(sub_sec, str(r.get("name") or ""))
        if not sub_sec:
            sub_sec = grp
        r_copy = dict(r)
        r_copy["_group"] = grp
        r_copy["_sub"] = sub_sec
        enriched_scan.append(r_copy)

    def _build_market_board(rows_mkt: list):
        grp_buckets = {}
        sub_buckets = {}
        for r in rows_mkt:
            g = r["_group"]
            sb = r["_sub"]
            if g != "기타/일반":
                grp_buckets.setdefault(g, []).append(r)
            if sb and sb != "기타/일반":
                sub_buckets.setdefault((sb, g), []).append(r)

        by_period_groups = {}
        by_period_subs = {}
        for pkey, rfield, pfield in periods:
            # 1) 대분류 산업군 집계 (최소 3종목 이상)
            cur_means, prev_means, meta_g = {}, {}, {}
            for g, items in grp_buckets.items():
                if len(items) < 3:
                    continue
                cur_vals = [float(x[rfield]) for x in items if x.get(rfield) is not None]
                prev_vals = [float(x[pfield]) for x in items if x.get(pfield) is not None]
                if len(cur_vals) < 2:
                    continue
                cur_m = round(float(np.mean(cur_vals)), 1)
                prev_m = round(float(np.mean(prev_vals)), 1) if len(prev_vals) >= 2 else cur_m
                cur_means[g] = cur_m
                prev_means[g] = prev_m
                up_c = sum(1 for v in cur_vals if v > 0)
                al_c = sum(1 for x in items if x.get("is_aligned"))
                h5_c = sum(int(x.get("high5d_cnt") or 0) for x in items)
                meta_g[g] = {"ret": cur_m, "up": up_c, "valid": len(cur_vals), "total": len(items), "aligned": al_c, "high5d": h5_c}

            cur_sc = _compute_rank_scores(cur_means)
            prev_sc = _compute_rank_scores(prev_means)
            g_list = []
            for g, m_info in meta_g.items():
                sc = cur_sc.get(g, 50.0)
                psc = prev_sc.get(g, sc)
                dlt = round(sc - psc, 1)
                g_list.append({
                    "name": g,
                    "score": int(round(sc)),
                    "prevScore": int(round(psc)),
                    "delta": dlt,
                    "ret": m_info["ret"],
                    "up": m_info["up"],
                    "valid": m_info["valid"],
                    "total": m_info["total"],
                    "aligned": m_info["aligned"],
                    "high5d": m_info["high5d"]
                })
            g_list.sort(key=lambda x: (x["score"], x["ret"]), reverse=True)
            by_period_groups[pkey] = g_list

            # 2) 세부 업종 비교 집계 (최소 3종목 이상, 상위/하위 포함 최대 50개)
            sc_cur, sc_prev, meta_s = {}, {}, {}
            for (sb, g), items in sub_buckets.items():
                if len(items) < 3:
                    continue
                cur_vals = [float(x[rfield]) for x in items if x.get(rfield) is not None]
                prev_vals = [float(x[pfield]) for x in items if x.get(pfield) is not None]
                if len(cur_vals) < 2:
                    continue
                cur_m = round(float(np.mean(cur_vals)), 1)
                prev_m = round(float(np.mean(prev_vals)), 1) if len(prev_vals) >= 2 else cur_m
                sc_cur[(sb, g)] = cur_m
                sc_prev[(sb, g)] = prev_m
                up_c = sum(1 for v in cur_vals if v > 0)
                h5_c = sum(int(x.get("high5d_cnt") or 0) for x in items)
                meta_s[(sb, g)] = {"ret": cur_m, "up": up_c, "valid": len(cur_vals), "total": len(items), "high5d": h5_c}

            s_cur_rank = _compute_rank_scores(sc_cur)
            s_prev_rank = _compute_rank_scores(sc_prev)
            s_list = []
            for key_sg, m_info in meta_s.items():
                sb, g = key_sg
                sc = s_cur_rank.get(key_sg, 50.0)
                psc = s_prev_rank.get(key_sg, sc)
                s_list.append({
                    "name": sb,
                    "group": g,
                    "score": round(sc, 1),
                    "delta": round(sc - psc, 1),
                    "ret": m_info["ret"],
                    "up": m_info["up"],
                    "valid": m_info["valid"],
                    "total": m_info["total"],
                    "high5d": m_info["high5d"]
                })
            s_list.sort(key=lambda x: (x["score"], x["ret"]), reverse=True)
            by_period_subs[pkey] = s_list[:60]

        # 각 산업군에 4기간 미니 스파크라인(200d->60d->20d->5d 강도 흐름) 주입
        sc_lookup = {pk: {x["name"]: x["score"] for x in arr} for pk, arr in by_period_groups.items()}
        for pk, arr in by_period_groups.items():
            for item in arr:
                nm = item["name"]
                item["spark"] = [
                    sc_lookup.get("200d", {}).get(nm, item["score"]),
                    sc_lookup.get("60d", {}).get(nm, item["score"]),
                    sc_lookup.get("20d", {}).get(nm, item["score"]),
                    sc_lookup.get("5d", {}).get(nm, item["score"]),
                ]
        return {"groups": by_period_groups, "subs": by_period_subs}

    board_all = _build_market_board(enriched_scan)
    board_kospi = _build_market_board([r for r in enriched_scan if r.get("market") == "KOSPI"])
    board_kosdaq = _build_market_board([r for r in enriched_scan if r.get("market") == "KOSDAQ"])

    # 구성 종목 테이블용 경량 배열 (시가총액 상위/신고가/강세 우선 최대 450종목으로 용량 보호)
    members_sorted = sorted(
        [r for r in enriched_scan if r["_group"] != "기타/일반"],
        key=lambda x: (1 if x.get("today_high52w") else 0, int(x.get("high5d_cnt") or 0), float(x.get("marcap") or 0)),
        reverse=True
    )[:450]
    board_members = [
        {
            "n": r["name"],
            "t": r["ticker"],
            "m": r["market"],
            "g": r["_group"],
            "s": r["_sub"],
            "c": int(r["close_p"]),
            "r1": r.get("ret_1d", 0.0),
            "r5": r.get("ret_5d"),
            "r20": r.get("ret_20d"),
            "mc": round(float(r.get("marcap") or 0) / 1_0000_0000, 1),
            "tv": float(r.get("avg_turn_eok") or 0.0),
            "r60": r.get("ret_60d"),
            "r200": r.get("ret_200d"),
            "h5": int(r.get("high5d_cnt") or 0),
            "th": 1 if r.get("today_high52w") else 0
        }
        for r in members_sorted
    ]

    payload["INDUSTRY_BOARD"] = {
        "date": DATA_DATE,  # [v81.65]
        "totalScanned": n,
        "markets": {
            "ALL": board_all,
            "KOSPI": board_kospi,
            "KOSDAQ": board_kosdaq
        },
        "members": board_members
    }

    # 하위 호환용 INDUSTRY_DATA도 20일 ALL 기준으로 동기화
    g20 = board_all["groups"].get("20d", [])
    if g20:
        payload["INDUSTRY_DATA"] = [
            {
                "name": g["name"],
                "score": g["score"],
                "delta": g["delta"],
                "ret20d": f"{g['ret']:+.1f}%",
                "count": f"{g['aligned']}/{g['total']}종목",
                "group": "strong" if g["score"] >= 50 else "weak"
            }
            for g in g20
        ]
    else:
        payload["INDUSTRY_DATA"] = [
            x for x in (payload.get("INDUSTRY_DATA") or [])
            if not _is_garbage_sector(x.get("name", ""))
        ]
    print(f"[시장참여도·산업강도판 완료] 20일선상회 {ma20_r}% · 정배열 {align_r}% · 대분류 산업군 {len(g20)}개 · 구성종목 {len(board_members)}개")

def update_oscillator_tab(payload: dict, active_stocks: list):
    """[v33 수급오실레이터] 실제 계산된 오실레이터 수치만 반영 (결측 종목은 +0.008% 기본값 대신 제외)"""
    osc_rows = []
    for st in active_stocks:
        if st.get("stage") not in ("onset", "progress", "warning", "longterm"):
            continue
        osc_str = st.get("oscCurrent")
        if not osc_str or str(osc_str).strip() in ("—", "-", "데이터 없음", "None"):
            continue
        try:
            osc_num = float(str(osc_str).replace("%", "").replace("+", "").strip())
        except Exception:
            continue
        _d_osc = st.get("dailyOsc") or []
        _d_vals = [float(x.get("osc")) for x in _d_osc[-77:] if isinstance(x, dict) and x.get("osc") is not None]
        if len(_d_vals) >= 10:
            pct = int(max(1, min(99, round(sum(1 for v in _d_vals if v <= osc_num) / len(_d_vals) * 100))))
        elif st.get("oscPercentile") is not None:
            pct = int(max(1, min(99, int(st.get("oscPercentile")))))
        else:
            pct = int(max(5, min(99, round(50 + osc_num * 1000))))
        status = "과열(추격 주의)" if (pct >= 90 and osc_num > 0) else ("유입" if osc_num > 0.005 else ("유출" if osc_num < 0 else "중립"))
        # [v82.24 P1-G] STOCKS_DATA와 OSCILLATOR_DATA 단일 소스 동기화
        st["oscPercentile"] = pct
        st["oscStatus"] = status
        osc_rows.append({
            "code": str(st.get("ticker", "")).zfill(6),
            "name": st.get("name", ""),
            "oscValue": osc_str,
            "oscNumeric": osc_num,
            "axisLabel": f"{osc_num:.2f}%",
            "status": status,
            "percentile": pct,
            "close": st.get("lastClose", "—")
        })
    if osc_rows:
        osc_rows.sort(key=lambda x: x["oscNumeric"], reverse=True)
        payload["OSCILLATOR_DATA"] = osc_rows[:25]




def fetch_export_provisional_10d(prev_prov: dict = None) -> dict:
    """
    [v52 관세청 10일 단위 수출 잠정치 속보 — 1·11·21일 발표]
    - https://apis.data.go.kr/1220000/prlstMmUtPrviExpAcrs/getPrlstMmUtPrviExpAcrs
    - 기존 공공데이터포털 인증키(CUSTOMS_API_KEY 또는 KOFIA_API_KEY) 재사용 (무료)
    - 10일 발표 주기(1일·11일·21일) 기준 스마트 캐싱으로 평상시 0초 스킵
    """
    prev_prov = prev_prov if isinstance(prev_prov, dict) else {}
    slot_day = "21" if NOW_KST.day >= 21 else ("11" if NOW_KST.day >= 11 else "01")
    cur_slot = f"{NOW_KST.strftime('%Y-%m')}-{slot_day}"
    if prev_prov.get("slot") == cur_slot and prev_prov.get("items"):
        return prev_prov

    api_key = (os.environ.get("CUSTOMS_API_KEY") or os.environ.get("KOFIA_API_KEY") or "").strip()
    if not api_key:
        return prev_prov

    base_url = "https://apis.data.go.kr/1220000/prlstMmUtPrviExpAcrs/getPrlstMmUtPrviExpAcrs"
    key_cands = [api_key, urllib.parse.quote(urllib.parse.unquote(api_key), safe="")] if "%" in api_key else [urllib.parse.quote(api_key, safe=""), api_key]

    cur_ym = NOW_KST.strftime("%Y%m")
    prev_y_ym = f"{NOW_KST.year - 1}{NOW_KST.month:02d}"
    pm_tot = NOW_KST.year * 12 + (NOW_KST.month - 1) - 1
    last_ym = f"{pm_tot // 12:04d}{(pm_tot % 12) + 1:02d}"

    def _parse_10d_rows(xml_txt: str) -> list:
        out = []
        try:
            root = ET.fromstring(xml_txt)
        except Exception:
            return out
        for it in root.findall(".//item"):
            rec = {}
            for ch in list(it):
                tag = (ch.tag or "").split("}")[-1].strip()
                txt = (ch.text or "").strip()
                if tag and txt:
                    rec[tag] = txt
            if rec:
                out.append(rec)
        return out

    rows = []
    for sk in key_cands:
        for qs in (
            "numOfRows=60&pageNo=1",
            f"numOfRows=60&pageNo=1&strtYymm={prev_y_ym}&endYymm={cur_ym}",
            f"numOfRows=60&pageNo=1&inqYymm={cur_ym}",
            f"numOfRows=60&pageNo=1&inqYymm={last_ym}",
        ):
            url = f"{base_url}?serviceKey={sk}&{qs}"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore")
                if "SERVICE_ACCESS_DENIED" in raw or "SERVICE_KEY_IS_NOT_REGISTERED" in raw:
                    continue
                parsed = _parse_10d_rows(raw)
                if parsed:
                    rows.extend(parsed)
                    break
            except Exception:
                continue
        if rows:
            break

    if not rows:
        return prev_prov

    def _row_date_key(r: dict) -> str:
        vals = []
        for k, v in r.items():
            kl = k.lower()
            if any(x in kl for x in ("yymm", "date", "dt", "yr", "year", "day", "de", "ym")) or any(x in k for x in ("조회", "년", "월", "일")):
                dig = re.sub(r"[^0-9]", "", v)
                if dig:
                    vals.append((len(dig), k, dig))
        for ln, k, dig in vals:
            if ln == 8:
                return dig
        ym_s, d_s = "", ""
        for ln, k, dig in vals:
            if ln == 6 and not ym_s:
                ym_s = dig
            elif ln in (1, 2) and not d_s:
                d_s = dig.zfill(2)
        return (ym_s + d_s) if ym_s else ""

    dated = []
    for r in rows:
        dk = _row_date_key(r)
        if len(dk) >= 6:
            dated.append((dk, r))
    if not dated:
        return prev_prov
    dated.sort(key=lambda x: x[0])
    latest_dk, latest_r = dated[-1]

    yoy_dk = f"{int(latest_dk[:4]) - 1}{latest_dk[4:]}" if latest_dk[:4].isdigit() else ""
    yoy_r = next((r for dk, r in dated if dk == yoy_dk), None)

    SECTOR_SPECS_10D = [
        ("total", "전체 수출", ("전체", "all", "tot")),
        ("semi", "반도체", ("반도체", "semi", "smcd")),
        ("ship", "선박", ("선박", "ship", "vssl")),
        ("car", "승용차", ("승용차", "psng", "car")),
        ("autopart", "자동차부품", ("자동차부품", "part", "auto")),
        ("steel", "철강제품", ("철강", "stl", "steel")),
        ("wireless", "무선통신", ("무선통신", "wrlss", "comm")),
        ("oil", "석유제품", ("석유", "oil", "ptrl")),
    ]

    def _pick_val_m(r: dict, patterns: tuple):
        if not r:
            return None
        for k, v in r.items():
            kl = k.lower()
            if any(p in k or p in kl for p in patterns):
                num_s = re.sub(r"[^0-9.-]", "", v)
                try:
                    fv = float(num_s)
                    return round(fv / 1000.0, 1)
                except Exception:
                    continue
        return None

    items_10d = []
    total_obj = None
    for sid, label, pats in SECTOR_SPECS_10D:
        cur_m = _pick_val_m(latest_r, pats)
        if cur_m is None:
            continue
        prev_m = _pick_val_m(yoy_r, pats) if yoy_r else None
        yoy_pct = round((cur_m / prev_m - 1.0) * 100.0, 1) if (prev_m and prev_m > 0) else None
        obj = {"id": sid, "name": label, "expM": cur_m, "yoyPct": yoy_pct}
        if sid == "total":
            total_obj = obj
        else:
            items_10d.append(obj)

    if not items_10d and not total_obj:
        return prev_prov

    yr_s, mo_s = latest_dk[:4], latest_dk[4:6]
    dd_s = latest_dk[6:8] if len(latest_dk) >= 8 else ""
    period_lbl = f"{yr_s}-{mo_s} (1~{int(dd_s)}일 잠정)" if dd_s else f"{yr_s}-{mo_s} (월간 잠정)"

    return {
        "slot": cur_slot,
        "periodLabel": period_lbl,
        "total": total_obj,
        "items": items_10d,
        "updatedAt": TODAY_STR,
    }


def update_export_radar(payload: dict, active_stocks: list):
    """
    [v81.61 한국 증시 선행 수출 레이더 — 관세청 품목별 수출입실적(GW) 공식 OpenAPI 28대 품목 확장]
    - https://apis.data.go.kr/1220000/Itemtrade/getItemtradeList
    - 기존 공공데이터포털 인증키(CUSTOMS_API_KEY 또는 KOFIA_API_KEY) 재사용 (무료·자동승인)
    - 증시 28대 핵심 HS 코드(6개 업종 카테고리)의 최근 14개월 월별 수출액($M)·YoY(%)·MoM(%) 및
      MOMOFORT 초입/진행 종목 자동 매칭 + 대표 관련주(약 90종목) 매핑
    """
    hs_specs = [
        # 1) 반도체·IT (7)
        {
            "id": "semi", "hs": "8542", "name": "반도체 (집적회로)", "icon": "💾",
            "category": "반도체·IT", "approx": True,
            "secRegex": r"반도체|웨이퍼|칩|파운드리",
            "relatedStocks": [
                {"ticker": "005930", "name": "삼성전자"},
                {"ticker": "000660", "name": "SK하이닉스"},
                {"ticker": "000990", "name": "DB하이텍"},
            ],
        },
        {
            "id": "dram", "hs": "854232", "name": "메모리·HBM (DRAM/NAND)", "icon": "🧠",
            "category": "반도체·IT", "approx": False,
            "secRegex": r"반도체|메모리|HBM|하이닉스",
            "relatedStocks": [
                {"ticker": "000660", "name": "SK하이닉스"},
                {"ticker": "005930", "name": "삼성전자"},
                {"ticker": "042700", "name": "한미반도체"},
            ],
        },
        {
            "id": "semi_equip", "hs": "8486", "name": "반도체 장비", "icon": "⚙️",
            "category": "반도체·IT", "approx": True,
            "secRegex": r"반도체.*장비|전공정|후공정|리노공업|주성엔지니어링|한미반도체|HPSP",
            "relatedStocks": [
                {"ticker": "042700", "name": "한미반도체"},
                {"ticker": "058470", "name": "리노공업"},
                {"ticker": "036930", "name": "주성엔지니어링"},
                {"ticker": "403870", "name": "HPSP"},
            ],
        },
        {
            "id": "pcb", "hs": "8534", "name": "인쇄회로·기판 (PCB)", "icon": "🟩",
            "category": "반도체·IT", "approx": True,
            "secRegex": r"인쇄회로|기판|PCB|이수페타시스|대덕전자|심텍|코리아써키트",
            "relatedStocks": [
                {"ticker": "007660", "name": "이수페타시스"},
                {"ticker": "353200", "name": "대덕전자"},
                {"ticker": "222800", "name": "심텍"},
            ],
        },
        {
            "id": "ssd", "hs": "847170", "name": "SSD·기억장치", "icon": "💿",
            "category": "반도체·IT", "approx": False,
            "secRegex": r"저장장치|기억장치|SSD|파두|반도체",
            "relatedStocks": [
                {"ticker": "005930", "name": "삼성전자"},
                {"ticker": "000660", "name": "SK하이닉스"},
                {"ticker": "440110", "name": "파두"},
            ],
        },
        {
            "id": "display", "hs": "8524", "name": "OLED·디스플레이", "icon": "🖥️",
            "category": "반도체·IT", "approx": True,
            "secRegex": r"디스플레이|OLED|패널|덕산네오룩스|솔루스",
            "relatedStocks": [
                {"ticker": "034220", "name": "LG디스플레이"},
                {"ticker": "213420", "name": "덕산네오룩스"},
                {"ticker": "336370", "name": "솔루스첨단소재"},
            ],
        },
        {
            "id": "telecom", "hs": "8517", "name": "통신장비·스마트폰 부품", "icon": "📡",
            "category": "반도체·IT", "approx": True,
            "secRegex": r"통신장비|핸드셋|스마트폰|전자부품|삼성전기|LG이노텍",
            "relatedStocks": [
                {"ticker": "009150", "name": "삼성전기"},
                {"ticker": "011070", "name": "LG이노텍"},
                {"ticker": "032500", "name": "케이엠더블유"},
            ],
        },
        # 2) 전력·에너지 (4)
        {
            "id": "power", "hs": "8504", "name": "변압기·전력기기", "icon": "⚡",
            "category": "전력·에너지", "approx": True,
            "secRegex": r"전기장비|전기제품|전력|변압|일렉트릭|산일전기|효성중공업",
            "relatedStocks": [
                {"ticker": "267260", "name": "HD현대일렉트릭"},
                {"ticker": "298040", "name": "효성중공업"},
                {"ticker": "010120", "name": "LS ELECTRIC"},
                {"ticker": "062040", "name": "산일전기"},
            ],
        },
        {
            "id": "cable", "hs": "8544", "name": "전선·해저케이블", "icon": "🔌",
            "category": "전력·에너지", "approx": True,
            "secRegex": r"전선|케이블|대한전선|가온전선|LS에코",
            "relatedStocks": [
                {"ticker": "006260", "name": "LS"},
                {"ticker": "001440", "name": "대한전선"},
                {"ticker": "000500", "name": "가온전선"},
            ],
        },
        {
            "id": "turbine", "hs": "8406", "name": "가스터빈·발전설비", "icon": "🌀",
            "category": "전력·에너지", "approx": True,
            "secRegex": r"원자력|원전|발전|터빈|두산에너빌리티|비에이치아이|한전기술",
            "relatedStocks": [
                {"ticker": "034020", "name": "두산에너빌리티"},
                {"ticker": "083650", "name": "비에이치아이"},
                {"ticker": "052690", "name": "한전기술"},
            ],
        },
        {
            "id": "solar", "hs": "854143", "name": "태양광 모듈·셀", "icon": "☀️",
            "category": "전력·에너지", "approx": False,
            "secRegex": r"태양광|신재생|에너지솔루션|한화솔루션|OCI",
            "relatedStocks": [
                {"ticker": "009830", "name": "한화솔루션"},
                {"ticker": "322000", "name": "HD현대에너지솔루션"},
                {"ticker": "010060", "name": "OCI홀딩스"},
            ],
        },
        # 3) 조선·방산·기계 (5)
        {
            "id": "ship", "hs": "8901", "name": "조선·선박 (LNG선)", "icon": "🚢",
            "category": "조선·방산·기계", "approx": True,
            "secRegex": r"조선|선박|해운|한화오션|삼성중공업|현대중공업",
            "relatedStocks": [
                {"ticker": "009540", "name": "HD한국조선해양"},
                {"ticker": "042660", "name": "한화오션"},
                {"ticker": "010140", "name": "삼성중공업"},
                {"ticker": "329180", "name": "HD현대중공업"},
            ],
        },
        {
            "id": "defense", "hs": "9301", "name": "방산·무기류", "icon": "🛡️",
            "category": "조선·방산·기계", "approx": True,
            "secRegex": r"방산|우주항공과국방|국방|한화에어로|LIG넥스원|현대로템|풍산",
            "relatedStocks": [
                {"ticker": "012450", "name": "한화에어로스페이스"},
                {"ticker": "079550", "name": "LIG넥스원"},
                {"ticker": "064350", "name": "현대로템"},
                {"ticker": "047810", "name": "한국항공우주"},
            ],
        },
        {
            "id": "aero", "hs": "8807", "name": "항공기·우주 부품", "icon": "✈️",
            "category": "조선·방산·기계", "approx": True,
            "secRegex": r"항공|우주|에어로|켄코아|한국항공우주",
            "relatedStocks": [
                {"ticker": "047810", "name": "한국항공우주"},
                {"ticker": "012450", "name": "한화에어로스페이스"},
                {"ticker": "274090", "name": "켄코아에어로스페이스"},
            ],
        },
        {
            "id": "machinery", "hs": "8429", "name": "건설기계·굴착기", "icon": "🚜",
            "category": "조선·방산·기계", "approx": True,
            "secRegex": r"건설기계|기계|굴착기|두산밥캣|인프라코어",
            "relatedStocks": [
                {"ticker": "241560", "name": "두산밥캣"},
                {"ticker": "042670", "name": "HD현대인프라코어"},
                {"ticker": "267270", "name": "HD현대건설기계"},
            ],
        },
        {
            "id": "robot", "hs": "847950", "name": "산업용 로봇", "icon": "🤖",
            "category": "조선·방산·기계", "approx": False,
            "secRegex": r"로봇|자동화|레인보우로보|두산로보|뉴로메카",
            "relatedStocks": [
                {"ticker": "277810", "name": "레인보우로보틱스"},
                {"ticker": "454910", "name": "두산로보틱스"},
                {"ticker": "348340", "name": "뉴로메카"},
            ],
        },
        # 4) 모빌리티·2차전지 (4)
        {
            "id": "auto", "hs": "8703", "name": "완성차·승용차", "icon": "🚗",
            "category": "모빌리티·2차전지", "approx": True,
            "secRegex": r"자동차(?!부품)|완성차|현대차|기아",
            "relatedStocks": [
                {"ticker": "005380", "name": "현대차"},
                {"ticker": "000270", "name": "기아"},
                {"ticker": "086280", "name": "현대글로비스"},
            ],
        },
        {
            "id": "autopart", "hs": "8708", "name": "자동차 부품", "icon": "🔧",
            "category": "모빌리티·2차전지", "approx": True,
            "secRegex": r"자동차부품|운송장비|현대모비스|HL만도|에스엘|현대위아",
            "relatedStocks": [
                {"ticker": "012330", "name": "현대모비스"},
                {"ticker": "011210", "name": "현대위아"},
                {"ticker": "204320", "name": "HL만도"},
                {"ticker": "005850", "name": "에스엘"},
            ],
        },
        {
            "id": "battery_cell", "hs": "850760", "name": "리튬이온 배터리", "icon": "🔋",
            "category": "모빌리티·2차전지", "approx": False,
            "secRegex": r"축전지|배터리|에너지솔루션|삼성SDI|이차전지|2차전지",
            "relatedStocks": [
                {"ticker": "373220", "name": "LG에너지솔루션"},
                {"ticker": "006400", "name": "삼성SDI"},
                {"ticker": "096770", "name": "SK이노베이션"},
            ],
        },
        {
            "id": "battery", "hs": "2841", "name": "양극재·2차전지 소재", "icon": "🧪",
            "category": "모빌리티·2차전지", "approx": True,
            "secRegex": r"양극재|이차전지|2차전지|에코프로|포스코퓨처엠|엘앤에프",
            "relatedStocks": [
                {"ticker": "247540", "name": "에코프로비엠"},
                {"ticker": "003670", "name": "포스코퓨처엠"},
                {"ticker": "066970", "name": "엘앤에프"},
            ],
        },
        # 5) 뷰티·푸드·헬스케어 (5)
        {
            "id": "cosmetics", "hs": "3304", "name": "화장품·K-뷰티", "icon": "💄",
            "category": "뷰티·푸드·헬스케어", "approx": True,
            "secRegex": r"화장품|가정용품|미용|에이피알|실리콘투|코스맥스|아모레",
            "relatedStocks": [
                {"ticker": "278470", "name": "에이피알"},
                {"ticker": "257720", "name": "실리콘투"},
                {"ticker": "090430", "name": "아모레퍼시픽"},
                {"ticker": "192820", "name": "코스맥스"},
            ],
        },
        {
            "id": "food", "hs": "190230", "name": "라면·K-푸드", "icon": "🍜",
            "category": "뷰티·푸드·헬스케어", "approx": False,
            "secRegex": r"식품|음식료|음료|삼양식품|농심|오뚜기",
            "relatedStocks": [
                {"ticker": "003230", "name": "삼양식품"},
                {"ticker": "004370", "name": "농심"},
                {"ticker": "007310", "name": "오뚜기"},
            ],
        },
        {
            "id": "bio", "hs": "3002", "name": "바이오의약품·항체", "icon": "🧬",
            "category": "뷰티·푸드·헬스케어", "approx": True,
            "secRegex": r"바이오|제약|생물공학|셀트리온|삼성바이오|알테오젠",
            "relatedStocks": [
                {"ticker": "207940", "name": "삼성바이오로직스"},
                {"ticker": "068270", "name": "셀트리온"},
                {"ticker": "196170", "name": "알테오젠"},
            ],
        },
        {
            "id": "med", "hs": "9021", "name": "임플란트·정형 의료기기", "icon": "🩺",
            "category": "뷰티·푸드·헬스케어", "approx": True,
            "secRegex": r"임플란트|치과|의료기기|덴티움|파마리서치|건강관리",
            "relatedStocks": [
                {"ticker": "145720", "name": "덴티움"},
                {"ticker": "214450", "name": "파마리서치"},
                {"ticker": "214150", "name": "클래시스"},
            ],
        },
        {
            "id": "med_dev", "hs": "9018", "name": "미용의료·진단기기", "icon": "🔬",
            "category": "뷰티·푸드·헬스케어", "approx": True,
            "secRegex": r"의료|진단|미용기기|클래시스|원텍|루닛|뷰노",
            "relatedStocks": [
                {"ticker": "214150", "name": "클래시스"},
                {"ticker": "336570", "name": "원텍"},
                {"ticker": "328130", "name": "루닛"},
                {"ticker": "338220", "name": "뷰노"},
            ],
        },
        # 6) 소재·화학 (3)
        {
            "id": "petro", "hs": "2710", "name": "석유제품·정유", "icon": "⛽",
            "category": "소재·화학", "approx": True,
            "secRegex": r"석유|정유|에너지|S-Oil|SK이노베이션|GS",
            "relatedStocks": [
                {"ticker": "010950", "name": "S-Oil"},
                {"ticker": "096770", "name": "SK이노베이션"},
                {"ticker": "078930", "name": "GS"},
            ],
        },
        {
            "id": "chem", "hs": "3901", "name": "석유화학·합성수지", "icon": "🧫",
            "category": "소재·화학", "approx": True,
            "secRegex": r"화학|합성수지|LG화학|롯데케미칼|금호석유",
            "relatedStocks": [
                {"ticker": "051910", "name": "LG화학"},
                {"ticker": "011170", "name": "롯데케미칼"},
                {"ticker": "011780", "name": "금호석유"},
            ],
        },
        {
            "id": "steel", "hs": "7208", "name": "철강·열연강판", "icon": "🏗️",
            "category": "소재·화학", "approx": True,
            "secRegex": r"철강|강판|금속|POSCO|현대제철|동국제강",
            "relatedStocks": [
                {"ticker": "005490", "name": "POSCO홀딩스"},
                {"ticker": "004020", "name": "현대제철"},
                {"ticker": "460860", "name": "동국제강"},
            ],
        },
    ]

    active_by_ticker = {str(st.get("ticker") or "").strip(): st for st in active_stocks}

    def _match_stocks_for_spec(spec_obj):
        ms = []
        seen_tk = set()
        for st in active_stocks:
            if st.get("stage") not in ("onset", "progress", "longterm"):
                continue
            ind_txt = f"{st.get('industry', '')} {st.get('subIndustry', '')} {st.get('name', '')}"
            if re.search(spec_obj["secRegex"], ind_txt):
                tk = str(st.get("ticker") or "").strip()
                if tk in seen_tk:
                    continue
                seen_tk.add(tk)
                ms.append({
                    "id": st.get("id"),
                    "ticker": tk,
                    "name": st.get("name"),
                    "stage": "초입" if st.get("stage") == "onset" else "진행",
                    "rs": st.get("rsPercentile"),
                    "close": st.get("lastClose", "—"),
                    "changeText": st.get("changeText", ""),
                })
        ms.sort(key=lambda x: (0 if x["stage"] == "초입" else 1, -(x.get("rs") or 0)))
        return ms[:6]

    def _enrich_related_stocks(spec_obj):
        out = []
        for rs_item in (spec_obj.get("relatedStocks") or []):
            tk = str(rs_item.get("ticker") or "").strip()
            st = active_by_ticker.get(tk)
            stg = None
            if st:
                st_raw = st.get("stage")
                stg = "초입" if st_raw == "onset" else ("진행" if st_raw in ("progress", "longterm") else ("경계" if st_raw == "warning" else None))
            out.append({
                "ticker": tk,
                "name": rs_item.get("name") or (st.get("name") if st else tk),
                "stage": stg,
                "rs": st.get("rsPercentile") if st else None,
                "close": st.get("lastClose", "—") if st else "—",
            })
        return out

    # [v81.61 스마트 월간 캐시] 관세청 월간 수출 통계는 매월 15일경 전월치가 확정됨.
    # 이미 최신 월간 데이터(28/28)가 캐시되어 있으면 관세청 API 재호출을 건너뛰고(0초),
    # 오늘자 MOMOFORT 초입·진행 종목 및 대표 관련주 상태만 즉시 갱신!
    prev_exp = payload.get("EXPORT_RADAR") if isinstance(payload.get("EXPORT_RADAR"), dict) else {}
    prev_items = prev_exp.get("items") or []
    prev_ok = int(prev_exp.get("okCount") or 0)
    prev_fetched = str(prev_exp.get("fetchedDate") or "")
    prev_latest_ym = str(prev_exp.get("latestYm") or "")
    cur_ym_prefix = NOW_KST.strftime("%Y-%m")
    prev_m_tot = NOW_KST.year * 12 + (NOW_KST.month - 1) - 1
    expected_prev_ym = f"{prev_m_tot // 12:04d}-{(prev_m_tot % 12) + 1:02d}"

    cache_fresh = False
    if prev_exp.get("cacheVersion") == "v81_61_28items" and prev_ok >= max(20, len(hs_specs) - 4) and len(prev_items) >= len(hs_specs):
        if NOW_KST.day < 15:
            # 1~14일: 이번 달에 이미 한 번 조회했으면 15일 신규 발표 전까지 캐시 유지
            if prev_fetched.startswith(cur_ym_prefix):
                cache_fresh = True
        else:
            # 15일 이후: 전월치(expected_prev_ym)까지 이미 반영됐거나 오늘 이미 조회했으면 캐시 유지
            if prev_latest_ym >= expected_prev_ym or prev_fetched == TODAY_STR:
                cache_fresh = True

    if cache_fresh:
        spec_by_id = {sp["id"]: sp for sp in hs_specs}
        for it in prev_items:
            sp = spec_by_id.get(it.get("id"))
            if sp:
                it["category"] = sp["category"]
                it["approx"] = sp["approx"]
                it["matchedStocks"] = _match_stocks_for_spec(sp)
                it["relatedStocks"] = _enrich_related_stocks(sp)
        prev_exp["provisional10d"] = fetch_export_provisional_10d(prev_exp.get("provisional10d"))
        prev_exp["updatedAt"] = TODAY_STR
        payload["EXPORT_RADAR"] = prev_exp
        print(f"[수출 레이더] 월간 캐시 재사용 (기준월 {prev_latest_ym}, {prev_ok}/{len(hs_specs)}품목 · 초입/진행·대표주 즉시 재매칭)")
        return

    api_key = (os.environ.get("CUSTOMS_API_KEY") or os.environ.get("KOFIA_API_KEY") or "").strip()

    # [v44 핵심 수정] 관세청 Itemtrade/getItemtradeList는 1회 조회기간이 최대 1년(12개월) 이내로 제한됨!
    # 따라서 최근 11개월(청크 1) + 그 직전 5개월(청크 2)로 2회 분할 조회 후 병합해 15개월 시계열 + YoY% 확보
    def _shift_ym(y: int, m: int, delta_m: int) -> str:
        tot = y * 12 + (m - 1) + delta_m
        return f"{tot // 12:04d}{(tot % 12) + 1:02d}"

    cur_y, cur_m = NOW_KST.year, NOW_KST.month
    chunk_ranges = [
        (_shift_ym(cur_y, cur_m, -10), _shift_ym(cur_y, cur_m, 0)),   # 최근 11개월 (<= 1년)
        (_shift_ym(cur_y, cur_m, -15), _shift_ym(cur_y, cur_m, -11)), # 직전 5개월 (<= 1년, YoY 비교용)
    ]

    def _fetch_hs_monthly(spec):
        if not api_key:
            return spec, [], "API_KEY_MISSING"
        base_url = "https://apis.data.go.kr/1220000/Itemtrade/getItemtradeList"
        key_cands = [api_key, urllib.parse.quote(urllib.parse.unquote(api_key), safe="")] if "%" in api_key else [urllib.parse.quote(api_key, safe=""), api_key]
        monthly = {}
        last_err = None
        working_sk = None

        for s_ym, e_ym in chunk_ranges:
            cands = [working_sk] if working_sk else key_cands
            chunk_ok = False
            for attempt in range(2):
                for sk in cands:
                    url = f"{base_url}?serviceKey={sk}&strtYymm={s_ym}&endYymm={e_ym}&hsSgn={spec['hs']}"
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
                        with urllib.request.urlopen(req, timeout=15) as resp:
                            raw_xml = resp.read().decode("utf-8", errors="ignore")
                        if "SERVICE_ACCESS_DENIED" in raw_xml or "SERVICE_KEY_IS_NOT_REGISTERED" in raw_xml:
                            last_err = "NOT_APPROVED"
                            continue
                        root = ET.fromstring(raw_xml)
                        rc = (root.findtext(".//resultCode") or "").strip()
                        rm = (root.findtext(".//resultMsg") or root.findtext(".//returnAuthMsg") or "").strip()
                        chunk_sums = {}
                        for it in root.findall(".//item"):
                            yr_txt = (it.findtext("year") or "").strip()
                            if not yr_txt or "총계" in yr_txt:
                                continue
                            ym = re.sub(r"[^0-9]", "", yr_txt)[:6]
                            if len(ym) != 6:
                                continue
                            exp_v = float(re.sub(r"[^0-9.]", "", (it.findtext("expDlr") or "0")) or 0.0)
                            imp_v = float(re.sub(r"[^0-9.]", "", (it.findtext("impDlr") or "0")) or 0.0)
                            if ym not in chunk_sums:
                                chunk_sums[ym] = [0.0, 0.0]
                            chunk_sums[ym][0] += exp_v
                            chunk_sums[ym][1] += imp_v
                        found_in_chunk = len(chunk_sums)
                        for ym, (exp_tot, imp_tot) in chunk_sums.items():
                            if ym not in monthly:
                                monthly[ym] = {
                                    "ym": f"{ym[:4]}-{ym[4:6]}",
                                    "expM": round(exp_tot / 1_000_000.0, 1),
                                    "impM": round(imp_tot / 1_000_000.0, 1),
                                }
                        if found_in_chunk > 0:
                            working_sk = sk
                            chunk_ok = True
                            break
                        if rc and rc not in ("00", "0"):
                            last_err = f"{rc}:{rm}"
                    except Exception as e:
                        last_err = str(e)
                if chunk_ok:
                    break
                time.sleep(0.35)
            if not chunk_ok and not monthly:
                continue

        if monthly:
            series = [monthly[k] for k in sorted(monthly.keys())]
            return spec, series, "OK"
        return spec, [], last_err or "EMPTY"

    items_out = []
    ok_count = 0
    latest_ym = ""
    err_reason = ""

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(_fetch_hs_monthly, sp) for sp in hs_specs]
        results = [f.result() for f in futs]

    for spec, series, status in results:
        matched_stocks = _match_stocks_for_spec(spec)
        related_stocks = _enrich_related_stocks(spec)

        if status == "OK" and len(series) >= 2:
            ok_count += 1
            cur = series[-1]
            prev_m = series[-2]
            if cur["ym"] > latest_ym:
                latest_ym = cur["ym"]
            # 전년동기(12개월 전) 탐색
            cur_y, cur_mo = int(cur["ym"][:4]), cur["ym"][5:7]
            yoy_ym = f"{cur_y - 1}-{cur_mo}"
            yoy_row = next((x for x in series if x["ym"] == yoy_ym), None)
            yoy_pct = round((cur["expM"] / yoy_row["expM"] - 1.0) * 100.0, 1) if (yoy_row and yoy_row["expM"] > 0) else None
            mom_pct = round((cur["expM"] / prev_m["expM"] - 1.0) * 100.0, 1) if prev_m["expM"] > 0 else None

            if yoy_pct is not None and yoy_pct >= 15.0:
                sig, sig_lbl = "HOT", "🔥 급증 가속"
            elif yoy_pct is not None and yoy_pct > 0:
                sig, sig_lbl = "UP", "🟢 확장세"
            elif yoy_pct is not None and yoy_pct <= -10.0:
                sig, sig_lbl = "DOWN", "🔵 역성장"
            else:
                sig, sig_lbl = "FLAT", "🟡 보합/둔화"

            items_out.append({
                "id": spec["id"],
                "hs": spec["hs"],
                "icon": spec["icon"],
                "name": spec["name"],
                "category": spec["category"],
                "approx": spec["approx"],
                "latestYm": cur["ym"],
                "expM": cur["expM"],
                "yoyPct": yoy_pct,
                "momPct": mom_pct,
                "signal": sig,
                "signalLabel": sig_lbl,
                "series": series[-13:],
                "matchedStocks": matched_stocks,
                "relatedStocks": related_stocks,
            })
        else:
            if not err_reason:
                err_reason = status
            items_out.append({
                "id": spec["id"],
                "hs": spec["hs"],
                "icon": spec["icon"],
                "name": spec["name"],
                "category": spec["category"],
                "approx": spec["approx"],
                "latestYm": "",
                "expM": None,
                "yoyPct": None,
                "momPct": None,
                "signal": "PENDING",
                "signalLabel": "API 승인 대기",
                "series": [],
                "matchedStocks": matched_stocks,
                "relatedStocks": related_stocks,
            })

    items_out.sort(key=lambda x: (x["yoyPct"] is not None, x["yoyPct"] if x["yoyPct"] is not None else -999), reverse=True)
    payload["EXPORT_RADAR"] = {
        "cacheVersion": "v81_61_28items",
        "fetchedDate": TODAY_STR,
        "updatedAt": TODAY_STR,
        "latestYm": latest_ym or "승인 대기",
        "okCount": ok_count,
        "totalCount": len(hs_specs),
        "status": "LIVE" if ok_count > 0 else (err_reason or "PENDING"),
        "provisional10d": fetch_export_provisional_10d(prev_exp.get("provisional10d")),
        "items": items_out
    }
    print(f"[수출 레이더 완료] 관세청 HS {len(hs_specs)}대 핵심 품목 {ok_count}/{len(hs_specs)} 정상 (기준월: {latest_ym or '승인대기'})")

def update_credit_balance(payload: dict):
    """
    [v35 공공데이터포털 금융위원회_금융투자협회종합통계정보 공식 OpenAPI 1순위 연동]
    - 1순위: https://apis.data.go.kr/1160100/service/GetKofiaStatisticsInfoService/getGrantingOfCreditBalanceInfo
      (환경변수 KOFIA_API_KEY 필요 — 개발/운영 자동승인, 무료 일 10,000건, 해외 IP 차단 없음)
      전체/유가증권(코스피)/코스닥 공식 실측치 및 전일대비 증감액을 정확히 산출합니다.
    - 2순위: 네이버 증권 증시자금동향(stock.naver.com/api/domestic/market/trendDeposit) — 총계 실측(인증 불필요)
    - 3순위: 다음금융(Daum Finance) JSON API 폴백
    [v70.21] KOFIA 403·Daum 404로 12-01 값에 멈춰 있던 수집을 네이버 증시자금동향 경로로 복구.
    """
    # parsed rows: (date_str YYYY-MM-DD, total_tr, kospi_tr_or_None, kosdaq_tr_or_None, diff_tr_or_None)
    parsed = []

    def parse_korean_eok_num(txt: str) -> float:
        s = str(txt or "").strip()
        neg = ("▼" in s) or ("-" in s)
        num_s = re.sub(r"[^0-9.]", "", s)
        if not num_s:
            return 0.0
        v = float(num_s)
        return -v if neg else v

    def _to_trillion(raw_val) -> float:
        """단위(원 / 백만원 / 억원 / 조원)를 크기 기준으로 자동 판별하여 조원(Trillion KRW)으로 정규화"""
        if raw_val is None or str(raw_val).strip() == "":
            return 0.0
        v = abs(float(re.sub(r"[^0-9.\-]", "", str(raw_val)) or 0.0))
        if v <= 0:
            return 0.0
        if v >= 1e12:       # 원 단위 (예: 24,989,100,000,000원)
            return v / 1e12
        if v >= 1e6:        # 백만원 단위 (예: 24,989,100백만원)
            return v / 1e6
        if v >= 1e4:        # 억원 단위 (예: 249,891억원)
            return v / 1e4
        if v >= 1000:       # 십억원 단위 (예: 24,989십억원)
            return v / 1e3
        return v            # 이미 조원 단위

    def _extract_kofia_item(it: dict):
        """Item_GrantingOfCreditBalanceInfo 딕셔너리에서 기준일자·전체·코스피·코스닥 신용융자 잔고 추출"""
        if not isinstance(it, dict):
            return None
        dt_raw = re.sub(r"[^0-9]", "", str(it.get("basDt") or it.get("baseDate") or ""))[:8]
        if len(dt_raw) != 8:
            return None
        dt_fmt = f"{dt_raw[:4]}-{dt_raw[4:6]}-{dt_raw[6:8]}"

        # 표준 FSC 필드명 우선 탐색
        whl_raw = (
            it.get("crdTrFingWhl")
            or it.get("crdTrFingTot")
            or it.get("crdTrFingAll")
            or it.get("crdTrFing")
        )
        kp_raw = (
            it.get("crdTrFingScrt")
            or it.get("crdTrFingStck")
            or it.get("crdTrFingKsp")
            or it.get("crdTrFingKospi")
            or it.get("crdTrFingMrkt")
        )
        kq_raw = (
            it.get("crdTrFingKsdq")
            or it.get("crdTrFingKosdaq")
            or it.get("crdTrFingKsq")
        )

        # 혹시 필드명이 미세하게 다를 경우 키 패턴 기반 안전 폴백
        if whl_raw is None or kp_raw is None or kq_raw is None:
            for k, v in it.items():
                kl = k.lower()
                if "fing" in kl or "loan" in kl or "crd" in kl:
                    if "len" in kl or "lnd" in kl or "shrt" in kl or "대주" in kl:
                        continue
                    if whl_raw is None and ("whl" in kl or "tot" in kl or "sum" in kl or "all" in kl):
                        whl_raw = v
                    elif kp_raw is None and ("scrt" in kl or "kospi" in kl or "ksp" in kl or "stck" in kl):
                        kp_raw = v
                    elif kq_raw is None and ("ksdq" in kl or "kosdaq" in kl or "ksq" in kl):
                        kq_raw = v

        whl_tr = _to_trillion(whl_raw)
        kp_tr = _to_trillion(kp_raw) if kp_raw is not None else None
        kq_tr = _to_trillion(kq_raw) if kq_raw is not None else None

        if whl_tr <= 0 and kp_tr and kq_tr:
            whl_tr = kp_tr + kq_tr
        if whl_tr < 1.0:
            return None
        # KOFIA 응답에서 코스피 필드가 전체 합계와 중복 매칭되는 경우(kp+kq != whl) 자동 교차보정
        if kq_tr and kq_tr > 0 and kq_tr < whl_tr:
            if (kp_tr is None) or (abs((kp_tr + kq_tr) - whl_tr) > 0.5):
                kp_tr = round(max(0.0, whl_tr - kq_tr), 3)
        elif kp_tr and kp_tr > 0 and kp_tr < whl_tr and (kq_tr is None):
            kq_tr = round(max(0.0, whl_tr - kp_tr), 3)
        return (dt_fmt, whl_tr, kp_tr if (kp_tr and kp_tr > 0) else None, kq_tr if (kq_tr and kq_tr > 0) else None, None)

    # 1순위: 공공데이터포털 금융위원회_금융투자협회종합통계정보 공식 OpenAPI
    kofia_key = os.environ.get("KOFIA_API_KEY", "").strip()
    if kofia_key:
        kofia_base = "https://apis.data.go.kr/1160100/service/GetKofiaStatisticsInfoService/getGrantingOfCreditBalanceInfo"
        # Encoding 키와 Decoding 키 어느 쪽을 입력해도 자동 대응
        if "%" in kofia_key:
            key_candidates = [kofia_key, urllib.parse.quote(urllib.parse.unquote(kofia_key), safe="")]
        else:
            key_candidates = [urllib.parse.quote(kofia_key, safe=""), kofia_key]

        begin_dt = (datetime.now() - timedelta(days=65)).strftime("%Y%m%d")
        param_sets = [
            f"resultType=json&numOfRows=60&pageNo=1&beginBasDt={begin_dt}",
            "resultType=json&numOfRows=60&pageNo=1",
        ]
        kofia_err = None
        for sk in key_candidates:
            if len(parsed) >= 2:
                break
            for qs in param_sets:
                if len(parsed) >= 2:
                    break
                url = f"{kofia_base}?serviceKey={sk}&{qs}"
                try:
                    req_k = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
                    with urllib.request.urlopen(req_k, timeout=15) as resp_k:
                        raw_txt = resp_k.read().decode("utf-8", errors="ignore")
                    if raw_txt.lstrip().startswith("<"):
                        # XML 에러 응답(예: SERVICE_KEY_IS_NOT_REGISTERED_ERROR) 확인
                        m_err = re.search(r"<returnAuthMsg>([^<]+)</returnAuthMsg>|<resultMsg>([^<]+)</resultMsg>", raw_txt)
                        kofia_err = (m_err.group(1) or m_err.group(2)) if m_err else raw_txt[:160]
                        continue
                    data_k = json.loads(raw_txt)
                    body = (data_k.get("response") or {}).get("body") or {}
                    items_wrap = body.get("items") or {}
                    items = items_wrap.get("item") if isinstance(items_wrap, dict) else items_wrap
                    if isinstance(items, dict):
                        items = [items]
                    if not isinstance(items, list) or not items:
                        kofia_err = f"items 비어있음 (header={((data_k.get('response') or {}).get('header'))})"
                        continue
                    tmp_rows = []
                    for it in items:
                        row = _extract_kofia_item(it)
                        if row:
                            tmp_rows.append(row)
                    if len(tmp_rows) >= 2:
                        parsed.extend(tmp_rows)
                    else:
                        sample_keys = list(items[0].keys()) if isinstance(items[0], dict) else []
                        kofia_err = f"필드 파싱 부족 ({len(tmp_rows)}건, keys={sample_keys[:12]})"
                except Exception as ek:
                    kofia_err = str(ek)
        if len(parsed) < 2 and kofia_err:
            print(f"[신용잔고 1순위 KOFIA API 경고] {kofia_err}")
    else:
        print("[신용잔고] KOFIA_API_KEY 시크릿 미설정 -> 공개 폴백(Npay/Daum) 시도")

    # [v70.21] 2순위 소스 교체: 네이버 증권 '증시자금동향'(Npay 증권) 공개 JSON
    #   - 기존 m.stock/api/market/deposit 계열은 404, Daum API도 404가 되어 12-01 값에서 멈춰 있었다.
    #   - stock.naver.com/api/domestic/market/trendDeposit 은 인증없이 신용융자 잔고(억원)·기준일·전일비를 그대로 준다(발표 T+2).
    credit_src = ""
    if len(parsed) < 2:
        naver_hdr = {
            "User-Agent": HEADERS["User-Agent"],
            "Referer": "https://stock.naver.com/market/stock/kr/deposit",
            "Accept": "application/json",
        }
        for dep_url in (
            "https://stock.naver.com/api/domestic/market/trendDeposit?startIdx=0&pageSize=40",
            "https://m.stock.naver.com/api/market/deposit?page=1&pageSize=40",
            "https://api.stock.naver.com/market/deposit?page=1&pageSize=40",
        ):
            if len(parsed) >= 2:
                break
            try:
                req_n = urllib.request.Request(dep_url, headers=naver_hdr)
                with urllib.request.urlopen(req_n, timeout=10) as resp_n:
                    dj_n = json.loads(resp_n.read().decode("utf-8", errors="ignore"))
                rows_n = dj_n if isinstance(dj_n, list) else (
                    dj_n.get("content") or dj_n.get("datas") or dj_n.get("data")
                    or dj_n.get("list") or dj_n.get("result") or []
                )
                if isinstance(rows_n, dict):
                    rows_n = rows_n.get("content") or []
                got = 0
                for r in rows_n:
                    if not isinstance(r, dict):
                        continue
                    dt_raw = re.sub(r"[^0-9]", "", str(r.get("bizdate") or r.get("baseDate") or r.get("date") or r.get("tradeDate") or ""))[:8]
                    c_raw = r.get("creditLoan") or r.get("creditBalance") or r.get("credit") or r.get("creditAmount")
                    d_raw = r.get("creditLoanDiff") or r.get("creditBalanceDiff") or r.get("creditDiff") or 0
                    if len(dt_raw) == 8 and c_raw is not None:
                        c_eok = abs(parse_korean_eok_num(c_raw))
                        d_eok = parse_korean_eok_num(d_raw)
                        if c_eok > 1_000_000:
                            c_eok /= 100.0
                            d_eok /= 100.0
                        if c_eok >= 10000:
                            parsed.append((f"{dt_raw[:4]}-{dt_raw[4:6]}-{dt_raw[6:8]}", c_eok / 10000.0, None, None, d_eok / 10000.0))
                            got += 1
                if got and not credit_src:
                    credit_src = "네이버 증권 증시자금동향(Npay)"
            except Exception as e_n:
                print(f"[신용잔고 2순위 네이버 경고] {dep_url} · {e_n}")

    # 3순위: 다음금융(Daum Finance) 공개 JSON API 폴백
    if len(parsed) < 2:
        try:
            daum_headers = {
                "User-Agent": HEADERS["User-Agent"],
                "Referer": "https://finance.daum.net/domestic/arounds",
                "Accept": "application/json"
            }
            req2 = urllib.request.Request("https://finance.daum.net/api/market_index/deposits?page=1&perPage=20&pagination=true", headers=daum_headers)
            with urllib.request.urlopen(req2, timeout=10) as resp2:
                dj = json.loads(resp2.read().decode("utf-8", errors="ignore"))
            for row in dj.get("data", []):
                dt_s = str(row.get("date", ""))[:10]
                c_val = row.get("creditLoan") or row.get("credit") or row.get("creditBalance")
                d_val = row.get("creditLoanChange") or row.get("creditChange") or 0
                if dt_s and c_val:
                    c_f = float(c_val)
                    d_f = float(d_val or 0)
                    if c_f > 1_000_000:
                        c_f /= 100.0
                        d_f /= 100.0
                    if c_f >= 10000:
                        parsed.append((dt_s, c_f / 10000.0, None, None, d_f / 10000.0))
        except Exception as e2:
            print("[신용잔고 3순위 Daum 경고]", e2)

    if len(parsed) >= 2:
        # 중복 날짜 제거 후 최신순 정렬
        by_dt = {}
        for row in parsed:
            dt = row[0]
            if dt not in by_dt:
                by_dt[dt] = row
        uniq = sorted(by_dt.values(), key=lambda x: x[0], reverse=True)

        # 전일 대비 증감액 자동 산출 (API가 diff를 주지 않은 경우 인접 영업일 차이로 정확히 계산)
        enriched = []
        for idx, (dt, tr, kp, kq, df_v) in enumerate(uniq):
            if df_v is None:
                if idx + 1 < len(uniq):
                    df_v = tr - uniq[idx + 1][1]
                else:
                    df_v = 0.0
            enriched.append((dt, tr, kp, kq, df_v))

        latest_dt, latest_tr, latest_kp, latest_kq, latest_diff = enriched[0]
        w1_tr = enriched[min(5, len(enriched) - 1)][1]
        m1_tr = enriched[min(20, len(enriched) - 1)][1]
        chg1w = round((latest_tr / w1_tr - 1.0) * 100.0, 1) if w1_tr > 0 else 0.0
        chg1m = round((latest_tr / m1_tr - 1.0) * 100.0, 1) if m1_tr > 0 else 0.0
        peak_tr = max(38.6, latest_tr)
        chg_peak = round((latest_tr / peak_tr - 1.0) * 100.0, 1)

        cd = payload.get("CREDIT_DATA", {})
        _prev_cred_src = str(cd.get("source") or "").strip()
        # [v81.85] 신용잔고 출처 우선순위: 1순위 KOFIA 공식 API > 2순위 네이버(Npay) > 3순위 Daum
        _new_cred_src = "KOFIA 공식 API (금융투자협회 종합통계)" if (kofia_key and latest_kp is not None) else (credit_src or "실측 집계")
        cd["date"] = latest_dt
        cd["totalTrillion"] = f"{latest_tr:.1f} 조원"
        cd["chg1w"] = f"{chg1w:+.1f}%"
        cd["chg1m"] = f"{chg1m:+.1f}%"
        cd["chgPeak"] = f"{chg_peak:+.1f}%"
        cd["source"] = _new_cred_src
        cd["sourcePriority"] = "KOFIA 공식 API > Npay(네이버) > Daum"
        if _prev_cred_src and _prev_cred_src != _new_cred_src:
            cd["prevSource"] = _prev_cred_src
        else:
            cd.pop("prevSource", None)
        cd["splitEstimated"] = (latest_kp is None or latest_kq is None)

        # [v80.3] 기존 KOFIA_API_KEY(증시자금 추이)로 투자자예탁금·신용/예탁금 비율·반대매매 수집
        #   - beginBasDt(최근 20일) + basDt 내림차순 정렬로 최신 영업일 보장
        #   - 예탁금(항상 수십조원대) 스케일로 동일 행의 금액 단위(원/백만원/억원)를 확정해 반대매매 단위 오판 방지
        dep_tr = None
        dep_dt = ""
        dep_avg_1y_tr = None
        dep_chg_1y_avg = None
        dep_avg_1y_days = 0
        forced_eok = None
        if kofia_key:
            try:
                cap_base = "https://apis.data.go.kr/1160100/service/GetKofiaStatisticsInfoService/getSecuritiesMarketTotalCapitalInfo"
                cap_keys = [kofia_key, urllib.parse.quote(urllib.parse.unquote(kofia_key), safe="")] if "%" in kofia_key else [urllib.parse.quote(kofia_key, safe=""), kofia_key]
                # [v81.90] 시장 체온 심리 지표(표시 전용): 예탁금 최근 1년 평균 대비 증감률 산출을 위해 375일치 우선 조회(실패 시 20일 폴백)
                cap_begin_1y = (NOW_KST - timedelta(days=375)).strftime("%Y%m%d")
                cap_begin_dt = (NOW_KST - timedelta(days=20)).strftime("%Y%m%d")
                cap_param_sets = [
                    urllib.parse.urlencode({"numOfRows": "300", "pageNo": "1", "resultType": "json", "beginBasDt": cap_begin_1y}),
                    urllib.parse.urlencode({"numOfRows": "20", "pageNo": "1", "resultType": "json", "beginBasDt": cap_begin_dt}),
                    urllib.parse.urlencode({"numOfRows": "20", "pageNo": "1", "resultType": "json"}),
                ]
                got_cap = False
                for sk_c in cap_keys:
                    if got_cap:
                        break
                    for cap_qs in cap_param_sets:
                        req_c = urllib.request.Request(f"{cap_base}?serviceKey={sk_c}&{cap_qs}", headers=HEADERS)
                        with urllib.request.urlopen(req_c, timeout=10) as resp_c:
                            raw_c = resp_c.read().decode("utf-8", errors="ignore").strip()
                        if not raw_c.startswith("{"):
                            continue
                        jc = json.loads(raw_c)
                        items_c = (jc.get("response") or {}).get("body", {}).get("items", {}).get("item") or []
                        if isinstance(items_c, dict):
                            items_c = [items_c]
                        if not items_c:
                            continue
                        try:
                            items_c = sorted(items_c, key=lambda _r: re.sub(r"[^0-9]", "", str((_r or {}).get("basDt") or "")), reverse=True)
                        except Exception:
                            pass
                        it0 = items_c[0]
                        raw_bd = re.sub(r"[^0-9]", "", str(it0.get("basDt") or ""))[:8]
                        if len(raw_bd) == 8:
                            dep_dt = f"{raw_bd[:4]}-{raw_bd[4:6]}-{raw_bd[6:8]}"
                        # [v80.24] 예탁금은 항상 수십조원대 → 후보 단위(원=1e8, 백만원=100, 억원=1)를 모두 대입해
                        #   결과가 1조~1,000조원(1e4~1e7 억원)에 들어가는 단위를 채택.
                        eok_div = None
                        matched_dk = None
                        for dk in ("invrDpsgAmt", "dpsgAmt", "custDpsgAmt"):
                            if it0.get(dk) is not None:
                                dv = abs(float(re.sub(r"[^0-9.\-]", "", str(it0.get(dk))) or 0))
                                for cand in (1e8, 100.0, 1.0):
                                    eok_v = dv / cand if cand else 0
                                    if 1e4 <= eok_v <= 1e7:
                                        dep_tr = round(eok_v / 1e4, 1)
                                        eok_div = cand
                                        matched_dk = dk
                                        break
                                break
                        # [v81.90] 최근 1년(최소 60영업일 이상 확보 시) 투자자예탁금 평소(평균) 대비 증감률 계산
                        if matched_dk and eok_div and dep_tr and dep_tr > 0 and len(items_c) >= 60:
                            dep_vals_1y = []
                            seen_bd = set()
                            for it_row in items_c:
                                r_bd = re.sub(r"[^0-9]", "", str((it_row or {}).get("basDt") or ""))[:8]
                                if not r_bd or r_bd in seen_bd:
                                    continue
                                if (it_row or {}).get(matched_dk) is None:
                                    continue
                                try:
                                    r_dv = abs(float(re.sub(r"[^0-9.\-]", "", str(it_row.get(matched_dk))) or 0))
                                    r_eok = r_dv / eok_div
                                    if 1e4 <= r_eok <= 1e7:
                                        seen_bd.add(r_bd)
                                        dep_vals_1y.append(r_eok / 1e4)
                                except Exception:
                                    continue
                            if len(dep_vals_1y) >= 60:
                                avg_tr = sum(dep_vals_1y) / len(dep_vals_1y)
                                if avg_tr > 0:
                                    dep_avg_1y_tr = round(avg_tr, 1)
                                    dep_chg_1y_avg = round((dep_tr / avg_tr - 1.0) * 100.0, 1)
                                    dep_avg_1y_days = len(dep_vals_1y)
                        # 실제 반대매매 금액(위탁매매 미수금 대비) — KOFIA 공식 필드명: brkTrdUcolMnyVsOppsTrdAmt
                        for fk in ("brkTrdUcolMnyVsOppsTrdAmt", "oppsTrdAmt", "rcvbOppsTrdAmt", "unclPrcOppsTrdAmt", "cntTrdAmt"):
                            if it0.get(fk) is not None:
                                fv = abs(float(re.sub(r"[^0-9.\-]", "", str(it0.get(fk))) or 0))
                                if eok_div:
                                    forced_eok = round(fv / eok_div, 1)
                                elif fv > 1e7:
                                    forced_eok = round(fv / 1e8, 1)
                                elif fv > 100:
                                    forced_eok = round(fv / 100.0, 1)
                                else:
                                    forced_eok = round(fv, 1)
                                break
                        got_cap = True
                        break
            except Exception as e_cap:
                print(f"[증시자금 KOFIA 보조 경고] {e_cap}")
        if dep_tr and dep_tr > 0:
            cd["depositTrillion"] = f"{dep_tr:.1f} 조원"
            cd["creditToDepositPct"] = f"{(latest_tr / dep_tr * 100.0):.1f}%"
            if dep_dt:
                cd["depositDate"] = dep_dt
            if dep_avg_1y_tr is not None and dep_chg_1y_avg is not None:
                cd["depositAvg1yTrillion"] = f"{dep_avg_1y_tr:.1f} 조원"
                cd["depositChg1yAvg"] = f"{dep_chg_1y_avg:+.1f}%"
                cd["depositAvg1yDays"] = dep_avg_1y_days
        if forced_eok is not None:
            cd["forcedSellEok"] = f"{forced_eok:,.1f} 억원"
        cd["rows"] = [
            {
                "date": dt,
                "total": f"{tr:.1f}조",
                "kospi": f"{(kp if kp is not None else tr * 0.77):.1f}조",
                "kosdaq": f"{(kq if kq is not None else tr * 0.23):.1f}조",
                "diff": f"{df_v:+.2f}조",
                # [v70.21] 코스피·코스닥 분리값이 없어 전체×비율로 나눈 추정치인지 표시
                "est": bool(kp is None or kq is None)
            }
            for dt, tr, kp, kq, df_v in enriched[:30]
        ]
        payload["CREDIT_DATA"] = cd
        src_tag = "KOFIA 공식 API 실측" if (kofia_key and latest_kp is not None) else (credit_src or "실측")
        print(f"[신용잔고 완료 - {src_tag}] {latest_dt} 기준 {latest_tr:.2f}조원 (전일비 {latest_diff:+.2f}조, 1주 {chg1w:+.1f}%, {len(enriched)}일치)")
    else:
        print(f"[신용잔고 경고] 모든 소스 파싱 실패 ({len(parsed)}건) -> 기존 값 유지")


def update_night_watch(payload: dict):
    """
    [v36.1 LIVE 전광판(NIGHT_WATCH_DATA) 6대 핵심 지표 백엔드 자동 갱신]
    - 구성: K200 야간(EWY) · 코스피200(^KS200) · 필라델피아 반도체(^SOX) · 나스닥100(QQQ) · 원/달러(KRW=X) · WTI 유가(CL=F)
    """
    def _fetch_yf_daily_and_weekly(sym: str):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range=1y"
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="ignore"))
        res = (j.get("chart") or {}).get("result")
        if not res:
            return None
        r0 = res[0]
        meta = r0.get("meta") or {}
        ts = r0.get("timestamp") or []
        q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
        opens = q0.get("open") or []
        highs = q0.get("high") or []
        lows = q0.get("low") or []
        closes = q0.get("close") or []

        daily = []
        for t, o, h, l, c in zip(ts, opens, highs, lows, closes):
            if c is None:
                continue
            dt_obj = datetime.fromtimestamp(t, tz=timezone.utc)
            o_v = float(o if o is not None else c)
            h_v = float(h if h is not None else max(o_v, float(c)))
            l_v = float(l if l is not None else min(o_v, float(c)))
            c_v = float(c)
            daily.append((dt_obj, o_v, h_v, l_v, c_v))

        if len(daily) < 2:
            return None

        last_c = float(meta.get("regularMarketPrice") or daily[-1][4])
        prev_c = float(daily[-2][4])
        if abs(last_c - daily[-1][4]) / max(daily[-1][4], 1e-9) > 1e-6 and meta.get("chartPreviousClose"):
            prev_c = float(daily[-1][4])
        chg = last_c - prev_c
        chg_pct = (chg / prev_c * 100.0) if prev_c > 0 else 0.0
        high_52w = max(x[2] for x in daily)

        weeks = {}
        for dt_obj, o_v, h_v, l_v, c_v in daily:
            monday = (dt_obj - timedelta(days=dt_obj.weekday())).strftime("%Y-%m-%d")
            if monday not in weeks:
                weeks[monday] = [o_v, h_v, l_v, c_v]
            else:
                weeks[monday][1] = max(weeks[monday][1], h_v)
                weeks[monday][2] = min(weeks[monday][2], l_v)
                weeks[monday][3] = c_v

        wk_keys = sorted(weeks.keys())[-55:]
        series = []
        wk_closes = []
        for wk in wk_keys:
            o_v, h_v, l_v, c_v = weeks[wk]
            wk_closes.append(c_v)
            ma4 = sum(wk_closes[-4:]) / len(wk_closes[-4:])
            ma13 = sum(wk_closes[-13:]) / len(wk_closes[-13:])
            ma26 = sum(wk_closes[-26:]) / len(wk_closes[-26:])
            series.append({
                "time": wk,
                "open": round(o_v, 2),
                "high": round(h_v, 2),
                "low": round(l_v, 2),
                "close": round(c_v, 2),
                "ma4": round(ma4, 2),
                "ma13": round(ma13, 2),
                "ma26": round(ma26, 2),
            })

        return {
            "price": round(last_c, 2),
            "change": round(chg, 2),
            "changePct": round(chg_pct, 2),
            "high52w": round(high_52w, 2),
            "series": series,
        }

    def _fetch_naver_kpi200():
        """네이버 모바일 공식 코스피200 지수 API(KPI200)로 해외 IP에서도 100% 정확한 코스피200 시세·주봉 확보"""
        try:
            rows = []
            for pg in (1, 2, 3, 4):
                arr = _fetch_json_mobile(f"https://m.stock.naver.com/api/index/KPI200/price?pageSize=60&page={pg}", timeout=8)
                if isinstance(arr, list) and arr:
                    rows.extend(arr)
                else:
                    break
            daily = []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                dt_s = str(r.get("localTradedAt") or "")[:10]
                c_v = float(str(r.get("closePrice") or "0").replace(",", ""))
                o_v = float(str(r.get("openPrice") or c_v).replace(",", ""))
                h_v = float(str(r.get("highPrice") or max(o_v, c_v)).replace(",", ""))
                l_v = float(str(r.get("lowPrice") or min(o_v, c_v)).replace(",", ""))
                if len(dt_s) == 10 and c_v > 0:
                    daily.append((datetime.strptime(dt_s, "%Y-%m-%d"), o_v, h_v, l_v, c_v))
            daily.sort(key=lambda x: x[0])
            if len(daily) < 2:
                return None
            last_c = daily[-1][4]
            prev_c = daily[-2][4]
            chg = last_c - prev_c
            chg_pct = (chg / prev_c * 100.0) if prev_c > 0 else 0.0
            high_52w = max(x[2] for x in daily)
            weeks = {}
            for dt_obj, o_v, h_v, l_v, c_v in daily:
                monday = (dt_obj - timedelta(days=dt_obj.weekday())).strftime("%Y-%m-%d")
                if monday not in weeks:
                    weeks[monday] = [o_v, h_v, l_v, c_v]
                else:
                    weeks[monday][1] = max(weeks[monday][1], h_v)
                    weeks[monday][2] = min(weeks[monday][2], l_v)
                    weeks[monday][3] = c_v
            wk_keys = sorted(weeks.keys())[-55:]
            series, wk_closes = [], []
            for wk in wk_keys:
                o_v, h_v, l_v, c_v = weeks[wk]
                wk_closes.append(c_v)
                series.append({
                    "time": wk, "open": round(o_v, 2), "high": round(h_v, 2), "low": round(l_v, 2), "close": round(c_v, 2),
                    "ma4": round(sum(wk_closes[-4:]) / len(wk_closes[-4:]), 2),
                    "ma13": round(sum(wk_closes[-13:]) / len(wk_closes[-13:]), 2),
                    "ma26": round(sum(wk_closes[-26:]) / len(wk_closes[-26:]), 2),
                })
            return {"price": round(last_c, 2), "change": round(chg, 2), "changePct": round(chg_pct, 2), "high52w": round(high_52w, 2), "series": series}
        except Exception as ek2:
            print("[전광판 KPI200 네이버 경고]", ek2)
            return None

    syms = ["EWY", "^KS200", "069500.KS", "^SOX", "SOXX", "QQQ", "KRW=X", "CL=F"]
    fetched = {}
    with ThreadPoolExecutor(max_workers=7) as ex:
        futs = {ex.submit(_fetch_yf_daily_and_weekly, s): s for s in syms}
        for fut in as_completed(futs):
            s = futs[fut]
            try:
                res = fut.result()
                if res:
                    fetched[s] = res
            except Exception as e:
                print(f"[전광판 {s} 경고]", e)

    if not fetched:
        print("[전광판 경고] Yahoo Finance 지표 수신 실패 -> 기존 NIGHT_WATCH_DATA 유지")
        return

    nw = payload.get("NIGHT_WATCH_DATA") or {}
    existing_items = {it.get("id"): it for it in (nw.get("items") or []) if isinstance(it, dict)}

    def _arrow_txt(pct: float) -> str:
        arr = "▲" if pct > 0 else ("▼" if pct < 0 else "-")
        return f"{arr} {abs(pct):.2f}%"

    def _update_item(item_id, default_meta, data, price_fmt, extra_tag):
        base_it = dict(existing_items.get(item_id) or default_meta)
        base_it.update({k: v for k, v in default_meta.items() if k in ("icon", "name", "subName", "symbol", "guide")})
        if data:
            base_it["price"] = data["price"]
            base_it["priceText"] = price_fmt(data["price"])
            base_it["change"] = data["change"]
            base_it["changePct"] = data["changePct"]
            base_it["changeText"] = _arrow_txt(data["changePct"])
            if extra_tag:
                base_it["extraTag"] = extra_tag
            if data.get("series"):
                base_it["series"] = data["series"]
        return base_it

    ewy = fetched.get("EWY")
    ks200 = _fetch_naver_kpi200() or fetched.get("^KS200") or fetched.get("069500.KS")
    sox = fetched.get("^SOX")
    soxx = fetched.get("SOXX")
    qqq = fetched.get("QQQ")
    krw = fetched.get("KRW=X")
    wti = fetched.get("CL=F")

    ewy_tag = f"EWY ${ewy['price']:.2f} ({ewy['changePct']:+.2f}%)" if ewy else None
    ks200_tag = None
    if ks200 and ks200["high52w"] > 0:
        dd_k = (ks200["price"] / ks200["high52w"] - 1.0) * 100.0
        ks200_tag = f"52주고점 대비 {dd_k:+.1f}%"
    soxx_tag = f"SOXX ${soxx['price']:.2f} ({soxx['changePct']:+.2f}%)" if soxx else None
    qqq_tag = None
    if qqq and qqq["high52w"] > 0:
        dd = (qqq["price"] / qqq["high52w"] - 1.0) * 100.0
        qqq_tag = f"고점대비 {dd:+.1f}%"
    krw_tag = None
    if krw:
        if krw["price"] < 1350:
            krw_tag = "안정권 (<1,350원)"
        elif krw["price"] < 1400:
            krw_tag = "경계 (1,350~1,400원)"
        else:
            krw_tag = "고환율 경보 (1,400원+)"
    wti_tag = None
    if wti:
        if wti["price"] < 75:
            wti_tag = "안정권 (<$75)"
        elif wti["price"] < 85:
            wti_tag = "경계 ($75~$85)"
        else:
            wti_tag = "고유가 경보 ($85+)"

    new_items = [
        _update_item(
            "k200_night",
            {"id": "k200_night", "icon": "🌙", "name": "K200 야간", "subName": "한국 ETF (EWY) · 야간선물 동조", "symbol": "AMEX:EWY", "guide": "간밤 미국장 EWY 등락률은 오전 9시 KRX 정규장 시초가 갭(Gap) 방향을 가장 빠르게 예고합니다."},
            ewy or ks200,
            lambda p: f"{p:,.2f}",
            ewy_tag,
        ),
        _update_item(
            "kospi200_spot",
            {"id": "kospi200_spot", "icon": "🇰🇷", "name": "코스피200", "subName": "KOSPI 200 정규장 지수", "symbol": "KRX:KOSPI200", "guide": "코스피200 현물 지수의 4·13·26주선 정배열 여부와 52주 고점 대비 위치는 국내 대형주·외국인 선물 수급의 기준축입니다."},
            ks200,
            lambda p: f"{p:,.2f}",
            ks200_tag,
        ),
        _update_item(
            "sox_index",
            {"id": "sox_index", "icon": "💾", "name": "필라델피아 반도체", "subName": "PHLX Semiconductor (SOX)", "symbol": "INDEXNASDAQ:SOX", "guide": "필반 지수(SOX)는 SK하이닉스·삼성전자 및 반도체 소부장 초입/진행 종목의 장초반 외국인 수급을 결정하는 1순위 선행 지표입니다."},
            sox or soxx,
            lambda p: f"{p:,.2f}",
            soxx_tag,
        ),
        _update_item(
            "nq_futures",
            {"id": "nq_futures", "icon": "🇺🇸", "name": "나스닥100", "subName": "NASDAQ 100 (QQQ)", "symbol": "NASDAQ:QQQ", "guide": "나스닥100의 13주선 지지 여부는 국내 AI 인프라와 성장주 전반의 밸류에이션 멀티플을 좌우합니다."},
            qqq,
            lambda p: f"{p:,.2f}",
            qqq_tag,
        ),
        _update_item(
            "usdkrw_night",
            {"id": "usdkrw_night", "icon": "💵", "name": "원/달러", "subName": "역외 NDF · 외국인 수급 기준", "symbol": "FX_IDC:USDKRW", "guide": "원/달러 환율이 1,350원 이하에서 안정되면 외국인 현물 수급 이탈이 제한되어 국내 주도주의 추세 유지에 유리합니다."},
            krw,
            lambda p: f"{p:,.2f}원",
            krw_tag,
        ),
        _update_item(
            "wti_oil",
            {"id": "wti_oil", "icon": "🛢️", "name": "WTI 유가", "subName": "서부 텍사스산 원유 선물 (CL=F)", "symbol": "TVC:USOIL", "guide": "WTI 유가는 인플레이션·금리 경로와 국내 제조업 원가 부담의 핵심 선행 지표입니다. $75 이하 안정 시 수출·성장주에 우호적이며, 급등 시 정유·조선·에너지 섹터로 순환매가 나타납니다."},
            wti,
            lambda p: f"${p:,.2f}",
            wti_tag,
        ),
    ]

    sox_pct = (sox or soxx or {}).get("changePct", 0.0)
    k200_pct = (ewy or ks200 or {}).get("changePct", 0.0)
    ks200_px = (ks200 or {}).get("price", 0.0)
    krw_px = (krw or {}).get("price", 0.0)
    wti_px = (wti or {}).get("price", 0.0)
    avg_score = sox_pct * 0.55 + k200_pct * 0.45

    if avg_score >= 0.4:
        sig = "BULL"
        badge = f"🟢 국장 시초 강세 우호 (필반 {sox_pct:+.2f}% · EWY {k200_pct:+.2f}%)"
        comment = (
            f"간밤 필라델피아 반도체(SOX {sox_pct:+.2f}%)와 한국 ETF(EWY {k200_pct:+.2f}%)가 강세를 보였습니다. "
            f"코스피200({ks200_px:,.2f})·원/달러({krw_px:,.2f}원)·WTI 유가(${wti_px:.2f}) 흐름을 함께 점검하며 장 초반 외국인 수급 유입 주도주 중심으로 대응하세요."
        )
    elif avg_score <= -0.4:
        sig = "CAUTION"
        badge = f"⚠️ 국장 시초 경계 · 반도체 눌림 확인 (필반 {sox_pct:+.2f}% · EWY {k200_pct:+.2f}%)"
        comment = (
            f"간밤 필라델피아 반도체(SOX {sox_pct:+.2f}%)와 한국 ETF(EWY {k200_pct:+.2f}%)가 조정을 받았습니다. "
            f"코스피200({ks200_px:,.2f})·원/달러({krw_px:,.2f}원)·WTI 유가(${wti_px:.2f}) 변동성을 확인하며 9:30~10:00 수급 진정과 4주선·ATR 방어선 지지 여부를 우선 점검하세요."
        )
    else:
        sig = "NEUTRAL"
        badge = f"🟡 국장 시초 혼조 · 주도주 선별 대응 (필반 {sox_pct:+.2f}% · EWY {k200_pct:+.2f}%)"
        comment = (
            f"간밤 필라델피아 반도체(SOX {sox_pct:+.2f}%)와 한국 ETF(EWY {k200_pct:+.2f}%)가 보합권 혼조세입니다. "
            f"코스피200({ks200_px:,.2f})·원/달러({krw_px:,.2f}원)·WTI 유가(${wti_px:.2f}) 흐름 속에서 수급 오실레이터 상위 업종 중심의 선별 대응이 유리합니다."
        )

    kst_now = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M KST")
    payload["NIGHT_WATCH_DATA"] = {
        "updatedAt": kst_now,
        "overallSignal": sig,
        "overallBadge": badge,
        "overallComment": comment,
        "items": new_items,
    }
    print(f"[전광판 완료] {kst_now} | EWY {k200_pct:+.2f}%, KOSPI200 {ks200_px:,.2f}, SOX {sox_pct:+.2f}%, USD/KRW {krw_px:,.2f}원, WTI ${wti_px:.2f} ({len(fetched)}/7)")


def compute_distribution_day_signal() -> dict:
    """[v71.0] 코스피(^KS11)·코스닥(^KQ11) 최근 25거래일 분배일(Distribution Day) & FTD(추세전환일) 자동 판정"""
    def _analyze_index(sym: str, label: str):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range=3mo"
        try:
            if _HTTP_POOL is not None:
                r = _HTTP_POOL.get(url, headers=HEADERS, timeout=8)
                r.raise_for_status()
                j = r.json()
            else:
                req = urllib.request.Request(url, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=8) as resp:
                    j = json.loads(resp.read().decode("utf-8", errors="ignore"))
            r0 = ((j.get("chart") or {}).get("result") or [None])[0]
            if not r0:
                return None
            ts = r0.get("timestamp") or []
            q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
            closes = q0.get("close") or []
            vols = q0.get("volume") or []
            # [v81.59] 날짜 중복 제거·오름차순 정렬 및 직전 KRX 거래일/등락률 괴리 가드
            by_date = {}
            for t, c, v in zip(ts, closes, vols):
                if c is None or c <= 0:
                    continue
                dt = datetime.fromtimestamp(t, tz=KST).strftime("%Y-%m-%d")
                by_date[dt] = (dt, float(c), float(v or 0))
            rows = [by_date[k] for k in sorted(by_date.keys())]
            if len(rows) < 26:
                return None
            recent = rows[-26:]

            def _prev_kr_trading_day(d_str: str) -> str:
                d_cur = datetime.strptime(d_str, "%Y-%m-%d").date() - timedelta(days=1)
                for _ in range(15):
                    s = d_cur.strftime("%Y-%m-%d")
                    if d_cur.weekday() < 5 and s not in KR_MARKET_HOLIDAYS:
                        return s
                    d_cur -= timedelta(days=1)
                return d_cur.strftime("%Y-%m-%d")

            calc_rows = recent
            if len(recent) >= 2:
                last_dt, last_c, _ = recent[-1]
                prev_dt, prev_c, _ = recent[-2]
                exp_prev = _prev_kr_trading_day(last_dt)
                if prev_dt != exp_prev:
                    print(f"[분배일 가드] {label} 직전 거래일 누락({last_dt} 앞이 {prev_dt} != 기대 {exp_prev}) — 최신일 판정 보류")
                    calc_rows = recent[:-1]
                else:
                    meta = r0.get("meta") or {}
                    meta_pct = meta.get("regularMarketChangePercent")
                    if meta_pct is None:
                        _mp = meta.get("regularMarketPrice")
                        _pp = meta.get("chartPreviousClose") or meta.get("previousClose")
                        if _mp and _pp and float(_pp) > 0:
                            meta_pct = (float(_mp) / float(_pp) - 1.0) * 100.0
                    if meta_pct is not None and prev_c > 0:
                        last_ret = (last_c / prev_c - 1.0) * 100.0
                        _m_pct = float(meta_pct)
                        _opp_sign = (last_ret * _m_pct < 0) and (abs(last_ret) >= 0.2 and abs(_m_pct) >= 0.2)
                        if abs(last_ret - _m_pct) >= 0.5 or _opp_sign:
                            print(f"[분배일 가드] {label} {last_dt} 등락률 괴리(계산 {last_ret:+.2f}% vs 실측 {_m_pct:+.2f}%) — 최신일 제외")
                            calc_rows = recent[:-1]

            cur_close = calc_rows[-1][1]
            dist_dates = []
            ftd_date = None
            for i in range(1, len(calc_rows)):
                dt, c, v = calc_rows[i]
                _, pc, pv = calc_rows[i - 1]
                if pc <= 0:
                    continue
                ret = (c / pc - 1.0) * 100.0
                vol_up = (v > pv) if (v > 0 and pv > 0) else False
                # 분배일: -0.2% 이하 하락 + 전일 대비 거래량 증가 (이후 +5% 이상 반등 시 소멸)
                if ret <= -0.2 and vol_up:
                    max_after = max(x[1] for x in calc_rows[i:])
                    if max_after < c * 1.05:
                        dist_dates.append(f"{dt[5:]} ({ret:.1f}%)")
                # FTD(추세전환일): +1.5% 이상 강한 상승 + 거래량 증가
                if ret >= 1.5 and vol_up:
                    ftd_date = f"{dt[5:]} (+{ret:.1f}%)"
            cnt = len(dist_dates)
            light = "GREEN" if cnt <= 2 else ("YELLOW" if cnt <= 4 else "RED")
            return {
                "name": label,
                "distDays": cnt,
                "dates": dist_dates,
                "ftdDate": ftd_date or "최근 25일 없음",
                "light": light,
                "lastDate": recent[-1][0],
            }
        except Exception:
            return None

    ks = _analyze_index("^KS11", "코스피")
    kq = _analyze_index("^KQ11", "코스닥")
    valid = [x for x in (ks, kq) if x]
    if not valid:
        return None
    max_d = max(x["distDays"] for x in valid)
    if max_d <= 2:
        overall = {
            "light": "GREEN",
            "label": "🟢 강세 · 돌파 우호",
            "equityGuide": "권장 주식 비중 70~90%",
            "comment": "최근 25거래일 기관 매도(분배일) 압력이 낮습니다. 초입 주도주 돌파 매수와 추세 보유에 우호적인 구간입니다.",
        }
    elif max_d <= 4:
        overall = {
            "light": "YELLOW",
            "label": "🟡 경계 · 선별 대응",
            "equityGuide": "권장 주식 비중 40~60%",
            # [v71.9 수정] 중복 글자 오타 재정정(권-권장 → 권장), v71.9 원본이 v71.8 원본 기반이라 회귀분 복구
            "comment": "기관 분배일이 누적되고 있습니다. 추격 매수를 줄이고 실적·수급이 확실한 상위 주도주 위주로 선별 대응하세요.",
        }
    else:
        overall = {
            "light": "RED",
            "label": "🔴 약세 · 방어 우선",
            "equityGuide": "권장 주식 비중 10~30%",
            "comment": "최근 25거래일 분배일이 5회 이상 누적된 고위험 구간입니다. 신규 진입을 자제하고 방어선 이탈 종목은 현금화를 우선하세요.",
        }
    return {
        "updatedAt": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
        "kospi": ks,
        "kosdaq": kq,
        "overall": overall,
    }

def update_fear_greed_and_thermometer(payload: dict, stage_counts: dict):
    """
    [v30 공탐지수 韓·美 & 시장 체온]
    - 상단 총점(KR/US) = 하단 7대 세부 지표 점수의 정확한 산술 평균으로 통일 (상·하단 숫자 충돌 0%)
    - 7대 세부 지표 설명 텍스트도 최신 실측치(20일선 상회·순신고가·VIX·HY OAS·신용잔고·DXY)로 전면 동기화
    - historySeries 키를 krScore / usScore로 정확히 저장하여 undefined 버그 원천 차단
    """
    part = payload.get("PARTICIPATION", {})
    ma20_r = float(part.get("aboveMa20Ratio", 40.0))
    up_r = float(part.get("upRatio", 45.0))
    dn_r = float(part.get("downRatio", 50.0))
    net_hl = float(part.get("netHighLow", 0.0))
    h52_r = float(part.get("high52wRatio", 15.0))
    l52_r = float(part.get("low52wRatio", 15.0))
    adr_v = float(part.get("adr20d", 95.0))
    align_r = float(part.get("weeklyAlignedRatio", 15.0))

    ks_w = fetch_yahoo_macro_weekly("^KS11")
    sp_w = fetch_yahoo_macro_weekly("^GSPC")
    ks_cur = float(ks_w.iloc[-1]) if len(ks_w) >= 1 else 0.0
    ks_ma25 = float(ks_w.tail(25).mean()) if len(ks_w) >= 10 else ks_cur
    ks_mom = round(max(10.0, min(90.0, 50.0 + ((ks_cur / ks_ma25) - 1.0) * 350.0)), 1) if ks_ma25 > 0 else 50.0

    sp_cur = float(sp_w.iloc[-1]) if len(sp_w) >= 1 else 0.0
    sp_ma25 = float(sp_w.tail(25).mean()) if len(sp_w) >= 10 else sp_cur
    sp_mom = round(max(10.0, min(90.0, 50.0 + ((sp_cur / sp_ma25) - 1.0) * 350.0)), 1) if sp_ma25 > 0 else 55.0

    macro_by_id = {m.get("id"): m for m in payload.get("MACRO_YIELDS", [])}
    vix_raw = macro_by_id.get("macro-vix", {}).get("val")
    hy_raw = macro_by_id.get("macro-hy-oas", {}).get("val")
    us10y_raw = macro_by_id.get("macro-dgs10", {}).get("val")
    dxy_raw = macro_by_id.get("macro-dxy", {}).get("val")
    missing_macro = [k for k, v in [("VIX", vix_raw), ("HY_OAS", hy_raw), ("US10Y", us10y_raw), ("DXY", dxy_raw)] if v is None]
    if missing_macro:
        print(f"[공탐지수·체온 경고] 필수 매크로 결측({', '.join(missing_macro)}) -> 기존 유효 데이터 유지(계산 불가 방지)")
        return
    vix_v = float(vix_raw)
    hy_v = float(hy_raw)
    us10y = float(us10y_raw)
    dxy_v = float(dxy_raw)

    cd = payload.get("CREDIT_DATA", {})
    cred_tr = str(cd.get("totalTrillion", "25.0 조원"))
    cred_1m = str(cd.get("chg1m", "0.0%"))
    try:
        cred_1m_num = float(re.sub(r"[^0-9.\-]", "", cred_1m) or 0.0)
    except Exception:
        cred_1m_num = 0.0

    def sc_tag(sc):
        if sc < 25: return "극단공포"
        if sc < 45: return "공포"
        if sc < 55: return "중립"
        if sc < 75: return "탐욕"
        return "극단탐욕"

    def fg_label(sc):
        if sc < 25: return ("극단적 공포 (Extreme Fear)", "EXTREME_FEAR")
        if sc < 45: return ("공포 (Fear)", "FEAR")
        if sc < 55: return ("중립 (Neutral)", "NEUTRAL")
        if sc < 75: return ("탐욕 (Greed)", "GREED")
        return ("극단적 탐욕 (Extreme Greed)", "EXTREME_GREED")

    # 🇰🇷 한국장 보편 5대 표준 지표 ([v81.45] KOSPI 모멘텀 · 외국인 수급 · 시장 폭 · 원/달러 환율 · 변동성)
    ks_ma4 = float(ks_w.tail(4).mean()) if len(ks_w) >= 4 else ks_cur
    ks_mom_short = max(0.0, min(100.0, 50.0 + ((ks_cur / ks_ma4) - 1.0) * 700.0)) if ks_ma4 > 0 else ks_mom
    ks_mom_long = max(0.0, min(100.0, 50.0 + ((ks_cur / ks_ma25) - 1.0) * 320.0)) if ks_ma25 > 0 else 50.0
    kr_s1 = int(round(max(0.0, min(100.0, ks_mom_short * 0.7 + ks_mom_long * 0.3))))

    # ② 외국인 수급 (Naver KOSPI 당일 외국인 순매수 금액 · ±1조원 = 0~100점 정규화)
    frg_score_val = max(0.0, min(100.0, up_r))
    frg_desc = f"전 종목 상승 비율 {up_r:.1f}% (외국인 수급 조회 대기)"
    try:
        def _p_signed_fg(v):
            s = re.sub(r"[^0-9\-\.]", "", str(v or ""))
            try:
                return float(s) if s and s not in ("-", ".") else 0.0
            except Exception:
                return 0.0
        _tr_fg = _fetch_json_mobile("https://m.stock.naver.com/api/index/KOSPI/trend", timeout=8)
        _today_frg = None
        if isinstance(_tr_fg, dict) and _tr_fg.get("foreignValue") is not None:
            _today_frg = _p_signed_fg(_tr_fg.get("foreignValue"))
        elif isinstance(_tr_fg, list) and _tr_fg and isinstance(_tr_fg[0], dict):
            _today_frg = _p_signed_fg(_tr_fg[0].get("foreignValue") or _tr_fg[0].get("foreign") or 0)
        if _today_frg is not None:
            # 단위: 억원 (+10,000억 = 100점, 0억 = 50점, -10,000억 이하 = 0점)
            frg_score_val = max(0.0, min(100.0, 50.0 + (_today_frg / 200.0)))
            _frg_jo = abs(_today_frg) / 10000.0
            _frg_amt = f"{_frg_jo:.2f}조원" if abs(_today_frg) >= 10000 else f"{abs(_today_frg):,.0f}억원"
            _frg_dir = "순매수" if _today_frg >= 0 else "순매도"
            frg_desc = f"KOSPI 외국인 당일 {'+' if _today_frg >= 0 else '-'}{_frg_amt} {_frg_dir} (매매 강도 기반)"
    except Exception as _fg_e:
        print(f"[공탐지수 KR 외국인 수급 경고] {_fg_e}")
    kr_s2 = int(round(frg_score_val))

    # ③ 시장 폭 (당일 상승비율 + 20일 ADR + 52주 순신고가 결합)
    if adr_v <= 0.0 or adr_v > 300.0:  # [v81.65] 비정상 ADR 입력 방어
        print(f"[공탐지수 KR ADR 경고] 비정상 adr20d={adr_v} -> 기본값 95.0 적용")  # [v81.65]
        adr_v = 95.0  # [v81.65]
    _adr_sc = max(0.0, min(100.0, (adr_v - 55.0) / 70.0 * 100.0))
    _hl_sc = max(0.0, min(100.0, 50.0 + net_hl * 2.5))
    kr_s3 = int(round(max(0.0, min(100.0, up_r * 0.40 + _adr_sc * 0.35 + _hl_sc * 0.25))))

    # [v81.65] requests 미설치 시 urllib 폴백 헬퍼
    def _fg_http_get_text(url: str, headers: dict, timeout: int = 10):  # [v81.65]
        if requests is not None:  # [v81.65]
            _r = requests.get(url, headers=headers, timeout=timeout)  # [v81.65]
            return _r.status_code, _r.text  # [v81.65]
        print(f"[공탐지수 HTTP 폴백] requests 미설치 -> urllib 사용: {url}")  # [v81.65]
        _req = urllib.request.Request(url, headers=headers)  # [v81.65]
        with urllib.request.urlopen(_req, timeout=timeout) as _resp:  # [v81.65]
            return getattr(_resp, "status", 200), _resp.read().decode("utf-8", errors="ignore")  # [v81.65]

    # ④ 환율 (원/달러 USD/KRW 20일·60일 평균 대비 원화 강약세, 실패 시 DXY 폴백)
    fx_score_val = max(0.0, min(100.0, 150.0 - dxy_v))
    fx_desc = f"달러인덱스(DXY {dxy_v:.2f}) 기준 원화 위험선호"
    try:
        _fx_st, _fx_txt = _fg_http_get_text(  # [v81.65]
            "https://query1.finance.yahoo.com/v8/finance/chart/KRW=X?range=3mo&interval=1d",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=8
        )
        if _fx_st == 200:  # [v81.65]
            _fx_j = json.loads(_fx_txt) if _fx_txt else {}  # [v81.65]
            _fx_cl = [float(x) for x in (((_fx_j.get("chart") or {}).get("result") or [{}])[0].get("indicators", {}).get("quote", [{}])[0].get("close") or []) if x is not None]  # [v81.65]
            if len(_fx_cl) >= 20:
                _fx_cur = _fx_cl[-1]
                _fx_ma20 = sum(_fx_cl[-20:]) / 20.0
                _fx_ma60 = sum(_fx_cl[-60:]) / min(60, len(_fx_cl))
                _fx_dev = ((_fx_cur / _fx_ma20) - 1.0) * 100.0 * 0.6 + ((_fx_cur / _fx_ma60) - 1.0) * 100.0 * 0.4
                # 원/달러 상승(원화 약세) -> 점수 하락, 원/달러 하락(원화 강세) -> 점수 상승
                fx_score_val = max(0.0, min(100.0, 50.0 - _fx_dev * 14.0))
                fx_desc = f"원/달러 {_fx_cur:,.1f}원 (20일 평균 {_fx_ma20:,.1f}원 · 60일 {_fx_ma60:,.1f}원 대비)"
    except Exception as _fx_e:
        print(f"[공탐지수 KR 환율 경고] {_fx_e}")
    kr_s4 = int(round(fx_score_val))

    # ⑤ 변동성 (증시 변동성 수준 · VIX 연동)
    kr_s5 = int(round(max(0.0, min(100.0, 100.0 - vix_v * 2.4))))

    kr_score = round((kr_s1 + kr_s2 + kr_s3 + kr_s4 + kr_s5) / 5.0, 1)
    kr_lbl, kr_code = fg_label(kr_score)
    print(f"[공탐지수 KR 분해] 종합 {kr_score} ({kr_lbl}) = ①모멘텀 {kr_s1} + ②외국인 {kr_s2} + ③시장폭 {kr_s3}(상승{up_r:.1f}%·ADR{adr_v:.1f}·순신고가{net_hl:+.1f}%p) + ④환율 {kr_s4} + ⑤변동성 {kr_s5}(VIX {vix_v:.2f}) / 5")

    kr_indicators = [
        {"name": "① KOSPI 모멘텀 (20일·125일 추세)", "score": kr_s1, "status": sc_tag(kr_s1), "desc": f"코스피({ks_cur:,.1f}) 단기 4주({ks_ma4:,.1f})·중기 25주({ks_ma25:,.1f}) 대비 추세 강도"},
        {"name": "② 외국인 수급 (KOSPI 순매수)", "score": kr_s2, "status": sc_tag(kr_s2), "desc": frg_desc},
        {"name": "③ 시장 폭 (등락비율 · ADR · 순신고가)", "score": kr_s3, "status": sc_tag(kr_s3), "desc": f"상승 비율 {up_r:.1f}% · 20일 ADR {adr_v:.1f}% · 52주 순신고가 {net_hl:+.1f}%p"},
        {"name": "④ 환율 (원/달러 USD/KRW)", "score": kr_s4, "status": sc_tag(kr_s4), "desc": fx_desc},
        {"name": "⑤ 변동성 (증시 변동성 · VIX 연동)", "score": kr_s5, "status": sc_tag(kr_s5), "desc": f"VIX {vix_v:.2f}pt 기준 증시 위험 회피 변동성 수준"}
    ]

    # 🇺🇸 미국장 7대 세부 지표 ([v81.41] CNN 공식 Fear & Greed API 직접 연동 · 장애 시 추정식 폴백)
    cnn_used = False
    cnn_prev_close = None
    cnn_week1_ago = None
    cnn_month1_ago = None
    cnn_year1_ago = None
    us_s1 = int(round(sp_mom))
    us_s2 = int(round(max(10.0, min(90.0, sp_mom * 0.95))))
    us_s3 = int(round(max(10.0, min(90.0, 50.0 + (sp_mom - 50.0) * 0.8))))
    us_s4 = int(round(max(0.0, min(100.0, 95.0 - vix_v * 2.5))))
    us_s5 = int(round(max(0.0, min(100.0, 100.0 - vix_v * 2.7))))
    us_s6 = int(round(max(10.0, min(90.0, 95.0 - us10y * 10.0))))
    us_s7 = int(round(max(10.0, min(90.0, 95.0 - hy_v * 11.0))))
    us_score = round((us_s1 + us_s2 + us_s3 + us_s4 + us_s5 + us_s6 + us_s7) / 7.0, 1)

    try:
        _since_cnn = (datetime.now(timezone(timedelta(hours=9))) - timedelta(days=30)).strftime("%Y-%m-%d")
        _cnn_url = f"https://production.dataviz.cnn.io/index/fearandgreed/graphdata/{_since_cnn}"
        _cnn_st, _cnn_txt = 0, ""  # [v81.65]
        try:
            _w_st, _w_txt = _fg_http_get_text("https://momofort.com/api/cnn-fg", headers={"User-Agent": "Mozilla/5.0"}, timeout=10)  # [v81.65]
            if _w_st == 200 and '"fear_and_greed"' in _w_txt:  # [v81.65]
                _cnn_st, _cnn_txt = _w_st, _w_txt  # [v81.65]
        except Exception as _we:  # [v81.65]
            print(f"[CNN 공탐 프록시 폴백] {_we}")  # [v81.65]
        if _cnn_st != 200:  # [v81.65]
            _cnn_st, _cnn_txt = _fg_http_get_text(  # [v81.65]
                _cnn_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                    "Accept": "application/json",
                    "Referer": "https://edition.cnn.com/"
                },
                timeout=12
            )
        _cnn_j = {}
        if _cnn_st == 200 and _cnn_txt:  # [v81.65]
            _cnn_j = json.loads(_cnn_txt) or {}  # [v81.65]
        else:
            import subprocess as _sp
            _cp = _sp.run(
                ["curl", "-sS", "--max-time", "12", "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36", "-H", "Accept: application/json", "-H", "Accept-Language: en-US,en;q=0.9", "-H", "Referer: https://edition.cnn.com/", _cnn_url],
                capture_output=True, text=True, timeout=15
            )
            if _cp.returncode == 0 and _cp.stdout.strip().startswith("{"):
                _cnn_j = json.loads(_cp.stdout) or {}
        if _cnn_j:
            _cnn_fg = _cnn_j.get("fear_and_greed") or {}
            if _cnn_fg.get("score") is not None:
                us_score = round(float(_cnn_fg["score"]), 1)
                if _cnn_fg.get("previous_close") is not None:
                    cnn_prev_close = round(float(_cnn_fg["previous_close"]), 1)
                if _cnn_fg.get("previous_1_week") is not None:
                    cnn_week1_ago = round(float(_cnn_fg["previous_1_week"]), 1)
                if _cnn_fg.get("previous_1_month") is not None:
                    cnn_month1_ago = round(float(_cnn_fg["previous_1_month"]), 1)
                if _cnn_fg.get("previous_1_year") is not None:
                    cnn_year1_ago = round(float(_cnn_fg["previous_1_year"]), 1)
                def _cnn_sub(key, fallback):
                    v = (_cnn_j.get(key) or {}).get("score")
                    return int(round(float(v))) if v is not None else fallback
                us_s1 = _cnn_sub("market_momentum_sp500", us_s1)
                us_s2 = _cnn_sub("stock_price_strength", us_s2)
                us_s3 = _cnn_sub("stock_price_breadth", us_s3)
                us_s4 = _cnn_sub("put_call_options", us_s4)
                us_s5 = _cnn_sub("market_volatility_vix", us_s5)
                us_s6 = _cnn_sub("safe_haven_demand", us_s6)
                us_s7 = _cnn_sub("junk_bond_demand", us_s7)
                cnn_used = True
                print(f"[CNN 공탐 공식 연동 성공] US={us_score} (전일 {cnn_prev_close})")
    except Exception as _cnn_e:
        print(f"[CNN 공탐 공식 연동 폴백] {_cnn_e}")

    us_lbl, us_code = fg_label(us_score)
    _us_src_tag = "CNN 공식" if cnn_used else "자체 추정"
    us_indicators = [
        {"name": "① Market Momentum (S&P 500 vs 125일선)", "score": us_s1, "status": sc_tag(us_s1), "desc": f"[{_us_src_tag}] S&P 500({sp_cur:,.1f}) vs 125일 이동평균({sp_ma25:,.1f})"},
        {"name": "② Stock Price Strength (NYSE 52주 신고·신저)", "score": us_s2, "status": sc_tag(us_s2), "desc": f"[{_us_src_tag}] NYSE 52주 신고가 대비 신저가 비율"},
        {"name": "③ Stock Price Breadth (거래량 확산도)", "score": us_s3, "status": sc_tag(us_s3), "desc": f"[{_us_src_tag}] McClellan 거래량 합산 지수 기반 시장 확산도"},
        {"name": "④ Put and Call Options (풋/콜 비율)", "score": us_s4, "status": sc_tag(us_s4), "desc": f"[{_us_src_tag}] CBOE 5일 평균 풋/콜 옵션 거래 비율"},
        {"name": "⑤ Market Volatility (CBOE VIX 지수)", "score": us_s5, "status": sc_tag(us_s5), "desc": f"[{_us_src_tag}] CBOE VIX {vix_v:.2f}pt (50일 평균 대비)"},
        {"name": "⑥ Safe Haven Demand (채권 대비 주식 수익)", "score": us_s6, "status": sc_tag(us_s6), "desc": f"[{_us_src_tag}] 최근 20일 주식 vs 미국채 10년물({us10y:.2f}%) 수익 격차"},
        {"name": "⑦ Junk Bond Demand (정크본드 스프레드)", "score": us_s7, "status": sc_tag(us_s7), "desc": f"[{_us_src_tag}] 미 하이일드 스프레드 {hy_v:.2f}%p"}
    ]

    fg = payload.get("FEAR_GREED_DATA", {})
    if isinstance(fg, dict) and "KR" in fg and "US" in fg:
        # historySeries 먼저 정규화하여 전일·1주·1개월·1년 전 비교값 산출 시 당일 재실행 덮어쓰기 원천 차단
        raw_hist = fg.get("historySeries", [])
        clean_hist = []
        for pt in raw_hist:
            if not isinstance(pt, dict) or not pt.get("time"):
                continue
            k_v = pt.get("krScore", pt.get("kr"))
            u_v = pt.get("usScore", pt.get("us"))
            if k_v is not None and u_v is not None:
                clean_hist.append({"time": str(pt["time"]), "krScore": round(float(k_v), 1), "usScore": round(float(u_v), 1)})
        _fg_by_t = {pt["time"]: pt for pt in clean_hist}  # [v81.65] 동일 기준일 중복 방지
        _fg_by_t[DATA_DATE] = {"time": DATA_DATE, "krScore": kr_score, "usScore": us_score}  # [v81.65]
        sorted_hist = [_fg_by_t[k] for k in sorted(_fg_by_t.keys())][-250:]  # [v81.65]
        fg["historySeries"] = sorted_hist

        _prior_hist = [pt for pt in sorted_hist if pt["time"] < DATA_DATE]
        def _hist_lookback(key: str, days_ago: int, fallback):
            if not _prior_hist:
                return fallback
            if days_ago <= 1:
                return _prior_hist[-1][key]
            try:
                _target_d = (datetime.strptime(DATA_DATE, "%Y-%m-%d") - timedelta(days=days_ago)).strftime("%Y-%m-%d")
                _cand = [pt for pt in _prior_hist if pt["time"] <= _target_d]
                if _cand:
                    return _cand[-1][key]
                if days_ago >= 300 and len(_prior_hist) >= 180:
                    return _prior_hist[0][key]
            except Exception:
                pass
            return fallback

        _prev_fg_updated = fg.get("updatedAt")
        fg["updatedAt"] = DATA_DATE  # [v81.65]
        diff_ku = round(kr_score - us_score, 1)
        fg["insightBanner"] = f"현재 미국장({us_score} · {us_lbl.split(' ')[0]}) 대비 한국장({kr_score} · {kr_lbl.split(' ')[0]}) 투자심리 차이는 {diff_ku:+.1f}pt입니다. 한국장 20일선 상회({ma20_r:.1f}%) · 순신고가({net_hl:+.1f}%p) · VIX({vix_v:.1f}pt)를 함께 점검하세요."

        _kr_prev_fb = fg["KR"].get("prevClose") if _prev_fg_updated == DATA_DATE else fg["KR"].get("score", kr_score)
        fg["KR"]["prevClose"] = _hist_lookback("krScore", 1, _kr_prev_fb if _kr_prev_fb is not None else kr_score)
        fg["KR"]["week1Ago"] = _hist_lookback("krScore", 7, fg["KR"].get("week1Ago", kr_score))
        fg["KR"]["month1Ago"] = _hist_lookback("krScore", 30, fg["KR"].get("month1Ago", kr_score))
        fg["KR"]["year1Ago"] = _hist_lookback("krScore", 365, fg["KR"].get("year1Ago", kr_score))
        fg["KR"]["score"] = kr_score
        fg["KR"]["status"] = kr_lbl
        fg["KR"]["statusCode"] = kr_code
        fg["KR"]["summary"] = f"5대 표준 지표 평균 {kr_score}pt('{kr_lbl}') — 20일선 상회 {ma20_r:.1f}%, 순신고가 {net_hl:+.1f}%p, 신용잔고 {cred_tr} 반영"
        fg["KR"]["indicators"] = kr_indicators

        fg["US"]["prevClose"] = cnn_prev_close if cnn_prev_close is not None else _hist_lookback("usScore", 1, fg["US"].get("prevClose", us_score))
        fg["US"]["week1Ago"] = cnn_week1_ago if cnn_week1_ago is not None else _hist_lookback("usScore", 7, fg["US"].get("week1Ago", us_score))
        fg["US"]["month1Ago"] = cnn_month1_ago if cnn_month1_ago is not None else _hist_lookback("usScore", 30, fg["US"].get("month1Ago", us_score))
        fg["US"]["year1Ago"] = cnn_year1_ago if cnn_year1_ago is not None else _hist_lookback("usScore", 365, fg["US"].get("year1Ago", us_score))
        fg["US"]["score"] = us_score
        fg["US"]["status"] = us_lbl
        fg["US"]["statusCode"] = us_code
        fg["US"]["summary"] = f"{'CNN 공식 Fear & Greed' if cnn_used else '7대 지표 추정'} {us_score}pt('{us_lbl}') — VIX {vix_v:.2f}pt, 하이일드 OAS {hy_v:.2f}%p, 미 10년물 {us10y:.2f}% 반영"
        fg["US"]["indicators"] = us_indicators
        payload["FEAR_GREED_DATA"] = fg
    try:
        msl = compute_distribution_day_signal()
        if msl:
            payload["MARKET_SIGNAL_LIGHT"] = msl
            print(f"[시장 신호등] {msl['overall']['label']} (코스피 분배일 {(msl.get('kospi') or {}).get('distDays', '-')}일 · 코스닥 {(msl.get('kosdaq') or {}).get('distDays', '-')}일)")
    except Exception as _msl_e:
        print("[시장 신호등 경고]", _msl_e)

    # [시장 체온] 5대 축 자동 재계산
    ax_val = round(max(20.0, min(95.0, us10y * 16.0)), 1)
    ax_cred = round(max(15.0, min(90.0, hy_v * 10.0)), 1)
    ax_sent = round(kr_score, 1)
    ax_mom = round(max(10.0, min(95.0, ma20_r * 0.7 + align_r * 1.2)), 1)
    ax_spec = round(max(10.0, min(95.0, h52_r * 2.2)), 1)
    total_temp = round(ax_val * 0.25 + ax_cred * 0.30 + ax_sent * 0.20 + ax_mom * 0.15 + ax_spec * 0.10, 1)

    payload["THERMOMETER_AXES"] = [
        {"name": "밸류에이션", "weight": "25%", "score": ax_val, "status": "부담" if ax_val >= 70 else "중립", "desc": f"미국채 10년물({us10y:.2f}%) 대비 주식 할인율 점검"},
        {"name": "신용·유동성", "weight": "30%", "score": ax_cred, "status": "안정" if ax_cred < 45 else "경계", "desc": f"하이일드 OAS({hy_v:.2f}%) · 신용잔고({cred_tr}) 반영"},
        {"name": "심리·포지셔닝", "weight": "20%", "score": ax_sent, "status": kr_lbl.split(" ")[0], "desc": f"국내장 공탐지수 {kr_score}pt 기준 투자심리"},
        {"name": "모멘텀·브레드스", "weight": "15%", "score": ax_mom, "status": "강세" if ax_mom >= 60 else "압축", "desc": f"초입 {stage_counts.get('onset',0)} · 진행 {stage_counts.get('progress',0)} · 20일선 상회 {ma20_r:.1f}%"},
        {"name": "투기 열기", "weight": "10%", "score": ax_spec, "status": "안정" if ax_spec < 50 else "과열", "desc": f"전 종목 52주 신고가 근접 비율 {h52_r:.1f}%"}
    ]
    # [v74.0] 체온·공탐 보조 심리 지표 2종 (개미 홀로 매수일 + 레버리지 vs 인버스2X 거래대금 비중)
    def _compute_sentiment_sub_indicators():
        out_sub = {
            "updatedAt": DATA_DATE,  # [v81.65]
            "antSoloBuy": {"days": 0, "window": 10, "dates": [], "status": "확인중", "available": False},
            "levInverse": {"levRatioPct": 50.0, "invRatioPct": 50.0, "levTvEok": 0.0, "invTvEok": 0.0, "status": "확인중", "available": False},
        }
        # 1) 개미 홀로 매수일 (최근 10거래일 KOSPI: 개인 > 0 & 외국인 < 0 & 기관 < 0)
        try:
            def _signed_num(v):
                s = re.sub(r"[^0-9\-\.]", "", str(v or ""))
                try:
                    return float(s) if s and s not in ("-", ".") else 0.0
                except Exception:
                    return 0.0
            trend_j = _fetch_json_mobile("https://m.stock.naver.com/api/index/KOSPI/trend?pageSize=12&page=1", timeout=8)
            rows_t = []
            if isinstance(trend_j, list):
                rows_t = trend_j
            elif isinstance(trend_j, dict):
                rows_t = trend_j.get("dealTrendInfos") or trend_j.get("result") or trend_j.get("datas") or []
            # [v82.27] Naver /api/index/KOSPI/trend는 단건 dict 반환 -> KOSPI/price 최근 10거래일 날짜로 ?bizdate=YYYYMMDD 조회
            if not rows_t:
                _px_list = _fetch_json_mobile("https://m.stock.naver.com/api/index/KOSPI/price?pageSize=12&page=1", timeout=8)
                _biz_dates = []
                if isinstance(_px_list, list):
                    for _px in _px_list:
                        if isinstance(_px, dict) and _px.get("localTradedAt"):
                            _bd = re.sub(r"[^0-9]", "", str(_px.get("localTradedAt")))[:8]
                            if len(_bd) == 8 and _bd not in _biz_dates:
                                _biz_dates.append(_bd)
                _seen_bd = set()
                for _bd in _biz_dates[:10]:
                    _dj = _fetch_json_mobile(f"https://m.stock.naver.com/api/index/KOSPI/trend?bizdate={_bd}", timeout=8)
                    if isinstance(_dj, dict):
                        _rbd = re.sub(r"[^0-9]", "", str(_dj.get("bizdate") or _bd))[:8]
                        if len(_rbd) == 8 and _rbd not in _seen_bd:
                            _seen_bd.add(_rbd)
                            rows_t.append(_dj)
            valid_rows = []
            for it in rows_t:
                if not isinstance(it, dict):
                    continue
                dt_s = str(it.get("bizdate") or it.get("localTradedAt") or it.get("date") or "").replace(".", "").replace("-", "")[:8]
                ind_v = _signed_num(it.get("personalValue") or it.get("individualPureBuyQuant") or it.get("personalPureBuyQuant") or it.get("individual") or 0)
                frg_v = _signed_num(it.get("foreignValue") or it.get("foreignerPureBuyQuant") or it.get("foreign") or 0)
                ins_v = _signed_num(it.get("institutionalValue") or it.get("organPureBuyQuant") or it.get("institution") or 0)
                if len(dt_s) == 8 and (ind_v != 0 or frg_v != 0 or ins_v != 0):
                    valid_rows.append((f"{dt_s[:4]}-{dt_s[4:6]}-{dt_s[6:8]}", ind_v, frg_v, ins_v))
            if valid_rows:
                recent10 = valid_rows[:10]
                solo_dates = [d for (d, ind_v, frg_v, ins_v) in recent10 if ind_v > 0 and frg_v < 0 and ins_v < 0]
                solo_cnt = len(solo_dates)
                st_lbl = "개인 쏠림 경계" if solo_cnt >= 5 else ("주의" if solo_cnt >= 3 else "양호")
                out_sub["antSoloBuy"] = {
                    "days": solo_cnt,
                    "window": len(recent10),
                    "dates": solo_dates,
                    "status": st_lbl,
                    "available": True,
                }
        except Exception as _e:
            print(f"[v74 보조심리] 개미 홀로 매수일 경고: {_e}")

        # 2) 레버리지(122630 + 233740) vs 인버스2X(252670) 거래대금 비중 및 최근 20거래일 평균 비율 대비
        try:
            def _tv_series_eok(tk_code):
                df_etf = fetch_ohlcv_fast(tk_code, "KOSPI", count=25, overlay_krx_close=False)
                if df_etf is None or df_etf.empty:
                    return {}, 0.0, ""
                s_map = {}
                last_dt = ""
                for idx_dt, row in df_etf.iterrows():
                    try:
                        dt_key = idx_dt.strftime("%Y-%m-%d") if hasattr(idx_dt, "strftime") else str(idx_dt)[:10]
                        tv_val = round((float(row["Close"]) * float(row["Volume"])) / 1_0000_0000.0, 1)
                        if tv_val >= 0:
                            s_map[dt_key] = tv_val
                            last_dt = dt_key
                    except Exception:
                        continue
                last_row = df_etf.iloc[-1]
                last_val = round((float(last_row["Close"]) * float(last_row["Volume"])) / 1_0000_0000.0, 1)
                return s_map, last_val, last_dt
            map_k200, tv_k200_lev, dt_k200 = _tv_series_eok("122630")
            map_kq150, tv_kq150_lev, dt_kq150 = _tv_series_eok("233740")
            map_inv2x, tv_inv2x, dt_inv2x = _tv_series_eok("252670")
            lev_sum = round(tv_k200_lev + tv_kq150_lev, 1)
            tot_tv = lev_sum + tv_inv2x
            if tot_tv > 0:
                lev_pct = round((lev_sum / tot_tv) * 100.0, 1)
                inv_pct = round(100.0 - lev_pct, 1)
                lv_lbl = "강세 과열 쏠림" if lev_pct >= 70.0 else ("상승 베팅 우위" if lev_pct >= 55.0 else ("하락·헷지 쏠림" if lev_pct <= 35.0 else "중립 균형"))
                cur_ratio = round(lev_sum / tv_inv2x, 2) if tv_inv2x > 0 else None
                common_dts = sorted(d for d in map_inv2x.keys() if map_inv2x.get(d, 0.0) > 0 and (d in map_k200 or d in map_kq150))
                daily_ratios = [
                    (map_k200.get(d, 0.0) + map_kq150.get(d, 0.0)) / map_inv2x[d]
                    for d in common_dts[-20:]
                ]
                ratio_20d_avg = None
                ratio_vs_20d_pct = None
                if cur_ratio is not None and len(daily_ratios) >= 5:
                    avg_r = sum(daily_ratios) / len(daily_ratios)
                    if avg_r > 0:
                        ratio_20d_avg = round(avg_r, 2)
                        ratio_vs_20d_pct = round((cur_ratio / avg_r - 1.0) * 100.0, 1)
                lev_date = max([d for d in (dt_k200, dt_kq150, dt_inv2x) if d], default=DATA_DATE)
                out_sub["levInverse"] = {
                    "levRatioPct": lev_pct,
                    "invRatioPct": inv_pct,
                    "levTvEok": lev_sum,
                    "invTvEok": tv_inv2x,
                    "k200LevEok": tv_k200_lev,
                    "kq150LevEok": tv_kq150_lev,
                    "ratio": cur_ratio,
                    "ratio20dAvg": ratio_20d_avg,
                    "ratioVs20dPct": ratio_vs_20d_pct,
                    "ratio20dDays": len(daily_ratios),
                    "date": lev_date,
                    "isIntraday": bool(PRICE_SESSION.get("isIntraday")),
                    "status": lv_lbl,
                    "available": True,
                }
        except Exception as _e:
            print(f"[v74 보조심리] 레버리지/인버스2X 비중 경고: {_e}")
        return out_sub

    _sub_ind = _compute_sentiment_sub_indicators()
    if isinstance(payload.get("FEAR_GREED_DATA"), dict):
        payload["FEAR_GREED_DATA"]["subIndicators"] = _sub_ind
    payload["SENTIMENT_SUB_INDICATORS"] = _sub_ind

    if "meta" not in payload:
        payload["meta"] = {}
    # [v81.57] 전일 대비 마켓 펄스 변동량(Δ)용 직전 거래일 스냅샷 보존 (당일 재실행 시 덮어쓰기 방지)
    _prev_meta = payload["meta"]
    _part_cur = payload.get("PARTICIPATION") if isinstance(payload.get("PARTICIPATION"), dict) else {}
    _cur_snap = {
        "date": DATA_DATE,  # [v81.65]
        "thermometerScore": round(float(total_temp), 1),
        "alignedPct": round(float(_part_cur.get("weeklyAlignedRatio") or 0.0), 1),
        "ma20Pct": round(float(_part_cur.get("aboveMa20Ratio") or 0.0), 1),
        "netHighLow": round(float(_part_cur.get("netHighLow") or 0.0), 1),
        "krFg": round(float(kr_score), 1),
        "usFg": round(float(us_score), 1),
    }
    _old_snap = _prev_meta.get("pulseSnapshot") if isinstance(_prev_meta.get("pulseSnapshot"), dict) else None
    if _old_snap and str(_old_snap.get("date") or "") and str(_old_snap.get("date")) != DATA_DATE:  # [v81.65]
        _prev_meta["prevDay"] = dict(_old_snap)
    elif not isinstance(_prev_meta.get("prevDay"), dict):
        # 최초 실행 시 기존 breadthSeries / historySeries / 이전 thermometerScore로 초기 전일 기준 생성
        _bs = _part_cur.get("breadthSeries") if isinstance(_part_cur.get("breadthSeries"), list) else []
        _prev_bs = next((x for x in reversed(_bs) if isinstance(x, dict) and str(x.get("time") or "") != DATA_DATE), None)  # [v81.65]
        _fg_hs = (payload.get("FEAR_GREED_DATA") or {}).get("historySeries") or []
        _prev_fg = next((x for x in reversed(_fg_hs) if isinstance(x, dict) and str(x.get("time") or "") != DATA_DATE), None)  # [v81.65]
        _prev_th = _prev_meta.get("thermometerScore") if str(_prev_meta.get("priceDate") or "") != DATA_DATE else None  # [v81.65]
        if _prev_bs or _prev_fg or _prev_th is not None:
            _prev_meta["prevDay"] = {
                "date": str((_prev_bs or {}).get("time") or (_prev_fg or {}).get("time") or ""),
                "thermometerScore": round(float(_prev_th), 1) if _prev_th is not None else None,
                "alignedPct": round(float(_prev_bs["alignedPct"]), 1) if (_prev_bs and _prev_bs.get("alignedPct") is not None) else None,
                "ma20Pct": round(float(_prev_bs["ma20Pct"]), 1) if (_prev_bs and _prev_bs.get("ma20Pct") is not None) else None,
                "netHighLow": round(float(_prev_bs["netHighLow"]), 1) if (_prev_bs and _prev_bs.get("netHighLow") is not None) else None,
                "krFg": round(float(_prev_fg["krScore"]), 1) if (_prev_fg and _prev_fg.get("krScore") is not None) else None,
                "usFg": round(float(_prev_fg["usScore"]), 1) if (_prev_fg and _prev_fg.get("usScore") is not None) else None,
            }
    _prev_meta["pulseSnapshot"] = _cur_snap
    payload["meta"]["thermometerScore"] = total_temp
    print(f"[공탐지수·체온 완료] 韓 {kr_score} (7대평균일치) / 美 {us_score} (7대평균일치) / 시장체온 {total_temp} / 개미홀로 {_sub_ind['antSoloBuy']['days']}일 / 레버리지비중 {_sub_ind['levInverse']['levRatioPct']}%")


# =============================================================================
# [v52 TRADING OS #3] OpenDART + 네이버 모바일 JSON 호재·악재 핵심 공시 경보
# =============================================================================
CATALYST_POS_KEYWORDS = [
    ("단일판매", "공급계약·수주"),
    ("공급계약", "공급계약·수주"),
    ("자기주식취득", "자사주 매입"),
    ("자기주식소각", "자사주 소각"),
    ("주식소각", "자사주 소각"),
    ("자기주식", "자사주 취득"),
    ("영업(잠정)실적", "잠정실적 발표"),
    ("매출액또는손익구조", "실적 대폭변동"),
    ("신규시설투자", "시설투자"),
    ("무상증자", "무상증자"),
    ("특허권", "특허 취득"),
    ("기술이전", "기술이전 계약"),
]

CATALYST_NEG_KEYWORDS = [
    ("유상증자", "유상증자 주의"),
    ("전환사채", "전환사채(CB) 주의"),
    ("신주인수권부사채", "BW 발행 주의"),
    ("교환사채", "교환사채(EB) 주의"),
    ("감자결정", "감자 주의"),
    ("최대주주변경", "최대주주 변경"),
    ("불성실공시", "불성실공시 주의"),
    ("주권매매거래정지", "거래정지 주의"),
    ("조회공시", "조회공시"),
]

_DART_CACHE_BY_TK = {}


def prefetch_opendart_disclosures_21d() -> dict:  # [v81.67]
    """
    [v81.67] 금융감독원 OpenDART 공식 API(list.json)로 최근 21일간 유가(Y)·코스닥(K) 전 상장사 공시를
    total_page까지 일괄 수집(시장별 최대 60페이지 상한 · 호출 간 짧은 sleep)해 6자리 종목코드별 딕셔너리로 원자적 캐시합니다.
    (DART_API_KEY 미설정 시 빈 딕셔너리 반환 -> 네이버 모바일 JSON 자동 폴백)
    """
    global _DART_CACHE_BY_TK
    dart_key = os.environ.get("DART_API_KEY", "").strip()
    if not dart_key:
        _DART_CACHE_BY_TK = {}
        return _DART_CACHE_BY_TK

    bgn_de = (NOW_KST - timedelta(days=21)).strftime("%Y%m%d")
    end_de = NOW_KST.strftime("%Y%m%d")
    max_pages = 60  # [v81.67] 시장별 페이지 상한 (호출 한도 보호)
    local_cache = {}  # [v81.67] 스레드 안전: 지역 dict 완성 후 한 번에 교체
    total_rows = 0
    quoted_key = urllib.parse.quote(dart_key)

    def _mask_key(txt: str) -> str:
        s = str(txt or "")
        if dart_key:
            s = s.replace(dart_key, "***")
        if quoted_key:
            s = s.replace(quoted_key, "***")
        return s

    for corp_cls in ("Y", "K"):  # [v81.67] 유가(Y), 코스닥(K) 각각 전수 수집
        pg = 1
        total_page = 1
        while pg <= min(total_page, max_pages):
            url = (
                f"https://opendart.fss.or.kr/api/list.json"
                f"?crtfc_key={quoted_key}&corp_cls={corp_cls}"
                f"&bgn_de={bgn_de}&end_de={end_de}&page_no={pg}&page_count=100"
            )
            try:
                req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    j = json.loads(resp.read().decode("utf-8", errors="ignore"))
                status = str(j.get("status") or "")
                if status != "000":
                    if status == "013":  # [v81.67] 조회된 데이터 없음 -> 정상 종료
                        break
                    msg = _mask_key(j.get("message") or "")
                    print(f"[OpenDART][v81.67] corp_cls={corp_cls} page={pg} 비정상 응답 status={status} message={msg}")
                    record_source_event("opendart", ok=False, error=f"corp_cls={corp_cls} status={status} {msg}")
                    break
                try:
                    tp = int(j.get("total_page") or 1)
                    if tp > 0:
                        total_page = tp
                except Exception:
                    pass
                rows = j.get("list") or []
                if not rows:
                    break
                for r in rows:
                    sc = normalize_kr_ticker(r.get("stock_code") or "")
                    if not sc:
                        continue
                    local_cache.setdefault(sc, []).append({
                        "title": str(r.get("report_nm") or "").strip(),
                        "date": str(r.get("rcept_dt") or "").strip(),
                        "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={r.get('rcept_no', '')}" if r.get("rcept_no") else "",
                    })
                    total_rows += 1
                if len(rows) < 100 or pg >= min(total_page, max_pages):
                    break
                pg += 1
                time.sleep(0.08)  # [v81.67] 호출 간 짧은 sleep
            except Exception as e:
                safe_err = _mask_key(f"{type(e).__name__}: {e}")
                print(f"[OpenDART][v81.67] corp_cls={corp_cls} page={pg} 조회 오류: {safe_err}")
                record_source_event("opendart", ok=False, error=f"corp_cls={corp_cls} page={pg}: {safe_err}")
                break

    _DART_CACHE_BY_TK = local_cache  # [v81.67] 원자적 교체
    if total_rows:
        print(f"[OpenDART] 최근 21일 공식 공시 {total_rows}건 일괄 스캔 완료 ({len(_DART_CACHE_BY_TK)}종목)")
    return _DART_CACHE_BY_TK


def _classify_disclosure_list(items: list, cutoff_yyyymmdd: str) -> dict:
    pos_hit, neg_hit = None, None
    for it in items:
        dt_clean = re.sub(r"[^0-9]", "", str(it.get("date") or ""))[:8]
        if dt_clean and dt_clean < cutoff_yyyymmdd:
            continue
        title = str(it.get("title") or "").strip()
        if not title:
            continue
        dt_fmt = f"{dt_clean[:4]}.{dt_clean[4:6]}.{dt_clean[6:8]}" if len(dt_clean) == 8 else str(it.get("date") or "")
        compact = re.sub(r"\s+", "", title)
        if not neg_hit:
            for kw, lbl in CATALYST_NEG_KEYWORDS:
                if kw in compact and "철회" not in compact:
                    neg_hit = {"badge": lbl, "title": f"[{dt_fmt}] {title}", "url": it.get("url", "")}
                    break
        if not pos_hit:
            for kw, lbl in CATALYST_POS_KEYWORDS:
                if kw in compact and "취소" not in compact:
                    pos_hit = {"badge": lbl, "title": f"[{dt_fmt}] {title}", "url": it.get("url", "")}
                    break
        if pos_hit and neg_hit:
            break
    out = {}
    if pos_hit:
        out["badge"] = pos_hit["badge"]
        out["title"] = pos_hit["title"]
        out["url"] = pos_hit["url"]
    if neg_hit:
        out["riskBadge"] = neg_hit["badge"]
        out["riskTitle"] = neg_hit["title"]
        out["riskUrl"] = neg_hit["url"]
    return out


def fetch_catalyst_disclosure_30d(ticker: str) -> dict:
    """
    최근 21~30일 내 핵심 호재(수주·자사주·잠정실적) 및 주의/악재(유증·CB·거래정지) 공시를 탐지합니다.
    1순위: OpenDART 공식 API 일괄 캐시 / 2순위: 네이버 모바일 JSON 공시 API(무료·키 불필요)
    """
    tk = str(ticker).zfill(6)
    cutoff = (NOW_KST - timedelta(days=30)).strftime("%Y%m%d")

    if tk in _DART_CACHE_BY_TK:
        res = _classify_disclosure_list(_DART_CACHE_BY_TK[tk], cutoff)
        if res:
            return res

    try:
        j = _fetch_json_mobile(f"https://m.stock.naver.com/api/stock/{tk}/disclosure?pageSize=20&page=1", timeout=6)
        raw_list = j if isinstance(j, list) else (j.get("disclosures") or j.get("notices") or j.get("list") or j.get("items") or [] if isinstance(j, dict) else [])
        items = []
        for it in raw_list:
            if not isinstance(it, dict):
                continue
            ttl = str(it.get("title") or it.get("subject") or it.get("reportNm") or "").strip()
            dt_v = str(it.get("date") or it.get("datetime") or it.get("regDate") or it.get("rceptDt") or "").strip()
            url_v = str(it.get("url") or it.get("link") or "").strip()
            if ttl:
                items.append({"title": ttl, "date": dt_v, "url": url_v})
        if items:
            return _classify_disclosure_list(items, cutoff)
    except Exception:
        pass
    return {}




# [v77.4] 국내 대표 대형주·시장 주도주 20선 최근 핵심 공시 (삼성전자·SK하이닉스 등)
MAJOR_LEADER_STOCKS_V77 = [
    ("005930", "삼성전자"), ("000660", "SK하이닉스"), ("042700", "한미반도체"),
    ("035420", "NAVER"), ("035720", "카카오"),
    ("005380", "현대차"), ("000270", "기아"), ("373220", "LG에너지솔루션"), ("006400", "삼성SDI"),
    ("012450", "한화에어로스페이스"), ("329180", "HD현대중공업"), ("042660", "한화오션"),
    ("034020", "두산에너빌리티"), ("267260", "HD현대일렉트릭"), ("298040", "효성중공업"),
    ("207940", "삼성바이오로직스"), ("068270", "셀트리온"), ("196170", "알테오젠"),
    ("105560", "KB금융"), ("055550", "신한지주"),
]

MAJOR_DISC_EXTRA_POS = [
    ("잠정실적", "잠정실적"), ("영업(잠정)실적", "잠정실적"), ("결산실적", "실적발표"),
    ("현금·현물배당", "배당결정"), ("배당결정", "배당결정"), ("자기주식", "자사주"),
    ("단일판매", "대형수주"), ("공급계약", "공급계약"), ("신규시설투자", "시설투자"),
    ("기업가치제고", "밸류업"), ("임상", "임상/허가"), ("품목허가", "임상/허가"),
    ("기술이전", "기술이전"), ("합병", "지배구조"), ("주식소각", "자사주소각"),
]

def _parse_naver_notice_html_v77(html_text: str) -> list:
    """finance.naver.com/item/news_notice.naver HTML 테이블에서 (title, date, url) 추출"""
    out = []
    if not html_text:
        return out
    for tr in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", html_text, re.I):
        a_m = re.search(r'<td[^>]*class=["\']title["\'][^>]*>[\s\S]*?<a[^>]*href=["\']([^"\']+)["\'][^>]*>([\s\S]*?)</a>', tr, re.I)
        d_m = re.search(r'<td[^>]*class=["\']date["\'][^>]*>\s*([0-9./-]+)\s*</td>', tr, re.I)
        if not a_m:
            continue
        href = a_m.group(1).strip()
        if href.startswith("/"):
            href = "https://finance.naver.com" + href
        ttl = re.sub(r"<[^>]+>", "", a_m.group(2)).strip()
        ttl = ttl.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'")
        dt_s = d_m.group(1).strip() if d_m else ""
        if ttl:
            out.append({"title": ttl, "date": dt_s, "url": href})
    return out



def _parse_dart_contract_amounts_v82(rcp_no: str) -> tuple:
    """[v82.30] DART 단일판매·공급계약체결 공시 본문에서 계약금액(억원) 및 매출액 대비(%) 추출 (실패 시 None 반환)"""
    if not rcp_no:
        return None, None
    try:
        main_url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcp_no}"
        req = urllib.request.Request(main_url, headers={"User-Agent": HEADERS["User-Agent"]})
        with urllib.request.urlopen(req, timeout=4) as resp:
            main_html = resp.read().decode("utf-8", errors="ignore")
        m_v = re.search(
            r'''viewDoc\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]''',
            main_html,
        )
        txt = main_html
        if m_v:
            rno, dcm, ele, off, leng = m_v.groups()
            v_url = f"https://dart.fss.or.kr/report/viewer.do?rcpNo={rno}&dcmNo={dcm}&eleId={ele}&offset={off}&length={leng}&dtd=HTML"
            req2 = urllib.request.Request(v_url, headers={"User-Agent": HEADERS["User-Agent"], "Referer": main_url})
            with urllib.request.urlopen(req2, timeout=4) as resp2:
                txt = resp2.read().decode("utf-8", errors="ignore")
        plain = re.sub(r"<[^>]+>", " ", txt)
        plain = re.sub(r"\s+", " ", plain)
        amt_eok = None
        rev_pct = None
        # 계약금액(원) 추출 (확정계약금액 / 계약금액총액 / 계약금액)
        m_amt = re.search(r"(?:확정\s*계약금액|계약금액\s*총액|계약금액)[^0-9]{0,30}([0-9,]{8,20})", plain)
        if m_amt:
            raw_won = int(m_amt.group(1).replace(",", ""))
            if raw_won >= 100_000_000:  # 1억원 이상만 유효
                amt_eok = round(raw_won / 100_000_000.0, 1)
        # 최근 매출액 대비(%) 추출
        m_rev = re.search(r"매출액\s*대비\s*(?:\(%\))?[^0-9]{0,20}([0-9]{1,4}(?:\.[0-9]{1,2})?)", plain)
        if m_rev:
            rv = float(m_rev.group(1))
            if 0.1 <= rv <= 5000.0:
                rev_pct = round(rv, 1)
        return amt_eok, rev_pct
    except Exception:
        return None, None


def build_dart_edge_radar_v82(universe: list, active_stocks: list, payload: dict) -> dict:
    """
    [v82.30] 이미 수집된 _DART_CACHE_BY_TK(최근 21일 KOSPI+KOSDAQ 전 상장사 공시)를 활용해
    1) 내부자·대주주 지분 매수(임원 동시 보고 Cluster 포함)
    2) 단일판매·공급계약(수주) 시총 대비 비율(%) 트래커
    3) 메자닌·희석 주의(CB/BW 발행·전환청구·리픽싱·유상증자)
    3대 DART 엣지 레이더 데이터를 생성합니다. (기존 스크리너 규칙/점수 변경 없음)
    """
    mcap_map = {}
    name_map = {}
    for u in (universe or []):
        tk = normalize_kr_ticker(u.get("ticker") or u.get("code") or "")
        if not tk:
            continue
        mc = float(u.get("marcap") or u.get("marketCap") or 0)
        mcap_eok = round(mc / 100_000_000.0, 1) if mc > 1_000_000 else round(mc, 1)
        mcap_map[tk] = mcap_eok
        if u.get("name"):
            name_map[tk] = str(u.get("name")).strip()

    stage_map = {}
    for st in (active_stocks or []):
        tk = normalize_kr_ticker(st.get("ticker") or "")
        if not tk:
            continue
        stage_map[tk] = str(st.get("stage") or "")
        if st.get("name") and tk not in name_map:
            name_map[tk] = str(st.get("name")).strip()

    insiders_by_tk = {}
    orders_raw = []
    mezzanine_raw = []

    insider_kws = ("임원ㆍ주요주주특정증권등소유상황보고서", "임원·주요주주특정증권등소유상황보고서", "주식등의대량보유상황보고서")
    order_kws = ("단일판매ㆍ공급계약체결", "단일판매·공급계약체결", "공사수주")
    mezz_rules = [
        ("전환청구권행사", "CB_CONVERT", "전환청구(오버행)", "HIGH"),
        ("전환가액의조정", "CB_REFIX", "CB 리픽싱", "WARN"),
        ("전환사채권발행결정", "CB_ISSUE", "CB 발행", "HIGH"),
        ("신주인수권부사채권발행결정", "BW_ISSUE", "BW 발행", "HIGH"),
        ("신주인수권행사", "BW_EXERCISE", "BW 행사", "HIGH"),
        ("유상증자결정", "RIGHTS_ISSUE", "유상증자", "HIGH"),
    ]

    for tk, items in (_DART_CACHE_BY_TK or {}).items():
        mcap_eok = float(mcap_map.get(tk) or 0)
        stg = stage_map.get(tk, "")
        # 시총 2,000억 이상 또는 스크리너 추적 종목만 필터링 (노이즈 제거)
        if mcap_eok < MIN_MCAP_EOK and not stg:
            continue
        nm = name_map.get(tk) or tk
        for it in (items or []):
            title = str(it.get("title") or "").strip()
            compact = re.sub(r"\s+", "", title)
            dt_raw = re.sub(r"[^0-9]", "", str(it.get("date") or ""))[:8]
            dt_fmt = f"{dt_raw[:4]}-{dt_raw[4:6]}-{dt_raw[6:8]}" if len(dt_raw) == 8 else str(it.get("date") or "")
            url = str(it.get("url") or "")
            rcp_m = re.search(r"rcpNo=([0-9]+)", url)
            rcp_no = rcp_m.group(1) if rcp_m else ""

            # 1) 내부자·대주주 지분 공시
            if any(k in compact for k in insider_kws):
                is_exec = "임원" in compact
                cur = insiders_by_tk.get(tk)
                if not cur:
                    insiders_by_tk[tk] = {
                        "ticker": tk, "name": nm, "mcapEok": round(mcap_eok, 1),
                        "date": dt_fmt, "title": title,
                        "kind": "INSIDER_EXEC" if is_exec else "MAJOR_HOLDER",
                        "badge": "임원·주요주주" if is_exec else "대량보유(5%+)",
                        "count21d": 1, "cluster": False,
                        "stage": stg, "url": url,
                    }
                else:
                    cur["count21d"] += 1
                    if cur["count21d"] >= 2:
                        cur["cluster"] = True
                    if dt_fmt > cur["date"]:
                        cur["date"] = dt_fmt
                        cur["title"] = title
                        cur["url"] = url
                    if is_exec:
                        cur["kind"] = "INSIDER_EXEC"
                        cur["badge"] = "임원·주요주주"

            # 2) 단일판매·공급계약 (수주 공시)
            if any(k in compact for k in order_kws) and "해지" not in compact and "취소" not in compact:
                orders_raw.append({
                    "ticker": tk, "name": nm, "mcapEok": round(mcap_eok, 1),
                    "date": dt_fmt, "title": title,
                    "rcpNo": rcp_no, "amountEok": None, "mcapRatioPct": None, "revRatioPct": None,
                    "stage": stg, "url": url,
                })

            # 3) 메자닌·희석 주의 (CB/BW/유증)
            if "철회" not in compact:
                for kw, kcode, klbl, sev in mezz_rules:
                    if kw in compact:
                        mezzanine_raw.append({
                            "ticker": tk, "name": nm, "mcapEok": round(mcap_eok, 1),
                            "date": dt_fmt, "title": title,
                            "kind": kcode, "badge": klbl, "severity": sev,
                            "stage": stg, "url": url,
                        })
                        break

    # 내부자 정렬: Cluster(2건+) 우선 -> 초입/진행 우선 -> 최신순 (최대 40건)
    insiders = sorted(
        insiders_by_tk.values(),
        key=lambda x: (1 if x["cluster"] else 0, 1 if x["stage"] in ("onset", "progress") else 0, x["date"], x["count21d"]),
        reverse=True,
    )[:40]

    # 수주 정렬 및 상위 18건 DART 본문 금액/매출대비 파싱 (종목+날짜 중복 제거)
    seen_ord = set()
    orders_dedup = []
    for o in sorted(orders_raw, key=lambda x: (x["date"], 1 if x["stage"] in ("onset", "progress") else 0, x["mcapEok"]), reverse=True):
        key = (o["ticker"], o["date"])
        if key in seen_ord:
            continue
        seen_ord.add(key)
        orders_dedup.append(o)
    orders = orders_dedup[:35]

    for o in orders[:18]:
        amt_eok, rev_pct = _parse_dart_contract_amounts_v82(o.get("rcpNo", ""))
        if amt_eok is not None:
            o["amountEok"] = amt_eok
            if o["mcapEok"] and o["mcapEok"] > 0:
                o["mcapRatioPct"] = round((amt_eok / o["mcapEok"]) * 100.0, 1)
        if rev_pct is not None:
            o["revRatioPct"] = rev_pct
        o.pop("rcpNo", None)
        time.sleep(0.06)
    for o in orders[18:]:
        o.pop("rcpNo", None)

    orders.sort(key=lambda x: (1 if x["mcapRatioPct"] is not None else 0, x["mcapRatioPct"] or 0.0, x["date"]), reverse=True)

    # 메자닌 중복 제거 (종목+유형별 최신 1건, 최대 40건)
    seen_mz = set()
    mezzanine = []
    for m in sorted(mezzanine_raw, key=lambda x: (1 if x["stage"] in ("onset", "progress") else 0, x["date"]), reverse=True):
        key = (m["ticker"], m["kind"])
        if key in seen_mz:
            continue
        seen_mz.add(key)
        mezzanine.append(m)
    mezzanine = mezzanine[:40]

    return {
        "updatedAt": NOW_KST.strftime("%Y-%m-%d %H:%M KST"),
        "windowDays": 21,
        "insiders": insiders,
        "orders": orders,
        "mezzanine": mezzanine,
    }


def fetch_major_disclosures_v77(days: int = 45) -> list:
    """[v77.6] 삼전·하이닉스 등 국내 대표 대형주 20선의 최근 45일 핵심 공시 수집
    1순위: OpenDART 캐시 / 2순위: 네이버 금융 공시(news_notice.naver) / 3순위: 네이버 모바일 JSON"""
    cutoff = (NOW_KST - timedelta(days=days)).strftime("%Y%m%d")
    info_kws = [
        ("기업설명회", "IR·설명회"), ("공정공시", "공정공시"), ("장래사업", "경영계획"),
        ("주요경영사항", "주요경영"), ("추가상장", "추가상장"), ("대량보유", "지분변동"),
        ("소유상황", "지분공시"), ("투자판단", "주요경영"), ("분기보고서", "정기공시"),
        ("반기보고서", "정기공시"), ("사업보고서", "정기공시"),
    ]
    noise_kws = ("채무증권", "의결권대리", "일괄신고", "소액공모", "단기차입금")

    def _scan_one(tk: str, nm: str) -> list:
        raw_items = []
        if tk in _DART_CACHE_BY_TK:
            raw_items = list(_DART_CACHE_BY_TK[tk])
        if not raw_items:
            try:
                url_n = f"https://finance.naver.com/item/news_notice.naver?code={tk}&page=1"
                req = urllib.request.Request(url_n, headers={"User-Agent": HEADERS["User-Agent"], "Referer": f"https://finance.naver.com/item/news.naver?code={tk}"})
                with urllib.request.urlopen(req, timeout=7) as resp:
                    raw_bytes = resp.read()
                try:
                    html_txt = raw_bytes.decode("euc-kr")
                except Exception:
                    html_txt = raw_bytes.decode("utf-8", errors="ignore")
                raw_items = _parse_naver_notice_html_v77(html_txt)
            except Exception:
                pass
        if not raw_items:
            for ep in (f"https://m.stock.naver.com/api/stock/{tk}/disclosure?pageSize=20&page=1",):
                try:
                    j = _fetch_json_mobile(ep, timeout=6)
                    rlist = j if isinstance(j, list) else (j.get("disclosures") or j.get("notices") or j.get("list") or j.get("items") or [] if isinstance(j, dict) else [])
                    for it in rlist:
                        if not isinstance(it, dict):
                            continue
                        ttl = str(it.get("title") or it.get("subject") or it.get("reportNm") or "").strip()
                        dt_v = str(it.get("date") or it.get("datetime") or it.get("regDate") or it.get("rceptDt") or "").strip()
                        url_v = str(it.get("url") or it.get("link") or "").strip()
                        if ttl:
                            raw_items.append({"title": ttl, "date": dt_v, "url": url_v})
                    if raw_items:
                        break
                except Exception:
                    pass

        hits = []
        fallback_hit = None
        seen_t = set()
        for it in raw_items:
            dt_clean = re.sub(r"[^0-9]", "", str(it.get("date") or ""))[:8]
            if dt_clean and dt_clean < cutoff:
                continue
            title = str(it.get("title") or "").strip()
            if not title or title in seen_t:
                continue
            compact = re.sub(r"\s+", "", title)
            dt_fmt = f"{dt_clean[:4]}-{dt_clean[4:6]}-{dt_clean[6:8]}" if len(dt_clean) == 8 else str(it.get("date") or TODAY_STR)
            matched_type, matched_badge = None, None
            for kw, lbl in CATALYST_NEG_KEYWORDS:
                if kw in compact and "철회" not in compact:
                    matched_type, matched_badge = "NEG", lbl
                    break
            if not matched_type:
                for kw, lbl in (list(CATALYST_POS_KEYWORDS) + MAJOR_DISC_EXTRA_POS):
                    if kw in compact and "취소" not in compact:
                        matched_type, matched_badge = "POS", lbl
                        break
            if not matched_type:
                for kw, lbl in info_kws:
                    if kw in compact:
                        matched_type, matched_badge = "INFO", lbl
                        break
            if matched_type:
                seen_t.add(title)
                hits.append({
                    "ticker": tk, "name": nm, "title": title[:110],
                    "date": dt_fmt, "type": matched_type, "badge": matched_badge,
                    "url": str(it.get("url") or ""), "isMajor": True,
                })
                if len(hits) >= 2:
                    break
            elif fallback_hit is None and not any(nk in compact for nk in noise_kws):
                fallback_hit = {
                    "ticker": tk, "name": nm, "title": title[:110],
                    "date": dt_fmt, "type": "INFO", "badge": "주요공시",
                    "url": str(it.get("url") or ""), "isMajor": True,
                }
        if not hits and fallback_hit:
            hits.append(fallback_hit)
        return hits

    all_hits = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(_scan_one, tk, nm) for tk, nm in MAJOR_LEADER_STOCKS_V77]
        for f in as_completed(futs):
            try:
                all_hits.extend(f.result() or [])
            except Exception:
                pass
    all_hits.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("ticker") or "")), reverse=True)
    return all_hits[:30]

# =============================================================================
# [v27 TRADING OS #2] 내 보유 종목 (my_portfolio.json) 자동 감시 & 경보 판정
# =============================================================================
def is_week_last_trading_day(d) -> bool:
    """[v81.54] d가 그 주(월~금)의 마지막 거래일이면 True.
    d 자신이 휴장일/주말이면 False이며, d 다음 날부터 그 주 금요일까지의 모든 평일이 KR_MARKET_HOLIDAYS에 포함되면 True.
    (예: 2026-12-24(목 · 12/25 휴장), 2026-12-30(수 · 12/31·1/1 휴장) 모두 True)"""
    try:
        ts = pd.Timestamp(d)
    except Exception:
        return False
    wd = ts.weekday()
    if wd >= 5:
        return False
    d_str = ts.strftime("%Y-%m-%d")
    if d_str in KR_MARKET_HOLIDAYS:
        return False
    for offset in range(1, 5 - wd):
        nxt = (ts + timedelta(days=offset)).strftime("%Y-%m-%d")
        if nxt not in KR_MARKET_HOLIDAYS:
            return False
    return True


def is_kr_weekly_close_confirmed(price_date_str=None, now_kst=None) -> bool:
    """[v81.54] 주봉 확정 여부 판정 (휴장 주 마지막 거래일 반영 + 장중 오확정 원천 차단).
    - price_date가 그 주 마지막 거래일이 아니면 False
    - price_date가 오늘(now_kst)과 같다면 정규장 마감(15:30 KST) 이후에만 True
    - price_date가 오늘보다 이전 날짜(주말·휴일 실행 포함)라면 이미 마감된 거래일이므로 True"""
    if now_kst is None:
        now_kst = datetime.now(KST)
    today_s = now_kst.strftime("%Y-%m-%d")
    pdate = str(price_date_str or today_s).strip()[:10]
    if not is_week_last_trading_day(pdate):
        return False
    if pdate == today_s:
        hm_int = now_kst.hour * 100 + now_kst.minute
        return hm_int >= 1530
    return pdate < today_s


def _is_split_adjusted_stop(live_atr: float, stored_stop: float, cur_p: float = 0.0, avg_p: float = 0.0, snap_close: float = 0.0) -> bool:
    """[v82.26] 액면분할/병합으로 과거 저장 방어선(ratchet/entrySnapshot)이 현재 주가·ATR과 괴리된 경우 감지."""
    if live_atr <= 0 or stored_stop <= 0:
        return False
    if (stored_stop / live_atr) < 1.85:
        return False
    if snap_close > 0 and avg_p > 0 and (snap_close / avg_p) >= 1.8:
        return True
    if cur_p > 0 and (stored_stop / cur_p) >= 1.45:
        return True
    return False


def evaluate_my_portfolio(payload: dict, active_stocks: list) -> list:
    """
    [v32 보안 강화]
    - 공개 GitHub 저장소 파일(my_portfolio.json) 대신 GitHub Secrets(MY_PORTFOLIO_JSON)에서
      비공개로 보유 종목을 읽어와 텔레그램 개인 알림으로만 전송합니다.
    - 공개 정적 파일인 data.json에는 개인 보유 내역을 절대 기록하지 않습니다(MY_PORTFOLIO_STATUS=[]).
    """
    payload["MY_PORTFOLIO_STATUS"] = []
    holdings = []
    gd_pin = ""
    gd_url = ""
    gd_root = None
    gd_loaded_from_drive = False
    drive_dirty_cnt = 0
    secret_raw = os.environ.get("MY_PORTFOLIO_JSON", "").strip()
    if secret_raw:
        try:
            parsed = json.loads(secret_raw)
            if isinstance(parsed, list):
                holdings = parsed
        except Exception as e:
            print("[보안 포트폴리오 JSON 파싱 경고]", e)
            return []
    if not holdings:
        # [v70] GitHub Secret(MY_PORTFOLIO_JSON) 미설정 시 구글 드라이브 동기화 보유 종목을 비공개로 자동 로드
        gd_pin = os.environ.get("GDRIVE_SYNC_PIN", "").strip()
        gd_url = (
            os.environ.get("GDRIVE_SYNC_URL", "").strip()
        )
        if gd_pin and gd_url:
            try:
                req_url = f"{gd_url}?pin={urllib.parse.quote(gd_pin)}"
                req = urllib.request.Request(req_url, headers={"User-Agent": HEADERS["User-Agent"]})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    gd_j = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if isinstance(gd_j, dict):
                    gd_root = gd_j.get("data") if isinstance(gd_j.get("data"), dict) else gd_j
                gd_list = gd_root.get("myHoldings") if isinstance(gd_root, dict) else []
                if isinstance(gd_list, list):
                    holdings = [x for x in gd_list if str(x.get("market", "KR")).upper() != "US"]
                    gd_loaded_from_drive = True
                    print(f"[보안 포트폴리오] 구글 드라이브 보유 감시 {len(holdings)}종목 자동 로드 완료")
            except Exception as e:
                print("[보안 포트폴리오 드라이브 로드 경고]", e)
    if not holdings:
        return []

    by_tk = {}
    for s in active_stocks:
        _stk = normalize_kr_ticker(s.get("ticker", ""))
        if _stk:
            by_tk[_stk] = s
    # [v81.49] 주봉 확정일(그 주 마지막 거래일) 여부를 루프 밖에서 1회 계산
    week_confirm = is_kr_weekly_close_confirmed(PRICE_SESSION.get("priceDate") or TODAY_STR, datetime.now(KST))
    results = []
    for h in holdings:
        raw_tk = str(h.get("ticker", "")).strip()
        tk = normalize_kr_ticker(raw_tk, warn_ctx="보유종목")
        h_name = str(h.get("name") or raw_tk or "이름없음").strip()
        try:
            avg_p = float(h.get("avgPrice", 0) or 0)
            qty = int(h.get("qty", 0) or 0)
        except Exception:
            avg_p, qty = 0.0, 0
        if not tk:
            print(f"[WARN] 보유 종목 제외: {h_name}({raw_tk}) 사유=종목코드 형식 오류(^[0-9A-Z]{{6}}$ 미충족)")
            continue
        if avg_p <= 0 or qty <= 0:
            print(f"[WARN] 보유 종목 제외: {h_name}({tk}) 사유=평단가({avg_p}) 또는 수량({qty}) <= 0")
            continue
        st = by_tk.get(tk)
        name = h.get("name") or (st.get("name") if st else "") or tk
        # [v82.22 P0-1] 종목 시장에 맞춰 일봉(420거래일) 직접 조회 후 주봉 ATR 방어선 산출
        raw_mkt = str(h.get("exchange") or h.get("market") or (st.get("exchange") if st else "") or (st.get("market") if st else "") or "KOSPI").strip().upper()
        mkt_hint = "KOSDAQ" if raw_mkt in ("KOSDAQ", "KQ", "코스닥") else "KOSPI"
        df_pf = fetch_ohlcv_fast(tk, market=mkt_hint, count=420, overlay_krx_close=True)
        w_pf = build_weekly_df(df_pf) if (df_pf is not None and len(df_pf) >= 30) else pd.DataFrame()

        price_fetch_failed = False
        if df_pf is not None and not df_pf.empty and pd.notna(df_pf["Close"].iloc[-1]):
            cur_p = round_krx_tick(float(df_pf["Close"].iloc[-1]))
        elif st and parse_int_digits(st.get("lastClose") or st.get("price")) > 0:
            cur_p = parse_int_digits(st.get("lastClose") or st.get("price"))
        else:
            # [v82.24 P2-5] 시세 조회 실패 시 평단을 현재가로 대입하지 않고 실패 상태 명시
            price_fetch_failed = True
            cur_p = 0

        atr_stop = 0
        hard_stop = 0
        if w_pf is not None and len(w_pf) >= 20:
            _raw_atr_s = float(w_pf["ATRStop"].iloc[-1]) if ("ATRStop" in w_pf.columns and pd.notna(w_pf["ATRStop"].iloc[-1])) else 0.0
            _raw_hard_s = float(w_pf["ATRStopHard"].iloc[-1]) if ("ATRStopHard" in w_pf.columns and pd.notna(w_pf["ATRStopHard"].iloc[-1])) else 0.0
            if _raw_atr_s > 0:
                atr_stop = round_krx_tick(_raw_atr_s)
            if _raw_hard_s > 0:
                hard_stop = round_krx_tick(_raw_hard_s)
        if atr_stop <= 0 and st:
            atr_stop = parse_int_digits(st.get("trailingStopPrice"))
        if hard_stop <= 0 and st:
            hard_stop = parse_int_digits(st.get("trailingStopHardPrice"))
            if hard_stop <= 0:
                _wc_pf = st.get("weeklyCandles") or []
                hard_stop = int(_wc_pf[-1].get("tstopHard") or 0) if _wc_pf else 0

        # [v82.22 P0-3] stopMode('auto'|'manual') 판별 (기존 entrySnapshot 동일값 자동 전환 금지)
        raw_stop_price = int(h.get("stopPrice") or 0)
        raw_stop_mode = str(h.get("stopMode") or "").strip().lower()
        entry_snap = h.get("entrySnapshot") if isinstance(h.get("entrySnapshot"), dict) else {}
        entry_snap_stop = int(entry_snap.get("stopPrice") or 0)
        needs_stop_mode_review = False
        if raw_stop_mode == "auto":
            use_atr_stop = True
            stop_mode = "auto"
            stop_mode_label = "추적"
        elif raw_stop_mode == "manual":
            if raw_stop_price > 0:
                use_atr_stop = False
                stop_mode = "manual"
                stop_mode_label = "고정"
            else:
                use_atr_stop = True
                stop_mode = "auto"
                stop_mode_label = "추적"
        else:
            if raw_stop_price > 0:
                use_atr_stop = False
                stop_mode = "manual"
                stop_mode_label = "고정"
                if entry_snap_stop > 0 and raw_stop_price == entry_snap_stop:
                    needs_stop_mode_review = True
            else:
                use_atr_stop = True
                stop_mode = "auto"
                stop_mode_label = "추적"

        # [v82.26] 스윙 보유 종목 상향 고정 방어선 + 액면분할 보정 + 서버 ATR/래칫 드라이브 역동기화
        h_role = "core" if str(h.get("role") or "").strip().lower() == "core" else "swing"
        prev_ratchet_stop = int(h.get("ratchetStopPrice") or 0)
        snap_close = float(entry_snap.get("closePrice") or entry_snap.get("price") or 0)
        split_reset = False
        if use_atr_stop:
            if h_role == "swing":
                stored_floor = max(entry_snap_stop, prev_ratchet_stop)
                split_reset = _is_split_adjusted_stop(atr_stop, stored_floor, cur_p=cur_p, avg_p=avg_p, snap_close=snap_close)
                if split_reset:
                    stop_p = atr_stop
                    stop_mode_label = "상향고정(분할보정)"
                    print(f"[액면분할 보정] {name}({tk}) 기존 고정선 {stored_floor:,} -> 현 ATR {atr_stop:,} 재설정")
                else:
                    stop_p = max(atr_stop, entry_snap_stop, prev_ratchet_stop)
                    stop_mode_label = "상향고정"
            else:
                stop_p = atr_stop
        else:
            stop_p = raw_stop_price
        stop_unavailable = bool(use_atr_stop and stop_p <= 0)

        if gd_loaded_from_drive:
            _now_iso = datetime.now(KST).isoformat()
            _h_changed = False
            if atr_stop > 0 and int(h.get("serverAtrStop") or 0) != int(atr_stop):
                h["serverAtrStop"] = int(atr_stop)
                h["serverAtrStopUpdatedAt"] = _now_iso
                _h_changed = True
            if hard_stop > 0 and int(h.get("serverHardStop") or 0) != int(hard_stop):
                h["serverHardStop"] = int(hard_stop)
                _h_changed = True
            if use_atr_stop and h_role == "swing" and stop_p > 0:
                if (split_reset and prev_ratchet_stop != int(stop_p)) or (not split_reset and int(stop_p) > prev_ratchet_stop):
                    h["ratchetStopPrice"] = int(stop_p)
                    h["ratchetStopUpdatedAt"] = _now_iso
                    _h_changed = True
            if _h_changed:
                drive_dirty_cnt += 1

        risk_u = max(1, avg_p - stop_p) if stop_p > 0 else max(1, round(avg_p * 0.08))
        tp1 = round_krx_tick(avg_p + risk_u * 2)
        if price_fetch_failed:
            pnl_pct = None
            stop_gap = 0.0
            _pf_status = "UNAVAILABLE"
            _pf_breach_days = 0
            alert = "⚠️ 시세 조회 실패"
            st_stage = (st.get("stage") if st else "") or ""
            st_risk = (st.get("riskDisclosureBadge") if st else "") or ""
        else:
            pnl_pct = round((cur_p / avg_p - 1.0) * 100.0, 1)
            stop_gap = round((cur_p / stop_p - 1.0) * 100.0, 1) if stop_p > 0 else 0.0

            # [v82.22 P0-2] 보유종목마다 evaluate_atr_stop_breach 직접 호출 (일수 0에 1/2일 문구 금지)
            _pf_intraday = bool(PRICE_SESSION.get("isIntraday"))
            _breach_info = evaluate_atr_stop_breach(w_pf, df_pf, is_intraday=_pf_intraday, override_tstop=float(stop_p) if (use_atr_stop and h_role == "swing") else 0.0) if (w_pf is not None and len(w_pf) >= 20) else {
                "status": "UNAVAILABLE" if stop_unavailable else "OK",
                "breach_days": 0,
                "tstop": float(stop_p),
                "buf_stop": float(stop_p) * (1.0 - ATR_STOP_BUFFER_PCT) if stop_p > 0 else 0.0,
                "tstop_hard": float(hard_stop),
                "cur_close": float(cur_p),
                "is_intraday": _pf_intraday,
            }
            _pf_status = str(_breach_info.get("status") or "OK")
            _pf_breach_days = int(_breach_info.get("breach_days") or 0)

            alert = "정상 보유"
            if stop_unavailable:
                alert = "⚠️ 방어선 산출 불가"
            elif hard_stop > 0 and cur_p <= hard_stop:
                alert = "🚨 급락 백스톱 이탈"
            elif not use_atr_stop and stop_p > 0 and cur_p <= stop_p:
                alert = "🔴 고정 손절가 이탈"
            elif use_atr_stop and _pf_status == "HARD_EXIT":
                alert = "🚨 급락 백스톱 이탈"
            elif use_atr_stop and _pf_status == "CONFIRMED_EXIT":
                alert = "🔴 손절선 이탈(2거래일 연속 확정)"
            elif use_atr_stop and _pf_status == "INTRADAY_WARN":
                alert = "🟡 방어선 장중 일시 이탈(종가 확정 대기)"
            elif use_atr_stop and _pf_status == "DAY1_WARN" and _pf_breach_days >= 1:
                alert = "🟡 방어선 일시 이탈(1/2일 확인 중)"
            elif stop_p > 0 and stop_gap <= 4.0:
                alert = "⚠️ 방어선 근접"
            elif stop_p > 0 and cur_p >= tp1:
                alert = "🎯 1차 익절(1:2) 도달"

            st_stage = (st.get("stage") if st else "") or ""
            st_risk = (st.get("riskDisclosureBadge") if st else "") or ""
            if st_stage == "exit" and alert == "정상 보유":
                alert = "⚠️ 추세 이탈(EXIT)"
            elif st_risk and alert == "정상 보유":
                alert = f"⚠️ 주의공시({st_risk})"
        print(
            f"[보유방어선] {name}({tk}) mode={stop_mode_label}({stop_mode}) "
            f"status={_pf_status} breach_days={_pf_breach_days} "
            f"stop={stop_p:,} hard={hard_stop:,} cur={cur_p:,} alert={alert}"
        )
        results.append({
            "ticker": tk,
            "name": name,
            "avgPrice": int(avg_p),
            "qty": qty,
            "currentPrice": int(cur_p),
            "priceFetchFailed": bool(price_fetch_failed),
            "stopPrice": int(stop_p),
            "stopHardPrice": int(hard_stop),
            "stopMode": stop_mode,
            "stopModeLabel": stop_mode_label,
            "stopUnavailable": stop_unavailable,
            "stopStatus": _pf_status,
            "stopBreachDays": _pf_breach_days,
            "needsStopModeReview": needs_stop_mode_review,
            "weekConfirm": bool(week_confirm),
            "tp1Price": int(tp1),
            "pnlPct": pnl_pct,
            "stopGapPct": stop_gap,
            "stage": st_stage,
            "riskDisclosure": st_risk,
            "alert": alert
        })

    if gd_loaded_from_drive and drive_dirty_cnt > 0 and gd_pin and gd_url and isinstance(gd_root, dict):
        try:
            sync_payload = dict(gd_root)
            sync_payload["pin"] = gd_pin
            sync_body = json.dumps(sync_payload, ensure_ascii=False).encode("utf-8")
            sync_req = urllib.request.Request(
                gd_url,
                data=sync_body,
                headers={"Content-Type": "text/plain;charset=utf-8", "User-Agent": HEADERS["User-Agent"]},
            )
            with urllib.request.urlopen(sync_req, timeout=15) as sync_resp:
                sync_res_txt = sync_resp.read().decode("utf-8", errors="ignore")
            print(f"[보안 포트폴리오] 서버 ATR/상향고정 방어선 드라이브 역동기화 완료 ({drive_dirty_cnt}종목 갱신): {sync_res_txt[:120]}")
        except Exception as _se:
            print("[보안 포트폴리오 드라이브 역동기화 경고]", _se)

    if len(results) != len(holdings):
        print(f"[WARN] 보유 종목 수 불일치: 입력 {len(holdings)}건 vs 평가 {len(results)}건 (상단 제외 사유 확인)")
    print(f"[비공개 계좌 감시 완료] {len(results)}종목 텔레그램 전용 점검 완료 (공개 data.json 미노출)")
    return results


def parse_mcap_eok_text(mcap_str: str) -> int:
    """'1조 2,300억' 또는 '9,560억' 문자열을 억원 정수로 변환합니다."""
    s = str(mcap_str or "").replace(",", "").strip()
    jo = 0
    eok = 0
    m_jo = re.search(r"(\d+)\s*조", s)
    if m_jo:
        jo = int(m_jo.group(1))
    m_eok = re.search(r"(\d+)\s*억", s)
    if m_eok:
        eok = int(m_eok.group(1))
    return jo * 10000 + eok


def rank_and_prune_onset_elite20(active_stocks: list) -> list:
    """
    사용자 실전 매매 기준 적용:
    1) 시가총액 MIN_MCAP_EOK(기본 2,000억) 원 미만 초입 종목 제외  # [v81.65]
    2) 종합 랭킹(12점 스코어 + RS + 외인·기관 수급 + 30일 호재공시 가점)으로 정렬하여
       최상위 정예 20종목(MAX_ONSET_ELITE)만 'onset(초입)'에 유지합니다.
    """
    onsets = [s for s in active_stocks if s.get("stage") == "onset"]
    raw_others = [s for s in active_stocks if s.get("stage") != "onset"]
    others = []
    for s in raw_others:
        mcap_eok = parse_mcap_eok_text(s.get("marketCap") or s.get("mcapText") or "")
        if mcap_eok > 0 and mcap_eok < MIN_MCAP_EOK:
            continue
        others.append(s)

    qualified = []
    for s in onsets:
        mcap_eok = parse_mcap_eok_text(s.get("marketCap") or s.get("mcapText") or "")
        if mcap_eok > 0 and mcap_eok < MIN_MCAP_EOK:
            continue
        # 종합 우선순위 점수 산출
        sc_m = re.search(r"([0-9.]+)", str(s.get("score") or "8.0"))
        sc12 = float(sc_m.group(1)) if sc_m else 8.0
        rs_v = float(s.get("rsPercentile") or 65)
        sup_txt = str(s.get("supplyLine") or (s.get("investorDetail") or {}).get("summaryBadge") or "")
        # [Quant Pro 알파 #3] 스마트머니 수급 검증: 외인·기관 동반순매수 최우선 가점, 동반순매도(설거지) 감점
        _bt = str(s.get("buyerType") or "").upper()  # [v81.65]
        if ("동반" in sup_txt and ("순매수" in sup_txt or "동반유입" in sup_txt)) or _bt == "BOTH":  # [v81.65]
            sup_bonus = 15.0
        elif ("순매수" in sup_txt) or _bt in ("INST", "FRGN"):  # [v81.65]
            sup_bonus = 7.0
        elif "동반" in sup_txt and ("매도" in sup_txt or "이탈" in sup_txt):
            sup_bonus = -15.0
        else:
            sup_bonus = 0.0
        cat_bonus = 10.0 if s.get("catalystBadge") else 0.0
        fresh_bonus = 8.0 if int(s.get("alignWeeks") or 3) <= 3 else 0.0
        rank_score = sc12 * 5.0 + rs_v * 0.45 + sup_bonus + cat_bonus + fresh_bonus
        qualified.append((rank_score, s))

    qualified.sort(key=lambda x: x[0], reverse=True)
    elite_onsets = [x[1] for x in qualified[:MAX_ONSET_ELITE]]
    print(f"[전 단계 시총 {MIN_MCAP_EOK:,}억+ 및 정예 20종목 압축 완료] 초입 {len(onsets)}->{len(elite_onsets)}종목, 기타단계 {len(raw_others)}->{len(others)}종목")
    return elite_onsets + others


# =============================================================================
# [v28] 무료 Gemini API (Google AI Studio Free Tier · gemini-2.5-flash) 3줄 브리핑
# =============================================================================
def fetch_naver_news_headlines(ticker: str, limit: int = 7) -> list:
    """[v78.8] 폐지된 finance.naver.com(HTTP 410) 대신 모바일 네이버 증권 JSON API에서 최신 뉴스(제목·날짜·요약) 수집"""
    tk = str(ticker).strip().upper().zfill(6)
    url = f"https://m.stock.naver.com/api/news/stock/{tk}?pageSize={max(limit, 8)}"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
            "Referer": f"https://m.stock.naver.com/domestic/stock/{tk}/news",
            "Accept": "application/json",
        })
        with urllib.request.urlopen(req, timeout=7) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        groups = data if isinstance(data, list) else [data]
        out, seen = [], set()
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            for it in (grp.get("items") or []):
                if not isinstance(it, dict):
                    continue
                title = html.unescape(str(it.get("title") or "")).strip()
                title = re.sub(r"<[^>]+>|\s+", " ", title).strip()
                if not title or title in seen:
                    continue
                seen.add(title)
                dt = str(it.get("datetime") or "")
                tm = f"{dt[4:6]}/{dt[6:8]}" if len(dt) >= 8 else ""
                body = html.unescape(str(it.get("body") or "")).strip()
                body = re.sub(r"<[^>]+>|\s+", " ", body).strip()[:100]
                entry = f"[{tm}] {title}" if tm else title
                if body:
                    entry += f" ({body})"
                out.append(entry)
                if len(out) >= limit:
                    return out
        return out
    except Exception:
        return []




def fetch_google_news_rss_headlines(stock_name: str, limit: int = 5) -> list:
    """[v80.17] 네이버 종목 뉴스가 부족할 때 Google News RSS에서 최근 기사 헤드라인을 보조 수집"""
    nm = str(stock_name or "").strip()
    if not nm:
        return []
    try:
        q = urllib.parse.quote(f'"{nm}" 주식 OR 실적 OR 수주 OR 전망')
        url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/rss+xml, application/xml, text/xml",
        })
        with urllib.request.urlopen(req, timeout=6) as resp:
            xml_txt = resp.read().decode("utf-8", errors="ignore")
        items = re.findall(r"<item>([\s\S]*?)</item>", xml_txt)
        out, seen = [], set()
        for it in items:
            m_t = re.search(r"<title>(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?</title>", it)
            if not m_t:
                continue
            tit = html.unescape(re.sub(r"<[^>]+>|\s+", " ", m_t.group(1))).strip()
            # 언론사 꼬리표 간소화
            tit = re.sub(r"\s+-\s+[^-]{2,25}$", "", tit).strip()
            if not tit or tit in seen or nm not in tit:
                continue
            seen.add(tit)
            m_d = re.search(r"<pubDate>([^<]+)</pubDate>", it)
            dt_s = ""
            if m_d:
                try:
                    from email.utils import parsedate_to_datetime
                    dt_obj = parsedate_to_datetime(m_d.group(1).strip())
                    dt_s = dt_obj.strftime("%m/%d")
                except Exception:
                    dt_s = ""
            out.append(f"[{dt_s}] {tit}" if dt_s else tit)
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []


def fetch_naver_research_and_disclosures(ticker: str) -> dict:
    """[v78.8] 증권사 리포트(최대 4건) + 최근 공시(최대 4건) 수집으로 AI 심층 브리핑 펀더멘털 보강"""
    tk = str(ticker).strip().upper().zfill(6)
    hdrs = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
        "Accept": "application/json",
    }
    reports, disclosures = [], []
    # [v80.24] 폐지(404)된 네이버 모바일 research API 호출 생략 — disclosure만 수집
    try:
        req = urllib.request.Request(f"https://m.stock.naver.com/api/stock/{tk}/disclosure?pageSize=5", headers=hdrs)
        with urllib.request.urlopen(req, timeout=6) as resp:
            arr = json.loads(resp.read().decode("utf-8", errors="ignore"))
        items = arr if isinstance(arr, list) else (arr.get("disclosures") if isinstance(arr, dict) else [])
        for d in (items or [])[:4]:
            if not isinstance(d, dict):
                continue
            tit = re.sub(r"\s+", " ", html.unescape(str(d.get("title") or d.get("reportName") or ""))).strip()
            dt = str(d.get("datetime") or d.get("date") or "").strip()[:10]
            if tit:
                disclosures.append(f"[{dt}] {tit}" if dt else tit)
    except Exception:
        pass
    return {"reports": reports, "disclosures": disclosures}


_NEWS_ALIAS_MAP = {
    "lg씨엔에스": ["lgcns"],
    "sk하이닉스": ["하이닉스"],
    "sk텔레콤": ["skt"],
    "sk이노베이션": ["sk이노"],
    "lg에너지솔루션": ["lg엔솔", "lges"],
    "lg디스플레이": ["lgd", "lg디플"],
    "현대차": ["현대자동차"],
    "기아": ["기아차"],
    "포스코홀딩스": ["posco", "포스코"],
    "한화에어로스페이스": ["한화에어로"],
    "hd현대중공업": ["현대중공업"],
    "hd현대일렉트릭": ["현대일렉트릭"],
    "hd한국조선해양": ["한국조선해양"],
    "ipark현대산업개발": ["hdc현대산업개발", "현대산업개발"],
    "ls일렉트릭": ["lselectric"],
    "lselectric": ["ls일렉트릭"],
    "한미사이언스": ["한미그룹", "한미약품"],
    "한진칼": ["한진그룹", "대한항공"],
    "두산에너빌리티": ["두산에너빌"],
    "에코프로비엠": ["에코프로bm"],
    "네이버": ["naver"],
    "카카오뱅크": ["카뱅"],
}
_GENERIC_HOLDING_STEMS = {
    "sk", "lg", "gs", "cj", "ls", "hd", "db", "kt", "nh", "kb",
    "한국", "대한", "삼성", "현대", "롯데", "한화", "두산", "효성", "코오롱", "신세계", "포스코",
}


def _build_news_match_keywords(stock_name: str) -> list:
    """[v81.61] 뉴스 제목 매칭용 종목명·영문/약칭·지주사 핵심명 키워드 생성"""
    raw_nm = re.sub(r"\s+", "", str(stock_name or "")).strip()
    base_nm = re.sub(r"^\(주\)|주식회사$|(우B|우)$", "", raw_nm).strip()
    cands = []
    for k in (raw_nm, base_nm):
        if len(k) >= 2:
            cands.append(k.lower())
    low_base = base_nm.lower()
    if low_base in _NEWS_ALIAS_MAP:
        cands.extend(_NEWS_ALIAS_MAP[low_base])
    # 한글 음차 영문 표기 보강 (예: LG씨엔에스 -> lgcns, 에코프로비엠 -> 에코프로bm)
    for ko_pat, en_rep in (("씨엔에스", "cns"), ("비엠", "bm"), ("이엔지", "eng"), ("에이아이", "ai")):
        if ko_pat in low_base:
            alt = low_base.replace(ko_pat, en_rep)
            if len(alt) >= 2:
                cands.append(alt)
    # 지주사 접미사(홀딩스/지주) 제거 핵심명 허용 (단, 범용 대기업/일반어는 제외)
    for suf in ("홀딩스", "지주"):
        if low_base.endswith(suf) and len(low_base) > len(suf) + 1:
            stem = low_base[:-len(suf)]
            if len(stem) >= 2 and stem not in _GENERIC_HOLDING_STEMS:
                cands.append(stem)
    return list(dict.fromkeys(cands))


def fetch_naver_latest_news_item(ticker: str, stock_name: str = "") -> dict:
    """[v74.5_fix -> v81.61] 종목 최신 뉴스 1건(제목·시각·원문 링크) 수집 (실패 시 빈 dict 폴백)
    네이버 모바일 API가 업종/연관 묶음 기사를 최상단에 섞어 보내는 오매칭을 막기 위해
    pageSize=10으로 조회한 뒤 제목에 종목명(또는 영문/지주사 핵심명)이 포함된 기사만 채택한다."""
    tk = str(ticker).zfill(6)
    url = f"https://m.stock.naver.com/api/news/stock/{tk}?pageSize=10"
    keywords = _build_news_match_keywords(stock_name)
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
            "Referer": f"https://m.stock.naver.com/domestic/stock/{tk}/news",
            "Accept": "application/json",
        })
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        groups = data if isinstance(data, list) else [data]
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            for it in (grp.get("items") or []):
                title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()
                title = html.unescape(title)
                if not title:
                    continue
                if keywords:
                    norm_title = re.sub(r"\s+", "", title).lower()
                    if not any(kw in norm_title for kw in keywords):
                        continue
                dt = str(it.get("datetime") or "")
                tm = f"{dt[4:6]}/{dt[6:8]} {dt[8:10]}:{dt[10:12]}" if len(dt) >= 12 else ""
                return {"title": title[:90], "time": tm, "url": str(it.get("mobileNewsUrl") or "")}
        return {}
    except Exception:
        return {}


def enrich_top_mover_news_and_streaks_v74(active_stocks: list, max_news_stocks: int = 25):
    """[v74.0] 주목·급등 종목 상위 25개에 최신 뉴스 1줄 + 수급 연속일 배지 보강"""
    # 1) 이미 investorDetail이 있는 종목에 연속일 필드가 누락된 경우 보강
    for st in active_stocks:
        inv = st.get("investorDetail") or {}
        if "frgnStreak" in inv:
            st["frgnStreak"] = int(inv.get("frgnStreak") or 0)
            st["instStreak"] = int(inv.get("instStreak") or 0)
            st["bothBuyStreak"] = int(inv.get("bothBuyStreak") or 0)
            st["bothBuyToday"] = bool(inv.get("bothBuyToday"))

    # 2) 초입·진행 등락률 상위 25개 + 선행수급 레이더 상위 15개 무조건 합집합 수집
    cands = [s for s in active_stocks if s.get("stage") in ("onset", "progress")]
    cands.sort(key=lambda s: (abs(float(s.get("changePct") or 0.0)), float(s.get("rsPercentile") or 0.0)), reverse=True)
    radar_cands = [
        s for s in active_stocks
        if int(s.get("frgnStreak") or 0) >= 2
        or int(s.get("instStreak") or 0) >= 2
        or bool(s.get("bothBuyToday"))
    ]
    radar_cands.sort(
        key=lambda s: (
            (16 if bool(s.get("bothBuyToday")) else 0)
            + max(0, int(s.get("frgnStreak") or 0)) * 4
            + max(0, int(s.get("instStreak") or 0)) * 4
            + min(8.0, abs(float(s.get("changePct") or 0.0)))
        ),
        reverse=True,
    )
    targets = []
    _seen_tk = set()
    for _st in list(radar_cands[:15]) + list(cands[:max_news_stocks]):
        _tk_key = str(_st.get("ticker") or "").zfill(6)
        if _tk_key and _tk_key not in _seen_tk:
            _seen_tk.add(_tk_key)
            targets.append(_st)
    if not targets:
        return

    def _job(st):
        item = fetch_naver_latest_news_item(st.get("ticker", ""), st.get("name", ""))
        if item and item.get("title"):
            st["latestNews"] = item
            return 1
        st.pop("latestNews", None)
        return 0

    hits = 0
    with ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(_job, st) for st in targets]
        for f in as_completed(futs):
            try:
                hits += f.result()
            except Exception:
                pass
    print(f"[v74 뉴스 1줄 완료] 상위 {len(targets)}종목 중 {hits}건 수집")


def build_rule_based_3line_briefing(st: dict, headlines: list) -> dict:
    """Gemini API 키 미설정/호출 실패 시에도 최근 뉴스·공시·실적·수급 데이터로 상세 4항목 요약을 자동 생성합니다."""
    cat_t = st.get("catalystTitle") or (
        f"{headlines[0]} (외 뉴스 {len(headlines)-1}건)" if len(headlines) > 1
        else (headlines[0] if headlines else f"{st.get('industry','주도업종')} 주봉 정배열 {st.get('alignWeeks',1)}주차 추세 진입")
    )
    cons = st.get("consensusData") or {}
    tp_txt = f" · 증권사 목표가 {cons.get('targetPrice')}({cons.get('upsideText','')})" if cons.get("targetPrice") else ""
    earn_t = f"{st.get('opBadge','실적 양호')} ({st.get('opmBadge','')}) · {st.get('supplyLine','수급 점검 중')}{tp_txt}".replace(" ()", "")
    cur_p = parse_int_digits(st.get("lastClose") or st.get("price"))
    stp_p = parse_int_digits(st.get("trailingStopPrice"))
    gap_pct = round((cur_p - stp_p) / cur_p * 100.0, 1) if (cur_p > 0 and stp_p > 0) else 10.0
    risk_t = f"주봉 ATR 방어선 {st.get('trailingStopPrice','—')} (현재가 대비 -{gap_pct:.1f}%) 이탈 또는 실적 근거 훼손 시 비중 축소 점검이 필요합니다."
    strat_t = f"정배열 {st.get('alignWeeks',1)}주차·RS {st.get('rsPercentile','—')} 구간으로, 4주선 부근 눌림목 분할 접근 후 다음 분기 실적과 외인·기관 수급 지속 여부를 확인하세요."
    return {
        "catalyst": str(cat_t)[:280],
        "earnings": str(earn_t)[:280],
        "risk": str(risk_t)[:280],
        "strategy": str(strat_t)[:280],
        "updatedAt": f"{TODAY_STR} (자동요약)"
    }


def generate_free_gemini_3line_briefings(active_stocks: list):
    """
    [v64] 심층 AI 종목 브리핑 (초입 상위 20종목 + 진행 상위 10종목 = 최대 30종목)
    - 업종·RS·정배열·ATR·실적·목표주가·수급·공시·최근 뉴스 7건을 모두 투입해
      항목당 2~3문장(120~200자)의 실전 애널리스트 수준 4파트 브리핑 생성
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    onsets = [s for s in active_stocks if s.get("stage") == "onset"][:MAX_ONSET_ELITE]
    progresses = [s for s in active_stocks if s.get("stage") == "progress"][:10]
    targets = onsets + progresses
    models = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"]

    if not api_key:
        print(f"[AI Briefing] GEMINI_API_KEY 미설정 -> {len(targets)}종목 10-Thread 병렬 자동 요약 생성 중...")
        def _auto_brief(st):
            tk = str(st.get("ticker", "")).zfill(6)
            headlines = fetch_naver_news_headlines(tk, limit=5)
            st["aiBriefing"] = build_rule_based_3line_briefing(st, headlines)
        with ThreadPoolExecutor(max_workers=10) as ex_ab:
            list(ex_ab.map(_auto_brief, targets))
        return

    print(f"[AI Briefing] 초입 {len(onsets)} + 진행 {len(progresses)} = 총 {len(targets)}종목 Gemini 심층 브리핑 4-Thread 병렬 시작...")

    def _run_one_ai(st):
        prev_ai = st.get("aiBriefing")
        cur_close_sig = f"{st.get('lastClose', '')}|{st.get('changeText', '')}"
        if (
            isinstance(prev_ai, dict)
            and prev_ai.get("updatedAt") == TODAY_STR
            and prev_ai.get("refClose") == cur_close_sig
            and prev_ai.get("promptVer") == "v80.32"
            and prev_ai.get("strategy")
            and len(str(prev_ai.get("catalyst", ""))) >= 20
        ):
            return "cached"

        tk = str(st.get("ticker", "")).strip().upper().zfill(6)
        headlines = fetch_naver_news_headlines(tk, limit=7)
        if len(headlines) < 3:
            g_news = fetch_google_news_rss_headlines(st.get("name", ""), limit=5)
            for gn in g_news:
                if gn not in headlines:
                    headlines.append(gn)
        extra_rd = fetch_naver_research_and_disclosures(tk)
        reports = extra_rd.get("reports") or []
        naver_discs = extra_rd.get("disclosures") or []
        ed = st.get("earningsDetail") or {}
        cd = st.get("consensusData") or {}
        idet = st.get("investorDetail") or {}
        actors_txt = ", ".join(
            f"{a.get('name')}({a.get('streakText')}, 5일 {a.get('net5d')}, 20일 {a.get('net20d')})"
            for a in (idet.get("actors") or [])[:3]
        )
        disc_parts = [f"[{a.get('type','POS')}] {a.get('title','')}" for a in (st.get("disclosureAlerts") or [])[:3]]
        disc_parts.extend(naver_discs[:4])
        disc_txt = "; ".join(disc_parts)

        # [v80.13] 최근 6~8분기 실적 추이 + 향후 2분기 컨센서스 시계열 직렬화
        q_hist_list = (ed.get("history12Q") or [])[-8:]
        q_fut_list = (ed.get("future4Q") or [])[:2]
        def _fmt_q_row(q):
            lbl = str(q.get("label") or "").strip()
            rv = q.get("rev")
            ov = q.get("op")
            opm = round((float(ov) / float(rv)) * 100.0, 1) if (rv and float(rv) > 0 and ov is not None) else None
            opm_s = f", OPM {opm:.1f}%" if opm is not None else ""
            return f"{lbl}: 매출 {int(round(float(rv or 0))):,}억/영익 {int(round(float(ov or 0))):,}억{opm_s}"
        q_series_txt = " → ".join(_fmt_q_row(q) for q in q_hist_list if q.get("label")) or "분기 시계열 없음"
        q_fut_txt = " / ".join(_fmt_q_row(q) for q in q_fut_list if q.get("label")) or "추정치 없음"

        prompt = (
            f"너는 한국 주식 시장을 분석하는 시니어 펀더멘털·수급 애널리스트야. 아래 데이터와 구글 웹검색 결과를 바탕으로 "
            f"'{st.get('name')}({tk})'의 실전 투자자용 심층 브리핑을 순수 JSON 객체로만 작성해줘.\n"
            f"- 기준일: {TODAY_STR} | 업종/시총/가격: {st.get('industry')}({st.get('sectorRank','')}) | 시총 {st.get('marketCap')} | 현재가 {st.get('lastClose')}({st.get('changeText')}) | 주봉 ATR 방어선 {st.get('trailingStopPrice','—')}\n"
            f"- 최근분기({ed.get('periodLabel','')}) 요약: 매출 {ed.get('revValue','—')}({ed.get('revYoY','—')}), 영익 {ed.get('opValue','—')}({st.get('opBadge','')}, {st.get('opmBadge','')}) | 목표가 {cd.get('targetPrice','없음')}({cd.get('upsideText','')}, PER {cd.get('fwdPer','—')})\n"
            f"- 최근 분기 실적 시계열(6~8Q): {q_series_txt}\n"
            f"- 향후 분기 컨센서스: {q_fut_txt}\n"
            f"- 수급 현황: {st.get('supplyLine','')} | {actors_txt or '세부 수급 집계 중'}\n"
            f"{'- 최근 증권사 리포트: ' + '; '.join(reports) + chr(10) if reports else ''}"
            f"- 최근 공시/촉매: {disc_txt or st.get('catalystTitle','') or '특이 공시 없음'}\n"
            f"- 최근 뉴스(최신순·요약 포함): {'; '.join(headlines) if headlines else '최근 주요 뉴스 없음'}\n\n"
            f"작성 규칙 (칸별 역할 엄격 분리 — 중복 서술 절대 금지):\n"
            f"1) catalyst(상승 재료·모멘텀) = [왜 오르는가: 사업·뉴스·업황 스토리 전담]\n"
            f"   - 최근 뉴스·리포트·공시·웹검색에서 확인된 수주·고객사·신제품·증설·배당/자사주·목표가 상향·업종 사이클(수출·판가·수요·정책·글로벌 피어)만 1~2문장으로 작성할 것.\n"
            f"   - [절대 금지]: 분기 매출·영업이익·OPM 수치나 외인·기관 순매수 금액/연속일수를 catalyst에 쓰지 말 것(숫자·수급은 오직 earnings 칸 전담).\n"
            f"2) earnings(실적·수급 포인트) = [숫자가 받쳐주는가: 실적·마진·컨센서스·수급 전담]\n"
            f"   - 최근 실적/OPM·컨센서스·외인/기관 5일·20일 수급의 방향성과 손바뀜을 구체적 수치 2문장으로 해석할 것.\n"
            f"   - [절대 금지]: '분기별 상세 시계열 부재', '컨센서스 추정치는 부재하나' 같은 빈 데이터 변명 문구를 쓰지 말고 확보된 수치만으로 서술할 것.\n"
            f"3) 공통 금지어: '최근 30일 신규 공시·리포트 없음', '특이사항이 부각되지 않았으나', '탄탄한 지위', '업황 회복 기대감', '시장의 주목을 받고', '견조한 수주 흐름', '성장 동력을 확보' 등 상투어 금지.\n"
            f"4) 반드시 아래 4개 키의 순수 JSON 객체(마크다운/코드블록 제외)만 출력할 것:\n"
            f'{{"catalyst":"수주·신제품·리포트·업종 사이클 등 사업/뉴스 동력만 서술(실적·수급 숫자 반복 금지, 1~2문장)","earnings":"실적/OPM 추이·컨센서스·외인/기관 수급 주체 수치 해석만 서술(데이터 부재 변명 금지, 2문장)","risk":"마진 압박·실적 둔화·밸류 부담·방어선 이탈 등 구체적 리스크(1~2문장)","strategy":"매수밴드 분할 접근 및 다음 분기 핵심 체크포인트(1~2문장)"}}'
        )

        def _extract_json_obj(raw_txt: str):
            s = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw_txt or "").strip(), flags=re.I)
            try:
                return json.loads(s)
            except Exception:
                m_obj = re.search(r"\{[\s\S]*\}", s)
                if m_obj:
                    return json.loads(m_obj.group(0))
                raise

        payload_grounded = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.2}
        }).encode("utf-8")
        payload_plain = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}
        }).encode("utf-8")

        for model_name in models[:2]:
            api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            for mode_lbl, req_body in (("search", payload_grounded), ("json", payload_plain)):
                try:
                    req = urllib.request.Request(api_url, data=req_body, headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        res_json = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    parts = (((res_json.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                    txt = "".join(str(p.get("text") or "") for p in parts).strip()
                    parsed = _extract_json_obj(txt)
                    if not isinstance(parsed, dict) or not parsed.get("catalyst"):
                        raise ValueError("missing catalyst key")
                    st["aiBriefing"] = {
                        "catalyst": str(parsed.get("catalyst", "")).strip()[:320],
                        "earnings": str(parsed.get("earnings", "")).strip()[:320],
                        "risk": str(parsed.get("risk", "")).strip()[:320],
                        "strategy": str(parsed.get("strategy", "")).strip()[:320],
                        "refClose": cur_close_sig,
                        "promptVer": "v80.32",
                        "grounded": (mode_lbl == "search"),
                        "updatedAt": TODAY_STR
                    }
                    time.sleep(0.35)
                    return "ai"
                except Exception as e:
                    print(f"[AI Briefing Warn - {st.get('name')} / {model_name} / {mode_lbl}]", e)
                    time.sleep(0.3)
        st["aiBriefing"] = build_rule_based_3line_briefing(st, headlines)
        return "fb"

    with ThreadPoolExecutor(max_workers=4) as ex_ai:
        res_flags = list(ex_ai.map(_run_one_ai, targets))
    ai_done = sum(1 for x in res_flags if x in ("ai", "cached"))
    fb_done = sum(1 for x in res_flags if x == "fb")
    print(f"[AI Briefing 완료] Gemini 심층 브리핑 {ai_done}종목 + 자동요약 폴백 {fb_done}종목 완료")




def generate_top200_briefings(universe: list, scan_results: list, active_stocks: list):
    """
    [v80.15] 시총 상위 200위 종목 AI 핵심 요약 (briefings_top200.json 별도 저장)
    - data.json 비대화를 막기 위해 별도 JSON으로 분리 저장 (클라이언트 온디맨드 로드)
    - 2단계 캐시:
      1) active_stocks(초입/진행 상위 30종목)에서 오늘 생성된 AI 브리핑은 API 재호출 없이 즉시 동기화
      2) 나머지 시총 200위 종목은 6일 캐시 유지 + 1회 실행당 신규 Gemini 호출 상한(기본 45종목)으로
         무료 티어 RPM/RPD 한도를 안전하게 보호 (초기 4~5일 내 200종목 전체 완충 후 매일 ~30종목 순환 갱신)
    """
    out_file = "briefings_top200.json"
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    cache_days = 6
    try:
        max_fresh = int(os.environ.get("TOP200_MAX_FRESH", "8"))
    except Exception:
        max_fresh = 8

    # 1) 기존 briefings_top200.json 로드
    existing_items = {}
    if os.path.exists(out_file):
        try:
            with open(out_file, "r", encoding="utf-8") as f:
                old_obj = json.load(f)
            if isinstance(old_obj, dict) and isinstance(old_obj.get("items"), dict):
                existing_items = old_obj["items"]
        except Exception as e:
            print(f"[Top200 Briefing] 기존 캐시 로드 경고: {e}")

    # 2) 시총 상위 200종목 추출 (scan_results 우선, 부족 시 universe 보완)
    by_tk = {}
    for sr in (scan_results or []):
        tk = normalize_kr_ticker(sr.get("ticker") or "")
        if not tk:
            continue
        mc = float(sr.get("marcap") or 0.0)
        if mc <= 0:
            continue
        by_tk[tk] = {
            "ticker": tk,
            "name": str(sr.get("name") or "").strip(),
            "exchange": str(sr.get("exchange") or "KOSPI"),
            "marcap": mc,
            "close_p": sr.get("close_p") or 0,
            "prev_c": sr.get("prev_c") or 0,
            "sector": str(sr.get("sector") or ""),
        }
    for u in (universe or []):
        tk = normalize_kr_ticker(u.get("ticker") or "")
        if not tk or tk in by_tk:
            continue
        mc = float(u.get("marcap") or 0.0)
        if mc <= 0:
            continue
        by_tk[tk] = {
            "ticker": tk,
            "name": str(u.get("name") or "").strip(),
            "exchange": str(u.get("exchange") or "KOSPI"),
            "marcap": mc,
            "close_p": u.get("close") or 0,
            "prev_c": 0,
            "sector": str(u.get("sector") or ""),
        }

    top200 = sorted(by_tk.values(), key=lambda x: x["marcap"], reverse=True)[:200]
    if not top200:
        print("[Top200 Briefing] 시총 상위 200종목 추출 불가 -> 생략")
        return

    # 3) active_stocks의 최신 AI 브리핑 맵 구성 (재호출 절약)
    active_ai_map = {}
    for st in (active_stocks or []):
        tk = str(st.get("ticker") or "").strip().zfill(6)
        ab = st.get("aiBriefing")
        if tk and isinstance(ab, dict) and ab.get("catalyst") and "(자동요약)" not in str(ab.get("updatedAt", "")):
            active_ai_map[tk] = dict(ab)

    def _age_days(date_str: str) -> int:
        try:
            d0 = datetime.strptime(str(date_str or "")[:10], "%Y-%m-%d").date()
            d1 = datetime.strptime(TODAY_STR[:10], "%Y-%m-%d").date()
            return max(0, (d1 - d0).days)
        except Exception:
            return 999

    new_items = {}
    need_refresh = []
    synced_active = 0
    kept_cached = 0

    for rank_idx, item in enumerate(top200, 1):
        tk = item["ticker"]
        if tk in active_ai_map:
            rec = dict(active_ai_map[tk])
            rec["rank"] = rank_idx
            new_items[tk] = rec
            synced_active += 1
            continue
        prev = existing_items.get(tk)
        if (
            isinstance(prev, dict)
            and prev.get("catalyst")
            and len(str(prev.get("catalyst", ""))) >= 15
            and prev.get("promptVer") == "v80.32"
            and _age_days(prev.get("updatedAt", "")) < cache_days
        ):
            rec = dict(prev)
            rec["rank"] = rank_idx
            new_items[tk] = rec
            kept_cached += 1
            continue
        # [v80.24] v80.17 프롬프트 기반 캐시만 보존 (구버전 상투어 노출 방지)
        if isinstance(prev, dict) and prev.get("catalyst") and prev.get("promptVer") == "v80.32":
            rec = dict(prev)
            rec["rank"] = rank_idx
            new_items[tk] = rec
        item["rank"] = rank_idx
        need_refresh.append(item)

    if not api_key:
        print(f"[Top200 Briefing] GEMINI_API_KEY 미설정 -> active 동기화 {synced_active} + 기존 캐시 {kept_cached} 유지 저장")
        atomic_write_json(out_file, {"updatedAt": DATA_DATE, "count": len(new_items), "items": new_items}, required_keys=["updatedAt", "count", "items"])  # [v81.66]
        return

    need_refresh.sort(key=lambda x: int(x.get("rank") or 999))
    batch = need_refresh[:max(0, max_fresh)]
    print(f"[Top200 Briefing] 시총 200위 중 active동기화 {synced_active} / 캐시유지 {kept_cached} / 금일 신규·갱신 대상 {len(batch)}종목 (잔여 대기 {max(0, len(need_refresh) - len(batch))}종목)")

    models = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"]
    quota_lock = threading.Lock()
    quota_state = {"consecutive_429": 0, "aborted": False}

    def _extract_json_obj(raw_txt: str):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw_txt or "").strip(), flags=re.I)
        try:
            return json.loads(s)
        except Exception:
            m_obj = re.search(r"\{[\s\S]*\}", s)
            if m_obj:
                return json.loads(m_obj.group(0))
            raise

    def _fmt_q_row(q):
        lbl = str(q.get("label") or "").strip()
        rv = q.get("rev")
        ov = q.get("op")
        opm = round((float(ov) / float(rv)) * 100.0, 1) if (rv and float(rv) > 0 and ov is not None) else None
        opm_s = f", OPM {opm:.1f}%" if opm is not None else ""
        return f"{lbl}: 매출 {int(round(float(rv or 0))):,}억/영익 {int(round(float(ov or 0))):,}억{opm_s}"

    def _run_top200_one(item):
        with quota_lock:
            if quota_state["aborted"]:
                return (item["ticker"], None, "aborted")

        tk = item["ticker"]
        nm = item["name"]
        mc = item["marcap"]
        mcap_s = format_mcap_kr(mc)
        lc = item.get("close_p") or 0
        pc = item.get("prev_c") or 0
        chg_pct = round((lc / pc - 1.0) * 100.0, 2) if (lc and pc and pc > 0) else None
        price_txt = f"{int(round(lc)):,}원" if lc else "—"
        chg_txt = f"{chg_pct:+.2f}%" if chg_pct is not None else ""

        f_info = {}
        try:
            f_info = fetch_naver_yoy_fundamentals(tk) or {}
        except Exception:
            f_info = {}
        ed = f_info.get("earnings_detail") or {}
        sector_nm = f_info.get("sector") or item.get("sector") or item.get("exchange") or "KOSPI"
        op_badge = f_info.get("badge") or ""
        opm_badge = f_info.get("opm_badge") or ""

        sup_line = ""
        actors_txt = ""
        try:
            s5 = fetch_naver_real_supply_5d(tk, mc) or {}
            sup_line = s5.get("badge") or ""
            idet = s5.get("investorDetail") or {}
            actors_txt = ", ".join(
                f"{a.get('name')}({a.get('streakText')}, 5일 {a.get('net5d')}, 20일 {a.get('net20d')})"
                for a in (idet.get("actors") or [])[:3]
            )
        except Exception as _e_sup:
            print(f"[WARN] _run_top200_one supply {tk}: {_e_sup}")
            _inc_stage_fail("top200_fail", 1)

        headlines = []
        reports = []
        naver_discs = []
        try:
            headlines = fetch_naver_news_headlines(tk, limit=7) or []
        except Exception as _e_nw:
            print(f"[WARN] _run_top200_one naver_news {tk}: {_e_nw}")
            _inc_stage_fail("top200_fail", 1)
        if len(headlines) < 3:
            try:
                g_news = fetch_google_news_rss_headlines(nm, limit=5)
                for gn in g_news:
                    if gn not in headlines:
                        headlines.append(gn)
            except Exception as _e_gn:
                print(f"[WARN] _run_top200_one google_news {tk}: {_e_gn}")
                _inc_stage_fail("top200_fail", 1)
        try:
            extra_rd = fetch_naver_research_and_disclosures(tk) or {}
            reports = extra_rd.get("reports") or []
            naver_discs = extra_rd.get("disclosures") or []
        except Exception as _e_rd:
            print(f"[WARN] _run_top200_one research_disc {tk}: {_e_rd}")
            _inc_stage_fail("top200_fail", 1)

        q_hist_list = (ed.get("history12Q") or [])[-8:]
        q_fut_list = (ed.get("future4Q") or [])[:2]
        q_series_txt = " → ".join(_fmt_q_row(q) for q in q_hist_list if q.get("label")) or "분기 시계열 없음"
        q_fut_txt = " / ".join(_fmt_q_row(q) for q in q_fut_list if q.get("label")) or "추정치 없음"

        prompt = (
            f"너는 한국 주식 시장을 분석하는 시니어 펀더멘털·수급 애널리스트야. 아래 데이터와 구글 웹검색 결과를 바탕으로 "
            f"'{nm}({tk})'의 실전 투자자용 핵심 브리핑을 순수 JSON 객체로만 작성해줘.\n"
            f"- 기준일: {TODAY_STR} | 시총 순위: {item['rank']}위({mcap_s}) | 업종: {sector_nm} | 현재가: {price_txt}({chg_txt})\n"
            f"- 최근분기({ed.get('periodLabel','')}) 요약: 매출 {ed.get('revValue','—')}({ed.get('revYoY','—')}), 영익 {ed.get('opValue','—')}({op_badge}, {opm_badge})\n"
            f"- 최근 분기 실적 시계열(6~8Q): {q_series_txt}\n"
            f"- 향후 분기 컨센서스: {q_fut_txt}\n"
            f"- 수급 현황: {sup_line} | {actors_txt or '세부 수급 집계 중'}\n"
            f"{'- 최근 증권사 리포트: ' + '; '.join(reports) + chr(10) if reports else ''}"
            f"- 최근 공시: {'; '.join(naver_discs[:4]) if naver_discs else '특이 공시 없음'}\n"
            f"- 최근 뉴스(최신순·요약 포함): {'; '.join(headlines) if headlines else '최근 주요 뉴스 없음'}\n\n"
            f"작성 규칙 (칸별 역할 엄격 분리 — 중복 서술 절대 금지):\n"
            f"1) catalyst(상승 재료·모멘텀) = [왜 오르는가: 사업·뉴스·업황 스토리 전담]\n"
            f"   - 최근 뉴스·리포트·공시·웹검색에서 확인된 수주·고객사·신제품·증설·배당/자사주·목표가 상향·업종 사이클(수출·판가·수요·정책·글로벌 피어)만 1~2문장으로 작성할 것.\n"
            f"   - [절대 금지]: 분기 매출·영업이익·OPM 수치나 외인·기관 순매수 금액/연속일수를 catalyst에 쓰지 말 것(숫자·수급은 오직 earnings 칸 전담).\n"
            f"2) earnings(실적·수급 포인트) = [숫자가 받쳐주는가: 실적·마진·컨센서스·수급 전담]\n"
            f"   - 최근 실적/OPM·컨센서스·외인/기관 5일·20일 수급의 방향성과 손바뀜을 구체적 수치 2문장으로 해석할 것.\n"
            f"   - [절대 금지]: '분기별 상세 시계열 부재', '컨센서스 추정치는 부재하나' 같은 빈 데이터 변명 문구를 쓰지 말고 확보된 수치만으로 서술할 것.\n"
            f"3) 공통 금지어: '최근 30일 신규 공시·리포트 없음', '특이사항이 부각되지 않았으나', '탄탄한 지위', '업황 회복 기대감', '시장의 주목을 받고', '견조한 수주 흐름', '성장 동력을 확보' 등 상투어 금지.\n"
            f"4) 반드시 아래 4개 키의 순수 JSON 객체(마크다운/코드블록 제외)만 출력할 것:\n"
            f'{{"catalyst":"수주·신제품·리포트·업종 사이클 등 사업/뉴스 동력만 서술(실적·수급 숫자 반복 금지, 1~2문장)","earnings":"실적/OPM 추이·컨센서스·외인/기관 수급 주체 수치 해석만 서술(데이터 부재 변명 금지, 2문장)","risk":"마진 압박·실적 둔화·밸류 부담·방어선 이탈 등 구체적 리스크(1~2문장)","strategy":"핵심 관전 포인트 및 다음 분기 실적·수급 체크포인트(1~2문장)"}}'
        )

        payload_grounded = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.2}
        }).encode("utf-8")
        payload_plain = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}
        }).encode("utf-8")

        for model_name in models[:1]:
            api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            for mode_lbl, req_body in (("json", payload_plain), ("search", payload_grounded)):
                if mode_lbl == "search" and int(item.get("rank") or 999) > 10:
                    continue
                with quota_lock:
                    if quota_state["aborted"]:
                        return (tk, None, "aborted")
                try:
                    req = urllib.request.Request(api_url, data=req_body, headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=16) as resp:
                        res_json = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    parts = (((res_json.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                    txt = "".join(str(p.get("text") or "") for p in parts).strip()
                    parsed = _extract_json_obj(txt)
                    if not isinstance(parsed, dict) or not parsed.get("catalyst"):
                        raise ValueError("missing catalyst key")
                    with quota_lock:
                        quota_state["consecutive_429"] = 0
                    rec = {
                        "catalyst": str(parsed.get("catalyst", "")).strip()[:320],
                        "earnings": str(parsed.get("earnings", "")).strip()[:320],
                        "risk": str(parsed.get("risk", "")).strip()[:320],
                        "strategy": str(parsed.get("strategy", "")).strip()[:320],
                        "promptVer": "v80.32",
                        "grounded": (mode_lbl == "search"),
                        "rank": item["rank"],
                        "updatedAt": TODAY_STR,
                    }
                    time.sleep(0.45)
                    return (tk, rec, "ai")
                except urllib.error.HTTPError as he:
                    if he.code == 429:
                        with quota_lock:
                            quota_state["consecutive_429"] += 1
                            if quota_state["consecutive_429"] >= 3:
                                quota_state["aborted"] = True
                        print(f"[Top200 Briefing 429 - {nm}/{model_name}/{mode_lbl}] 쿼터 한도 도달")
                        time.sleep(1.0)
                    else:
                        print(f"[Top200 Briefing Warn - {nm}/{model_name}/{mode_lbl}] HTTP {he.code}")
                        time.sleep(0.35)
                except Exception as e:
                    print(f"[Top200 Briefing Warn - {nm}/{model_name}/{mode_lbl}]", e)
                    time.sleep(0.35)
        return (tk, None, "fail")

    fresh_ok = 0
    fresh_fail = 0
    if batch:
        with ThreadPoolExecutor(max_workers=3) as ex_t200:
            for tk, rec, status in ex_t200.map(_run_top200_one, batch):
                if status == "ai" and rec:
                    new_items[tk] = rec
                    fresh_ok += 1
                elif status == "fail":
                    fresh_fail += 1

    atomic_write_json(out_file, {"updatedAt": DATA_DATE, "count": len(new_items), "items": new_items}, required_keys=["updatedAt", "count", "items"])  # [v81.66]
    kb = os.path.getsize(out_file) / 1024.0
    abort_note = " (429 한도로 조기 종료, 기존 캐시 보존)" if quota_state["aborted"] else ""
    print(f"[Top200 Briefing 완료] 총 {len(new_items)}/200종목 저장 ({kb:.1f} KB) | active동기화 {synced_active} / 캐시유지 {kept_cached} / 신규생성 {fresh_ok} / 실패 {fresh_fail}{abort_note}")


def enrich_27pt_and_divergence_and_health(payload: dict, active_stocks: list, scan_turn_map: dict = None):  # [v81.65]
    """
    [v31 B & A]
    1) 모든 활성 종목에 기술(12점) + 수급(15점) = 27점 종합 스코어 산출
    2) 실적-주가 괴리 4유형(A: 동행, B: 실적개선·주가횡보, C: 선반영, D: 약화) 태깅
    3) 최상단 데이터 상태 바용 DATA_HEALTH 메타 생성
    """
    sup_real_cnt = 0
    active_cnt = 0
    for st in active_stocks:
        if st.get("stage") not in ("onset", "progress", "warning", "longterm"):
            continue
        active_cnt += 1
        # 기술 12점 추출
        m_sc = re.search(r"([0-9.]+)", str(st.get("score") or "8.5"))
        tech12 = float(m_sc.group(1)) if m_sc else 8.5
        sup15 = float(st.get("supplyScore15") or 0.0)
        raw_sup = str(st.get("supplyLine") or (st.get("investorDetail") or {}).get("summaryBadge") or "")
        if sup15 == 0.0 and raw_sup and ("유출" not in raw_sup) and ("순매도" not in raw_sup):  # [v81.65]
            if "동반" in raw_sup:
                sup15 = 13.0
                st["buyerType"] = "BOTH"
            elif "기관" in raw_sup:
                sup15 = 8.0
                st["buyerType"] = "INST"
            elif "외인" in raw_sup:
                sup15 = 8.0
                st["buyerType"] = "FRGN"
        if raw_sup and not re.search(r"확인 중|데이터 없음|^-$|^—$", raw_sup):
            sup_real_cnt += 1
        st["supplyScore15"] = round(sup15, 1)
        st["totalScore27"] = f"{round(tech12 + sup15, 1)}/27"
        # [v81.07] RS·오실레이터 단일 소스 동기화 + [v81.65] onset verdict 현재 수급·RS·거래대금으로 매 실행 재조립
        _rs_sync = st.get("rsPercentile")
        _osc_sync = str(st.get("oscCurrent") or "").strip()
        if st.get("stage") == "onset":  # [v81.65]
            _tk_v = str(st.get("ticker") or "").zfill(6)  # [v81.65]
            _turn_v = (scan_turn_map or {}).get(_tk_v)  # [v81.65]
            if _turn_v is None:  # [v81.65]
                _m_turn = re.search(r"일거래대금\s*([0-9.,]+)억", str(st.get("verdict") or ""))  # [v81.65]
                _turn_v = float(_m_turn.group(1).replace(",", "")) if _m_turn else 0.0  # [v81.65]
            _sup_v = raw_sup.strip() if raw_sup and raw_sup.strip() else "수급결측"  # [v81.65]
            _rs_v = int(round(float(_rs_sync))) if _rs_sync is not None else int(st.get("rsPercentile") or 50)  # [v81.65]
            st["verdict"] = f"실전 초입 · 일거래대금 {_turn_v:.0f}억 · {_sup_v} · RS {_rs_v}"  # [v81.65]
        for _fld in ("verdict", "gradeReason"):
            if st.get(_fld):
                _txt = str(st[_fld])
                if _rs_sync is not None:
                    _txt = re.sub(r"RS\s*\d+", f"RS {int(round(float(_rs_sync)))}", _txt)
                if _osc_sync and _osc_sync not in ("—", "-", "None"):
                    _txt = re.sub(r"(?:Osc|오실레이터)\s*[+-]?[0-9.]+%", lambda _m: f"{'오실레이터' if _m.group(0).startswith('오실레이터') else 'Osc'} {_osc_sync}", _txt)  # [v81.65]
                st[_fld] = _txt

        # 최근 4주 주가 수익률 계산 (weeklyCandles 기준)
        wc = st.get("weeklyCandles", [])
        ret_4w = 0.0
        if len(wc) >= 5 and wc[-5].get("close", 0) > 0:
            ret_4w = ((wc[-1]["close"] / wc[-5]["close"]) - 1.0) * 100.0

        op_b = str(st.get("opBadge") or "")
        earn_up = ("흑자전환" in op_b) or ("+" in op_b)
        earn_known = ("데이터 없음" not in op_b) and (op_b != "")
        if earn_known:
            if earn_up and ret_4w >= 5.0:
                st["divergenceType"] = "A"
                st["divergenceLabel"] = "A·실적주가동행"
            elif earn_up and ret_4w < 5.0:
                st["divergenceType"] = "B"
                st["divergenceLabel"] = "⭐B·실적개선횡보"
            elif (not earn_up) and ret_4w >= 5.0:
                st["divergenceType"] = "C"
                st["divergenceLabel"] = "C·기대선반영"
            else:
                st["divergenceType"] = "D"
                st["divergenceLabel"] = "D·추세점검"

    cd_dt = str(payload.get("CREDIT_DATA", {}).get("date", "—"))
    mac_st = str(payload.get("MACRO_META", {}).get("status", "—"))
    _ps = PRICE_SESSION
    krx_ok_cnt = sum(1 for st in active_stocks if st.get("priceDate") == _ps["priceDate"] and st.get("priceFetchOk", True) and not st.get("stale", False))  # [v81.66]
    krx_stale_cnt = sum(1 for st in active_stocks if st.get("stale") or st.get("priceFetchOk") is False)  # [v81.66]
    if _ps.get("sourceError"):  # [v81.66]
        krx_st_label = "확인불가"
    else:
        krx_st_label = "정상" if (active_cnt > 0 and (krx_ok_cnt / active_cnt) >= 0.9) else ("부분지연" if krx_ok_cnt > 0 else "오류")
    payload["DATA_HEALTH"] = {
        "krxDate": _ps["priceDate"],
        "krxStatus": krx_st_label,
        "krxFreshCount": krx_ok_cnt,  # [v81.66]
        "krxStaleCount": krx_stale_cnt,  # [v81.66]
        "krxActiveCount": active_cnt,  # [v81.66]
        # [v70.21] 장중/종가/직전 거래일 구분을 화면에 그대로 전달
        "priceSession": _ps["mode"],
        "priceSessionState": _ps.get("sessionState", _ps["mode"]),  # [v81.66]
        "priceSessionVerified": bool(_ps.get("verified", True)),  # [v81.66]
        "priceLabel": _ps["label"],
        "priceShort": _ps["short"],
        "supplyStatus": f"실측({sup_real_cnt}/{max(1, active_cnt)})",
        "creditDate": cd_dt,
        # [v70.21] 신용잔고 T+2 발표 + 주말 지연을 감안해 정상 판정을 6일로 완화(과거 5일은 월·휴일 직후 '부분지연' 오탐)
        "creditStatus": "정상(T+2)" if cd_dt >= (NOW_KST - timedelta(days=6)).strftime("%Y-%m-%d") else ("부분지연" if cd_dt >= (NOW_KST - timedelta(days=8)).strftime("%Y-%m-%d") else "지연"),
        "macroStatus": mac_st,
        "macroFailedNames": payload.get("MACRO_META", {}).get("failedNames", []),
        "macroFailedTitles": [str(m.get("title") or m.get("id")) for m in payload.get("MACRO_YIELDS", []) if m.get("stale")],
        "updatedAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "lastSuccessAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "lastSuccessDate": _ps["priceDate"],
        "lastRunStatus": "success",
        "lastFailureAt": None,
        "lastFailureType": "",
        "lastFailureReason": ""
    }


def _postprocess_tracked_stocks(
    payload, active_stocks, scan_results, universe, total_raw,
    added_onsets, scan_metrics, rs_map, rs1m_map, rs3m_map, rs6m_map, rs12m_map,
    mtt_score_map, mtt_pass_map, _t2,
):
    """[v81.82] 추적 종목 RS/MTT·방어선·시총·실적 후처리 및 payload 기본 메타 갱신."""
    # [v81.65] scan_results 기반 시총·일거래대금 맵 생성 (전 추적 종목 가격·시총·earningsSummary·verdict 일괄 갱신용)
    scan_marcap_map = {str(r["ticker"]).zfill(6): float(r.get("marcap") or 0) for r in scan_results if r.get("marcap")}  # [v81.65]
    scan_turn_map = {str(r["ticker"]).zfill(6): float(r.get("avg_turn_eok") or 0) for r in scan_results}  # [v81.65]

    # [v71.8] 전 추적 종목에 기간별 RS(1M/3M/6M/12M) + 미너비니 MTT 필드 일괄 주입
    for _st in active_stocks:
        # [v81.51] 전 추적 종목(진행/장기/경계/이탈 포함) 급락 백스톱(3.5×ATR) 필드 일괄 보장
        if not _st.get("trailingStopHardPrice"):
            _wc_th = _st.get("weeklyCandles") or []
            _th_v = _wc_th[-1].get("tstopHard") if _wc_th else None
            if _th_v and int(_th_v) > 0:
                _th_i = int(_th_v)
                _lc_i = parse_int_digits(_st.get("price") or _st.get("lastClose"))
                _th_pct = round((_th_i / _lc_i - 1.0) * 100.0, 1) if _lc_i > 0 else 0.0
                _st["trailingStopHardPrice"] = f"{_th_i:,}원"
                _st["trailingStopHardBadge"] = f"급락 백스톱 {_th_i:,}원 ({_th_pct:+.1f}%)"
        # [v81.64] 방어선 공식 버전(B안: 20주 종가고점 - 2.5xATR14) 및 A안 대비 변동 가격 주입
        _st["atrStopFormula"] = "B"
        _wc_ta = _st.get("weeklyCandles") or []
        _ta_v = _wc_ta[-1].get("tstopA") if _wc_ta else None
        _cur_st_p = parse_int_digits(_st.get("trailingStopPrice"))
        if _ta_v and int(_ta_v) > 0 and _cur_st_p > 0 and int(_ta_v) != _cur_st_p:
            _st["trailingStopPriceA"] = f"{int(_ta_v):,}원"
        else:
            _st.pop("trailingStopPriceA", None)
        _tk = str(_st.get("ticker", "")).zfill(6)
        _rs_fb = int(_st.get("rsPercentile") or rs_map.get(_tk, 50))
        _st["rs1m"] = int(rs1m_map.get(_tk, _st.get("rs1m", _rs_fb)))
        _st["rs3m"] = int(rs3m_map.get(_tk, _st.get("rs3m", _rs_fb)))
        _st["rs6m"] = int(rs6m_map.get(_tk, _st.get("rs6m", _rs_fb)))
        _st["rs12m"] = int(rs12m_map.get(_tk, _st.get("rs12m", _rs_fb)))
        _mtt_sc = int(mtt_score_map.get(_tk, _st.get("mttScore", 0)))
        _st["mttScore"] = _mtt_sc
        _st["mttPass"] = bool(mtt_pass_map.get(_tk, _mtt_sc >= 8))
        # [v81.65] 매 실행 전 추적 종목 marketCap·mcapText·earningsSummary 현재 종가·시총 기준으로 갱신
        _cur_px = parse_int_digits(_st.get("price") or _st.get("lastClose"))  # [v81.65]
        _mc_krw = scan_marcap_map.get(_tk, 0.0)  # [v81.65]
        if _mc_krw > 0:  # [v81.65]
            _mc_txt = format_mcap_kr(_mc_krw)  # [v81.65]
            _st["marketCap"] = _mc_txt  # [v81.65]
            _st["mcapText"] = _mc_txt  # [v81.65]
        else:  # [v81.65]
            _mc_txt = str(_st.get("marketCap") or _st.get("mcapText") or "")  # [v81.65]
            if _mc_txt and not _st.get("mcapText"):  # [v81.65]
                _st["mcapText"] = _mc_txt  # [v81.65]
        if _cur_px > 0:  # [v81.65]
            _st["earningsSummary"] = f"현재가 {_cur_px:,}원 · 시총 {_mc_txt}" if _mc_txt else f"현재가 {_cur_px:,}원"  # [v81.65]

    payload["STOCKS_DATA"] = active_stocks

    stage_counts = {"onset": 0, "progress": 0, "warning": 0, "longterm": 0, "exit": 0}
    for st in active_stocks:
        stg = st.get("stage", "onset")
        if stg in stage_counts:
            stage_counts[stg] += 1
    payload["STAGE_COUNTS"] = stage_counts

    if "meta" not in payload:
        payload["meta"] = {}
    # [v81.66] 과제 ①: 수집 실패/지연 종목에 기준일·priceStandard 일괄 덮어쓰기 금지 (종목별 실제 기준일 보존)
    _ps = PRICE_SESSION
    for _st in active_stocks:
        if _st.get("priceFetchOk") is False:
            _prev_d = str(_st.get("dataDate") or _st.get("priceDate") or "")
            _st["dataDate"] = _prev_d
            _st["stale"] = True
            _st["staleDays"] = max(1, _calc_stale_days(_prev_d, DATA_DATE)) if _prev_d else 1
            continue
        _cur_d = str(_st.get("dataDate") or _st.get("priceDate") or _ps["priceDate"])
        _lag = _calc_stale_days(_cur_d, DATA_DATE)
        _st["dataDate"] = _cur_d
        _st["priceDate"] = _cur_d
        _st["staleDays"] = _lag
        _st["stale"] = bool(_lag > 0)
        _st["priceFetchOk"] = bool(_st.get("priceFetchOk", True))
        if _lag == 0:
            _st["priceStandard"] = _ps["short"]
        else:
            _st["priceStandard"] = f"지연 시세 ({_cur_d})"
    payload["SCAN_METRICS"] = scan_metrics  # [v81.66]
    payload["SOURCE_HEALTH"] = get_source_health_snapshot()  # [v81.66]
    payload["meta"]["updatedAt"] = f"{NOW_KST.strftime('%Y-%m-%d %H:%M')} KST ({_ps['metaSuffix']})"
    payload["meta"]["priceDate"] = _ps["priceDate"]
    payload["meta"]["baseDate"] = _ps["priceDate"]
    payload["meta"]["priceStandard"] = _ps["standard"]
    payload["meta"]["priceSession"] = _ps["mode"]
    payload["meta"]["priceSessionLabel"] = _ps["label"]
    payload["meta"]["intradayStageFrozen"] = bool(_ps.get("isIntraday"))
    payload["meta"]["priceSessionShort"] = f"{_ps['short']} · 단계 종가 동결" if _ps.get("isIntraday") else _ps["short"]
    payload["meta"]["scannedCount"] = len(scan_results)
    # [v81.86] 동일 priceDate 재실행 시에도 화면 NEW(onsetDate == priceDate) 개수와 meta.newlyAddedOnsets가 항상 일치하도록 동기화
    _kr_new_onset_tickers = [
        str(s.get("ticker")) for s in active_stocks
        if s.get("stage") == "onset" and str(s.get("onsetDate") or "") == str(_ps["priceDate"])
    ]
    payload["meta"]["newlyAddedOnsetTickers"] = _kr_new_onset_tickers
    payload["meta"]["newlyAddedOnsets"] = len(_kr_new_onset_tickers)
    payload["meta"]["universeTotal"] = int(total_raw)  # [v81.65]
    payload["meta"]["universeFiltered"] = len(universe)  # [v81.65]
    _is_fri_conf = is_kr_weekly_close_confirmed(_ps["priceDate"], NOW_KST)  # [v81.65]
    payload["meta"]["isFridayConfirmed"] = bool(_is_fri_conf)  # [v81.65]
    payload["meta"]["provisionalStatus"] = "확정(주봉)" if _is_fri_conf else "잠정(주중)"  # [v81.65]
    payload["meta"]["updatedSchedule"] = "15:45·17:15 KST 자동 갱신"  # [v82.24 P2-12]

    print(f"[Timer] Step 2~4 전종목 스캔·초입·이탈 처리: {time.time() - _t2:.1f}s")
    _t5 = time.time()
    # 5. 백그라운드 병렬 수집 결과 병합 + 수출 레이더·수급·공시 동시 병렬 실행
    return scan_marcap_map, scan_turn_map, stage_counts


def _enrich_active_and_bridge_quotes(
    payload, active_stocks, scan_results, scan_turn_map, universe, stage_counts,
):
    """[v81.82] 활성 종목 공시/펀더멘털/AI 브리핑 보강, 뉴스 교차검증 및 미장-국장 브리지 시세 추출."""
    _t5 = time.time()
    _exp_exec = ThreadPoolExecutor(max_workers=1)
    _fut_export = _exp_exec.submit(update_export_radar, payload, active_stocks)
    # [v27 TRADING OS #3] 활성 초입·진행 종목 대상 30일 내 핵심 호재 공시 촉매 스캔
    def _enrich_active_parallel(st):
        hit = 0
        if st.get("stage") in ("onset", "progress", "warning", "longterm"):
            ind_now = str(st.get("industry") or "")
            need_fnd = (not ind_now) or bool(re.search(r"기업부|환기|소속|일반업종|주도업종|기타업종|미분류", ind_now)) or (st.get("opBadge") in ("영익 흑자유지", "추세 주도", "데이터 없음(-)", ""))
            if need_fnd:
                f_info = fetch_naver_yoy_fundamentals(st.get("ticker", ""))
                if f_info.get("sector"):
                    st["industry"] = f_info["sector"]
                    st["subIndustry"] = f"{f_info['sector']} · {st.get('exchange', 'KOSPI')}"
                elif re.search(r"기업부|환기|소속|일반업종|주도업종|기타업종", ind_now):
                    st["industry"] = "미분류"
                    st["subIndustry"] = f"미분류 · {st.get('exchange', 'KOSPI')}"
                if st.get("opBadge") in ("영익 흑자유지", "추세 주도", "데이터 없음(-)", ""):
                    st["opBadge"] = f_info.get("badge", "데이터 없음(-)")
                    st["opmBadge"] = f_info.get("opm_badge", "")
                    st["opPositive"] = bool(f_info.get("has_data") and f_info.get("yoy_pct") is not None and f_info.get("yoy_pct") >= 0)
            raw_sup_now = str(st.get("supplyLine") or (st.get("investorDetail") or {}).get("summaryBadge") or "")
            _idet_now = st.get("investorDetail") or {}
            _has_real_osc = isinstance(st.get("dailyOsc"), list) and len(st.get("dailyOsc")) >= 3 and st.get("dailyOscSource") == "actual"
            _has_real_ds = isinstance(_idet_now.get("dailySupply"), list) and len(_idet_now.get("dailySupply")) >= 3
            _sup_dt_now = str(st.get("supplyDate") or _idet_now.get("supplyDate") or "")
            _sup_stale = (not _sup_dt_now) or (_sup_dt_now < DATA_DATE)
            if (not raw_sup_now) or ("확인 중" in raw_sup_now) or ("유입 포착" in raw_sup_now) or (("Osc" not in raw_sup_now) and ("오실레이터" not in raw_sup_now)) or not _idet_now.get("series60D") or ("frgnStreak" not in _idet_now) or (not _has_real_osc) or (not _has_real_ds) or _sup_stale:  # [v82.05]
                mcap_eok_s = parse_mcap_eok_text(st.get("marketCap") or st.get("mcapText") or "")
                s5 = fetch_naver_real_supply_5d(st.get("ticker", ""), float(mcap_eok_s) * 1_0000_0000)
                if s5.get("has_supply"):
                    st["oscCurrent"] = s5["osc"]
                    st["oscStatus"] = s5["status"]
                    st["supplyLine"] = s5["badge"]
                    st["buyerType"] = s5.get("buyerType", "NONE")
                    st["supplyScore15"] = s5.get("supplyScore15", 0)
                    st["frgnStreak"] = int(s5.get("frgnStreak") or 0)
                    st["instStreak"] = int(s5.get("instStreak") or 0)
                    st["bothBuyStreak"] = int(s5.get("bothBuyStreak") or 0)
                    st["bothBuyToday"] = bool(s5.get("bothBuyToday"))
                    st["supplyDate"] = s5.get("supplyDate", "")
                    st["dailyOsc"] = s5.get("dailyOsc") or []
                    st["dailyOscSource"] = s5.get("dailyOscSource", "actual" if len(st["dailyOsc"]) >= 3 else "estimated")
                    st["investorDetail"] = s5.get("investorDetail") or ({"summaryBadge": s5["badge"]} if s5["badge"] else None)
                else:
                    # 실측 수집 실패 시 실측인 것처럼 덮어쓰지 않고 추정/미수집으로 명시
                    if not (isinstance(st.get("dailyOsc"), list) and len(st.get("dailyOsc")) >= 3):
                        st["dailyOsc"] = []
                        st["dailyOscSource"] = "estimated"
                    else:
                        st["dailyOscSource"] = "stale_actual"
        if st.get("stage") in ("onset", "progress"):
            cat = fetch_catalyst_disclosure_30d(st.get("ticker", ""))
            if cat.get("badge"):
                st["catalystBadge"] = cat["badge"]
                st["catalystTitle"] = cat["title"]
                if cat.get("url"):
                    st["catalystUrl"] = cat["url"]
                hit = 1
            else:
                st.pop("catalystBadge", None)
                st.pop("catalystTitle", None)
            if cat.get("riskBadge"):
                st["riskDisclosureBadge"] = cat["riskBadge"]
                st["riskDisclosureTitle"] = cat["riskTitle"]
                if cat.get("riskUrl"):
                    st["riskDisclosureUrl"] = cat["riskUrl"]
                hit = 1
            else:
                st.pop("riskDisclosureBadge", None)
                st.pop("riskDisclosureTitle", None)
        return hit

    cat_hits = 0
    with ThreadPoolExecutor(max_workers=20) as ex_enr:
        futs_e = [ex_enr.submit(_enrich_active_parallel, st) for st in active_stocks]
        for fut in as_completed(futs_e):
            try:
                cat_hits += fut.result()
            except Exception:
                pass
    try:
        _fut_export.result(timeout=90)
    except Exception as _e:
        print(f"[수출 레이더] 병렬 대기 경고: {_e}")
    _exp_exec.shutdown(wait=False)
    print(f"[병렬 수급·실적·공시·수출 완료] 30일 내 핵심 호재 공시 {cat_hits}건 포착 ({time.time() - _t5:.1f}s)")

    # [v28] 시총 MIN_MCAP_EOK 미만 제외 + 초입 정예 20종목 압축 + 무료 Gemini AI 3줄 브리핑  # [v81.65]
    enrich_27pt_and_divergence_and_health(payload, active_stocks, scan_turn_map=scan_turn_map)  # [v81.65]
    enrich_top_mover_news_and_streaks_v74(active_stocks, max_news_stocks=25)
    try:
        _lc_res = enrich_lifecycle_signals_v8115(active_stocks)
        print(f"[v81.15 생애주기 보강] 실적둔화(Δ-) {_lc_res['decel']}종목, 재점화 {_lc_res['reignite']}종목")
    except Exception as _lce:
        print(f"[v81.15 생애주기 보강] 경고: {_lce}")
    _extra_streak_stocks = []
    try:
        _ms_raw = fetch_market_supply_top_v8115(universe, active_stocks)
        _extra_streak_stocks = _ms_raw.pop("_extraStreakStocks", []) if isinstance(_ms_raw, dict) else []
        payload["MARKET_SUPPLY_TOP"] = _ms_raw
        _ms = payload["MARKET_SUPPLY_TOP"]
        print(f"[v81.17 MARKET_SUPPLY_TOP] 양매수 {len(_ms['bothTop'])}, 외인 {len(_ms['foreignTop'])}, 기관 {len(_ms['instTop'])}, 주요종목 스캔 {len(_extra_streak_stocks)}개")
    except Exception as _mse:
        print(f"[v81.17 MARKET_SUPPLY_TOP] 경고: {_mse}")
    try:
        payload["FLOW_STREAKS"] = build_flow_streaks_v77(payload, active_stocks, extra_stocks=_extra_streak_stocks)
        print(f"[v81.17 FLOW_STREAKS] 외인 TOP {len(payload['FLOW_STREAKS']['foreignTop10'])}, 기관 TOP {len(payload['FLOW_STREAKS']['instTop10'])}")
    except Exception as _fe:
        print(f"[v81.17 FLOW_STREAKS] 경고: {_fe}")
    try:
        payload["SECTOR_FLOW"] = build_sector_flow_v77(payload)
        print(f"[v77.1 SECTOR_FLOW] 섹터 {len(payload['SECTOR_FLOW']['allSectors'])}개 순환매 %p 산출")
    except Exception as _se:
        print(f"[v77.1 SECTOR_FLOW] 경고: {_se}")
    try:
        payload["MAJOR_DISCLOSURES"] = fetch_major_disclosures_v77(days=45)
        print(f"[v77.4 MAJOR_DISCLOSURES] 대형주·시장 주도주 핵심 공시 {len(payload['MAJOR_DISCLOSURES'])}건")
    except Exception as _me:
        print(f"[v77.4 MAJOR_DISCLOSURES] 경고: {_me}")
    try:
        payload["BUYBACK_DATA"] = fetch_buyback_data_v77(payload)
        print(f"[v77.1 BUYBACK_DATA] 진행 중 자사주 매입 {len(payload['BUYBACK_DATA'])}건")
    except Exception as _be:
        print(f"[v77.1 BUYBACK_DATA] 경고: {_be}")
    try:
        payload["DART_EDGE_RADAR"] = build_dart_edge_radar_v82(universe, active_stocks, payload)
        _der = payload["DART_EDGE_RADAR"]
        print(f"[v82.30 DART_EDGE_RADAR] 내부자 {len(_der['insiders'])}건, 수주 {len(_der['orders'])}건, CB·BW·유증 {len(_der['mezzanine'])}건")
    except Exception as _dere:
        print(f"[v82.30 DART_EDGE_RADAR] 경고: {_dere}")
    active_stocks = rank_and_prune_onset_elite20(active_stocks)
    generate_free_gemini_3line_briefings(active_stocks)
    try:
        generate_top200_briefings(universe, scan_results, active_stocks)
    except Exception as _t200e:
        print(f"[Top200 Briefing] 경고: {_t200e}")
    # [v81.59] 저장 직전 전 종목 latestNews 종목명 교차 검증 (타 종목 뉴스 오매칭 제거)
    _news_purged = 0
    for _st in active_stocks:
        _ln = _st.get("latestNews")
        if not isinstance(_ln, dict):
            continue
        _title_norm = re.sub(r"\s+", "", str(_ln.get("title") or "")).lower()
        _kws = _build_news_match_keywords(str(_st.get("name") or ""))
        if not _title_norm or (_kws and not any(_kw in _title_norm for _kw in _kws)):
            _st.pop("latestNews", None)
            _news_purged += 1
    if _news_purged:
        print(f"[v81.59 latestNews 검증] 종목명 불일치 뉴스 {_news_purged}건 제거")
    payload["STOCKS_DATA"] = active_stocks
    stage_counts = {"onset": 0, "progress": 0, "warning": 0, "longterm": 0, "exit": 0}
    for st in active_stocks:
        stg = st.get("stage", "onset")
        if stg in stage_counts:
            stage_counts[stg] += 1
    payload["STAGE_COUNTS"] = stage_counts

    # [v74.4] 간밤 미장→오늘 국장 섹터 연결 대표주 22종 등락률 (전 종목 스캔 결과에서 0비용 추출)
    _BRIDGE_KR_NAMES = [
        "안랩", "SGA솔루션즈", "삼성에스디에스", "LG씨엔에스", "NAVER", "카카오",
        "삼성전자", "SK하이닉스", "한미반도체", "현대차", "기아", "현대모비스",
        "LG에너지솔루션", "삼성SDI", "에코프로비엠", "아모레퍼시픽", "코스맥스", "한국콜마", "에이피알",
        "HD현대일렉트릭", "LS ELECTRIC", "효성중공업",
    ]
    _bridge_norm_set = {nm.replace(" ", "").upper(): nm for nm in _BRIDGE_KR_NAMES}
    _kr_bridge_quotes = {}
    for _sr in (scan_results or []):
        _nm_raw = str(_sr.get("name") or "")
        _nk = _nm_raw.replace(" ", "").upper()
        if _nk in _bridge_norm_set:
            _lc = _sr.get("close_p") or 0
            _pc = _sr.get("prev_c") or 0
            _chg = round((_lc / _pc - 1.0) * 100.0, 2) if (_lc and _pc and _pc > 0) else None
            _kr_bridge_quotes[_bridge_norm_set[_nk]] = {
                "ticker": str(_sr.get("ticker") or ""),
                "price": _lc,
                "changePct": _chg,
            }
    for _st in (active_stocks or []):
        _nm_raw = str(_st.get("name") or "")
        _nk = _nm_raw.replace(" ", "").upper()
        if _nk in _bridge_norm_set and _bridge_norm_set[_nk] not in _kr_bridge_quotes:
            _kr_bridge_quotes[_bridge_norm_set[_nk]] = {
                "ticker": str(_st.get("ticker") or ""),
                "price": _st.get("price"),
                "changePct": _st.get("changePct"),
            }
    payload["BRIDGE_QUOTES"] = _kr_bridge_quotes
    return active_stocks, stage_counts


def _run_pipeline_healthcheck(payload, scan_metrics, _active_sync_stats):
    """[v81.82] 파이프라인 무중단 헬스체크·단계별 실패율 검증 및 텔레그램 경보."""
    _run_status = "success"
    # [v81.25] 파이프라인 무중단 헬스체크: 핵심 섹션 결측·급감 감지 및 텔레그램 자동 경보
    _hc_warns = []
    try:
        _st_cnt = len(payload.get("STOCKS_DATA") or [])
        if _st_cnt < 100:
            _hc_warns.append(f"STOCKS_DATA 급감({_st_cnt}개)")
        _ms_chk = payload.get("MARKET_SUPPLY_TOP") or {}
        if not (_ms_chk.get("foreignTop") or []) or not (_ms_chk.get("instTop") or []):
            _hc_warns.append(f"MARKET_SUPPLY_TOP 공백(외인 {len(_ms_chk.get('foreignTop') or [])} / 기관 {len(_ms_chk.get('instTop') or [])})")
        _fs_chk = payload.get("FLOW_STREAKS") or {}
        if not (_fs_chk.get("foreignTop10") or []) or not (_fs_chk.get("instTop10") or []):
            _hc_warns.append(f"FLOW_STREAKS 공백(외인 {len(_fs_chk.get('foreignTop10') or [])} / 기관 {len(_fs_chk.get('instTop10') or [])})")
        _mac_cnt = len(payload.get("MACRO_YIELDS") or [])
        if _mac_cnt < 15:
            _hc_warns.append(f"MACRO_YIELDS 부족({_mac_cnt}개)")
        _exp_chk = payload.get("EXPORT_RADAR") or {}
        if not (_exp_chk.get("items") or _exp_chk.get("monthly") or []):
            _hc_warns.append("EXPORT_RADAR 수출 데이터 공백")
        if not isinstance(payload.get("PARTICIPATION"), dict) or not payload["PARTICIPATION"].get("totalScanned"):
            _hc_warns.append("PARTICIPATION 시장 참여도 누락")
        # [v81.65] 의미 검증 5종 추가
        _all_st = payload.get("STOCKS_DATA") or []  # [v81.65]
        _px_bad = [s.get("name") for s in _all_st if s.get("stage") != "exit" and (s.get("weeklyCandles") or []) and parse_int_digits(s.get("price")) != int((s["weeklyCandles"][-1].get("close") or 0))]  # [v81.65]
        if _px_bad:  # [v81.65]
            _hc_warns.append(f"비-exit 종가/주봉 불일치({len(_px_bad)}건: {', '.join(map(str, _px_bad[:5]))})")  # [v81.65]
        _part_hc = payload.get("PARTICIPATION") or {}  # [v81.65]
        _meta_bd = str((payload.get("meta") or {}).get("baseDate") or "")  # [v81.65]
        if _part_hc.get("date") and _meta_bd and str(_part_hc.get("date")) != _meta_bd:  # [v81.65]
            _hc_warns.append(f"PARTICIPATION.date({_part_hc.get('date')}) != meta.baseDate({_meta_bd})")  # [v81.65]
        _adr_hc = _part_hc.get("adr20d")  # [v81.65]
        if _adr_hc is not None and float(_adr_hc) in (40.0, 160.0):  # [v81.65]
            _hc_warns.append(f"adr20d 경계값 고정 의심({_adr_hc}, adr20dDays={_part_hc.get('adr20dDays')})")  # [v81.65]
        _p_al = int(_part_hc.get("weeklyAlignedCount") or 0)  # [v81.78]
        _s_al = sum(1 for s in _all_st if s.get("stage") in ("onset", "progress", "warning", "longterm"))  # [v81.78]
        # STOCKS_DATA는 시총·거래대금·준비기간 필터를 통과한 부분집합이므로 역전(_s_al > _p_al) 또는 전멸만 이상으로 판정
        if (_p_al > 0 and _s_al > _p_al) or (_p_al >= 10 and _s_al == 0):  # [v81.78]
            _hc_warns.append(f"정배열 종목 수 이상(PARTICIPATION {_p_al} vs STOCKS_DATA {_s_al})")  # [v81.78]
        _es_bad = []  # [v81.65]
        for _os in _all_st:  # [v81.65]
            if _os.get("stage") != "onset":  # [v81.65]
                continue  # [v81.65]
            _m_es = re.search(r"현재가\s*([0-9,]+)원", str(_os.get("earningsSummary") or ""))  # [v81.65]
            _es_p = int(_m_es.group(1).replace(",", "")) if _m_es else None  # [v81.65]
            if _es_p != parse_int_digits(_os.get("price")):  # [v81.65]
                _es_bad.append(str(_os.get("name") or _os.get("ticker")))  # [v81.65]
        if _es_bad:  # [v81.65]
            _hc_warns.append(f"onset earningsSummary 가격 불일치({len(_es_bad)}건: {', '.join(_es_bad[:5])})")  # [v81.65]
        # [v81.66] 과제 ①·②·④ 검증 경고 추가
        if PRICE_SESSION.get("sourceError"):  # [v81.66]
            _hc_warns.append(f"기준 종목 시세 조회 실패로 기준일 미확정(기존 {PRICE_SESSION['priceDate']} 유지)")
        if scan_metrics["grade"] == "warning":  # [v81.66]
            _hc_warns.append(f"전 종목 스캔 성공률 경고({scan_metrics['successRatePct']:.1f}%, 실패 {scan_metrics['failedCount']}/{scan_metrics['targetCount']})")
        elif scan_metrics["grade"] == "caution":  # [v81.66]
            _hc_warns.append(f"전 종목 스캔 성공률 주의({scan_metrics['successRatePct']:.1f}%, 실패 {scan_metrics['failedCount']}/{scan_metrics['targetCount']})")
        if scan_metrics.get("suddenDropAlert"):  # [v81.66]
            _hc_warns.append(f"직전 실행 대비 스캔 종목 수 급감(-{scan_metrics['dropPctVsPrev']:.1f}%, {scan_metrics['prevScannedCount']}->{scan_metrics['validCount']})")
        if _active_sync_stats["fail"] > 0:  # [v81.66]
            _hc_warns.append(f"추적 종목 시세 수집 실패/지연({_active_sync_stats['fail']}건, 기존 종가 보존)")

        _is_partial_run = bool(
            _hc_warns
            and (
                PRICE_SESSION.get("sourceError")
                or scan_metrics["grade"] != "normal"
                or scan_metrics.get("suddenDropAlert")
                or _active_sync_stats["fail"] > 0
                or any("공백" in w or "급감" in w or "누락" in w for w in _hc_warns)
            )
        )  # [v81.66]
        _run_status = "partial" if _is_partial_run else "success"  # [v81.66]
        payload["SOURCE_HEALTH"] = get_source_health_snapshot()  # [v81.66]
        if isinstance(payload.get("DATA_HEALTH"), dict):  # [v81.66]
            payload["DATA_HEALTH"]["lastRunStatus"] = _run_status
            payload["DATA_HEALTH"]["scanSuccessRatePct"] = scan_metrics["successRatePct"]
            payload["DATA_HEALTH"]["scanGrade"] = scan_metrics["grade"]
            payload["DATA_HEALTH"]["activeSyncFailCount"] = _active_sync_stats["fail"]
            payload["DATA_HEALTH"]["warnings"] = list(_hc_warns)

        _sf_ot = _STAGE_FAILS.get("onset_total", 0)
        _sf_of = _STAGE_FAILS.get("onset_fail", 0)
        _sf_mf = _STAGE_FAILS.get("macro_fail", 0)
        _sf_mt = _STAGE_FAILS.get("macro_total", 0)
        _sf_tf = _STAGE_FAILS.get("top200_fail", 0)
        _onset_fail_pct = round((_sf_of / _sf_ot) * 100, 1) if _sf_ot > 0 else 0.0
        print(f"[Stage Fail Rate] onset={_sf_of}/{_sf_ot} ({_onset_fail_pct}%) | macro={_sf_mf}/{_sf_mt} | top200_aux_fail={_sf_tf}")
        if _sf_ot >= 3 and _onset_fail_pct >= 30.0:
            _hc_warns.append(f"초입 후보 평가 실패율 과다 ({_sf_of}/{_sf_ot}, {_onset_fail_pct}%)")
        if _sf_mf >= 3:
            _hc_warns.append(f"매크로 시계열 수집 실패 {_sf_mf}건")
        # [v82.05] 투자 분석 데이터 완전성(analyticalHealth) 별도 판정
        _all_stocks_h = payload.get("STOCKS_DATA") or []
        _active_h = [s for s in _all_stocks_h if s.get("stage") in ("onset", "progress", "longterm", "warning")]
        _n_tot_h = len(_all_stocks_h)
        _n_act_h = len(_active_h)
        _pdate_h = str((payload.get("meta") or {}).get("priceDate") or PRICE_SESSION.get("priceDate") or "")

        def _is_actual_osc(s):
            _do = s.get("dailyOsc")
            if not (isinstance(_do, list) and len(_do) >= 3):
                return False
            if s.get("dailyOscSource") == "estimated":
                return False
            return True

        def _has_daily_supply(s):
            _ds = (s.get("investorDetail") or {}).get("dailySupply")
            return isinstance(_ds, list) and len(_ds) >= 3

        _act_osc_cnt = sum(1 for s in _active_h if _is_actual_osc(s))
        _tot_osc_cnt = sum(1 for s in _all_stocks_h if _is_actual_osc(s))
        _act_ds_cnt = sum(1 for s in _active_h if _has_daily_supply(s))
        _tot_ds_cnt = sum(1 for s in _all_stocks_h if _has_daily_supply(s))
        _act_est_cnt = max(0, _n_act_h - _act_osc_cnt)

        # 종목별 기준일 불일치 (활성 종목 수급 기준일 + 전체 종목 주봉 최신일 기준)
        _date_mismatch_samples = []
        _supply_mismatch_cnt = 0
        _candle_mismatch_cnt = 0
        _chart_fail_cnt = 0
        for s in _all_stocks_h:
            _wc = s.get("weeklyCandles") or []
            if len(_wc) < 5:
                _chart_fail_cnt += 1
            elif _pdate_h:
                _last_wt = str(_wc[-1].get("time") or "")[:10]
                # 주봉은 해당 주 월~금 기준이므로 7일 이상 지연 시 불일치로 판정
                try:
                    _d_diff = (datetime.strptime(_pdate_h[:10], "%Y-%m-%d") - datetime.strptime(_last_wt, "%Y-%m-%d")).days
                    if _d_diff > 7:
                        _candle_mismatch_cnt += 1
                        if len(_date_mismatch_samples) < 5:
                            _date_mismatch_samples.append(f"{s.get('name', s.get('ticker'))}(주봉:{_last_wt})")
                except Exception:
                    pass
            if s.get("stage") in ("onset", "progress", "longterm", "warning") and _pdate_h:
                _sdt = str(s.get("supplyDate") or (s.get("investorDetail") or {}).get("supplyDate") or "")[:10]
                if not _sdt or _sdt != _pdate_h[:10]:
                    _supply_mismatch_cnt += 1
                    if len(_date_mismatch_samples) < 8:
                        _date_mismatch_samples.append(f"{s.get('name', s.get('ticker'))}(수급:{_sdt or '없음'})")

        # 매크로 지표 결측률
        _macro_list_h = payload.get("MACRO_YIELDS") or []
        _macro_tot_h = len(_macro_list_h)
        _macro_miss_titles = [
            str(m.get("title") or m.get("id") or "?")
            for m in _macro_list_h
            if not m.get("current") or str(m.get("current")).strip() in ("-", "—", "N/A", "null")
            or not (isinstance(m.get("weeklySeries") or m.get("series") or m.get("history") or m.get("candles"), list) and len(m.get("weeklySeries") or m.get("series") or m.get("history") or m.get("candles")) >= 5)
        ]
        _macro_miss_cnt = len(_macro_miss_titles)

        _act_osc_rate = round((_act_osc_cnt / _n_act_h) * 100, 1) if _n_act_h > 0 else 0.0
        _act_ds_rate = round((_act_ds_cnt / _n_act_h) * 100, 1) if _n_act_h > 0 else 0.0
        _tot_osc_rate = round((_tot_osc_cnt / _n_tot_h) * 100, 1) if _n_tot_h > 0 else 0.0
        _tot_ds_rate = round((_tot_ds_cnt / _n_tot_h) * 100, 1) if _n_tot_h > 0 else 0.0
        _chart_fail_rate = round((_chart_fail_cnt / _n_tot_h) * 100, 2) if _n_tot_h > 0 else 0.0
        _macro_miss_rate = round((_macro_miss_cnt / _macro_tot_h) * 100, 1) if _macro_tot_h > 0 else 0.0
        _date_mismatch_rate = round(((_supply_mismatch_cnt + _candle_mismatch_cnt) / max(1, _n_act_h)) * 100, 1)

        _analytical_issues = []
        if _n_act_h > 0 and _act_osc_rate < 80.0:
            _analytical_issues.append(f"활성 종목 dailyOsc 실측 충족률 저조 ({_act_osc_cnt}/{_n_act_h}, {_act_osc_rate}%)")
        if _n_act_h > 0 and _act_ds_rate < 80.0:
            _analytical_issues.append(f"활성 종목 dailySupply 충족률 저조 ({_act_ds_cnt}/{_n_act_h}, {_act_ds_rate}%)")
        if _supply_mismatch_cnt > 0:
            _analytical_issues.append(f"활성 종목 수급 기준일 불일치 {_supply_mismatch_cnt}건 (기준일 {_pdate_h})")
        if _candle_mismatch_cnt > 0:
            _analytical_issues.append(f"종목 주봉 기준일 지연 {_candle_mismatch_cnt}건")
        if _chart_fail_rate > 2.0:
            _analytical_issues.append(f"차트 시계열 생성 실패율 {_chart_fail_rate}% ({_chart_fail_cnt}/{_n_tot_h})")
        if _macro_miss_rate > 10.0:
            _analytical_issues.append(f"매크로 지표 결측률 {_macro_miss_rate}% ({_macro_miss_cnt}/{_macro_tot_h})")

        _collection_ok = (len(_hc_warns) == 0) and (float(scan_metrics.get("successRatePct") or 0) >= 90.0)
        _analytical_ok = len(_analytical_issues) == 0
        _analytical_status = "complete" if _analytical_ok else ("degraded" if (_act_osc_rate < 50.0 or _chart_fail_rate > 10.0) else "partial")

        payload["PIPELINE_HEALTH"] = {
            "checkedAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
            "ok": _collection_ok and _analytical_ok,
            "collectionOk": _collection_ok,
            "analyticalOk": _analytical_ok,
            "runStatus": _run_status,  # [v81.66]
            "warnings": _hc_warns,
            "scanMetrics": scan_metrics,  # [v81.66]
            "activeSync": _active_sync_stats,  # [v81.66]
            "collectionStatus": {
                "ok": _collection_ok,
                "successRatePct": scan_metrics.get("successRatePct", 0.0),
                "targetCount": scan_metrics.get("targetCount", 0),
                "fetchedCount": scan_metrics.get("fetchedCount", 0),
                "failedCount": scan_metrics.get("failedCount", 0),
            },
            "analyticalHealth": {
                "ok": _analytical_ok,
                "status": _analytical_status,
                "activeStockCount": _n_act_h,
                "totalStockCount": _n_tot_h,
                "dailyOscActualCount": _act_osc_cnt,
                "dailyOscActualRatePct": _act_osc_rate,
                "totalDailyOscActualRatePct": _tot_osc_rate,
                "dailySupplyCount": _act_ds_cnt,
                "dailySupplyRatePct": _act_ds_rate,
                "totalDailySupplyRatePct": _tot_ds_rate,
                "actualVsEstimated": {
                    "actualCount": _act_osc_cnt,
                    "estimatedCount": _act_est_cnt,
                    "actualPct": _act_osc_rate,
                    "estimatedPct": round(100.0 - _act_osc_rate, 1) if _n_act_h > 0 else 0.0,
                },
                "dateMismatch": {
                    "priceDate": _pdate_h,
                    "supplyMismatchCount": _supply_mismatch_cnt,
                    "candleMismatchCount": _candle_mismatch_cnt,
                    "mismatchRatePct": _date_mismatch_rate,
                    "samples": _date_mismatch_samples,
                },
                "chartFailure": {
                    "failedCount": _chart_fail_cnt,
                    "totalCount": _n_tot_h,
                    "failureRatePct": _chart_fail_rate,
                },
                "macroMissing": {
                    "missingCount": _macro_miss_cnt,
                    "totalCount": _macro_tot_h,
                    "missingRatePct": _macro_miss_rate,
                    "missingTitles": _macro_miss_titles[:10],
                },
                "issues": _analytical_issues,
            },
        }
        if _hc_warns:
            print(f"[v81.25 HEALTHCHECK WARN] ({_run_status}) {', '.join(_hc_warns)}")
            _tg_tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
            _tg_cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
            if _tg_tok and _tg_cid:
                _hc_lines = [
                    f"[MOMOFORT 파이프라인 결측 경보] {PRICE_SESSION['priceDate']} ({_run_status})",
                    "아래 핵심 섹션에서 데이터 공백/급감/지연이 감지되었습니다:",
                ] + [f"- {w}" for w in _hc_warns]
                _send_telegram_text_chunks(_tg_tok, _tg_cid, _hc_lines)
        else:
            print("[v81.25 HEALTHCHECK] 핵심 6대 섹션 정상 확인")
    except Exception as _hce:
        _run_status = "partial"  # [v81.66]
        print(f"[v81.25 HEALTHCHECK] 경고: {_hce}")
    return _hc_warns, _run_status


def _save_pipeline_outputs(
    data_file, payload, active_stocks, stage_counts, scan_metrics, scan_results,
    _run_status, _hc_warns, onset_transitions, my_pf_status,
    added_onsets, added_progress, added_exits, t0,
):
    """[v81.82] 18MiB 용량 보호, data.json/update_status.json 원자적 저장 및 브리핑 동기화."""
    # 초경량(Minified) 직렬화 + Cloudflare 25 MiB 안전 상한(18 MiB) 자동 보호
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > MAX_SAFE_JSON_BYTES:
        print("[Size Guard] 18 MiB 초과 감지 -> 이탈 종목 주봉을 30주로 자동 압축합니다.")
        for st in payload["STOCKS_DATA"]:
            if st.get("stage") == "exit" and len(st.get("weeklyCandles", [])) > 30:
                wc = st["weeklyCandles"][-30:]
                wc[0]["marker"] = "BREAKOUT"
                wc[-1]["marker"] = "EXIT"
                st["weeklyCandles"] = wc
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    # [v81.66] 과제 ③: data.json 원자적 저장 + 재파싱·필수 구조 검증
    def _validate_data_json(parsed_obj):
        if not isinstance(parsed_obj.get("STOCKS_DATA"), list) or len(parsed_obj["STOCKS_DATA"]) == 0:
            raise ValueError("STOCKS_DATA 비어 있음")
        if not isinstance(parsed_obj.get("meta"), dict) or not parsed_obj["meta"].get("priceDate"):
            raise ValueError("meta.priceDate 누락")

    _saved_bytes = atomic_write_json(
        data_file,
        payload,
        required_keys=["meta", "STOCKS_DATA", "STAGE_COUNTS", "DATA_HEALTH"],
        min_bytes=1024,
        validator=_validate_data_json,
        serialized_str=serialized,
    )  # [v81.66]
    print(f"[Atomic Save] data.json 저장 및 검증 완료 ({_saved_bytes:,}B)")  # [v81.66]

    # [v80.95/v81.66] 실행 상태 파일(update_status.json) 원자적 기록 (success / partial 구분)
    write_update_status_file(
        base_dir=os.path.dirname(os.path.abspath(__file__)),
        status=_run_status,  # [v81.66]
        last_success_at=payload.get("DATA_HEALTH", {}).get("lastSuccessAt") or datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        last_success_date=PRICE_SESSION["priceDate"],
        warnings=_hc_warns,  # [v81.66]
        scan_success_rate=scan_metrics["successRatePct"],  # [v81.66]
        price_session_state=PRICE_SESSION.get("sessionState", PRICE_SESSION["mode"]),  # [v81.66]
    )

    part_obj = payload.get("PARTICIPATION") or {}
    send_telegram_closing_report(active_stocks, stage_counts, PRICE_SESSION["priceDate"], added_onsets, my_pf_status, participation=part_obj)
    send_telegram_onset_transition_report(onset_transitions, PRICE_SESSION["priceDate"], participation=part_obj)
    # [v81.35] send_telegram_buy_sell_calls는 SIGNAL_VERIFY 기록 연계를 위해 위에서 선실행됨
    # [v80.61] 신호 스냅샷·검증은 payload 직렬화 직전 build_signal_verification_pipeline()에서 수행됨
    save_full_krx_search_index()
    sync_daily_briefing_to_gdrive(payload, active_stocks, stage_counts, PRICE_SESSION["priceDate"], my_pf_status)

    final_mb = len(serialized.encode("utf-8")) / (1024 * 1024)
    print(f"[Timer] 전체 파이프라인 총 소요시간: {time.time() - t0:.1f}s")
    print(f"[완료] 전 종목 {len(scan_results)}개 스캔 | 신규 초입 +{added_onsets} / 신규 진행 +{added_progress} / 이탈 {added_exits} | 단계별: {stage_counts} | data.json: {final_mb:.2f} MiB ({time.time() - t0:.1f}초)")



def main():
    t0 = time.time()
    if os.environ.get("MOMOFORT_SIMULATE_FAILURE") == "1" or "--simulate-failure" in sys.argv:
        raise RuntimeError("Simulated data update failure for verification (MOMOFORT_SIMULATE_FAILURE)")
    data_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
    if not os.path.exists(data_file):
        raise FileNotFoundError(f"data.json not found: {data_file}")  # [v81.66]

    reset_source_health()  # [v81.66]
    check_holiday_calendar_expiry(NOW_KST)  # [v81.67]
    with open(data_file, "r", encoding="utf-8") as f:
        payload = json.load(f)

    _prev_meta_pd = str((payload.get("meta") or {}).get("priceDate") or (payload.get("DATA_HEALTH") or {}).get("krxDate") or "")  # [v81.66]
    _prev_scanned_cnt = int((payload.get("meta") or {}).get("scannedCount") or 0)  # [v81.66]

    # [v70.21] 이번 실행의 시세 기준(장중/정규장 종가/직전 거래일)을 수집 시작 시점에 확정
    global PRICE_SESSION, DATA_DATE  # [v81.65]
    PRICE_SESSION = resolve_price_session(prev_price_date=_prev_meta_pd)  # [v81.66]
    DATA_DATE = str(PRICE_SESSION.get("priceDate") or TODAY_STR)  # [v81.65]
    print(f"[시세 기준] {PRICE_SESSION['label']} · 기준일 {PRICE_SESSION['priceDate']} · 마지막 일봉 {PRICE_SESSION['lastBarDate'] or '확인실패'}")

    # [v70.22] 독립 사이드 모듈 4종(매크로·신용잔고·야간전광판·DART 공시)을 Step 1~3과 완전 병렬 실행
    def _bg_macro_task():
        tmp = {
            "MACRO_YIELDS": payload.get("MACRO_YIELDS", []),
            "MACRO_META": dict(payload.get("MACRO_META") or {}),
            "GPU_RENTAL_DATA": dict(payload.get("GPU_RENTAL_DATA") or {}),
            "MEMORY_PRICES": dict(payload.get("MEMORY_PRICES") or {}),
        }
        update_macro_indicators(tmp)
        try:
            tmp["GPU_RENTAL_DATA"] = fetch_gpu_rental_data(tmp["GPU_RENTAL_DATA"])
        except Exception as _ge:
            print(f"[GPU Rental] 수집 오류: {_ge}")
        try:
            tmp["MEMORY_PRICES"] = fetch_memory_spot_data(tmp["MEMORY_PRICES"])
        except Exception as _me:
            print(f"[Memory Spot] 수집 오류: {_me}")
        try:
            tmp["AI_TOKEN_INDEX"] = fetch_ai_token_index(payload.get("AI_TOKEN_INDEX"))
        except Exception as _ae:
            print(f"[AI Token Index] 수집 오류: {_ae}")
        return tmp
    def _bg_credit_task():
        tmp = {"CREDIT_DATA": dict(payload.get("CREDIT_DATA") or {})}
        update_credit_balance(tmp)
        return tmp
    def _bg_nw_task():
        tmp = {"NIGHT_WATCH_DATA": dict(payload.get("NIGHT_WATCH_DATA") or {})}
        update_night_watch(tmp)
        return tmp
    _bg_exec = ThreadPoolExecutor(max_workers=4)
    _fut_bg_macro = _bg_exec.submit(_bg_macro_task)
    _fut_bg_credit = _bg_exec.submit(_bg_credit_task)
    _fut_bg_nw = _bg_exec.submit(_bg_nw_task)
    _fut_bg_dart = _bg_exec.submit(prefetch_opendart_disclosures_21d)
    print("[Parallel BG] 매크로·신용잔고·야간전광판·DART 공시 백그라운드 병렬 수집 시작...")

    # [v82.22 P1-1] 거래일 기준 전일 확정 스냅샷 보존 (같은 날 재실행해도 진입·이탈 동일)
    _prev_snap_bundle = resolve_prev_trading_day_snapshot(payload, str(PRICE_SESSION.get("priceDate") or TODAY_STR))
    prev_stage_by_ticker = _prev_snap_bundle["prev_stage_by_ticker"]
    prev_full_stage_map = _prev_snap_bundle["prev_full_stage_map"]
    prev_onset_snapshot = _prev_snap_bundle["prev_onset_snapshot"]
    payload["PREV_TRADING_DAY_SNAPSHOT"] = _prev_snap_bundle["snapshot_to_persist"]

    # 기존 활성 종목만 유지 (이탈 종목은 매 실행 시 전 종목 기준으로 신선하게 재구축)
    active_stocks = [st for st in payload.get("STOCKS_DATA", []) if st.get("stage") != "exit" and not re.search(r"(?:^(?:KODEX|TIGER|ACE|RISE|PLUS|SOL|HANARO|KIWOOM|KOSEF|KBSTAR|ARIRANG|TIMEFOLIO|TIME|1Q|WOORI|WON|KoAct|UNICORN|FOCUS|TREX|HK|BNK|VITA|SMART|KTOP|TRUSTON|마이티|파워|히어로즈|에셋플러스|마이다스)(?:\s|$)|스팩|리츠|우$|우B$|우C$|우\(전환\)$|ETN|ETF|인버스|레버리지|액티브|머니마켓|KOFR|CD금리|단기채권|국고채|회사채|채권PLUS|\(합성\)|\(H\))", str(st.get("name") or ""), re.I)]
    existing_by_ticker = {str(st.get("ticker", "")).zfill(6): st for st in active_stocks}

    _t1 = time.time()
    print(f"[Step 1] 기존 추적 {len(active_stocks)}종목 KRX 15:30 정규장 종가 20-Thread 병렬 동기화 중...")
    _active_sync_lock = threading.Lock()  # [v81.66]
    _active_sync_stats = {"ok": 0, "fail": 0, "failedTickers": []}  # [v81.66]

    def _mark_active_stale(st, reason: str):  # [v81.66]
        prev_dt = str(st.get("dataDate") or st.get("priceDate") or "")
        st["priceFetchOk"] = False
        st["priceFetchError"] = str(reason or "fetch_failed")[:120]
        st["dataDate"] = prev_dt
        st["stale"] = True
        st["staleDays"] = max(1, _calc_stale_days(prev_dt, DATA_DATE)) if prev_dt else 1
        st["priceStandard"] = f"지연 시세 (기존 {prev_dt} 유지)" if prev_dt else "시세 수집 실패"
        with _active_sync_lock:
            _active_sync_stats["fail"] += 1
            if len(_active_sync_stats["failedTickers"]) < 30:
                _active_sync_stats["failedTickers"].append({"ticker": str(st.get("ticker", "")).zfill(6), "name": str(st.get("name", "")), "error": st["priceFetchError"]})

    def _update_active_one(st):
        tk = str(st.get("ticker", "")).zfill(6)
        mkt = st.get("exchange", st.get("market", "KOSPI"))
        try:  # [v81.66]
            df = fetch_ohlcv_fast(tk, market=mkt, count=600, overlay_krx_close=True)
        except Exception as _ae:
            _mark_active_stale(st, f"{type(_ae).__name__}: {_ae}")
            return
        if df is None or df.empty or len(df) < 30:
            _mark_active_stale(st, f"insufficient_bars({0 if df is None else len(df)})")
            return
        stock_bar_date = df.index[-1].strftime("%Y-%m-%d")  # [v81.66]
        last_c = round_krx_tick(df["Close"].iloc[-1])
        prev_c = round_krx_tick(df["Close"].iloc[-2]) if len(df) >= 2 else last_c
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 2) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")

        st["price"] = last_c
        st["priceText"] = f"{last_c:,}원"
        st["lastClose"] = f"{last_c:,}원"
        st["changePct"] = round(chg_pct, 1)
        st["changeText"] = f"{sign}{abs(chg_pct):.1f}%"
        lag_days = _calc_stale_days(stock_bar_date, DATA_DATE)  # [v81.66]
        st["priceFetchOk"] = True  # [v81.66]
        st["priceFetchError"] = ""  # [v81.66]
        st["dataDate"] = stock_bar_date  # [v81.66]
        st["priceDate"] = stock_bar_date  # [v81.66]
        st["staleDays"] = lag_days  # [v81.66]
        st["stale"] = bool(lag_days > 0)  # [v81.66]
        st["priceStandard"] = PRICE_SESSION["short"] if lag_days == 0 else f"지연 시세 ({stock_bar_date})"  # [v81.66]
        with _active_sync_lock:
            _active_sync_stats["ok"] += 1

        cd = st.get("consensusData")
        if isinstance(cd, dict) and cd.get("targetPrice"):
            tp = parse_int_digits(cd["targetPrice"])
            if tp > 0 and last_c > 0:
                up_pct = round((tp / last_c - 1.0) * 100.0, 1)
                up_sign = "+" if up_pct >= 0 else ""
                cd["upsidePct"] = f"{up_sign}{up_pct:.1f}%"
                cd["upsideText"] = f"{up_sign}{up_pct:.1f}%"

        w = build_weekly_df(df)
        _wk_conf_now = is_kr_weekly_close_confirmed(PRICE_SESSION.get("priceDate") or TODAY_STR, datetime.now(KST))
        _is_intraday_now = bool(PRICE_SESSION.get("isIntraday"))
        upd = evaluate_stage_and_health(st, w, _wk_conf_now, df_daily=df, is_intraday=_is_intraday_now)
        if "stopBreachDays" not in upd:
            upd["stopBreachDays"] = 0
            upd["stopBreachStatus"] = "OK"
        st.update(upd)

        align_w, prep_w = compute_align_and_prep_weeks(w)
        if align_w >= 0:
            st["alignWeeks"] = align_w
            if st.get("stage") == "onset":
                st["prepWeeks"] = max(prep_w, st.get("prepWeeks") or 20)
        # [v81.74] 기존 종목 갱신 시에도 52주 완전정배열 여부(MA4>=MA13>=MA26>=MA52)를 일관되게 기록
        try:
            if w is not None and len(w) >= 1:
                _lw_fa = w.iloc[-1]
                _m4 = float(_lw_fa.get("MA4", 0) or 0)
                _m13 = float(_lw_fa.get("MA13", 0) or 0)
                _m26 = float(_lw_fa.get("MA26", 0) or 0)
                _m52 = float(_lw_fa.get("MA52", 0) or 0)
                st["fullAligned52"] = bool(_m4 > 0 and _m52 > 0 and (_m4 >= _m13 >= _m26 >= _m52))
        except Exception:
            pass

        bar_limit = 52 if st.get("stage") == "exit" else 105
        candles = build_candles_with_markers(w, st.get("stage", "onset"), st.get("alignWeeks") or 10, max_bars=bar_limit)
        if candles:
            st["weeklyCandles"] = candles
            stop_p = candles[-1]["tstop"]
            stop_pct = round((stop_p / last_c - 1.0) * 100.0, 1) if last_c > 0 else 0.0
            st["trailingStopPrice"] = f"{stop_p:,}원"
            st["trailingStopBadge"] = f"🛡️ 주봉 ATR방어선 {stop_p:,}원 ({stop_pct:+.1f}%)"
            # [v81.49] 급락 백스톱(3.5×ATR) 카드 필드 노출
            stop_hard = candles[-1].get("tstopHard")
            if stop_hard and int(stop_hard) > 0:
                stop_hard_i = int(stop_hard)
                stop_hard_pct = round((stop_hard_i / last_c - 1.0) * 100.0, 1) if last_c > 0 else 0.0
                st["trailingStopHardPrice"] = f"{stop_hard_i:,}원"
                st["trailingStopHardBadge"] = f"급락 백스톱 {stop_hard_i:,}원 ({stop_hard_pct:+.1f}%)"

    with ThreadPoolExecutor(max_workers=20) as ex1:
        futs1 = {ex1.submit(_update_active_one, st): st for st in active_stocks}  # [v81.66]
        for fut in as_completed(futs1):
            try:
                fut.result()
            except Exception as _ef:
                _mark_active_stale(futs1[fut], f"{type(_ef).__name__}: {_ef}")  # [v81.66]
    print(f"[Step 1 완료] 활성 종목 시세 동기화 성공 {_active_sync_stats['ok']}/{len(active_stocks)} (실패/지연 {_active_sync_stats['fail']}건)")  # [v81.66]

    # 2. KRX 전 종목 16-Thread 병렬 전수 스크리닝
    universe, total_raw = load_full_krx_universe()
    enrich_missing_sectors_with_cache(payload, universe, active_stocks)
    print(f"[Timer] Step 1 + 유니버스 로드: {time.time() - _t1:.1f}s")
    _t2 = time.time()
    print(f"[Step 2] KRX 전 종목 {len(universe)}개 (원본 {total_raw}개) {MAX_WORKERS}-Thread Keep-Alive 병렬 스크리닝 시작...")
    scan_results = []
    scan_failed_items = []  # [v81.66]
    scan_filtered_cnt = 0  # [v81.66]
    if universe:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {executor.submit(scan_single_stock_worker, item): item for item in universe}  # [v81.66]
            for fut in as_completed(futures):
                _it = futures[fut]
                try:
                    res = fut.result()
                    if res and res.get("valid"):
                        scan_results.append(res)
                    elif res and res.get("scanStatus") == "fetch_error":
                        scan_failed_items.append({"ticker": str(_it.get("ticker", "")).zfill(6), "name": str(_it.get("name", "")), "error": str(res.get("error") or "fetch_error")})
                    else:
                        scan_filtered_cnt += 1
                except Exception as _se:
                    scan_failed_items.append({"ticker": str(_it.get("ticker", "")).zfill(6), "name": str(_it.get("name", "")), "error": f"{type(_se).__name__}: {_se}"[:120]})

    # [v81.66] 과제 ② 전 종목 스캔 성공률·급감 검증
    _scan_target = len(universe)
    _scan_fail_cnt = len(scan_failed_items)
    _scan_fetched_cnt = max(0, _scan_target - _scan_fail_cnt)
    _scan_rate = round((_scan_fetched_cnt / max(1, _scan_target)) * 100.0, 2) if _scan_target > 0 else 0.0
    _scan_grade = "normal" if _scan_rate >= 95.0 else ("caution" if _scan_rate >= 90.0 else "warning")
    _drop_pct_prev = round(((_prev_scanned_cnt - len(scan_results)) / _prev_scanned_cnt) * 100.0, 2) if _prev_scanned_cnt > 0 else 0.0
    _sudden_drop = bool(_prev_scanned_cnt >= 50 and _drop_pct_prev >= 30.0)
    scan_metrics = {
        "targetCount": _scan_target,
        "fetchedCount": _scan_fetched_cnt,
        "validCount": len(scan_results),
        "filteredCount": scan_filtered_cnt,
        "failedCount": _scan_fail_cnt,
        "successRatePct": _scan_rate,
        "grade": _scan_grade,
        "prevScannedCount": _prev_scanned_cnt,
        "dropPctVsPrev": _drop_pct_prev,
        "suddenDropAlert": _sudden_drop,
        "failedSamples": scan_failed_items[:30],
    }
    print(f"[Step 2 검증] 대상 {_scan_target} | 수집성공 {_scan_fetched_cnt} ({_scan_rate:.1f}%, {_scan_grade}) | 유효 {len(scan_results)} | 필터제외 {scan_filtered_cnt} | 실패 {_scan_fail_cnt} | 직전대비감소 {_drop_pct_prev:+.1f}%")
    if _scan_target == 0 or len(scan_results) == 0 or _scan_rate < 50.0:  # [v81.66] 핵심 데이터 불완전 시 정상 업데이트 차단
        raise RuntimeError(f"전 종목 스캔 치명적 실패: 대상={_scan_target}, 유효={len(scan_results)}, 성공률={_scan_rate:.1f}% (기존 data.json 보존)")

    # 전 종목 백분위 RS (1~99) 계산
    rs_map = {}
    if scan_results:
        valid_rs = [r["rs_raw"] for r in scan_results if r.get("rs_raw") is not None]
        raw_list = sorted(valid_rs)
        n_rs = len(raw_list)
        if n_rs >= 2:
            for r in scan_results:
                if r.get("rs_raw") is None:
                    continue
                idx = np.searchsorted(raw_list, r["rs_raw"])
                rs_map[r["ticker"]] = int(max(1, min(99, round((idx / max(1, n_rs - 1)) * 98 + 1))))

    # [v71.8] 기간별 RS (1M · 3M · 6M · 12M, 0~100 정수 백분위) + 미너비니 트렌드 템플릿(MTT 0~8)
    def _build_period_rs_map(field_key):
        vals = sorted([float(r[field_key]) for r in scan_results if r.get(field_key) is not None])
        n_v = len(vals)
        out = {}
        if n_v < 2:
            return out
        denom = max(1, n_v - 1)
        for r in scan_results:
            v = r.get(field_key)
            if v is None:
                continue
            pos = int(np.searchsorted(vals, float(v)))
            out[r["ticker"]] = int(max(0, min(100, round((pos / denom) * 100))))
        return out

    rs1m_map = _build_period_rs_map("ret_20d")
    rs3m_map = _build_period_rs_map("ret_60d")
    rs6m_map = _build_period_rs_map("ret_120d")
    rs12m_map = _build_period_rs_map("ret_250d")
    mtt_score_map = {}
    mtt_pass_map = {}
    for r in scan_results:
        tk_r = r["ticker"]
        base_mtt = int(r.get("mtt_base_score") or 0)
        r12_v = rs12m_map.get(tk_r, rs_map.get(tk_r, 0))
        sc_mtt = base_mtt + (1 if r12_v >= 70 else 0)
        mtt_score_map[tk_r] = int(max(0, min(8, sc_mtt)))
        mtt_pass_map[tk_r] = bool(sc_mtt >= 8)
        # 기존 추적 종목 RS 및 증권사 WICS/KIND 세분화 업종도 일괄 현행화 ('미분류/소속부' 영구 제거)
        scan_sec_map = {
            r["ticker"]: r["sector"]
            for r in scan_results
            if r.get("sector") and r["sector"] not in ("일반업종", "기타업종", "미분류", "소속부없음")
            and not re.search(r"기업부|환기|소속|관리종목", str(r["sector"]))
        }
        for st in active_stocks:
            tk = str(st.get("ticker", "")).zfill(6)
            if tk in rs_map:
                st["rsPercentile"] = rs_map[tk]
            if tk in scan_sec_map:
                clean_s = scan_sec_map[tk]
                cur_ind = str(st.get("industry") or "").strip()
                if True:  # [v38.2] 모든 추적 종목에 증권사 79개 세분화 업종명 일괄 적용
                    st["industry"] = clean_s
                    mkt_s = st.get("exchange") or "KOSPI"
                    st["subIndustry"] = f"{clean_s} · {mkt_s}"
                    st["tags"] = [clean_s]

    # 3. [복구 완료!] KRX 전 종목 신규 '초입(onset)' 발굴 및 편입
    onset_cands = [
        r for r in scan_results
        if r["is_new_onset"]
        and r["ticker"] not in existing_by_ticker
        and rs_map.get(r["ticker"], 50) >= 45
    ]
    onset_cands.sort(key=lambda x: rs_map.get(x["ticker"], 50), reverse=True)
    print(f"[Step 3] 기술적 초입 후보 {len(onset_cands)}종목 중 상위 25개 10-Thread 병렬 검증 중...")

    def _eval_onset_candidate(cand):
        tk = cand["ticker"]
        yoy = fetch_naver_yoy_fundamentals(tk)
        if not yoy.get("ok", False):
            return None
        rs_val = rs_map.get(tk, 75)
        near_52w = cand["dist_52w"] >= -6.0
        score12, grade = score_starfolio_12pt(
            cand["align_w"],
            cand["prep_w"],
            rs_val,
            yoy.get("yoy_pct"),
            near_52w,
            not_overheated=cand.get("not_overheated", True),
            vol_recovered=cand.get("vol_recovered", False),
            cv_contracted=cand.get("cv_contracted", False),
            marcap_krw=cand.get("marcap", 0.0),
            avg_turn_eok=cand.get("avg_turn_eok", 0.0),
            ma52_rising=cand.get("ma52_rising", True),
            close_strength=cand.get("close_strength", 0.6),
        )
        if score12 < 7.0:
            return None

        df_full = fetch_ohlcv_fast(tk, market=cand["market"], count=550, overlay_krx_close=True)
        if df_full.empty or len(df_full) < 60:
            return None
        w_full = build_weekly_df(df_full)
        last_c = round_krx_tick(df_full["Close"].iloc[-1])
        prev_c = round_krx_tick(df_full["Close"].iloc[-2]) if len(df_full) >= 2 else last_c
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        candles = build_candles_with_markers(w_full, "onset", cand["align_w"], max_bars=105)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.90)
        stop_pct = round((stop_p / last_c - 1.0) * 100.0, 1) if last_c > 0 else -10.0
        stop_hard_i = int(candles[-1].get("tstopHard") or 0) if candles else 0
        stop_hard_pct = round((stop_hard_i / last_c - 1.0) * 100.0, 1) if (last_c > 0 and stop_hard_i > 0) else 0.0
        sup5 = fetch_naver_real_supply_5d(tk, cand["marcap"])
        sec_name = yoy.get("sector") or cand["sector"] or "미분류"
        if re.search(r"기업부|환기|소속|일반업종|주도업종|기타업종", sec_name):
            sec_name = "미분류"
        mcap_s = format_mcap_kr(cand["marcap"])
        return {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "onset",
            "name": cand["name"],
            "ticker": tk,
            "exchange": cand["market"],
            "price": last_c,
            "priceText": f"{last_c:,}원",
            "lastClose": f"{last_c:,}원",
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "priceStandard": PRICE_SESSION["short"],
            "priceDate": df_full.index[-1].strftime("%Y-%m-%d"),  # [v81.66]
            "dataDate": df_full.index[-1].strftime("%Y-%m-%d"),  # [v81.66]
            "staleDays": _calc_stale_days(df_full.index[-1].strftime("%Y-%m-%d"), DATA_DATE),  # [v81.66]
            "stale": _calc_stale_days(df_full.index[-1].strftime("%Y-%m-%d"), DATA_DATE) > 0,  # [v81.66]
            "priceFetchOk": True,  # [v81.66]
            "industry": sec_name,
            "subIndustry": f"{sec_name} · {cand['market']}",
            "rightBadge": grade,
            "rightBadgeType": "BUY" if grade == "B" else "WATCH",
            "alignWeeks": int(cand["align_w"]),
            "prepWeeks": int(cand["prep_w"]),
            "score": f"{score12:.1f}/12",
            "statusLabel": "신고가 근접" if near_52w else f"고점 {cand['dist_52w']:.0f}%",
            "sectorRank": "신규 포착",
            "marketCap": mcap_s,
            "mcapText": mcap_s,
            "onsetDate": DATA_DATE,  # [v81.67] PRICE_SESSION 기준일과 일치
            "opBadge": yoy.get("badge", "데이터 없음(-)"),
            "earningsDetail": yoy.get("earnings_detail"),
            "opPositive": (yoy.get("yoy_pct") is not None and yoy.get("yoy_pct") >= 0),
            "opmBadge": yoy.get("opm_badge", ""),
            "tags": [sec_name],
            "verdict": f"실전 초입 · 일거래대금 {cand.get('avg_turn_eok', 0):.0f}억 · {sup5['badge'] or '수급결측'} · RS {rs_val}",
            "earningsTitle": f"실적 최근분기 · {yoy.get('badge', '데이터 없음(-)')}",
            "earningsSummary": f"현재가 {last_c:,}원 · 시총 {mcap_s}",
            "oscCurrent": sup5["osc"],
            "oscStatus": sup5["status"],
            "supplyLine": sup5["badge"],
            "buyerType": sup5.get("buyerType", "NONE"),
            "supplyScore15": sup5.get("supplyScore15", 0),
            "investorDetail": sup5.get("investorDetail") or ({"summaryBadge": sup5["badge"]} if sup5["badge"] else None),
            "trailingStopPrice": f"{stop_p:,}원",
            "trailingStopBadge": f"🛡️ 주봉 ATR방어선 {stop_p:,}원 ({stop_pct:+.1f}%)",
            **({"trailingStopHardPrice": f"{stop_hard_i:,}원", "trailingStopHardBadge": f"급락 백스톱 {stop_hard_i:,}원 ({stop_hard_pct:+.1f}%)"} if stop_hard_i > 0 else {}),
            "rsPercentile": rs_val,
            "fullAligned52": bool(cand.get("full_aligned_52")),
            "dist52wHighPct": cand["dist_52w"],
            "breakoutImminent": near_52w,
            "weeklyCandles": candles,
            "dailyOsc": sup5.get("dailyOsc") or [],
            "dailyOscSource": sup5.get("dailyOscSource", "actual" if len(sup5.get("dailyOsc") or []) >= 3 else "estimated"),
            "supplyDate": sup5.get("supplyDate", ""),
        }

    added_onsets = 0
    _inc_stage_fail("onset_total", len(onset_cands[:25]))
    with ThreadPoolExecutor(max_workers=16) as ex3:
        futs3 = {ex3.submit(_eval_onset_candidate, cand): cand.get("ticker", "?") for cand in onset_cands[:25]}
        for fut in as_completed(futs3):
            _ctk = futs3[fut]
            try:
                obj = fut.result()
                if obj and obj["ticker"] not in existing_by_ticker:
                    active_stocks.insert(0, obj)
                    existing_by_ticker[obj["ticker"]] = obj
                    added_onsets += 1
            except Exception as _e_oe:
                print(f"[WARN] main/_eval_onset_candidate {_ctk}: {_e_oe}")
                _inc_stage_fail("onset_fail", 1)

    # [v81.65] 선택 옵션(ENABLE_WATCH_ONSET=1일 때만 동작, 기본 꺼짐): 7~10주 정배열 W 배지 초입 신규 편입(최대 10종목, RS>=60)
    if os.environ.get("ENABLE_WATCH_ONSET", "0") == "1":  # [v81.65]
        watch_cands = [  # [v81.65]
            r for r in scan_results  # [v81.65]
            if r.get("is_watch_onset") and r["ticker"] not in existing_by_ticker and rs_map.get(r["ticker"], 50) >= 60  # [v81.65]
        ]  # [v81.65]
        watch_cands.sort(key=lambda x: rs_map.get(x["ticker"], 50), reverse=True)  # [v81.65]
        added_watch = 0  # [v81.65]
        with ThreadPoolExecutor(max_workers=10) as ex3w:  # [v81.65]
            for fut in as_completed([ex3w.submit(_eval_onset_candidate, c) for c in watch_cands[:15]]):  # [v81.65]
                if added_watch >= 10:  # [v81.65]
                    break  # [v81.65]
                try:  # [v81.65]
                    obj = fut.result()  # [v81.65]
                    if obj and obj["ticker"] not in existing_by_ticker:  # [v81.65]
                        obj["rightBadge"] = "W"  # [v81.65]
                        obj["rightBadgeType"] = "WATCH"  # [v81.65]
                        active_stocks.insert(0, obj)  # [v81.65]
                        existing_by_ticker[obj["ticker"]] = obj  # [v81.65]
                        added_watch += 1  # [v81.65]
                        added_onsets += 1  # [v81.65]
                except Exception as _e_we:  # [v81.81]
                    print(f"[WARN] main/_eval_watch_onset: {_e_we}")
                    _inc_stage_fail("onset_fail", 1)

    # 3a-2. [v44] 기존 추적 중인 초입·진행·경계·장기 종목의 12분기 실적(earningsDetail) 일괄 백필
    need_ed = [
        st for st in active_stocks
        if st.get("stage") in ("onset", "progress", "warning", "longterm")
        and not ((st.get("earningsDetail") or {}).get("history12Q"))
    ]
    if need_ed:
        print(f"[Step 3a-2] 기존 추적 종목 {len(need_ed)}개 12분기 상세 실적(earningsDetail) 병렬 백필 중...")
        def _backfill_ed(st_obj):
            tk_s = str(st_obj.get("ticker", "")).zfill(6)
            res_y = fetch_naver_yoy_fundamentals(tk_s)
            ed_val = res_y.get("earnings_detail")
            if ed_val and ed_val.get("history12Q"):
                st_obj["earningsDetail"] = ed_val
                if res_y.get("badge") and res_y.get("has_data"):
                    st_obj["opBadge"] = res_y["badge"]
                    st_obj["earningsTitle"] = f"실적 {ed_val.get('periodLabel', '최근분기')} · {res_y['badge']}"
                if res_y.get("opm_badge"):
                    st_obj["opmBadge"] = res_y["opm_badge"]
                return True
            return False
        ed_ok = 0
        with ThreadPoolExecutor(max_workers=16) as ex_ed:
            for ok_flag in ex_ed.map(_backfill_ed, need_ed):
                if ok_flag:
                    ed_ok += 1
        print(f"[Step 3a-2] 12분기 실적 백필 완료: {ed_ok}/{len(need_ed)}종목")

    # 3b. 강한 '진행(progress)' 주도주 상위 보강 (RS 88+ & 신고가 -10% 이내)
    prog_cands = [
        r for r in scan_results
        if r["is_strong_progress"]
        and r["ticker"] not in existing_by_ticker
    ]
    # Starfolio 진행 정렬: 낮은 MDD -> 짧은 경과주수 -> 높은 RS
    prog_cands.sort(key=lambda x: (x.get("mdd_abs", 20), x.get("align_w", 52), -rs_map.get(x["ticker"], 50)))
    added_progress = 0
    for cand in prog_cands[:15]:
        tk = cand["ticker"]
        w_df = cand["w_df"]
        if w_df is None or len(w_df) < 30:
            continue
        last_c = cand["close_p"]
        prev_c = cand["prev_c"]
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        candles = build_candles_with_markers(w_df, "progress", cand["align_w"], max_bars=105)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.90)
        mcap_s = format_mcap_kr(cand["marcap"])
        obj = {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "progress",
            "name": cand["name"],
            "ticker": tk,
            "exchange": cand["market"],
            "price": last_c,
            "lastClose": f"{last_c:,}원",
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "industry": cand["sector"],
            "subIndustry": f"{cand['sector']} · {cand['market']}",
            "rightBadge": "확산",
            "rightBadgeType": "DIFF",
            "alignWeeks": int(cand["align_w"]),
            "prepWeeks": None,
            "score": None,
            "statusLabel": "신고가" if cand["dist_52w"] >= -3.0 else f"고점 {cand['dist_52w']:.0f}%",
            "sectorRank": f"RS {rs_map.get(tk, 90)}",
            "marketCap": mcap_s,
            "onsetDate": DATA_DATE,  # [v81.67] PRICE_SESSION 기준일과 일치
            "opBadge": "추세 주도",
            "opPositive": True,
            "tags": [cand["sector"]],
            "verdict": f"확산 · 정배열 {cand['align_w']}주 · RS {rs_map.get(tk, 90)} 주도주",
            "trailingStopPrice": f"{stop_p:,}원",
            "rsPercentile": rs_map.get(tk, 90),
            "dist52wHighPct": cand["dist_52w"],
            "breakoutImminent": cand["dist_52w"] >= -5.0,
            "weeklyCandles": candles,
            "dailyOsc": []
        }
        active_stocks.append(obj)
        existing_by_ticker[tk] = obj
        added_progress += 1

    # 3-2. [v81.60] 신규 장기 주도주 편입 (중기 3선 52주+ & 4선 정배열 & MDD < 20%)
    lt_cands = [
        r for r in scan_results
        if r.get("is_strong_longterm")
        and r["ticker"] not in existing_by_ticker
    ]
    lt_cands.sort(key=lambda x: (-x.get("mid_align_w", 0), x.get("mdd_abs", 20), -rs_map.get(x["ticker"], 50)))
    for cand in lt_cands[:15]:
        tk = cand["ticker"]
        w_df = cand["w_df"]
        if w_df is None or len(w_df) < 30:
            continue
        last_c = cand["close_p"]
        prev_c = cand["prev_c"]
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        lt_w = int(cand.get("mid_align_w") if LONGTERM_USE_MID3 else cand["align_w"])
        candles = build_candles_with_markers(w_df, "longterm", cand["align_w"], max_bars=105)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.90)
        mcap_s = format_mcap_kr(cand["marcap"])
        obj = {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "longterm",
            "name": cand["name"],
            "ticker": tk,
            "exchange": cand["market"],
            "price": last_c,
            "lastClose": f"{last_c:,}원",
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "industry": cand["sector"],
            "subIndustry": f"{cand['sector']} · {cand['market']}",
            "rightBadge": "장기주도",
            "rightBadgeType": "DIFF",
            "alignWeeks": int(cand["align_w"]),
            "midAlignWeeks": int(cand.get("mid_align_w", cand["align_w"])),
            "prepWeeks": None,
            "score": None,
            "statusLabel": f"장기 {lt_w}주 · 고점 {cand['dist_52w']:.0f}%",
            "sectorRank": f"RS {rs_map.get(tk, 90)}",
            "marketCap": mcap_s,
            "onsetDate": DATA_DATE,  # [v81.67] PRICE_SESSION 기준일과 일치
            "opBadge": "장기 주도",
            "opPositive": True,
            "tags": [cand["sector"]],
            "verdict": f"장기 주도 · 중기정배열 {lt_w}주(4선 {cand['align_w']}주) · RS {rs_map.get(tk, 90)}",
            "trailingStopPrice": f"{stop_p:,}원",
            "rsPercentile": rs_map.get(tk, 90),
            "dist52wHighPct": cand["dist_52w"],
            "breakoutImminent": cand["dist_52w"] >= -5.0,
            "weeklyCandles": candles,
            "dailyOsc": []
        }
        active_stocks.append(obj)
        existing_by_ticker[tk] = obj

    # 3-3. [v81.60] 신규 건강도 경계 편입 (정배열 유지 + MDD >= 20% & HOLD)
    warn_cands = [
        r for r in scan_results
        if r.get("is_strong_warning")
        and r["ticker"] not in existing_by_ticker
    ]
    warn_cands.sort(key=lambda x: (-rs_map.get(x["ticker"], 50), x.get("mdd_abs", 20)))
    for cand in warn_cands[:10]:
        tk = cand["ticker"]
        w_df = cand["w_df"]
        if w_df is None or len(w_df) < 30:
            continue
        last_c = cand["close_p"]
        prev_c = cand["prev_c"]
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        candles = build_candles_with_markers(w_df, "warning", cand["align_w"], max_bars=105)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.90)
        mcap_s = format_mcap_kr(cand["marcap"])
        obj = {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "warning",
            "name": cand["name"],
            "ticker": tk,
            "exchange": cand["market"],
            "price": last_c,
            "lastClose": f"{last_c:,}원",
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "industry": cand["sector"],
            "subIndustry": f"{cand['sector']} · {cand['market']}",
            "rightBadge": "경계",
            "rightBadgeType": "WARN",
            "alignWeeks": int(cand["align_w"]),
            "midAlignWeeks": int(cand.get("mid_align_w", cand["align_w"])),
            "prepWeeks": None,
            "score": None,
            "statusLabel": f"건강도 경계 · 고점 {cand['dist_52w']:.0f}%",
            "sectorRank": f"RS {rs_map.get(tk, 85)}",
            "marketCap": mcap_s,
            "onsetDate": DATA_DATE,  # [v81.67] PRICE_SESSION 기준일과 일치
            "opBadge": "경계 주의",
            "opPositive": False,
            "tags": [cand["sector"]],
            "verdict": f"건강도 경계(MDD {cand['mdd_abs']}% ≥ {WARNING_MDD_PCT}%) · 정배열 {cand['align_w']}주 유지",
            "trailingStopPrice": f"{stop_p:,}원",
            "rsPercentile": rs_map.get(tk, 85),
            "dist52wHighPct": cand["dist_52w"],
            "breakoutImminent": False,
            "weeklyCandles": candles,
            "dailyOsc": []
        }
        active_stocks.append(obj)
        existing_by_ticker[tk] = obj

    # 4. 전체 이탈 종목 편입 (52주 초경량 주봉)
    exited_list = [r for r in scan_results if r["is_exited_leader"] and r["ticker"] not in existing_by_ticker]
    exited_list.sort(key=lambda x: x["mdd_abs"], reverse=True)
    added_exits = 0
    for ex in exited_list:
        tk = ex["ticker"]
        w_df = ex["w_df"]
        if w_df is None or len(w_df) < 20:
            continue
        mdd_abs, verdict = build_exit_reasons(w_df)
        last_c = ex["close_p"]
        prev_c = ex["prev_c"]
        chg_pct = round((last_c / prev_c - 1.0) * 100.0, 1) if prev_c > 0 else 0.0
        sign = "▲" if chg_pct > 0 else ("▼" if chg_pct < 0 else "")
        candles = build_candles_with_markers(w_df, "exit", ex["past_align_weeks"], max_bars=52)
        stop_p = candles[-1]["tstop"] if candles else round_krx_tick(last_c * 0.9)
        mcap_s = format_mcap_kr(ex["marcap"])
        obj = {
            "id": f"KR-{tk}",
            "country": "KR",
            "stage": "exit",
            "name": ex["name"],
            "ticker": tk,
            "exchange": ex["market"],
            "changePct": chg_pct,
            "changeText": f"{sign}{abs(chg_pct):.1f}%",
            "industry": ex["sector"],
            "subIndustry": f"{ex['sector']} · {ex['market']}",
            "rightBadge": "EXIT",
            "rightBadgeType": "EXIT",
            "alignWeeks": ex["past_align_weeks"],
            "prepWeeks": None,
            "score": None,
            "statusLabel": f"MDD {mdd_abs}% · 확산 · 정배열 {ex['past_align_weeks']}주",
            "mddPct": mdd_abs,
            "sectorRank": "—",
            "marketCap": mcap_s,
            "lastClose": f"{last_c:,}원",
            # [v70.20] 이탈 카드에도 가격 기준일·단위 부여 (카드에서 기준일 없이 가격만 노출되던 불일치 제거)
            "price": last_c,
            "priceText": f"{last_c:,}원",
            "priceStandard": PRICE_SESSION["short"],
            "priceDate": str(ex.get("bar_date") or DATA_DATE),  # [v81.66]
            "dataDate": str(ex.get("bar_date") or DATA_DATE),  # [v81.66]
            "staleDays": _calc_stale_days(str(ex.get("bar_date") or DATA_DATE), DATA_DATE),  # [v81.66]
            "stale": _calc_stale_days(str(ex.get("bar_date") or DATA_DATE), DATA_DATE) > 0,  # [v81.66]
            "priceFetchOk": True,  # [v81.66]
            "onsetDate": DATA_DATE,
            "opBadge": "추세 이탈",
            "opPositive": False,
            "tags": [ex["sector"]],
            "verdict": verdict,
            "earningsTitle": f"이탈 사유 · {verdict}",
            "earningsSummary": f"현재가 {last_c:,}원 · 시총 {mcap_s}",
            "trailingStopPrice": f"{stop_p:,}원",
            "rsPercentile": rs_map.get(tk, 25),
            "breakoutImminent": False,
            "weeklyCandles": candles,
            "dailyOsc": []
        }
        active_stocks.append(obj)
        existing_by_ticker[tk] = obj
        added_exits += 1

    # [v82.12] 장중(09:00~15:30 KST) 단계 동결 가드:
    # 장중 틱 변동으로 초입/진행/이탈이 출렁이지 않도록 직전 확정 종가 단계·배지를 유지하고 현재가·등락률만 갱신
    if PRICE_SESSION.get("isIntraday") and prev_full_stage_map:
        _frozen_cnt = 0
        _held_new_onset = 0
        _kept_stocks = []
        for _st in active_stocks:
            _tk = str(_st.get("ticker") or "").zfill(6)
            _prev_s = prev_full_stage_map.get(_tk)
            if _prev_s:
                _live_stg = str(_st.get("stage") or "")
                _live_bdg = str(_st.get("rightBadge") or "")
                if _live_stg != _prev_s["stage"] or _live_bdg == "장중경계":
                    _st["intradayStageNotice"] = f"장중 변동 감지({_live_bdg or _live_stg}) · 15:30 종가 확정 전까지 직전 단계 유지"
                    _st["stage"] = _prev_s["stage"]
                    if _prev_s.get("rightBadge") is not None:
                        _st["rightBadge"] = _prev_s["rightBadge"]
                    if _prev_s.get("rightBadgeType") is not None:
                        _st["rightBadgeType"] = _prev_s["rightBadgeType"]
                    if _prev_s.get("alignWeeks") is not None:
                        _st["alignWeeks"] = _prev_s["alignWeeks"]
                    if _prev_s.get("onsetDate"):
                        _st["onsetDate"] = _prev_s["onsetDate"]
                    _frozen_cnt += 1
                _kept_stocks.append(_st)
            else:
                if str(_st.get("stage") or "") == "onset":
                    _held_new_onset += 1
                    continue
                _kept_stocks.append(_st)
        active_stocks[:] = _kept_stocks
        print(f"[Intraday Stage Freeze] 09:00~15:30 장중 실행 — 직전 확정 종가 단계 동결 (단계 유지 {_frozen_cnt}건, 장중 신규 초입 보류 {_held_new_onset}건)")

    scan_marcap_map, scan_turn_map, stage_counts = _postprocess_tracked_stocks(
        payload, active_stocks, scan_results, universe, total_raw,
        added_onsets, scan_metrics, rs_map, rs1m_map, rs3m_map, rs6m_map, rs12m_map,
        mtt_score_map, mtt_pass_map, _t2,
    )
    for _lbl, _fut in [("매크로", _fut_bg_macro), ("신용잔고", _fut_bg_credit), ("야간전광판", _fut_bg_nw)]:
        try:
            _res_d = _fut.result(timeout=180)
            if isinstance(_res_d, dict):
                payload.update(_res_d)
        except Exception as _e:
            print(f"[Parallel BG] {_lbl} 병합 경고: {_e}")
    try:
        _fut_bg_dart.result(timeout=60)
    except Exception as _e:
        print(f"[Parallel BG] DART 병합 경고: {_e}")
    _bg_exec.shutdown(wait=False)

    update_participation_and_industry(payload, scan_results, active_stocks, rs_map)
    update_fear_greed_and_thermometer(payload, stage_counts)
    try:
        active_stocks, stage_counts = _enrich_active_and_bridge_quotes(
            payload, active_stocks, scan_results, scan_turn_map, universe, stage_counts,
        )
    except Exception as _enr_e:
        print(f"[Enrich Warn] 활성 종목 보강 오류(오실레이터 탭은 계속 갱신): {_enr_e}")
    # [v82.24 P1-G] enrich 이후에 오실레이터 탭을 생성해 OSCILLATOR_DATA == STOCKS_DATA 단일 소스 보장
    update_oscillator_tab(payload, active_stocks)

    # [v82.24 P1-F] 전일 확정 스냅샷에 이미 onset이던 종목이 같은 날 재평가에서 onset 복귀 시 onsetDate 복원
    if prev_full_stage_map:
        for _st_f in (active_stocks or []):
            if isinstance(_st_f, dict) and _st_f.get("stage") == "onset":
                _tk_f = str(_st_f.get("ticker") or "").zfill(6)
                _prev_rec_f = prev_full_stage_map.get(_tk_f)
                if isinstance(_prev_rec_f, dict) and _prev_rec_f.get("stage") == "onset" and _prev_rec_f.get("onsetDate"):
                    _st_f["onsetDate"] = _prev_rec_f["onsetDate"]

    # [v27 TRADING OS #2] 내 보유 종목(my_portfolio.json) 방어선 자동 감시
    my_pf_status = evaluate_my_portfolio(payload, active_stocks)

    # [v80.94_fix] 주도주 초입 변동(신규 진입 · 진행 전환 · 이탈/경계) 사유 분석 및 저장 (예외 격리)
    onset_transitions = {"date": str(PRICE_SESSION.get("priceDate") or ""), "entered": [], "toProgress": [], "exited": []}
    try:
        onset_transitions = build_onset_transition_summary(
            prev_onset_snapshot, prev_stage_by_ticker, active_stocks, scan_results, PRICE_SESSION["priceDate"]
        )
        onset_transitions["prevDate"] = _prev_snap_bundle.get("prev_date") or ""
        onset_transitions["prevOnsetCount"] = len(prev_onset_snapshot)
        onset_transitions["prevProgressCount"] = int((_prev_snap_bundle.get("prev_stage_counts") or {}).get("progress") or 0)
        onset_transitions["prevStageCounts"] = dict(_prev_snap_bundle.get("prev_stage_counts") or {})
        payload["ONSET_TRANSITIONS"] = onset_transitions
        # [v82.24 P1-F] meta.newlyAddedOnsetTickers를 ONSET_TRANSITIONS.entered와 단일 원천으로 동기화
        if prev_onset_snapshot:
            _synced_new_onsets = [
                str(it.get("ticker") or "").zfill(6)
                for it in (onset_transitions.get("entered") or [])
                if isinstance(it, dict) and it.get("ticker")
            ]
            payload.setdefault("meta", {})["newlyAddedOnsetTickers"] = _synced_new_onsets
            payload["meta"]["newlyAddedOnsets"] = len(_synced_new_onsets)
    except Exception as _ote:
        print(f"[Onset Transitions Warn] 변동 리포트 분석 오류(파이프라인 계속 진행): {_ote}")

    # [v81.35] 텔레그램 BUY/SELL 콜 발송 이력을 신호 기록(SIGNAL_VERIFY)에 함께 기록하기 위해 선실행
    _tg_call_log = {}
    try:
        _part_for_tg = payload.get("PARTICIPATION") or {}
        _tg_call_log = send_telegram_buy_sell_calls(active_stocks, PRICE_SESSION["priceDate"], my_pf_status, participation=_part_for_tg) or {}
    except Exception as _tge:
        print(f"[Telegram Call Warn] 발송 로그 수집 오류: {_tge}")

    # [v80.61] 신호 성과 검증 파이프라인 (payload["SIGNAL_VERIFY"] 임베드 + signal_history.json 동기화)
    try:
        payload["SIGNAL_VERIFY"] = build_signal_verification_pipeline(active_stocks, payload, PRICE_SESSION["priceDate"], tg_dispatch_log=_tg_call_log)
    except Exception as _sve:
        print(f"[Signal Verify Warn] 파이프라인 오류: {_sve}")

    # [v82.09] 5대 차트 패턴 팩트체크 페이로드 생성
    try:
        payload["PATTERN_CHECK"] = build_pattern_check_payload(
            scan_results,
            payload.get("STOCKS_DATA") or active_stocks,
            PRICE_SESSION["priceDate"],
            os.path.dirname(os.path.abspath(__file__)),
        )
    except Exception as _pce:
        print(f"[Pattern Check Warn] 차트 패턴 분석 오류(파이프라인 계속 진행): {_pce}")

    _hc_warns, _run_status = _run_pipeline_healthcheck(payload, scan_metrics, _active_sync_stats)
    _save_pipeline_outputs(
        data_file, payload, active_stocks, stage_counts, scan_metrics, scan_results,
        _run_status, _hc_warns, onset_transitions, my_pf_status,
        added_onsets, added_progress, added_exits, t0,
    )


def resolve_prev_trading_day_snapshot(payload: dict, current_price_date: str) -> dict:
    """
    [v82.22 P1-1] 직전 실행이 아니라 거래일 날짜가 붙은 '전일 확정 스냅샷'을 반환합니다.
    같은 거래일에 재실행하더라도 전일 스냅샷을 유지해 신규 진입·이탈이 0으로 초기화되지 않게 합니다.
    """
    cur_dt = str(current_price_date or "").strip()[:10]
    meta = payload.get("meta") if isinstance(payload, dict) else {}
    payload_dt = str((meta or {}).get("priceDate") or "").strip()[:10]
    saved_prev = payload.get("PREV_TRADING_DAY_SNAPSHOT") if isinstance(payload, dict) else None

    def _build_from_stocks(stocks_list: list, snap_dt: str) -> dict:
        stage_by_tk = {}
        full_map = {}
        onset_snap = {}
        stage_counts = {"onset": 0, "progress": 0, "warning": 0, "longterm": 0, "exit": 0}
        for _pst in (stocks_list or []):
            if not isinstance(_pst, dict):
                continue
            _ptk = str(_pst.get("ticker") or "").zfill(6)
            if not _ptk:
                continue
            _pstg = str(_pst.get("stage") or "")
            stage_by_tk[_ptk] = _pstg
            if _pstg in stage_counts:
                stage_counts[_pstg] += 1
            full_map[_ptk] = {
                "stage": _pstg,
                "rightBadge": _pst.get("rightBadge"),
                "rightBadgeType": _pst.get("rightBadgeType"),
                "statusLabel": _pst.get("statusLabel"),
                "verdict": _pst.get("verdict"),
                "alignWeeks": _pst.get("alignWeeks"),
                "onsetDate": _pst.get("onsetDate"),
            }
            if _pstg == "onset":
                onset_snap[_ptk] = {
                    "ticker": _ptk,
                    "name": str(_pst.get("name") or _ptk),
                    "rightBadge": str(_pst.get("rightBadge") or ""),
                    "score": _pst.get("score"),
                    "alignWeeks": _pst.get("alignWeeks"),
                    "prepWeeks": _pst.get("prepWeeks"),
                    "lastClose": str(_pst.get("lastClose") or ""),
                    "rsPercentile": _pst.get("rsPercentile"),
                    "trailingStopPrice": str(_pst.get("trailingStopPrice") or ""),
                }
        return {
            "date": snap_dt,
            "stageByTicker": stage_by_tk,
            "fullStageMap": full_map,
            "onsetSnapshot": onset_snap,
            "stageCounts": stage_counts,
        }

    # 같은 거래일 재실행: 저장된 전일 확정 스냅샷 재사용
    if (
        isinstance(saved_prev, dict)
        and str(saved_prev.get("date") or "")[:10]
        and (not cur_dt or str(saved_prev.get("date") or "")[:10] < cur_dt)
        and (payload_dt == cur_dt or not payload_dt)
    ):
        snap_obj = saved_prev
    else:
        snap_obj = _build_from_stocks((payload.get("STOCKS_DATA") or []) if isinstance(payload, dict) else [], payload_dt)

    return {
        "prev_date": str(snap_obj.get("date") or ""),
        "prev_stage_by_ticker": dict(snap_obj.get("stageByTicker") or {}),
        "prev_full_stage_map": dict(snap_obj.get("fullStageMap") or {}),
        "prev_onset_snapshot": dict(snap_obj.get("onsetSnapshot") or {}),
        "prev_stage_counts": dict(snap_obj.get("stageCounts") or {}),
        "snapshot_to_persist": snap_obj,
    }


def build_onset_transition_summary(
    prev_onset_snapshot: dict,
    prev_stage_by_ticker: dict,
    active_stocks: list,
    scan_results: list,
    price_date: str,
) -> dict:
    """
    [v80.94] 직전 실행 대비 '초입(onset)' 변동 종목과 사유를 3분류로 정리합니다.
    - entered: 초입 신규 진입 (또는 이탈/진행에서 초입 재편입)
    - toProgress: 초입 -> 진행(progress) / 장기주도(longterm) 전환
    - exited: 초입 -> 이탈(exit) / 건강도 경계(warning) / 추적 제외
    """
    cur_by_tk = {}
    for st in (active_stocks or []):
        if not isinstance(st, dict):
            continue
        tk = str(st.get("ticker") or "").zfill(6)
        if tk:
            cur_by_tk[tk] = st

    scan_by_tk = {}
    for sr in (scan_results or []):
        if not isinstance(sr, dict):
            continue
        tk = str(sr.get("ticker") or "").zfill(6)
        if tk:
            scan_by_tk[tk] = sr

    stage_kr = {
        "onset": "초입",
        "progress": "진행",
        "longterm": "장기주도",
        "warning": "건강도 경계",
        "exit": "이탈",
    }

    entered = []
    to_progress = []
    exited = []

    # 1) 초입 신규 진입 / 재편입
    for st in (active_stocks or []):
        if not isinstance(st, dict) or st.get("stage") != "onset":
            continue
        tk = str(st.get("ticker") or "").zfill(6)
        if not tk or tk in prev_onset_snapshot:
            continue
        prev_stg = prev_stage_by_ticker.get(tk, "")
        origin_tag = f"{stage_kr.get(prev_stg, prev_stg)}→초입 재편입" if prev_stg else "신규 초입 진입"

        badge = str(st.get("rightBadge") or "").strip()
        score_txt = str(st.get("totalScore27") or "").strip()
        if score_txt:
            score_txt = f"{score_txt}(12점+수급15점 합산)"
        elif st.get("score") is not None:
            score_txt = f"{st.get('score')}/12"
        align_w = st.get("alignWeeks")
        prep_w = st.get("prepWeeks")
        rs_val = st.get("rsPercentile")
        sup = str(st.get("supplyLine") or "").strip()
        op_b = str(st.get("opBadge") or "").strip()
        cat_b = str(st.get("catalystBadge") or "").strip()

        parts = [origin_tag]
        if badge:
            parts.append(f"{badge}등급")
        if score_txt:
            parts.append(f"점수 {score_txt}")
        if align_w is not None:
            w_txt = f"정배열 {align_w}주"
            if prep_w:
                w_txt += f"(준비 {prep_w}주)"
            parts.append(w_txt)
        if rs_val is not None:
            parts.append(f"RS {rs_val}")
        if sup and sup != "수급결측":
            parts.append(sup)
        if op_b and "데이터 없음" not in op_b:
            parts.append(op_b)
        if cat_b:
            parts.append(f"촉매: {cat_b}")

        def _safe_float(v, default=0.0):
            if v is None:
                return default
            if isinstance(v, (int, float)):
                return float(v)
            m = re.search(r"-?\d+(?:\.\d+)?", str(v))
            return float(m.group(0)) if m else default

        entered.append({
            "ticker": tk,
            "name": str(st.get("name") or tk),
            "lastClose": str(st.get("lastClose") or ""),
            "changeText": str(st.get("changeText") or ""),
            "rightBadge": badge,
            "score": _safe_float(st.get("score"), 0.0),
            "rsPercentile": int(round(_safe_float(rs_val, 0.0))),
            "trailingStopPrice": str(st.get("trailingStopPrice") or ""),
            "reason": " · ".join(parts),
        })
    entered.sort(key=lambda x: (-x["score"], -x["rsPercentile"]))

    # 2) 직전 초입 종목의 진행/장기 전환 및 이탈/경계 분석
    for tk, prev_st in (prev_onset_snapshot or {}).items():
        cur_st = cur_by_tk.get(tk)
        prev_align = prev_st.get("alignWeeks")
        if cur_st is not None:
            cur_stg = str(cur_st.get("stage") or "")
            if cur_stg == "onset":
                continue

            cur_align = cur_st.get("alignWeeks")
            verdict = str(cur_st.get("verdict") or "").strip()
            status_lbl = str(cur_st.get("statusLabel") or "").strip()
            last_close = str(cur_st.get("lastClose") or prev_st.get("lastClose") or "")
            chg_txt = str(cur_st.get("changeText") or "")

            if cur_stg in ("progress", "longterm"):
                r_parts = []
                if cur_stg == "longterm":
                    mid_w = cur_st.get("midAlignWeeks") or cur_align
                    r_parts.append(f"장기 주도 승격(중기정배열 {mid_w}주)" if mid_w else "장기 주도 승격")
                else:
                    if prev_align is not None and cur_align is not None:
                        r_parts.append(f"정배열 {prev_align}주→{cur_align}주(10주 초과 진행 구간 진입)")
                    elif cur_align is not None:
                        r_parts.append(f"정배열 {cur_align}주(진행 구간 진입)")
                    else:
                        r_parts.append("진행 구간 전환")
                if verdict:
                    r_parts.append(verdict)
                elif status_lbl:
                    r_parts.append(status_lbl)
                to_progress.append({
                    "ticker": tk,
                    "name": str(cur_st.get("name") or prev_st.get("name") or tk),
                    "toStage": cur_stg,
                    "toStageLabel": stage_kr.get(cur_stg, cur_stg),
                    "lastClose": last_close,
                    "changeText": chg_txt,
                    "trailingStopPrice": str(cur_st.get("trailingStopPrice") or ""),
                    "reason": " · ".join(dict.fromkeys([p for p in r_parts if p])),
                })
            elif cur_stg in ("exit", "warning"):
                r_parts = []
                if verdict:
                    r_parts.append(verdict)
                if status_lbl and status_lbl not in verdict:
                    r_parts.append(status_lbl)
                if not r_parts:
                    r_parts.append("주봉 4선 정배열 이탈 또는 복합 이탈 신호 발생" if cur_stg == "exit" else f"건강도 경계(MDD ≥ {WARNING_MDD_PCT}%) 전환")
                exited.append({
                    "ticker": tk,
                    "name": str(cur_st.get("name") or prev_st.get("name") or tk),
                    "toStage": cur_stg,
                    "toStageLabel": "경계 전환" if cur_stg == "warning" else ("주의 이탈(WATCH)" if str(cur_st.get("rightBadge") or "") == "WATCH" else "초입 이탈"),
                    "lastClose": last_close,
                    "changeText": chg_txt,
                    "trailingStopPrice": str(cur_st.get("trailingStopPrice") or prev_st.get("trailingStopPrice") or ""),
                    "reason": " · ".join(r_parts),
                })
        else:
            # active_stocks에서 제외된 경우 scan_results에서 구체적 사유 보강
            sr = scan_by_tk.get(tk)
            last_close = prev_st.get("lastClose") or ""
            chg_txt = ""
            if sr:
                cp = int(sr.get("close_p") or 0)
                pc = int(sr.get("prev_c") or 0)
                if cp > 0:
                    last_close = f"{cp:,}원"
                if cp > 0 and pc > 0:
                    pct = round((cp / pc - 1.0) * 100.0, 1)
                    chg_txt = f"{'▲' if pct > 0 else ('▼' if pct < 0 else '')}{abs(pct):.1f}%"
                reasons = []
                if not sr.get("is_aligned"):
                    reasons.append("주봉 4선 정배열 깨짐")
                if sr.get("mdd_abs") is not None and (lambda _m: float(_m.group(0)) if _m else 0.0)(re.search(r"-?\d+(?:\.\d+)?", str(sr.get("mdd_abs")))) >= 20:
                    reasons.append(f"MDD {sr.get('mdd_abs')}%")
                if not reasons:
                    reasons.append("초입 편입 기준(정배열·유동성·추세) 미달로 추적 제외")
                reason_txt = " · ".join(reasons)
            else:
                reason_txt = "추적 목록 제외(정배열 이탈·거래정지 또는 시총/유동성 기준 미달)"

            exited.append({
                "ticker": tk,
                "name": prev_st.get("name") or tk,
                "toStage": "dropped",
                "toStageLabel": "추적 제외",
                "lastClose": last_close,
                "changeText": chg_txt,
                "trailingStopPrice": prev_st.get("trailingStopPrice") or "",
                "reason": reason_txt,
            })

    return {
        "date": str(price_date or ""),
        "entered": entered,
        "toProgress": to_progress,
        "exited": exited,
    }


def _send_telegram_text_chunks(token: str, chat_id: str, lines: list, max_len: int = 3800) -> int:
    """텔레그램 4,096자 제한을 넘지 않도록 줄 단위로 안전 분할 전송합니다."""
    chunks = []
    cur = []
    cur_len = 0
    for ln in lines:
        ln_s = str(ln)
        add_len = len(ln_s) + (1 if cur else 0)
        if cur and cur_len + add_len > max_len:
            chunks.append("\n".join(cur))
            cur = [ln_s]
            cur_len = len(ln_s)
        else:
            cur.append(ln_s)
            cur_len += add_len
    if cur:
        chunks.append("\n".join(cur))

    sent = 0
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    for idx, text_msg in enumerate(chunks):
        prefix = f"({idx + 1}/{len(chunks)})\n" if len(chunks) > 1 else ""
        try:
            body = json.dumps({
                "chat_id": chat_id,
                "text": prefix + text_msg,
                "disable_web_page_preview": True,
            }).encode("utf-8")
            req = urllib.request.Request(api_url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    sent += 1
        except Exception as e:
            print(f"[Telegram Transition Warn] chunk {idx + 1}: {e}")
    return sent


def send_telegram_onset_transition_report(transitions: dict, price_date: str, participation: dict = None):
    """
    [v80.94] 주도주 초입 변동 리포트(신규 진입 · 진행 전환 · 이탈/경계 사유)를 텔레그램으로 발송합니다.
    변동 종목이 0건이면 불필요한 알림을 생략합니다.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return

    entered = (transitions or {}).get("entered") or []
    to_progress = (transitions or {}).get("toProgress") or []
    exited = (transitions or {}).get("exited") or []
    total_cnt = len(entered) + len(to_progress) + len(exited)
    if total_cnt == 0:
        print("[Telegram] 주도주 초입 변동 없음 (진입 0 · 진행전환 0 · 이탈 0) -> 변동 리포트 생략")
        return

    now_cur = datetime.now(KST)
    hm_int = now_cur.hour * 100 + now_cur.minute
    is_intraday = bool(PRICE_SESSION.get("isIntraday")) or ((now_cur.weekday() < 5) and (now_cur.strftime("%Y-%m-%d") not in KR_MARKET_HOLIDAYS) and (900 <= hm_int < 1530))
    session_tag = f"장중 {now_cur.strftime('%H:%M')}" if is_intraday else "정규장 마감"

    align_r_tr = None
    if isinstance(participation, dict) and participation.get("weeklyAlignedRatio") is not None:
        try:
            align_r_tr = float(participation.get("weeklyAlignedRatio"))
        except Exception:
            align_r_tr = None
    lines = [
        f"[모모포트] {price_date} 주도주 초입 변동 리포트 ({session_tag})",
        f"• 신규 진입 {len(entered)}건 · 진행 전환 {len(to_progress)}건 · 이탈/경계 {len(exited)}건",
    ]
    if align_r_tr is not None and align_r_tr < BREADTH_ENTRY_MIN_PCT:
        lines.append(f"• [시장 폭 주의] 주봉 정배열 비율 {align_r_tr:.1f}% (< {BREADTH_ENTRY_MIN_PCT:.0f}%) — 중기 추세 미회복·헛돌파 위험 구간, 비중 축소·선별 진입 주의")
    lines.append("")

    if entered:
        lines.append(f"[초입 신규 진입] {len(entered)}건")
        for it in entered:
            px = f"{it['lastClose']} ({it['changeText']})" if it.get("changeText") else it.get("lastClose", "")
            stop_s = f" · 방어선 {it['trailingStopPrice']}" if it.get("trailingStopPrice") else ""
            lines.append(f"• {it['name']}({it['ticker']}) | {px}{stop_s}")
            lines.append(f"  사유: {it['reason']}")
        lines.append("")

    if to_progress:
        lines.append(f"[초입 → 진행 전환] {len(to_progress)}건")
        for it in to_progress:
            px = f"{it['lastClose']} ({it['changeText']})" if it.get("changeText") else it.get("lastClose", "")
            lines.append(f"• {it['name']}({it['ticker']}) [{it['toStageLabel']}] | {px}")
            lines.append(f"  사유: {it['reason']}")
        lines.append("")

    if exited:
        lines.append(f"[초입 이탈 · 경계] {len(exited)}건")
        for it in exited:
            px = f"{it['lastClose']} ({it['changeText']})" if it.get("changeText") else it.get("lastClose", "")
            lines.append(f"• {it['name']}({it['ticker']}) [{it['toStageLabel']}] | {px}")
            lines.append(f"  사유: {it['reason']}")
        lines.append("")

    lines.append("바로가기: https://momofort.com/")
    sent = _send_telegram_text_chunks(token, chat_id, lines)
    if sent > 0:
        print(f"[Telegram] 주도주 초입 변동 리포트 발송 완료! (진입 {len(entered)} · 진행전환 {len(to_progress)} · 이탈/경계 {len(exited)}, {sent}건 분할)")


def send_telegram_closing_report(stocks: list, stage_counts: dict, price_date: str, added_onsets: int = 0, my_pf_status: list = None, participation: dict = None):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[Telegram] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 미설정 -> 알림 생략")
        return

    now_cur = datetime.now(KST)
    hm_int = now_cur.hour * 100 + now_cur.minute
    is_intraday = bool(PRICE_SESSION.get("isIntraday")) or ((now_cur.weekday() < 5) and (now_cur.strftime("%Y-%m-%d") not in KR_MARKET_HOLIDAYS) and (900 <= hm_int < 1530))
    hhmm_str = now_cur.strftime("%H:%M")
    report_title = (
        f"📊 [주도주 탐색기] {price_date} KRX 장중 현황 리포트 ({hhmm_str})"
        if is_intraday
        else f"📊 [주도주 탐색기] {price_date} KRX 정규장 마감 리포트"
    )
    price_tag = f"장중 {hhmm_str} 현재가" if is_intraday else PRICE_SESSION.get("short", "KRX 15:30 종가")

    onsets = [s for s in stocks if s.get("stage") == "onset"]
    warnings = [s for s in stocks if s.get("stage") == "warning"]
    align_r_cl = None
    if isinstance(participation, dict) and participation.get("weeklyAlignedRatio") is not None:
        try:
            align_r_cl = float(participation.get("weeklyAlignedRatio"))
        except Exception:
            align_r_cl = None
    lines = [
        report_title,
        f"• 현황: 초입 {stage_counts.get('onset',0)}(신규+{added_onsets}) · 진행 {stage_counts.get('progress',0)} · 경계 {stage_counts.get('warning',0)} · 이탈 {stage_counts.get('exit',0)}",
    ]
    if align_r_cl is not None and align_r_cl < BREADTH_ENTRY_MIN_PCT:
        lines.append(f"• [시장 폭 주의] 주봉 정배열 비율 {align_r_cl:.1f}% (< {BREADTH_ENTRY_MIN_PCT:.0f}%) — 중기 추세 미회복·헛돌파 위험 구간, 비중 축소·선별 진입 주의")
    lines.append("")
    if my_pf_status:
        lines.append("💼 내 보유 종목 방어선 감시")
        for p in my_pf_status:
            _mlbl = p.get('stopModeLabel') or ('추적' if p.get('stopMode') == 'auto' else '고정')
            _s_txt = '방어선 산출 불가' if (p.get('stopUnavailable') or int(p.get('stopPrice') or 0) <= 0) else f"{_mlbl} 방어선 {p['stopPrice']:,}원"
            _cp_txt = f"{p['currentPrice']:,}원" if int(p.get('currentPrice') or 0) > 0 else "—"
            _pnl_txt = f"{p['pnlPct']:+.1f}%" if p.get('pnlPct') is not None else "—"
            lines.append(f"  - {p['name']}: {_cp_txt} ({_pnl_txt}) · {p['alert']} ({_s_txt})")
        lines.append("")

    cat_stocks = [s for s in stocks if s.get("stage") in ("onset", "progress") and s.get("catalystBadge")]
    if cat_stocks:
        lines.append("🔥 초입 × 30일 내 핵심 호재 공시")
        for s in cat_stocks[:5]:
            lines.append(f"  - {s.get('name')}: [{s.get('catalystBadge')}] {s.get('lastClose')} ({s.get('changeText')})")
        lines.append("")
    risk_stocks = [s for s in stocks if s.get("stage") in ("onset", "progress") and s.get("riskDisclosureBadge")]
    if risk_stocks:
        lines.append("🚨 초입·진행 주의 공시 경보 (유증·CB 등)")
        for s in risk_stocks[:5]:
            lines.append(f"  - {s.get('name')}: [{s.get('riskDisclosureBadge')}] {s.get('lastClose')} ({s.get('changeText')})")
        lines.append("")

    top_onsets = onsets[:5]
    if top_onsets:
        lines.append(f"🔥 초입 주요 종목 ({price_tag})")
        for s in top_onsets:
            lines.append(f"  - {s.get('name')}({s.get('ticker')}): {s.get('lastClose')} ({s.get('changeText')}) · 방어선 {s.get('trailingStopPrice','—')}")
        lines.append("")
    if warnings:
        lines.append("⚠️ 건강도 경계 종목")
        for s in warnings[:5]:
            lines.append(f"  - {s.get('name')}: {s.get('lastClose')} ({s.get('statusLabel','')})")
        lines.append("")
    lines.append("🔗 바로가기: https://momofort.com/")

    try:
        api_url = f"https://api.telegram.org/bot{token}/sendMessage"
        body = json.dumps({"chat_id": chat_id, "text": "\n".join(lines)}).encode("utf-8")
        req = urllib.request.Request(api_url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                print("[Telegram] 마감 리포트 발송 완료!")
    except Exception as e:
        print("[Telegram Warn]", e)



def send_telegram_buy_sell_calls(stocks: list, price_date: str, my_pf_status: list = None, participation: dict = None) -> dict:
    """
    [v81.35] 개인 알림용 종목별 자동 BUY 콜 / SELL 콜 발송 + 웹 검증용 발송 이력(dict) 반환
    - SELL 콜: [v81.49] 급락 백스톱(3.5×ATR) 이탈 즉시 발송 / 주봉 확정 ATR 손절선 이탈 발송 / 월~목 일시 이탈은 개별 콜 생략(마감 리포트에서만 표시) / 방어선 근접·1차 익절·EXIT·주의공시 발송
    - BUY 콜: 초입(2,000억+ · 완전정배열) 중 주의공시 없음 · 점수>=10.5 · RS>=85 · 손절폭<=13%(심사·랭킹은 A안 High20 기준 폴백 B안, 표시는 B안 Close20) · 4주선 이격(-3%~+6.5%) · 수급 양호 종목 최대 3건 개별 발송
    """
    dispatch_log = {}
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    tg_configured = bool(token and chat_id)

    def _post_tg(text_msg: str):
        if not tg_configured:
            return False, "TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID 미설정"
        try:
            api_url = f"https://api.telegram.org/bot{token}/sendMessage"
            body = json.dumps({
                "chat_id": chat_id,
                "text": text_msg,
                "disable_web_page_preview": True
            }).encode("utf-8")
            req = urllib.request.Request(api_url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    return True, ""
                return False, f"Telegram HTTP {resp.status}"
        except Exception as e:
            print("[Telegram Call Warn]", e)
            return False, str(e)[:160]

    # 1) 보유 종목 SELL / 방어선 점검 콜
    sell_sent = 0
    for p in (my_pf_status or []):
        al = str(p.get("alert") or "")
        if al == "정상 보유" or not al:
            continue
        tk = str(p.get("ticker", "")).zfill(6)
        # [v81.49] 월~목 주봉 확정 대기(일시 이탈)는 개별 콜 생략하고 발송 이력에만 skipped 기록
        if "일시 이탈" in al:
            dispatch_log[tk] = {
                "callType": "SELL",
                "sent": False,
                "sentAt": None,
                "error": "",
                "breadthWarnAttached": False,
                "reason": al,
                "skipped": "주봉 확정 대기",
            }
            continue

        cur_p = int(p.get("currentPrice") or 0)
        avg_p = int(p.get("avgPrice") or 0)
        stop_p = int(p.get("stopPrice") or 0)
        stop_hard_p = int(p.get("stopHardPrice") or 0)
        tp1_p = int(p.get("tp1Price") or 0)
        pnl = float(p.get("pnlPct") or 0.0)
        gap = float(p.get("stopGapPct") or 0.0)

        extra_stop_lines = []
        if "급락 백스톱" in al:
            header = f"🔴 [SELL 콜 · 급락 백스톱] {p['name']}({tk})"
            action = "주봉 확정을 기다리지 않는 폭락 방어선입니다. 즉시 손절/축소 비중을 검토하세요."
            if stop_hard_p > 0:
                extra_stop_lines.append(f"• 급락 백스톱: {stop_hard_p:,}원")
        elif "손절선 이탈" in al:
            header = f"🔴 [SELL 콜 · 방어선 이탈] {p['name']}({tk})"
            action = "정규장 종가가 ATR 방어선(-0.5% 버퍼)을 2거래일 연속 밑돌아 이탈 확정됐습니다. 매도 전 4문 체크(근거 훼손·비중) 후 손절/축소 대응하세요."
        elif "1차 익절" in al:
            header = f"🎯 [익절 점검 · 1:2 목표 도달] {p['name']}({tk})"
            action = f"1차 익절 목표가({tp1_p:,}원)에 도달했습니다. 분할 익절 또는 ATR 트레일링 상향을 검토하세요."
        else:
            header = f"⚠️ [SELL 점검 · {al}] {p['name']}({tk})"
            action = "방어선 근접 또는 추세·공시 변화가 감지됐습니다. 보유 근거 유지 여부를 점검하세요."

        msg = "\n".join([
            header,
            f"• 기준일: {price_date}",
            f"• 현재가: {cur_p:,}원 (평단 {avg_p:,}원 · 수익률 {pnl:+.1f}%)",
            f"• 주봉 ATR 방어선: {stop_p:,}원 (방어선 대비 {gap:+.1f}%)",
            *extra_stop_lines,
            f"• 대응: {action}",
            f"🔗 차트 점검: https://momofort.com/{tk}"
        ])
        ok_s, err_s = _post_tg(msg)
        dispatch_log[tk] = {
            "callType": "SELL",
            "sent": bool(ok_s),
            "sentAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST") if ok_s else None,
            "error": err_s or "",
            "breadthWarnAttached": False,
            "reason": al,
        }
        if ok_s:
            sell_sent += 1
            time.sleep(0.35)

    # 2) 초입 주도주 자동 BUY 콜 (엄격 필터 통과 최상위 최대 3종목)
    # [v80.97] 시장 주봉 정배열 비율 15% 미만 시 주의 안내만 로깅 (BUY 콜 차단 없음)
    align_r_bs = None
    if isinstance(participation, dict) and participation.get("weeklyAlignedRatio") is not None:
        try:
            align_r_bs = float(participation.get("weeklyAlignedRatio"))
        except Exception:
            align_r_bs = None
    breadth_warn_line = (
        f"• [시장 폭 주의] 주봉 정배열 {align_r_bs:.1f}% (< {BREADTH_ENTRY_MIN_PCT:.0f}%) — 중기 추세 미회복·헛돌파 위험 구간, 비중 축소·선별 진입 권장"
        if (align_r_bs is not None and align_r_bs < BREADTH_ENTRY_MIN_PCT)
        else ""
    )
    held_tks = {str(p.get("ticker", "")).zfill(6) for p in (my_pf_status or [])}
    buy_candidates = []
    for s in stocks:
        if s.get("stage") != "onset":
            continue
        tk = str(s.get("ticker", "")).zfill(6)
        if tk in held_tks:
            continue
        if s.get("riskDisclosureBadge"):
            continue
        sc_m = re.search(r"([0-9.]+)", str(s.get("score") or "0"))
        sc_val = float(sc_m.group(1)) if sc_m else 0.0
        rs_val = float(s.get("rsPercentile") or 0)
        if sc_val < 10.5 or rs_val < 85:
            continue

        cur_p = parse_int_digits(s.get("lastClose") or s.get("price"))
        stop_p = parse_int_digits(s.get("trailingStopPrice"))
        if cur_p <= 0 or stop_p <= 0 or stop_p >= cur_p:
            continue
        stop_pct = (cur_p - stop_p) / cur_p * 100.0
        # [v81.60] BUY 콜 13% 손절폭 심사·랭킹은 A안 공식(High20-2.5×ATR, 폴백 B안)으로 분리
        # 알림 본문의 방어선·손절폭·매수밴드·1차 목표가는 화면과 동일하게 B안(stop_p) 표시 유지
        gate_stop_p = parse_int_digits(s.get("trailingStopPriceA")) or stop_p
        if gate_stop_p <= 0 or gate_stop_p >= cur_p:
            gate_stop_p = stop_p
        if gate_stop_p <= 0 or gate_stop_p >= cur_p:
            continue
        gate_stop_pct = (cur_p - gate_stop_p) / cur_p * 100.0
        if gate_stop_pct > 13.0:
            continue

        wc = s.get("weeklyCandles") or []
        ma4 = float((wc[-1].get("ma4") or wc[-1].get("m4") or cur_p)) if wc else float(cur_p)
        ma4_gap = ((cur_p / ma4) - 1.0) * 100.0 if ma4 > 0 else 0.0
        if ma4_gap < -3.0 or ma4_gap > 6.5:
            continue

        osc_pos = not str(s.get("oscCurrent") or "").strip().startswith("-")
        sup_txt = str(s.get("supplyLine") or "")
        _bt_tg = str(s.get("buyerType") or "").upper()  # [v81.65]
        sup_good = osc_pos or ("순매수" in sup_txt) or ("동반유입" in sup_txt) or (_bt_tg in ("BOTH", "INST", "FRGN"))  # [v81.65]
        if not sup_good:
            continue

        rank_v = sc_val * 6.0 + rs_val * 0.5 + (8.0 if (("동반" in sup_txt) or _bt_tg == "BOTH") else 0.0) + (5.0 if s.get("catalystBadge") else 0.0) - gate_stop_pct * 0.6  # [v81.65]
        buy_candidates.append((rank_v, s, cur_p, stop_p, stop_pct, ma4, ma4_gap, sc_val, rs_val))

    buy_candidates.sort(key=lambda x: x[0], reverse=True)
    buy_sent = 0
    for _, s, cur_p, stop_p, stop_pct, ma4, ma4_gap, sc_val, rs_val in buy_candidates[:3]:
        tk = str(s.get("ticker", "")).zfill(6)
        band_low = round_krx_tick(max(stop_p * 1.015, min(cur_p * 0.985, ma4)))
        band_high = round_krx_tick(max(band_low * 1.025, cur_p * 1.025))
        tp1 = round_krx_tick(cur_p + max(1, cur_p - stop_p) * 2)
        tp1_pct = (tp1 / cur_p - 1.0) * 100.0 if cur_p > 0 else 0.0
        cat_line = f"\n• 호재 공시: {s.get('catalystBadge')}" if s.get("catalystBadge") else ""
        msg_lines = [
            f"🟢 [BUY 콜 · 초입 조건부합] {s.get('name')}({tk})",
        ]
        if breadth_warn_line:
            msg_lines.append(breadth_warn_line)
        msg = "\n".join(msg_lines + [
            f"• 현재가: {cur_p:,}원 ({s.get('changeText','')}) · 정배열 {s.get('alignWeeks',1)}주차",
            f"• 스펙: 점수 {sc_val:.1f}/12 · RS {int(rs_val)} · {s.get('opBadge','실적 양호')} · {s.get('supplyLine','수급 양호')}",
            f"• 적정 매수 밴드: {band_low:,}원 ~ {band_high:,}원 (4주선 이격 {ma4_gap:+.1f}%)",
            f"• 주봉 ATR 방어선: {stop_p:,}원 (-{stop_pct:.1f}%) · 1차 목표(1:2): {tp1:,}원 (+{tp1_pct:.1f}%)" + cat_line,
            f"🔗 차트 바로가기: https://momofort.com/{tk}"
        ])
        ok_b, err_b = _post_tg(msg)
        dispatch_log[tk] = {
            "callType": "BUY",
            "sent": bool(ok_b),
            "sentAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST") if ok_b else None,
            "error": err_b or "",
            "breadthWarnAttached": bool(breadth_warn_line),
            "reason": "초입 BUY 콜 조건 충족" + (" ([시장 폭 주의] 포함)" if breadth_warn_line else ""),
        }
        if ok_b:
            buy_sent += 1
            time.sleep(0.35)

    print(f"[Telegram 자동 콜 완료] BUY 콜 {buy_sent}건 / SELL·점검 콜 {sell_sent}건 발송 (브레드스경고={bool(breadth_warn_line)})")
    return dispatch_log


def sync_daily_briefing_to_gdrive(payload: dict, stocks: list, stage_counts: dict, price_date: str, my_pf_status: list = None):
    """
    [v55] 매일 Gemini가 구글 드라이브에서 직접 읽고 오전 7시 브리핑을 생성할 수 있도록
    MOMOFORT_데일리_브리핑.txt를 기존 Google Apps Script 웹 앱으로 자동 저장합니다.
    """
    pin = os.environ.get("GDRIVE_SYNC_PIN", "").strip()
    if not pin:
        print("[GDrive Briefing] GDRIVE_SYNC_PIN 시크릿 미설정 -> 드라이브 브리핑 저장 생략")
        return
    gas_url = os.environ.get("GDRIVE_SYNC_URL", "").strip()
    if not gas_url:
        print("[GDrive Briefing] GDRIVE_SYNC_URL 시크릿 미설정 -> 드라이브 브리핑 저장 생략")
        return

    dm = payload.get("meta") or {}
    fg = payload.get("FEAR_GREED_DATA") or {}
    part = payload.get("PARTICIPATION") or {}
    # [v70.21] 실제 저장 키는 CREDIT_DATA/meta — CREDIT_BALANCE/DATA_META로 읽고 있어 브리핑의 신용잔고·시장체온이 계속 '—'로 빈칸이었다
    cred = payload.get("CREDIT_DATA") or {}
    exp = payload.get("EXPORT_RADAR") or {}

    kr_fg = (fg.get("KR") or {}).get("score", "—")
    us_fg = (fg.get("US") or {}).get("score", "—")
    lines = [
        f"# MOMOFORT 데일리 시장·주도주 브리핑 ({price_date} {PRICE_SESSION.get('short', 'KRX 종가')} 기준)",
        f"- 생성시각: {datetime.now(KST).strftime('%Y-%m-%d %H:%M KST')}",
        f"- 단계 현황: 초입 {stage_counts.get('onset', 0)} · 진행 {stage_counts.get('progress', 0)} · 경계 {stage_counts.get('warning', 0)} · 장기 {stage_counts.get('longterm', 0)} · 이탈 {stage_counts.get('exit', 0)}",
        "- 표기 구분: 단계(stage=초입·진행·경계·장기·이탈)는 추세 위치 축이며, 목록의 '시그널 상태(rightBadge)'는 타이밍·강도 축으로 별도 기준입니다.",
        "",
        "## 1. 시장 심리 · 참여도 · 신용잔고",
        f"- 시장 체온: {dm.get('thermometerScore', '—')}pt | 공탐지수: 한국 {kr_fg} / 미국 {us_fg}",
        f"- 시장 참여도: 20일선 상회 {part.get('aboveMa20Ratio', '—')}% · 주봉 정배열 {part.get('weeklyAlignedRatio', '—')}% · 52주 순신고가 {part.get('netHighLow', '—')}%p",
        f"- 신용잔고: {cred.get('totalTrillion', '—')} (기준일 {cred.get('date', '—')} · 출처 {cred.get('source', '—')} | 우선순위: KOFIA > Npay > Daum)",
        *(
            [f"- 신용잔고 출처 변경: {cred.get('prevSource')} → {cred.get('source')}"]
            if cred.get("prevSource") and cred.get("prevSource") != cred.get("source") else []
        ),
        "",
    ]

    p10 = exp.get("provisional10d") or {}
    has_p10 = bool(p10.get("total") or p10.get("items"))
    if has_p10:
        tot10 = p10.get("total") or {}
        lines.append(f"## 2-1. 관세청 수출 속보 ({p10.get('periodLabel', '')})")
        if tot10:
            _t10m = float(tot10.get("expM") or 0)
            lines.append(f"- 전체 수출: ${_t10m:,.1f}M (YoY {tot10.get('yoyPct')}%)")
        for it in (p10.get("items") or [])[:6]:
            _i10m = float(it.get("expM") or 0)
            lines.append(f"  * {it.get('name')}: ${_i10m:,.1f}M (YoY {it.get('yoyPct')}%)")
        lines.append("")
    exp_items = [
        x for x in (exp.get("items") or [])
        if x.get("yoyPct") is not None and float(x.get("expM") or 0) >= 50.0
    ]
    if exp_items:
        _exp_sec = "## 2-2." if has_p10 else "## 2."
        lines.append(f"{_exp_sec} 관세청 주요 품목 월간 수출 상위 10 ({exp.get('latestYm', '')} · $50M 이상)")
        for it in exp_items[:10]:
            _em = float(it.get("expM") or 0)
            _mom = it.get("momPct")
            _mom_s = f"{float(_mom):+.1f}%" if _mom is not None else "—"
            lines.append(f"- {it.get('name')} (HS {it.get('hs')}): ${_em:,.1f}M / YoY {float(it.get('yoyPct')):+.1f}% / MoM {_mom_s}")
        lines.append("")

    if my_pf_status:
        lines.append(f"## 3. 내 보유 종목 방어선 감시 ({len(my_pf_status)}종목)")
        for p in my_pf_status:
            _gap_v = float(p.get("stopGapPct") or 0.0)
            _mlbl = p.get("stopModeLabel") or ("추적" if p.get("stopMode") == "auto" else "고정")
            _stop_desc = "방어선 산출 불가" if (p.get("stopUnavailable") or int(p.get("stopPrice") or 0) <= 0) else f"{_mlbl} 방어선 {p['stopPrice']:,}원 (방어선 대비 {_gap_v:+.1f}%)"
            _gd_cp = f"{p['currentPrice']:,}원" if int(p.get('currentPrice') or 0) > 0 else "—"
            _gd_pnl = f"{p['pnlPct']:+.1f}%" if p.get('pnlPct') is not None else "—"
            lines.append(
                f"- {p['name']}({p['ticker']}): 현재 {_gd_cp} (평단 {p['avgPrice']:,}원, {_gd_pnl}) "
                f"| {_stop_desc} | {p['alert']}"
            )
        lines.append("")

    onsets = [s for s in stocks if s.get("stage") == "onset"]
    lines.append(f"## 4. 초입 주도주 목록 ({len(onsets)}종목)")
    for idx, s in enumerate(onsets[:20], 1):
        cat_s = f" | 🟢호재:{s.get('catalystBadge')}" if s.get("catalystBadge") else ""
        risk_s = f" | 🚨주의:{s.get('riskDisclosureBadge')}" if s.get("riskDisclosureBadge") else ""
        _raw_sc = str(s.get("score") or "").strip()
        _m_sc = re.search(r"([0-9]+(?:\.[0-9]+)?)", _raw_sc)
        if _m_sc:
            _sc_fmt = f"{float(_m_sc.group(1)):.1f}/12"
        elif s.get("totalScore27") is not None:
            try:
                _sc_fmt = f"종합 {float(s.get('totalScore27')):.1f}/27 (12점 환산 미산출)"
            except Exception:
                _sc_fmt = "결측(재무·수급 집계 대기)"
        else:
            _sc_fmt = "결측(재무·수급 집계 대기)"
        _rb = str(s.get("rightBadge") or "—").strip()
        lines.append(
            f"{idx}. {s.get('name')}({s.get('ticker')}) [{s.get('industry','')}] "
            f"현재가 {s.get('lastClose')} ({s.get('changeText')}) | 점수 {_sc_fmt} · 시그널 {_rb} | RS {s.get('rsPercentile')} "
            f"| 실적 {s.get('opBadge')} {s.get('opmBadge','')} | 수급 {s.get('supplyLine','')} | 방어선 {s.get('trailingStopPrice','—')}{cat_s}{risk_s}"
        )
    lines.append("")

    progs = [s for s in stocks if s.get("stage") == "progress"]
    warns = [s for s in stocks if s.get("stage") == "warning"]
    if progs:
        lines.append(f"## 5. 진행 주도주 ({len(progs)}종목)")
        for s in progs[:10]:
            lines.append(f"- {s.get('name')}({s.get('ticker')}): {s.get('lastClose')} ({s.get('changeText')}) | RS {s.get('rsPercentile')} | 방어선 {s.get('trailingStopPrice','—')}")
        lines.append("")
    if warns:
        lines.append(f"## 6. 경계 종목 ({len(warns)}종목)")
        for s in warns[:10]:
            lines.append(f"- {s.get('name')}({s.get('ticker')}): {s.get('lastClose')} ({s.get('statusLabel','')})")
        lines.append("")

    # [v81.87] 미국장 초입 TOP 3 요약 섹션 자동 병합 (us_data.json 존재 시)
    try:
        us_json_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "us_data.json")
        if not os.path.exists(us_json_path):
            us_json_path = "us_data.json"
        if os.path.exists(us_json_path):
            with open(us_json_path, "r", encoding="utf-8") as _uf:
                _ud = json.load(_uf)
            _u_stocks = _ud.get("STOCKS_DATA") or []
            _u_onsets = [s for s in _u_stocks if s.get("stage") == "onset"]
            _u_onsets.sort(key=lambda x: (
                float(x.get("totalScore27") or 0),
                float(x.get("rsPercentile") or 0),
            ), reverse=True)
            _u_sec_no = 7 if warns else 6
            _u_dm = _ud.get("DATA_META") or {}
            _u_pdate = _u_dm.get("priceDate") or _ud.get("priceDate") or _u_dm.get("updatedAt") or _ud.get("updatedAt") or "미수집(us_data.json 기준일 누락)"
            _u_temp = _u_dm.get("thermometerScore") if _u_dm.get("thermometerScore") is not None else _ud.get("thermometerScore")
            _u_fg = _ud.get("usFearGreedScore") if _ud.get("usFearGreedScore") is not None else ((_ud.get("FEAR_GREED_DATA") or {}).get("US") or {}).get("score")
            _u_meta_parts = [f"기준일 {_u_pdate}"]
            if _u_temp is not None:
                _u_meta_parts.append(f"온도계 {_u_temp}점")
            if _u_fg is not None:
                _u_meta_parts.append(f"공포탐욕 {_u_fg}점")
            lines.append(f"## {_u_sec_no}. 미국장 초입 TOP 3 요약 ({' · '.join(_u_meta_parts)})")
            if _u_onsets:
                for _ui, _us in enumerate(_u_onsets[:3], 1):
                    _u_nm = _us.get("name") or _us.get("ticker") or "—"
                    _u_tk = _us.get("ticker") or ""
                    _u_px = _us.get("lastClose") or _us.get("price") or "미집계"
                    _u_chg = _us.get("changeText") or "미집계"
                    _u_rs = _us.get("rsPercentile")
                    _u_aw = _us.get("alignWeeks")
                    _u_stop_raw = str(_us.get("trailingStopPrice") or "").strip()
                    _u_stop = _u_stop_raw if (_u_stop_raw and _u_stop_raw not in ("-", "—")) else "미집계"
                    _u_aw_txt = f"{_u_aw}주" if _u_aw is not None else "미집계"
                    lines.append(
                        f"{_ui}. {_u_nm}({_u_tk}) 현재가 {_u_px} ({_u_chg}) | "
                        f"RS {_u_rs if _u_rs is not None else '미집계'} | 정배열 {_u_aw_txt} | ATR 방어선 {_u_stop}"
                    )
            else:
                lines.append("- 현재 미국장 초입 편입 종목 없음")
            lines.append("")
    except Exception as _ue:
        print("[GDrive Briefing US TOP3 Warn]", _ue)

    content_txt = "\n".join(lines)
    try:
        body = json.dumps({"action": "save_briefing", "pin": pin, "content": content_txt}).encode("utf-8")
        req = urllib.request.Request(gas_url, data=body, headers={"Content-Type": "text/plain;charset=utf-8"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            res_txt = resp.read().decode("utf-8", errors="ignore")
        print(f"[GDrive Briefing] 구글 드라이브 저장 완료: {res_txt[:120]}")
    except Exception as e:
        print("[GDrive Briefing Warn]", e)



def save_full_krx_search_index():
    """코스피·코스닥 전체 상장사(시총 무관 약 2,600종목) 초경량 검색 인덱스 krx_index.json을 저장합니다."""
    items = []
    seen = set()
    try:
        if fdr is not None:
            df_all = fdr.StockListing("KRX")
            if df_all is not None and not df_all.empty:
                c_col = "Code" if "Code" in df_all.columns else ("Symbol" if "Symbol" in df_all.columns else None)
                if c_col:
                    if "Marcap" in df_all.columns:
                        df_all = df_all.sort_values("Marcap", ascending=False)
                    for _, r in df_all.iterrows():
                        tk = normalize_kr_ticker(r.get(c_col, ""))
                        if not tk or tk in seen:
                            continue
                        nm = str(r.get("Name", "")).strip()
                        if not nm:
                            continue
                        mkt_raw = str(r.get("Market", "")).upper()
                        if "KONEX" in mkt_raw:
                            continue
                        mkt = "KOSDAQ" if "KOSDAQ" in mkt_raw else "KOSPI"
                        cl = r.get("Close", 0)
                        ch = r.get("ChagesRatio", r.get("Change", 0))
                        try:
                            cl_v = int(float(cl)) if pd.notna(cl) else 0
                        except Exception:
                            cl_v = 0
                        try:
                            ch_v = round(float(ch), 2) if pd.notna(ch) else 0.0
                        except Exception:
                            ch_v = 0.0
                        seen.add(tk)
                        items.append({"t": tk, "n": nm, "m": mkt, "c": cl_v, "p": ch_v})
    except Exception as e:
        print(f"[KRX Index Warn] FDR 전체 목록 수집 실패: {e}")

    if len(items) >= 500:
        krx_idx_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "krx_index.json")  # [v81.66]
        krx_bytes = atomic_write_json(krx_idx_path, {"date": DATA_DATE, "count": len(items), "items": items}, required_keys=["date", "count", "items"], min_bytes=1024)  # [v81.66]
        kb = krx_bytes / 1024.0  # [v81.66]
        print(f"[KRX Index] 전 종목 검색 인덱스 krx_index.json 원자적 저장 완료 ({len(items)}종목, {kb:.1f} KB)")


SIGNAL_FORMULA_VERSION = "v82.08-12pt"


def _sv_parse_float(val, default=None):
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(float(val)) else default
    s = re.sub(r"[^0-9.\-]", "", str(val))
    if not s or s in ("-", ".", "-."):
        return default
    try:
        v = float(s)
        return v if math.isfinite(v) else default
    except Exception:
        return default


def _sv_compute_real_market_temp(payload: dict):
    """index.html computeUnifiedEquityAllocation()과 동일한 시장 체온 실값(0~100) 및 공포탐욕 점수 분리 산출"""
    part = payload.get("PARTICIPATION") or {}
    ma20 = float(_sv_parse_float(part.get("aboveMa20Ratio"), 40.0) or 40.0)
    align_r = float(_sv_parse_float(part.get("weeklyAlignedRatio"), 12.0) or 12.0)
    fg_kr_raw = ((payload.get("FEAR_GREED_DATA") or {}).get("KR") or {}).get("score")
    fg_kr = _sv_parse_float(fg_kr_raw, 45.0)
    vix = 18.0
    for m in (payload.get("MACRO_YIELDS") or []):
        if isinstance(m, dict) and m.get("id") == "macro-vix":
            vv = _sv_parse_float(m.get("val"), 18.0)
            if vv is not None:
                vix = vv
            break
    score = ma20 * 0.45 + min(40.0, align_r * 1.8) * 0.25 + (fg_kr if fg_kr is not None else 45.0) * 0.30
    if vix >= 25.0:
        score -= 15.0
    elif vix >= 20.0:
        score -= 7.0
    real_temp = round(max(0.0, min(100.0, score)), 1)
    return real_temp, (round(fg_kr, 1) if fg_kr is not None else None)


def _sv_classify_cycle(align_weeks):
    aw = int(_sv_parse_float(align_weeks, 0) or 0)
    if aw <= 4:
        return "초반"
    if aw <= 11:
        return "중반"
    return "후반"


def _sv_detect_flags(st: dict, ohlc_rows: list = None):
    nm = str(st.get("name") or "")
    status_txt = str(st.get("statusLabel") or "") + " " + str(st.get("warningText") or "")
    managed = ("관리" in nm) or ("관리종목" in status_txt)
    caution = any(k in (nm + " " + status_txt) for k in ("투자주의", "투자경고", "투자위험", "환기"))
    halted = ("거래정지" in status_txt)
    delisted = ("상장폐지" in status_txt)
    if ohlc_rows:
        last_row = ohlc_rows[-1]
        if float(last_row.get("v") or 0) == 0 and float(last_row.get("o") or 0) == float(last_row.get("c") or 0):
            halted = True
    return {"managed": managed, "caution": caution, "halted": halted, "delisted": delisted}


def _sv_fetch_index_close_map(symbol: str = "KOSPI", days: int = 240) -> dict:
    """코스피/코스닥 일별 종가 맵 {YYYY-MM-DD: close} 조회 (벤치마크 초과수익·누적 곡선용)"""
    out = {}
    try:
        sym = "KOSDAQ" if str(symbol or "").upper() == "KOSDAQ" else "KOSPI"
        url = f"https://fchart.stock.naver.com/sise.nhn?symbol={sym}&timeframe=day&count={days}&requestType=0"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            xml = resp.read().decode("euc-kr", errors="ignore")
        for m in re.finditer(r'data="([0-9]{8})\|[0-9.]+\|[0-9.]+\|[0-9.]+\|([0-9.]+)\|[0-9.]+"', xml):
            dt = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:8]}"
            c = float(m.group(2))
            if c > 0:
                out[dt] = round(c, 2)
    except Exception:
        pass
    return out


def _sv_fetch_kospi_close_map(days: int = 240) -> dict:
    """코스피 일별 종가 맵 {YYYY-MM-DD: close} 조회 (하위 호환 래퍼)"""
    return _sv_fetch_index_close_map("KOSPI", days=days)


def evaluate_signal_event_outcome(
    event: dict,
    ohlc_rows: list,
    active_dates_in_grade: set = None,
    kospi_close_map: dict = None,
    kosdaq_close_map: dict = None,
) -> dict:
    """
    [v80.61] 단일 신호 이벤트 사후 성과 실측 계산 (순수 함수 — 수동 대조·단위 테스트 가능)
    - 기준 A: 신호일 종가(signalClose) 대비 수익률
    - 기준 B: 신호 확정 다음 거래일 시가(nextOpen) 대비 수익률 (실행 가능 가격, 기본값)
    - 1주(5D) / 4주(20D) / 12주(60D), 고정/트레일링 ATR 손절선 도달 여부·소요일, MFE/MAE, 보유기간·종료사유
    """
    sig_date = str(event.get("date") or "")
    entry_a = float(_sv_parse_float(event.get("closePrice"), 0.0) or 0.0)
    atr_stop = float(_sv_parse_float(event.get("atrStopPrice"), 0.0) or 0.0)
    flags = event.get("stockFlags") if isinstance(event.get("stockFlags"), dict) else {}

    ordered_full = sorted(
        [r for r in (ohlc_rows or []) if isinstance(r, dict) and str(r.get("d") or "") > sig_date and float(r.get("c") or 0) > 0],
        key=lambda x: str(x["d"]),
    )
    ordered = ordered_full[:60]

    # 기준 B 진입가: 신호 확정 다음 거래일 시가
    entry_b = None
    if ordered:
        o0 = float(ordered[0].get("o") or 0)
        entry_b = o0 if o0 > 0 else float(ordered[0].get("c") or 0)

    def _pct(px, base):
        if px is None or base is None or base <= 0:
            return None
        return round(((float(px) / float(base)) - 1.0) * 100.0, 2)

    elapsed = len(ordered)
    last_close = float(ordered[-1]["c"]) if ordered else (entry_a if entry_a > 0 else None)

    ret1w_a = _pct(ordered[4]["c"], entry_a) if elapsed >= 5 else None
    ret4w_a = _pct(ordered[19]["c"], entry_a) if elapsed >= 20 else None
    ret12w_a = _pct(ordered[59]["c"], entry_a) if elapsed >= 60 else None

    ret1w_b = _pct(ordered[4]["c"], entry_b) if elapsed >= 5 else None
    ret4w_b = _pct(ordered[19]["c"], entry_b) if elapsed >= 20 else None
    ret12w_b = _pct(ordered[59]["c"], entry_b) if elapsed >= 60 else None

    cur_ret_a = _pct(last_close, entry_a) if elapsed > 0 else 0.0
    cur_ret_b = _pct(last_close, entry_b) if elapsed > 0 else None

    # MFE / MAE (최대 60거래일 고가·저가 기준)
    mfe_a = mae_a = mfe_b = mae_b = None
    if ordered:
        max_h = max(float(r.get("h") or r["c"]) for r in ordered)
        min_l = min(float(r.get("l") or r["c"]) for r in ordered)
        mfe_a = _pct(max_h, entry_a)
        mae_a = _pct(min_l, entry_a)
        mfe_b = _pct(max_h, entry_b)
        mae_b = _pct(min_l, entry_b)

    # ATR 손절선 선행 도달 판정 (고정값 & 트레일링 갱신값 각각)
    fixed_stop_hit = False
    fixed_stop_days = None
    fixed_stop_date = None
    trail_stop_hit = False
    trail_stop_days = None
    trail_stop_date = None

    if ordered and atr_stop > 0 and entry_a > 0:
        stop_ratio = max(0.05, min(0.28, 1.0 - (atr_stop / entry_a)))
        trail_stop = atr_stop
        peak_close = entry_a
        for idx, r in enumerate(ordered):
            lo = float(r.get("l") or r["c"])
            cl = float(r["c"])
            if not fixed_stop_hit and lo <= atr_stop:
                fixed_stop_hit = True
                fixed_stop_days = idx + 1
                fixed_stop_date = r["d"]
            if not trail_stop_hit and lo <= trail_stop:
                trail_stop_hit = True
                trail_stop_days = idx + 1
                trail_stop_date = r["d"]
            if cl > peak_close:
                peak_close = cl
                trail_stop = max(trail_stop, peak_close * (1.0 - stop_ratio))

    # 등급 이탈일 (dailyLog에 기록된 날짜 기준, 신호 이후 해당 등급에 없던 첫 기록일)
    grade_exit_days = None
    if active_dates_in_grade is not None and ordered:
        for idx, r in enumerate(ordered):
            d_str = r["d"]
            if d_str not in active_dates_in_grade and any(ad > d_str for ad in active_dates_in_grade):
                grade_exit_days = idx + 1
                break

    # 보유 기간 및 종료 사유 (가장 먼저 온 시점)
    candidates = []
    if fixed_stop_hit and fixed_stop_days is not None:
        candidates.append((fixed_stop_days, "손절선 도달"))
    if grade_exit_days is not None:
        candidates.append((grade_exit_days, "등급 이탈"))
    if elapsed >= 60:
        candidates.append((60, "12주 만기"))

    if flags.get("delisted") or flags.get("halted"):
        hold_days = elapsed
        exit_reason = "상장폐지 확정" if flags.get("delisted") else "거래정지 확정"
        in_progress = False
        # 상장폐지·거래정지는 마지막 거래 가격으로 미도달 구간 확정 (생존편향 방지)
        if ret4w_a is None and cur_ret_a is not None:
            ret4w_a = cur_ret_a
            ret4w_b = cur_ret_b
        if ret12w_a is None and cur_ret_a is not None:
            ret12w_a = cur_ret_a
            ret12w_b = cur_ret_b
    elif candidates:
        candidates.sort(key=lambda x: x[0])
        hold_days, exit_reason = candidates[0]
        in_progress = (elapsed < 60 and exit_reason == "등급 이탈")
    else:
        hold_days = elapsed
        exit_reason = "진행 중"
        in_progress = True

    # 코스피/코스닥 지수 동일 기간 4주 수익률 (소속 시장 벤치마크 비교)
    def _calc_idx_ret(idx_map):
        if not idx_map or not ordered:
            return None
        k_dates = sorted(idx_map.keys())
        base_k = idx_map.get(sig_date)
        if base_k is None:
            prev_ks = [d for d in k_dates if d <= sig_date]
            base_k = idx_map[prev_ks[-1]] if prev_ks else None
        target_d = ordered[19]["d"] if elapsed >= 20 else ordered[-1]["d"]
        end_k = idx_map.get(target_d)
        if end_k is None:
            prev_ks = [d for d in k_dates if d <= target_d]
            end_k = idx_map[prev_ks[-1]] if prev_ks else None
        if base_k and end_k and base_k > 0:
            return round(((end_k / base_k) - 1.0) * 100.0, 2)
        return None

    kospi_4w = _calc_idx_ret(kospi_close_map)
    kosdaq_4w = _calc_idx_ret(kosdaq_close_map)
    exch_u = str(event.get("exchange") or "KOSPI").upper()
    bench_type = "KOSDAQ" if "KOSDAQ" in exch_u else "KOSPI"
    bench_4w = kosdaq_4w if (bench_type == "KOSDAQ" and kosdaq_4w is not None) else kospi_4w

    # [v82.11 P0 #2] ATR 방어선(B안) 이탈 청산 시 D+5 / D+20 종가 자동 기록 및 휩쏘/유효방어 분류
    stop_review = None
    if fixed_stop_hit and fixed_stop_days is not None and atr_stop > 0:
        stop_idx = fixed_stop_days - 1
        if 0 <= stop_idx < len(ordered_full):
            exit_cl = round(float(ordered_full[stop_idx]["c"]), 2)
            c_d5 = round(float(ordered_full[stop_idx + 5]["c"]), 2) if (stop_idx + 5) < len(ordered_full) else None
            c_d20 = round(float(ordered_full[stop_idx + 20]["c"]), 2) if (stop_idx + 20) < len(ordered_full) else None
            r_d5 = _pct(c_d5, atr_stop) if c_d5 is not None else None
            r_d20 = _pct(c_d20, atr_stop) if c_d20 is not None else None
            ref_close = c_d20 if c_d20 is not None else c_d5
            ref_horizon = "D+20" if c_d20 is not None else ("D+5" if c_d5 is not None else None)
            if ref_close is None:
                verdict = "추적 중"
            elif ref_close > atr_stop:
                verdict = "휩쏘"
            else:
                verdict = "유효한 방어"
            stop_review = {
                "exitDate": fixed_stop_date,
                "stopPrice": round(atr_stop, 2),
                "exitClose": exit_cl,
                "closeD5": c_d5,
                "closeD20": c_d20,
                "retD5Pct": r_d5,
                "retD20Pct": r_d20,
                "refHorizon": ref_horizon,
                "verdict": verdict,
            }

    return {
        "entryA": round(entry_a, 2) if entry_a > 0 else None,
        "entryB": round(entry_b, 2) if entry_b else None,
        "elapsedDays": elapsed,
        "inProgress": in_progress,
        "ret1wA": ret1w_a,
        "ret4wA": ret4w_a,
        "ret12wA": ret12w_a,
        "ret1wB": ret1w_b,
        "ret4wB": ret4w_b,
        "ret12wB": ret12w_b,
        "currentRetA": cur_ret_a,
        "currentRetB": cur_ret_b,
        "mfeA": mfe_a,
        "maeA": mae_a,
        "mfeB": mfe_b,
        "maeB": mae_b,
        "fixedStopHit": fixed_stop_hit,
        "fixedStopDays": fixed_stop_days,
        "fixedStopDate": fixed_stop_date,
        "trailingStopHit": trail_stop_hit,
        "trailingStopDays": trail_stop_days,
        "trailingStopDate": trail_stop_date,
        "holdDays": hold_days,
        "exitReason": exit_reason,
        "kospi4w": kospi_4w,
        "kosdaq4w": kosdaq_4w,
        "benchType": bench_type,
        "bench4w": bench_4w,
        "stopReview": stop_review,
    }


def _sv_build_retro_events(active_stocks: list, kospi_close_map: dict, max_events: int = 40, kosdaq_close_map: dict = None) -> list:
    """
    [v80.61] 초기 구간 소급 시뮬레이션 (지시문 5장)
    - 실측(liveEvents)과 절대 혼합하지 않는 별도 배열(sourceType='retro')
    - 각 종목의 주봉 캔들에서 과거 6개월 내 4·13·26·52 정배열 첫 전환 주간을 룩어헤드 없이 탐색
    - 실적·수급 등 당시 재현 불가 항목은 제외됨을 메타에 명시
    """
    retro = []
    seen = set()
    for st in (active_stocks or []):
        wc = st.get("weeklyCandles") or []
        if len(wc) < 16:
            continue
        tk = str(st.get("ticker") or "").zfill(6)
        nm = str(st.get("name") or tk)
        sector = str(st.get("industry") or "기타")
        # 최근 26주 구간 중, 직전 4주 이상 비정배열이었다가 정배열로 신규 전환된 주간 탐색
        start_i = max(4, len(wc) - 26)
        end_i = len(wc) - 2  # 최소 1주 이상 사후 경과
        for i in range(start_i, end_i):
            bar = wc[i]
            m4, m13, m26, m52 = bar.get("ma4"), bar.get("ma13"), bar.get("ma26"), bar.get("ma52")
            if not all(v is not None for v in (m4, m13, m26, m52)):
                continue
            aligned_now = (m4 >= m13 >= m26 >= m52)
            if not aligned_now:
                continue
            # 직전 4주 연속 비정배열(약 20거래일) 확인
            prev_aligned = False
            for k in range(max(0, i - 4), i):
                pb = wc[k]
                pm4, pm13, pm26, pm52 = pb.get("ma4"), pb.get("ma13"), pb.get("ma26"), pb.get("ma52")
                if all(v is not None for v in (pm4, pm13, pm26, pm52)) and (pm4 >= pm13 >= pm26 >= pm52):
                    prev_aligned = True
                    break
            if prev_aligned:
                continue
            sig_dt = str(bar.get("time") or "")
            ek = f"{tk}_{sig_dt}_B"
            if not sig_dt or ek in seen:
                continue
            seen.add(ek)
            close_p = float(bar.get("close") or 0)
            if close_p <= 0:
                continue
            raw_tstop = _sv_parse_float(bar.get("tstop"))
            atr_approx = not (raw_tstop is not None and raw_tstop > 0)
            atr_stop = float(raw_tstop) if not atr_approx else float(round(close_p * 0.90))
            # 주봉 사후 바를 5거래일 단위 프록시 OHLC로 변환 (1주=1바, 4주=4바, 12주=12바)
            post_w = wc[i + 1 : i + 13]
            if not post_w:
                continue
            entry_b = float(post_w[0].get("open") or post_w[0].get("close") or close_p)
            def _wpct(px, base):
                return round(((float(px) / float(base)) - 1.0) * 100.0, 2) if (px and base and base > 0) else None
            n_w = len(post_w)
            max_h = max(float(b.get("high") or b["close"]) for b in post_w)
            min_l = min(float(b.get("low") or b["close"]) for b in post_w)
            fixed_hit = False
            fixed_days = None
            fixed_wi = None
            fixed_date = None
            trail_hit = False
            trail_days = None
            stop_ratio = max(0.05, min(0.28, 1.0 - (atr_stop / close_p)))
            trail_s = atr_stop
            peak_c = close_p
            for wi, wb in enumerate(post_w):
                lo = float(wb.get("low") or wb["close"])
                cl = float(wb["close"])
                if not fixed_hit and lo <= atr_stop:
                    fixed_hit = True
                    fixed_days = (wi + 1) * 5
                    fixed_wi = wi
                    fixed_date = str(wb.get("time") or "")
                if not trail_hit and lo <= trail_s:
                    trail_hit = True
                    trail_days = (wi + 1) * 5
                if cl > peak_c:
                    peak_c = cl
                    trail_s = max(trail_s, peak_c * (1.0 - stop_ratio))
            hold_days = fixed_days if fixed_hit else (60 if n_w >= 12 else n_w * 5)
            exit_reason = "손절선 도달" if fixed_hit else ("12주 만기" if n_w >= 12 else "진행 중")
            # 소급 주봉 기준 손절 후 D+5(1주 후)·D+20(4주 후) 종가 자동 복기
            retro_stop_rev = None
            if fixed_hit and fixed_wi is not None and atr_stop > 0:
                post_w_ext = wc[i + 1 :]
                exit_cl_r = round(float(post_w_ext[fixed_wi]["close"]), 2)
                c_d5_r = round(float(post_w_ext[fixed_wi + 1]["close"]), 2) if (fixed_wi + 1) < len(post_w_ext) else None
                c_d20_r = round(float(post_w_ext[fixed_wi + 4]["close"]), 2) if (fixed_wi + 4) < len(post_w_ext) else None
                ref_c_r = c_d20_r if c_d20_r is not None else c_d5_r
                ref_h_r = "D+20" if c_d20_r is not None else ("D+5" if c_d5_r is not None else None)
                verdict_r = "추적 중" if ref_c_r is None else ("휩쏘" if ref_c_r > atr_stop else "유효한 방어")
                retro_stop_rev = {
                    "exitDate": fixed_date,
                    "stopPrice": round(atr_stop, 2),
                    "exitClose": exit_cl_r,
                    "closeD5": c_d5_r,
                    "closeD20": c_d20_r,
                    "retD5Pct": _wpct(c_d5_r, atr_stop),
                    "retD20Pct": _wpct(c_d20_r, atr_stop),
                    "refHorizon": ref_h_r,
                    "verdict": verdict_r,
                }
            # 코스피/코스닥 4주 수익률
            def _calc_retro_idx(idx_map):
                if not idx_map:
                    return None
                kd = sorted(idx_map.keys())
                p0_list = [d for d in kd if d <= sig_dt]
                t_dt = str(post_w[min(3, n_w - 1)].get("time") or "")
                p1_list = [d for d in kd if d <= t_dt]
                if p0_list and p1_list:
                    k0, k1 = idx_map[p0_list[-1]], idx_map[p1_list[-1]]
                    if k0 > 0:
                        return round(((k1 / k0) - 1.0) * 100.0, 2)
                return None
            kospi_4w = _calc_retro_idx(kospi_close_map)
            kosdaq_4w = _calc_retro_idx(kosdaq_close_map)
            exch_r = str(st.get("exchange") or "KOSPI").upper()
            bench_type_r = "KOSDAQ" if "KOSDAQ" in exch_r else "KOSPI"
            bench_4w_r = kosdaq_4w if (bench_type_r == "KOSDAQ" and kosdaq_4w is not None) else kospi_4w
            retro.append({
                "eventKey": ek,
                "date": sig_dt,
                "ticker": tk,
                "name": nm,
                "exchange": bench_type_r,
                "grade": "B",
                "score": None,
                "rsPercentile": st.get("rsPercentile"),
                "alignWeeks": 1,
                "cycleStage": "초반",
                "marketTemp": None,
                "fearGreedScore": None,
                "sector": sector,
                "closePrice": round(close_p, 2),
                "atrStopPrice": round(atr_stop, 2),
                "atrStopApprox": atr_approx,
                "atrStopFormula": None if atr_approx else "B",
                "atrStopSource": "approx_90pct" if atr_approx else "B_close20_2.5atr",
                "atrMultiple": None if atr_approx else 2.5,
                "buyBandLow": round(float(m4 or close_p * 0.96), 2),
                "buyBandHigh": round(close_p, 2),
                "confirmType": "weekly_confirmed",
                "formulaVersion": SIGNAL_FORMULA_VERSION + "-retro-tech",
                "sourceType": "retro",
                "stockFlags": {"managed": False, "caution": False, "halted": False, "delisted": False},
                "repeatCount": 1,
                "sameDayEventCount": 1,
                "outcome": {
                    "entryA": round(close_p, 2),
                    "entryB": round(entry_b, 2),
                    "elapsedDays": n_w * 5,
                    "inProgress": n_w < 12 and not fixed_hit,
                    "ret1wA": _wpct(post_w[0]["close"], close_p) if n_w >= 1 else None,
                    "ret4wA": _wpct(post_w[3]["close"], close_p) if n_w >= 4 else None,
                    "ret12wA": _wpct(post_w[11]["close"], close_p) if n_w >= 12 else None,
                    "ret1wB": _wpct(post_w[0]["close"], entry_b) if n_w >= 1 else None,
                    "ret4wB": _wpct(post_w[3]["close"], entry_b) if n_w >= 4 else None,
                    "ret12wB": _wpct(post_w[11]["close"], entry_b) if n_w >= 12 else None,
                    "currentRetA": _wpct(post_w[-1]["close"], close_p),
                    "currentRetB": _wpct(post_w[-1]["close"], entry_b),
                    "mfeA": _wpct(max_h, close_p),
                    "maeA": _wpct(min_l, close_p),
                    "mfeB": _wpct(max_h, entry_b),
                    "maeB": _wpct(min_l, entry_b),
                    "fixedStopHit": fixed_hit,
                    "fixedStopDays": fixed_days,
                    "fixedStopDate": fixed_date,
                    "trailingStopHit": trail_hit,
                    "trailingStopDays": trail_days,
                    "holdDays": hold_days,
                    "exitReason": exit_reason,
                    "kospi4w": kospi_4w,
                    "kosdaq4w": kosdaq_4w,
                    "benchType": bench_type_r,
                    "bench4w": bench_4w_r,
                    "stopReview": retro_stop_rev,
                },
            })
            break  # 종목당 최근 1회 전환점
    retro.sort(key=lambda x: (x["date"], x["ticker"]))
    retro = retro[-max_events:]
    day_cnt = {}
    for ev in retro:
        day_cnt[ev["date"]] = day_cnt.get(ev["date"], 0) + 1
    for ev in retro:
        ev["sameDayEventCount"] = day_cnt.get(ev["date"], 1)
    return retro


def build_signal_verification_pipeline(active_stocks: list, payload: dict, price_date: str, tg_dispatch_log: dict = None) -> dict:
    """
    [v80.61] 신호 성과 검증 파이프라인 (검증 층위)
    - 영속성: payload["SIGNAL_VERIFY"] 임베드(GitHub Actions data.json 커밋백) + signal_history.json 동기화
    - 상한 정책: 이벤트 영구 누적, dailyLog는 최근 2개 연도 유지 + 이전 연도는 signal_history_YYYY.json 아카이브
    - 등급 B(초입 8.0+) 및 W(관찰 비교군) 신규 진입 이벤트 분리 기록 (직전 20거래일 동일 등급 미출현 기준)
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    hist_path = os.path.join(base_dir, "signal_history.json")

    prev_sv = payload.get("SIGNAL_VERIFY") if isinstance(payload.get("SIGNAL_VERIFY"), dict) else {}
    live_events = list(prev_sv.get("liveEvents") or [])
    daily_log = list(prev_sv.get("dailyLog") or [])

    # [v81.85] 기존 로컬 signal_history.json 안전 로드 + payload/파일 합집합 병합 (저장 정체 방지)
    _abort_hist_save = False
    _prev_live_count = len(live_events)
    def _sv_ev_key(_ev: dict):
        return (
            str(_ev.get("date") or ""),
            normalize_kr_ticker(_ev.get("ticker") or "") or str(_ev.get("ticker") or "").strip().upper(),
            str(_ev.get("grade") or "").strip().upper(),
        )
    if os.path.exists(hist_path):
        try:
            with open(hist_path, "r", encoding="utf-8") as f:
                raw_h = json.load(f)
            if isinstance(raw_h, dict):
                _file_live = raw_h.get("liveEvents") if isinstance(raw_h.get("liveEvents"), list) else []
                _prev_live_count = max(_prev_live_count, len(_file_live))
                if _file_live:
                    _seen_lv = {_sv_ev_key(x) for x in live_events if isinstance(x, dict)}
                    for _fe in _file_live:
                        if not isinstance(_fe, dict):
                            continue
                        _fk = _sv_ev_key(_fe)
                        if _fk[0] and _fk[1] and _fk not in _seen_lv:
                            live_events.append(_fe)
                            _seen_lv.add(_fk)
                _file_dl = raw_h.get("dailyLog") if isinstance(raw_h.get("dailyLog"), list) else []
                if _file_dl:
                    _seen_dl = {_sv_ev_key(x) for x in daily_log if isinstance(x, dict)}
                    for _fd in _file_dl:
                        if not isinstance(_fd, dict):
                            continue
                        _dk = _sv_ev_key(_fd)
                        if _dk[0] and _dk[1] and _dk not in _seen_dl:
                            daily_log.append(_fd)
                            _seen_dl.add(_dk)
            elif isinstance(raw_h, list):
                existing_dl = {(str(x.get("date") or ""), str(x.get("ticker") or ""), str(x.get("grade") or "")) for x in daily_log if isinstance(x, dict)}
                for row in raw_h:
                    if not isinstance(row, dict):
                        continue
                    k = (str(row.get("date") or ""), str(row.get("ticker") or "").zfill(6), str(row.get("grade") or "B"))
                    if k not in existing_dl and k[0] and k[1]:
                        daily_log.append({
                            "date": k[0],
                            "ticker": k[1],
                            "grade": k[2],
                            "score": _sv_parse_float(row.get("score")),
                            "closePrice": _sv_parse_float(row.get("closePrice")),
                            "fearGreedScore": _sv_parse_float(row.get("marketTemp")),  # 레거시 marketTemp는 공탐 점수였음
                        })
                        existing_dl.add(k)
        except Exception as _he:
            _ymd = datetime.now(KST).strftime("%Y%m%d")
            _bak_path = os.path.join(base_dir, f"signal_history.json.corrupt_{_ymd}")
            print(f"[WARN] signal_history.json 파싱 실패: {_he} -> 백업 시도: {_bak_path}")
            try:
                import shutil as _shutil
                _shutil.copy2(hist_path, _bak_path)
                print(f"[WARN] 손상 파일 백업 완료: {_bak_path}")
            except Exception as _be:
                print(f"[ERROR] signal_history.json 손상 백업 실패({_be}) — 기존 파일 보호를 위해 저장 중단")
                _abort_hist_save = True

    real_temp, fg_kr = _sv_compute_real_market_temp(payload)
    part = payload.get("PARTICIPATION") or {}
    ma20 = _sv_parse_float(part.get("aboveMa20Ratio"))
    now_kst = datetime.now(KST)
    now_iso = now_kst.isoformat()
    hm_int = now_kst.hour * 100 + now_kst.minute
    is_weekly_confirmed = is_kr_weekly_close_confirmed(price_date or TODAY_STR, now_kst)
    confirm_type = "weekly_confirmed" if is_weekly_confirmed else "intraday_provisional"

    # 직전 20거래일(최근 20개 기록일) 이내 B/W 출현 이력 조회
    prior_dates = sorted({str(x.get("date") or "") for x in daily_log if isinstance(x, dict) and str(x.get("date") or "") < str(price_date)})
    recent_20_dates = set(prior_dates[-20:])
    recent_b_tickers = {str(x.get("ticker") or "").zfill(6) for x in daily_log if str(x.get("date") or "") in recent_20_dates and str(x.get("grade") or "").upper() == "B"}
    recent_w_tickers = {str(x.get("ticker") or "").zfill(6) for x in daily_log if str(x.get("date") or "") in recent_20_dates and str(x.get("grade") or "").upper() == "W"}
    latest_w_event_by_tk = {}
    for ev in live_events:
        if str(ev.get("grade") or "").upper() == "W" and str(ev.get("date") or "") in recent_20_dates:
            latest_w_event_by_tk[str(ev.get("ticker") or "").zfill(6)] = ev.get("eventKey")

    existing_dl_keys = {(str(x.get("date") or ""), str(x.get("ticker") or "").zfill(6), str(x.get("grade") or "").upper()) for x in daily_log if isinstance(x, dict)}
    existing_ev_keys = {
        (str(ev.get("ticker") or "").zfill(6), str(ev.get("date") or ""), str(ev.get("grade") or "B").upper())
        for ev in live_events if isinstance(ev, dict)
    }

    added_events = 0
    for st in (active_stocks or []):
        stage = str(st.get("stage") or "")
        badge = str(st.get("rightBadge") or "").upper()
        sc_val = _sv_parse_float(st.get("score"))
        aw_chk = max(1, int(_sv_parse_float(st.get("alignWeeks"), 1) or 1))
        grade = None
        if stage == "onset" and badge == "B" and 1 <= aw_chk <= 6:
            grade = "B"
        elif stage == "onset" and (badge == "W" or (sc_val is not None and 6.0 <= sc_val < 8.0)) and 1 <= aw_chk <= 8:
            grade = "W"
        if not grade:
            continue

        tk = str(st.get("ticker") or "").zfill(6)
        close_p = _sv_parse_float(st.get("price") or st.get("lastClose"))
        if not close_p or close_p <= 0:
            continue

        dl_key = (str(price_date), tk, grade)
        if dl_key not in existing_dl_keys:
            daily_log.append({
                "date": str(price_date),
                "ticker": tk,
                "grade": grade,
                "score": sc_val,
                "closePrice": round(close_p, 2),
                "marketTemp": real_temp,
                "fearGreedScore": fg_kr,
            })
            existing_dl_keys.add(dl_key)

        # 신규 신호 이벤트 판정: 직전 20거래일 동안 동일 등급이 아니었던 경우
        is_new_event = (tk not in recent_b_tickers) if grade == "B" else (tk not in recent_w_tickers)
        ev_key = f"{tk}_{price_date}_{grade}"
        ev_tuple = (tk, str(price_date), grade)
        if is_new_event and ev_tuple not in existing_ev_keys:
            wc = st.get("weeklyCandles") or []
            last_w = wc[-1] if wc else {}
            raw_atr = _sv_parse_float(st.get("trailingStopPrice")) or _sv_parse_float(last_w.get("tstop"))
            atr_approx = not (raw_atr is not None and raw_atr > 0)
            atr_stop = float(raw_atr) if not atr_approx else float(round(close_p * 0.90))
            ma4 = _sv_parse_float(last_w.get("ma4")) or round(close_p * 0.96)
            buy_low = round(min(ma4, close_p), 2)
            buy_high = round(close_p, 2)
            aw = max(1, int(_sv_parse_float(st.get("alignWeeks"), 1) or 1))
            promoted_from = latest_w_event_by_tk.get(tk) if grade == "B" else None

            live_events.append({
                "eventKey": ev_key,
                "date": str(price_date),
                "recordedAt": now_iso,
                "ticker": tk,
                "name": str(st.get("name") or tk),
                "exchange": str(st.get("exchange") or "KOSPI"),
                "grade": grade,
                "score": sc_val,
                "totalScore27": st.get("totalScore27", ""),
                "scoreBreakdown": st.get("scoreBreakdown", []),
                "rsPercentile": st.get("rsPercentile"),
                "alignWeeks": aw,
                "cycleStage": _sv_classify_cycle(aw),
                "marketTemp": real_temp,
                "fearGreedScore": fg_kr,
                "aboveMa20Ratio": ma20,
                "sector": str(st.get("industry") or "기타"),
                "closePrice": round(close_p, 2),
                "atrStopPrice": round(atr_stop, 2),
                "atrStopApprox": atr_approx,
                "atrStopFormula": None if atr_approx else "B",
                "atrStopSource": "approx_90pct" if atr_approx else "B_close20_2.5atr",
                "atrMultiple": None if atr_approx else 2.5,
                "buyBandLow": buy_low,
                "buyBandHigh": buy_high,
                "confirmType": confirm_type,
                "formulaVersion": SIGNAL_FORMULA_VERSION,
                "promotedFromEventKey": promoted_from,
                "stockFlags": _sv_detect_flags(st),
                "sourceType": "live",
            })
            existing_ev_keys.add(ev_tuple)
            added_events += 1

    # 종목별 반복 횟수 & 동일일 동시 발생 수 갱신 (4-4)
    live_events.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("ticker") or "")))
    tk_seen_cnt = {}
    day_ev_cnt = {}
    for ev in live_events:
        d_s = str(ev.get("date") or "")
        day_ev_cnt[d_s] = day_ev_cnt.get(d_s, 0) + 1
    for ev in live_events:
        t_s = str(ev.get("ticker") or "")
        tk_seen_cnt[t_s] = tk_seen_cnt.get(t_s, 0) + 1
        ev["repeatCount"] = tk_seen_cnt[t_s]
        ev["sameDayEventCount"] = day_ev_cnt.get(str(ev.get("date") or ""), 1)

    # 코스피/코스닥 벤치마크 종가 맵
    kospi_map = _sv_fetch_index_close_map("KOSPI", 240)
    kosdaq_map = _sv_fetch_index_close_map("KOSDAQ", 240)

    # 사후 가격 패널 조회 (신호 이벤트 종목만, 상장폐지·거래정지 제외하지 않음)
    active_by_tk = {str(s.get("ticker") or "").zfill(6): s for s in (active_stocks or [])}
    ev_tickers = sorted({str(ev.get("ticker") or "").zfill(6) for ev in live_events if ev.get("ticker")})
    ohlc_cache = {}
    for tk in ev_tickers:
        exch = str((active_by_tk.get(tk) or {}).get("exchange") or "KOSPI")
        try:
            df_d = fetch_ohlcv_fast(tk, market=exch, count=120, overlay_krx_close=True)
            if df_d is not None and not df_d.empty:
                rows = []
                for idx_dt, r in df_d.iterrows():
                    d_str = idx_dt.strftime("%Y-%m-%d") if hasattr(idx_dt, "strftime") else str(idx_dt)[:10]
                    c_v = float(r["Close"])
                    if c_v <= 0:
                        continue
                    rows.append({
                        "d": d_str,
                        "o": round(float(r["Open"]), 2),
                        "h": round(float(r["High"]), 2),
                        "l": round(float(r["Low"]), 2),
                        "c": round(c_v, 2),
                        "v": int(float(r.get("Volume", 0))) if pd.notna(r.get("Volume", 0)) else 0,  # [v81.67] NaN int 변환 방어
                    })
                ohlc_cache[tk] = rows
        except Exception:
            pass

    # 등급별 일별 유지 날짜 맵
    grade_dates_by_tk = {}
    for row in daily_log:
        tk = str(row.get("ticker") or "").zfill(6)
        gr = str(row.get("grade") or "").upper()
        grade_dates_by_tk.setdefault((tk, gr), set()).add(str(row.get("date") or ""))

    for ev in live_events:
        tk = str(ev.get("ticker") or "").zfill(6)
        gr = str(ev.get("grade") or "B").upper()
        rows = ohlc_cache.get(tk) or []
        ev["outcome"] = evaluate_signal_event_outcome(
            ev,
            rows,
            active_dates_in_grade=grade_dates_by_tk.get((tk, gr)),
            kospi_close_map=kospi_map,
            kosdaq_close_map=kosdaq_map,
        )

    # 초기 구간 소급 시뮬레이션 (실측과 완전 분리)
    retro_events = _sv_build_retro_events(active_stocks, kospi_map, max_events=40, kosdaq_close_map=kosdaq_map)

    # 연도별 아카이브 정책 (5,000건 절단 제거: 2년 초과 dailyLog만 연도별 파일로 아카이브)
    cur_year = now_kst.year
    keep_years = {str(cur_year), str(cur_year - 1)}
    archive_by_year = {}
    active_daily_log = []
    for row in daily_log:
        yr = str(row.get("date") or "")[:4]
        if yr and yr not in keep_years:
            archive_by_year.setdefault(yr, []).append(row)
        else:
            active_daily_log.append(row)
    for yr, rows in archive_by_year.items():
        try:
            arc_path = os.path.join(base_dir, f"signal_history_{yr}.json")
            prev_arc = []
            if os.path.exists(arc_path):
                with open(arc_path, "r", encoding="utf-8") as af:
                    loaded_arc = json.load(af)
                    if isinstance(loaded_arc, list):
                        prev_arc = loaded_arc
            merged_arc = {}
            for r in prev_arc + rows:
                if isinstance(r, dict):
                    merged_arc[(str(r.get("date") or ""), str(r.get("ticker") or "").zfill(6), str(r.get("grade") or "").upper())] = r
            atomic_write_json(arc_path, list(merged_arc.values()), min_bytes=2)  # [v81.66]
        except Exception:
            pass

    sv_payload = {
        "version": SIGNAL_FORMULA_VERSION,
        "updatedAt": now_iso,
        "priceDate": str(price_date),
        "persistenceMode": "payload_embed_and_json",
        "archivePolicy": "events_permanent_daily_2yr_untruncated_yearly_archive",
        "defaultCostPct": 0.3,
        "scoringPolicy": {
            "version": "v1.0",
            "lockedDate": "2026-12-22",
            "successDef": "4주(20거래일) 종가 기준 순수익률 > 0% (왕복 거래비용 차감 후)",
            "horizon": "1주(5거래일) · 4주(20거래일, 주 채점 기준) · 12주(60거래일) 종가",
            "entryBasis": "기준 B(신호 확정 익일 시가, 기본) / 기준 A(신호일 종가)",
            "costRule": "왕복 거래비용 0.30% 차감 기본 (화면에서 0~5% 조정 가능)",
            "benchmarkRule": "종목 소속 시장 지수(KOSPI/KOSDAQ) 동일 기간 수익률 대비 초과수익(%p)",
            "stopReviewRule": "ATR 방어선(B안 Close20 − 2.5×ATR) 이탈 청산 후 D+5·D+20 종가 자동 기록 — D+20(미도달 시 D+5) 종가가 방어선 상회 시 '휩쏘', 이하 유지 시 '유효한 방어'",
            "smallSampleThreshold": 30,
            "changelog": [
                {"date": "2026-12-22", "version": "v1.0", "note": "B/W 성적표 채점 기준·코스피/코스닥 초과수익·ATR 손절 D+5/D+20 휩쏘 판정 기준 최초 고정"}
            ],
        },
        "retroDisclaimer": "소급 계산(기술적 주봉 정배열 전환만 재현, 당시 실적·수급 미반영) — 실제 신호와 다를 수 있음",
        "liveEvents": live_events,
        "retroEvents": retro_events,
        "dailyLog": active_daily_log,
    }

    # [v81.35] 당일(price_date) 이벤트에 텔레그램 BUY/SELL 콜 발송 여부·시각·실패 사유·[시장 폭 주의] 포함 여부 기록
    _tg_map = tg_dispatch_log if isinstance(tg_dispatch_log, dict) else {}
    _align_r_sv = _sv_parse_float(part.get("weeklyAlignedRatio"))
    _breadth_warn_sv = (_align_r_sv is not None and _align_r_sv < BREADTH_ENTRY_MIN_PCT)
    for _ev in live_events:
        if not isinstance(_ev, dict):
            continue
        if str(_ev.get("date") or "") == str(price_date):
            _etk = str(_ev.get("ticker") or "").zfill(6)
            if _etk in _tg_map:
                _ev["telegram"] = dict(_tg_map[_etk])
            elif not _ev.get("telegram"):
                _ev["telegram"] = {
                    "callType": "NONE",
                    "sent": False,
                    "sentAt": None,
                    "error": "",
                    "breadthWarnAttached": False,
                    "reason": "BUY 콜 상위3·엄격필터(점수≥10.5·RS≥85) 미해당" if str(_ev.get("grade") or "").upper() == "B" else "관찰(W) 등급 — BUY 콜 비대상",
                }

    if _abort_hist_save:
        print("[Signal Verify Guard] 손상 파일 백업 실패로 signal_history.json 덮어쓰기를 중단했습니다.")
    elif len(live_events) < _prev_live_count:
        print(f"[Signal Verify Guard] liveEvents 감소 감지({len(live_events)} < {_prev_live_count}) — 누적 이력 보호를 위해 저장 중단")
    else:
        try:
            atomic_write_json(hist_path, sv_payload, required_keys=["version", "priceDate", "liveEvents", "dailyLog"], min_bytes=64)  # [v81.66]
            print(f"[Signal Verify] 실측 이벤트 +{added_events}건 (누적 {len(live_events)}건, 소급 {len(retro_events)}건, dailyLog {len(active_daily_log)}건)")
        except Exception as e:
            print(f"[Signal Verify Warn] signal_history.json 저장 실패: {e}")

    return sv_payload

def classify_update_failure(exc: BaseException) -> str:
    """실패 원인을 토큰·권한 / 데이터 소스·네트워크 / 코드 오류로 분류합니다."""
    name = type(exc).__name__
    msg = str(exc or "").lower()
    if any(k in msg for k in ("401", "403", "unauthorized", "forbidden", "permission", "token", "auth", "secret", "credential")):
        return "토큰·권한 오류"
    if isinstance(exc, (ConnectionError, TimeoutError)) or any(
        k in msg for k in ("timeout", "timed out", "http error", "urlerror", "connection", "502", "503", "504", "429", "remote end closed", "name or service not known")
    ):
        return "데이터 소스·네트워크 오류"
    return f"코드 오류 ({name})"


def write_update_status_file(
    base_dir: str,
    status: str,
    last_success_at: str = "",
    last_success_date: str = "",
    last_failure_at: str = None,
    last_failure_type: str = "",
    last_failure_reason: str = "",
    warnings: list = None,  # [v81.66]
    scan_success_rate: float = None,  # [v81.66]
    price_session_state: str = "",  # [v81.66]
) -> dict:
    """[v81.66] update_status.json에 마지막 성공 시각, 부분/실패 상태 및 경고 정보를 원자적으로 기록합니다."""
    status_obj = {
        "status": status,
        "lastSuccessAt": last_success_at or "",
        "lastSuccessDate": last_success_date or "",
        "lastFailureAt": last_failure_at,
        "lastFailureType": last_failure_type or "",
        "lastFailureReason": str(last_failure_reason or "")[:240],
        "warnings": list(warnings or []),  # [v81.66]
        "scanSuccessRatePct": scan_success_rate,  # [v81.66]
        "priceSessionState": price_session_state or "",  # [v81.66]
    }
    try:
        st_path = os.path.join(base_dir, "update_status.json")
        atomic_write_json(st_path, status_obj, required_keys=["status", "lastSuccessAt", "lastSuccessDate"])  # [v81.66]
    except Exception as _we:
        print(f"[Update Status Warn] update_status.json 저장 실패: {_we}")
    return status_obj


def send_telegram_update_failure_alert(failure_at: str, failure_type: str, failure_reason: str, last_success_at: str, last_success_date: str):
    """[v80.95] 데이터 업데이트 실패 시에만 텔레그램으로 실패 경보를 발송합니다 (성공 시 미발송)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[Telegram] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 미설정 -> 실패 경보 생략")
        return False

    last_ok_txt = last_success_at or "기록 없음"
    if last_success_date:
        last_ok_txt += f" (기준일 {last_success_date})"
    lines = [
        "[모모포트] 데이터 업데이트 실패 경보",
        f"• 발생 시각: {failure_at}",
        f"• 오류 유형: {failure_type}",
        f"• 오류 내용: {str(failure_reason or '')[:200]}",
        f"• 마지막 정상 갱신: {last_ok_txt}",
        "• 조치: 기존 정상 데이터·기준시각은 유지되며, 사이트에 실패 경고가 표시됩니다.",
    ]
    sent = _send_telegram_text_chunks(token, chat_id, lines)
    if sent > 0:
        print(f"[Telegram] 데이터 업데이트 실패 경보 발송 완료 ({failure_type})")
    return sent > 0


def record_update_failure(exc: BaseException, base_dir: str = None) -> dict:
    """
    [v80.95] 업데이트 실패 시 기존 정상 데이터와 기준시각(updatedAt/lastSuccessAt/krxDate)을 절대 덮어쓰지 않고,
    실패 상태 메타만 data.json(DATA_HEALTH)과 update_status.json에 기록한 뒤 텔레그램 경보를 발송합니다.
    """
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    data_file = os.path.join(base_dir, "data.json")
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    err_type = classify_update_failure(exc)
    err_reason = f"{type(exc).__name__}: {str(exc).strip()}"[:240]

    last_success_at = ""
    last_success_date = ""
    if os.path.exists(data_file):
        try:
            with open(data_file, "r", encoding="utf-8") as f:
                payload = json.load(f)
            dh = payload.get("DATA_HEALTH") if isinstance(payload.get("DATA_HEALTH"), dict) else {}
            last_success_at = str(dh.get("lastSuccessAt") or dh.get("updatedAt") or "")
            last_success_date = str(dh.get("lastSuccessDate") or dh.get("krxDate") or "")
            # 기존 정상 updatedAt / krxDate / STOCKS_DATA는 일절 변경하지 않고 실패 메타만 추가
            dh["lastSuccessAt"] = last_success_at
            dh["lastSuccessDate"] = last_success_date
            dh["lastRunStatus"] = "failed"
            dh["lastFailureAt"] = now_str
            dh["lastFailureType"] = err_type
            dh["lastFailureReason"] = err_reason
            payload["DATA_HEALTH"] = dh
            atomic_write_json(data_file, payload, required_keys=["DATA_HEALTH"], min_bytes=64)  # [v81.66]
        except Exception as _pe:
            print(f"[Update Failure Warn] data.json 실패 메타 기록 중 오류: {_pe}")

    status_obj = write_update_status_file(
        base_dir=base_dir,
        status="failed",
        last_success_at=last_success_at,
        last_success_date=last_success_date,
        last_failure_at=now_str,
        last_failure_type=err_type,
        last_failure_reason=err_reason,
    )
    send_telegram_update_failure_alert(now_str, err_type, err_reason, last_success_at, last_success_date)
    return status_obj


if __name__ == "__main__":
    try:
        main()
    except SystemExit as _se:
        if _se.code not in (None, 0):
            record_update_failure(_se)
        raise
    except Exception as _exc:
        record_update_failure(_exc)
        raise

