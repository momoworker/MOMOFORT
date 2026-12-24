#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
[v81.65] data.json 무결성 검증 스크립트 (check_data.py)
사용법: python3 check_data.py [data.json 경로]
"""
import json
import os
import re
import sys


def _parse_int(val) -> int:
    s = re.sub(r"[^0-9]", "", str(val or ""))
    return int(s) if s else 0


def _supply_polarity(text: str) -> str:
    t = str(text or "")
    if not t or "수급결측" in t or "데이터 없음" in t:
        return "UNKNOWN"
    if "순매도" in t or "유출" in t:
        return "OUT"
    if "동반" in t and ("순매수" in t or "동반유입" in t):
        return "BOTH_IN"
    if "기관" in t and "순매수" in t:
        return "INST_IN"
    if "외인" in t and "순매수" in t:
        return "FRGN_IN"
    if "순매수" in t or "동반유입" in t:
        return "IN"
    return "UNKNOWN"


def check_data(data_path: str) -> int:
    if not os.path.exists(data_path):
        print(f"[ERROR] 파일이 없습니다: {data_path}")
        return 2

    with open(data_path, "r", encoding="utf-8") as f:
        payload = json.load(f)

    stocks = payload.get("STOCKS_DATA") or []
    meta = payload.get("meta") or {}
    part = payload.get("PARTICIPATION") or {}
    stage_counts = payload.get("STAGE_COUNTS") or {}
    data_health = payload.get("DATA_HEALTH") or {}

    total_fail = 0

    # 1) 비-exit 종목의 price == weeklyCandles[-1].close
    f1 = []
    for s in stocks:
        if s.get("stage") == "exit":
            continue
        wc = s.get("weeklyCandles") or []
        p = _parse_int(s.get("price"))
        wc_close = int(wc[-1].get("close") or 0) if wc else None
        if wc_close is None or p != wc_close:
            f1.append((s.get("name") or s.get("ticker"), f"price={p}, weeklyCandles[-1].close={wc_close}"))
    if f1:
        total_fail += 1
        print(f"[FAIL 1] 비-exit 종목 price != weeklyCandles[-1].close ({len(f1)}건)")
        for nm, detail in f1:
            print(f"  - {nm}: {detail}")
    else:
        print("[PASS 1] 비-exit 종목 price == weeklyCandles[-1].close")

    # 2) onset 종목의 earningsSummary에 있는 "현재가 N원"의 N == price
    f2 = []
    for s in stocks:
        if s.get("stage") != "onset":
            continue
        p = _parse_int(s.get("price"))
        es = str(s.get("earningsSummary") or "")
        m = re.search(r"현재가\s*([0-9,]+)원", es)
        es_p = int(m.group(1).replace(",", "")) if m else None
        if es_p != p:
            f2.append((s.get("name") or s.get("ticker"), f"price={p}, earningsSummary_price={es_p} ({es})"))
    if f2:
        total_fail += 1
        print(f"[FAIL 2] onset 종목 earningsSummary 가격 != price ({len(f2)}건)")
        for nm, detail in f2:
            print(f"  - {nm}: {detail}")
    else:
        print("[PASS 2] onset 종목 earningsSummary 현재가 == price")

    # 3) PARTICIPATION.date == meta.baseDate == PRICE_SESSION 기준일(meta.priceDate / DATA_HEALTH.krxDate)
    p_date = str(part.get("date") or "")
    m_base = str(meta.get("baseDate") or "")
    m_price = str(meta.get("priceDate") or data_health.get("krxDate") or "")
    if not (p_date and p_date == m_base == m_price):
        total_fail += 1
        print(f"[FAIL 3] 날짜 불일치: PARTICIPATION.date={p_date}, meta.baseDate={m_base}, priceDate={m_price}")
    else:
        print(f"[PASS 3] 기준일 일치: {p_date}")

    # 4) adr20d가 160.0 또는 40.0이 아님 (또는 adr20dDays가 기록됨)
    adr = part.get("adr20d")
    adr_days = part.get("adr20dDays")
    is_clipped = adr in (40.0, 160.0, 40, 160)
    if adr is None or (is_clipped and not adr_days):
        total_fail += 1
        print(f"[FAIL 4] adr20d 경계 고정 또는 누락: adr20d={adr}, adr20dDays={adr_days}")
    else:
        print(f"[PASS 4] adr20d={adr}, adr20dDays={adr_days}")

    # 5) STAGE_COUNTS 합 == len(STOCKS_DATA)
    sc_sum = sum(int(v or 0) for v in stage_counts.values())
    if sc_sum != len(stocks):
        total_fail += 1
        print(f"[FAIL 5] STAGE_COUNTS 합({sc_sum}) != len(STOCKS_DATA)({len(stocks)}) | {stage_counts}")
    else:
        print(f"[PASS 5] STAGE_COUNTS 합 == len(STOCKS_DATA) ({sc_sum})")

    # 6) onset 종목의 verdict에 포함된 수급 문구와 supplyLine이 모순되지 않음
    f6 = []
    for s in stocks:
        if s.get("stage") != "onset":
            continue
        verdict = str(s.get("verdict") or "")
        sup_line = str(s.get("supplyLine") or (s.get("investorDetail") or {}).get("summaryBadge") or "")
        vp = _supply_polarity(verdict)
        sp = _supply_polarity(sup_line)
        if sp != "UNKNOWN" and vp != sp:
            f6.append((s.get("name") or s.get("ticker"), f"verdict='{verdict}' ({vp}) vs supplyLine='{sup_line}' ({sp})"))
    if f6:
        total_fail += 1
        print(f"[FAIL 6] onset verdict와 supplyLine 수급 문구 모순 ({len(f6)}건)")
        for nm, detail in f6:
            print(f"  - {nm}: {detail}")
    else:
        print("[PASS 6] onset verdict와 supplyLine 수급 문구 일치")

    # 7) STAGE_COUNTS 각 단계별 개수 == STOCKS_DATA 실제 단계별 집계
    actual_stages = {}
    for s in stocks:
        st = str(s.get("stage") or "")
        actual_stages[st] = actual_stages.get(st, 0) + 1
    f7 = []
    for st_key in ("onset", "progress", "warning", "longterm", "exit"):
        exp_c = int(stage_counts.get(st_key) or 0)
        act_c = int(actual_stages.get(st_key) or 0)
        if exp_c != act_c:
            f7.append(f"{st_key}: STAGE_COUNTS={exp_c} vs STOCKS_DATA={act_c}")
    if f7:
        total_fail += 1
        print(f"[FAIL 7] 단계별 개수 불일치 ({len(f7)}건): {', '.join(f7)}")
    else:
        print(f"[PASS 7] 단계별 개수 일치: { {k: actual_stages.get(k, 0) for k in ('onset','progress','warning','longterm','exit')} }")

    # 8) 매크로 지연 일수 7일 초과 경고
    macro_list = payload.get("MACRO_YIELDS") or []
    stale_warn = []
    for m in macro_list:
        sd = m.get("staleDays")
        if isinstance(sd, (int, float)) and sd > 7:
            stale_warn.append(f"{m.get('title') or m.get('id')} ({int(sd)}일 지연, 기준일 {m.get('dataDate') or '-'})")
    if stale_warn:
        print(f"[WARN 8] 매크로 7일 초과 지연 ({len(stale_warn)}건): {', '.join(stale_warn)}")
    else:
        print(f"[PASS 8] 매크로 지연 7일 초과 없음 ({len(macro_list)}개 지표)")

    # 9) data.json 최상위 키 vs index.html 전역 참조 대조 (경고 게이트)
    html_path = os.path.join(os.path.dirname(os.path.abspath(data_path)), "index.html")
    if os.path.exists(html_path):
        with open(html_path, "r", encoding="utf-8") as hf:
            html_txt = hf.read()
        top_keys = set(payload.keys())
        bad_refs = []
        for legacy_name, real_key in (("PARTICIPATION_DATA", "PARTICIPATION"), ("KRX_ALL_INDEX", "KRX_INDEX_LIST")):
            if legacy_name in html_txt:
                bad_refs.append(f"{legacy_name} -> {real_key}")
        unused_keys = sorted(k for k in top_keys if k not in html_txt and k != "meta")
        if bad_refs:
            total_fail += 1
            print(f"[FAIL 9] index.html 구형 전역 참조 잔존: {', '.join(bad_refs)}")
        else:
            print(f"[PASS 9] index.html 전역 키 참조 정합성 통과 (미참조 백엔드/메타 키: {', '.join(unused_keys) if unused_keys else '없음'})")

    print(f"\n검증 요약: {'전체 통과 (0건 실패)' if total_fail == 0 else f'{total_fail}개 항목 실패'}")
    return 0 if total_fail == 0 else 1


if __name__ == "__main__":
    default_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
    target = sys.argv[1] if len(sys.argv) > 1 else default_path
    sys.exit(check_data(target))
