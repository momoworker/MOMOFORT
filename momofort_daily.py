#!/usr/bin/env python3
"""MOMOFORT 데일리 브리프 — 숫자·차트 중심, 텍스트 최소화. 매일 자동 실행용.

데이터 소스 (하드코딩 스냅샷 없음)
- momofort.com/data.json : 주봉 정배열 비율, 초입 전이/명단, 업종 상대강도
- Yahoo Finance chart API: 지수·선물·환율·금리·원자재 일봉 (이격률·ATR 직접 계산)

원칙
- 없는 데이터는 그리지 않는다. N/A, '-', '조회 실패'를 독자에게 노출하지 않는다.
- 개수는 항상 len()으로 계산한다. 하드코딩 카운트 금지.
- 본문은 규칙 기반 템플릿으로 생성한다. LLM 환각·API 키 하드코딩 없음.
- 게시는 하지 않는다. 산출물(이미지 6장 + draft.md + preview.html)만 만든다.
- 수집 원본은 output/cache_YYYYMMDD.json에 남긴다. 실패 시 종료코드 1.

사용법
  python3 momofort_daily.py          # 오늘 데이터 수집 → 생성
  python3 momofort_daily.py --offline # 가장 최근 캐시로 재생성 (네트워크 없음)
  python3 momofort_daily.py --out DIR # 출력 폴더 지정
"""
import argparse, html, json, os, re, sys
from datetime import datetime, timezone, timedelta

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
import numpy as np
import requests

KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0 (momofort-daily)"}
MOMOFORT_DATA_URL = "https://momofort.com/data.json"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"

# ---------- 디자인 시스템 ----------
NAVY, BG, CARD, BORDER = "#10233F", "#F4F6F9", "#FFFFFF", "#E2E8F0"
INK, MUTED = "#101828", "#667085"
UP, DOWN, AMBER, TEAL = "#D92D20", "#175CD3", "#B54708", "#027A48"
import matplotlib.font_manager as _fm
_avail = {f.name for f in _fm.fontManager.ttflist}
_font = next((f for f in ["Malgun Gothic", "AppleGothic", "Noto Sans CJK KR",
                          "Noto Sans CJK JP", "NanumGothic"] if f in _avail), "DejaVu Sans")
plt.rcParams["font.family"] = _font
plt.rcParams["axes.unicode_minus"] = False
W, H = 16.0, 10.0  # 1600x1000 @100dpi

# ---------- 수집 ----------
# (표시명, 야후 심볼, 소수자리)
SERIES = [
    ("코스피", "^KS11", 2), ("코스닥", "^KQ11", 2),
    ("원/달러", "KRW=X", 2), ("VIX", "^VIX", 2),
    ("S&P500 선물", "ES=F", 2), ("나스닥100 선물", "NQ=F", 2),
    ("필라델피아 반도체", "^SOX", 2), ("미 10년물 금리", "^TNX", 2),
    ("WTI", "CL=F", 2),
]


def fetch_yahoo(symbol):
    r = requests.get(YAHOO_CHART_URL.format(symbol=symbol),
                     params={"range": "2y", "interval": "1d"},
                     headers=UA, timeout=20)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    rows = []
    for ts, o, h, l, c in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"]):
        if None in (o, h, l, c):
            continue
        rows.append({"ts": ts, "o": o, "h": h, "l": l, "c": c})
    if len(rows) < 250:
        raise ValueError(f"{symbol}: 일봉 부족 ({len(rows)}개)")
    return rows


def series_stats(rows):
    c = np.array([r["c"] for r in rows]); h = np.array([r["h"] for r in rows])
    l = np.array([r["l"] for r in rows])
    last, prev = c[-1], c[-2]
    disp = []
    for win in (20, 60, 120, 200, 240):
        ma = c[-win:].mean()
        disp.append((f"{win}일", (last / ma - 1) * 100))
    tr = np.maximum(h[1:] - l[1:],
                    np.maximum(abs(h[1:] - c[:-1]), abs(l[1:] - c[:-1])))
    atr_pct = tr[-14:].mean() / last * 100
    high52 = h[-252:].max()
    return {"last": float(last), "chg": float((last / prev - 1) * 100),
            "disp": disp, "atr": float(atr_pct),
            "from_high": float((last / high52 - 1) * 100),
            "ret20": float((last / c[-21] - 1) * 100)}


def _num(s, default=None):
    if s is None:
        return default
    m = re.search(r"-?[\d,]+\.?\d*", str(s))
    return float(m.group().replace(",", "")) if m else default


def fetch_momofort():
    r = requests.get(MOMOFORT_DATA_URL, headers=UA, timeout=30)
    r.raise_for_status()
    return r.json()


def build_data(momo, series):
    """수집 원본 → 장표 입력 dict. 결측 항목은 빼고, 개수는 명단으로 센다."""
    meta = momo.get("meta", {})
    date = meta.get("priceDate") or datetime.now(KST).strftime("%Y-%m-%d")
    asof = f"{date} 기준"
    stats = {name: series_stats(rows) for name, rows in series.items()}
    dec = {name: d for name, _, d in SERIES}

    def card(name, sub=None):
        s = stats[name]
        if sub is None:
            d20 = dict(s["disp"])["20일"]; d200 = dict(s["disp"])["200일"]
            sub = f"20일 {d20:+.1f}% · 200일 {d200:+.1f}%"
        return {"name": name, "value": f"{s['last']:,.{dec[name]}f}",
                "chg": s["chg"], "sub": sub}

    wti = stats["WTI"]
    cards = [card(n) for n in ("코스피", "코스닥", "원/달러", "VIX",
                               "S&P500 선물", "나스닥100 선물", "필라델피아 반도체")]
    cards.append(card("미 10년물 금리",
                      sub=f"WTI {wti['last']:,.2f} ({wti['chg']:+.2f}%)"))

    disp_names = ("코스피", "코스닥", "나스닥100 선물", "S&P500 선물",
                  "필라델피아 반도체", "원/달러")
    disparity = {n: stats[n]["disp"] for n in disp_names}
    atr = [(n, stats[n]["atr"], stats[n]["from_high"]) for n in disp_names]

    sectors = []
    for it in momo.get("INDUSTRY_DATA", []):
        ret = _num(it.get("ret20d"))
        if ret is None:
            continue
        sectors.append((it["name"], it.get("score"), ret, it.get("count", "")))

    trans = momo.get("ONSET_TRANSITIONS", {})

    def entered(items):
        return [(i["name"], i.get("rsPercentile")) for i in items]

    onset_stocks = [s for s in momo.get("STOCKS_DATA", []) if s.get("stage") == "onset"]
    top = []
    for s in onset_stocks:
        tech = _num(str(s.get("score", "")).split("/")[0], 0) or 0
        supply = s.get("supplyScore15") or 0
        m = re.search(r"RS\s*(\d+)", s.get("verdict", ""))
        top.append((s["name"], s.get("industry", ""), s.get("price") or 0,
                    s.get("changePct") or 0, tech + supply,
                    int(m.group(1)) if m else 0))
    top.sort(key=lambda t: t[5], reverse=True)

    return {
        "date": date, "asof": asof,
        "breadth_pct": (momo.get("PARTICIPATION", {}) or {}).get("weeklyAlignedRatio"),
        "breadth_kospi": ((momo.get("PARTICIPATION", {}) or {}).get("kospiBreakdown") or {}).get("alignedRatio"),
        "breadth_kosdaq": ((momo.get("PARTICIPATION", {}) or {}).get("kosdaqBreakdown") or {}).get("alignedRatio"),
        "thermometer": meta.get("thermometerScore"),
        "cards": cards, "disparity": disparity, "atr": atr,
        "sectors": sectors, "kospi_20d": stats["코스피"]["ret20"],
        "kospi": stats["코스피"], "kosdaq": stats["코스닥"],
        "global": [(n, f"{stats[n]['last']:,.2f}", stats[n]["chg"])
                   for n in ("필라델피아 반도체", "나스닥100 선물", "원/달러", "미 10년물 금리")],
        "wti": (f"{wti['last']:,.2f}", wti["chg"]),
        "vix": (f"{stats['VIX']['last']:,.2f}", stats["VIX"]["chg"]),
        "onset": {
            "entered": entered(trans.get("entered", [])),
            "promoted": entered(trans.get("toProgress", [])),
            "exited": [(i["name"], None) for i in trans.get("exited", [])],
            "top": top[:8],
        },
    }


def collect(cache_path):
    momo = fetch_momofort()
    series = {name: fetch_yahoo(sym) for name, sym, _ in SERIES}
    json.dump({"momo": momo, "series": series},
              open(cache_path, "w", encoding="utf-8"), ensure_ascii=False)
    return build_data(momo, series), series


def load_cache(cache_path):
    raw = json.load(open(cache_path, encoding="utf-8"))
    return build_data(raw["momo"], raw["series"]), raw["series"]


# ---------- 공통 레이아웃 ----------
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "assets", "momofort-icon.png")
LEFT, RIGHT = 28, 1572  # 좌우 여백 최소화


def canvas(kicker, title, asof):
    fig = plt.figure(figsize=(W, H), dpi=100)
    fig.patch.set_facecolor(BG)
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 1600); ax.set_ylim(0, 1000); ax.axis("off")
    ax.text(LEFT, 952, kicker, fontsize=13, fontweight="bold", color=AMBER, va="center")
    ax.text(LEFT, 908, title, fontsize=30, fontweight="bold", color=NAVY, va="center")
    ax.text(RIGHT, 952, asof, fontsize=12.5, color=MUTED, ha="right", va="center")
    ax.plot([LEFT, RIGHT], [868, 868], color=NAVY, lw=2.4)
    if os.path.exists(ICON_PATH):
        icon = plt.imread(ICON_PATH)
        ax.imshow(icon, extent=(LEFT, LEFT + 30, 19, 49), aspect="auto", zorder=5)
    ax.text(LEFT + 40, 34, "MOMOFORT · momofort.com", fontsize=11, fontweight="bold", color=MUTED, va="center")
    return fig, ax


def card(ax, x, y, w, h, face=CARD, edge=BORDER):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=14",
                                facecolor=face, edgecolor=edge, lw=1.2))


def chg_color(v): return UP if v > 0 else DOWN if v < 0 else MUTED
def arrow(v): return "▲" if v > 0 else "▼" if v < 0 else "—"


def save(fig, path):
    fig.savefig(path, dpi=100, facecolor=BG)
    plt.close(fig)
    print(" ", os.path.basename(path))


# ---------- 장표 1: 대시보드 ----------
def board1(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 01", "지수 · 선물 · 매크로", d["asof"])
    cw, ch, gx, gy, x0, y0 = 372, 340, 18, 18, LEFT, 492
    for i, c in enumerate(d["cards"][:8]):
        x = x0 + (i % 4) * (cw + gx); y = y0 - (i // 4) * (ch + gy)
        card(ax, x, y, cw, ch)
        ax.plot([x + 24, x + 76], [y + ch - 26, y + ch - 26], color=chg_color(c["chg"]), lw=5, solid_capstyle="round")
        ax.text(x + 24, y + ch - 66, c["name"], fontsize=16, color=MUTED, va="center")
        ax.text(x + 24, y + 172, c["value"], fontsize=33, fontweight="bold", color=INK, va="center")
        ax.text(x + 24, y + 108, f"{arrow(c['chg'])} {abs(c['chg']):.2f}%",
                fontsize=19, fontweight="bold", color=chg_color(c["chg"]), va="center")
        ax.text(x + 24, y + 50, c["sub"], fontsize=13.5, color=MUTED, va="center")
    # 정배열 비율은 참고 수치로만 작게 — 하단 한 줄, 강조 없음
    bits = []
    if d.get("breadth_kospi") is not None and d.get("breadth_kosdaq") is not None:
        bits.append(f"주봉 정배열 코스피 {d['breadth_kospi']:.1f}% · 코스닥 {d['breadth_kosdaq']:.1f}%")
    if d["thermometer"] is not None:
        bits.append(f"시장 체온 {d['thermometer']:.1f}")
    if bits:
        ax.text(RIGHT, 92, " · ".join(bits), fontsize=12.5,
                color=MUTED, ha="right", va="center")
    save(fig, out)


# ---------- 장표 2: 지수 캔들 ----------
def candle_panel(fig, rect, rows, name, stat):
    rows = rows[-110:]
    ax = fig.add_axes(rect); ax.set_facecolor(CARD)
    o = np.array([r["o"] for r in rows]); h = np.array([r["h"] for r in rows])
    l = np.array([r["l"] for r in rows]); c = np.array([r["c"] for r in rows])
    x = np.arange(len(rows))
    for i in x:
        col = UP if c[i] >= o[i] else DOWN
        ax.plot([i, i], [l[i], h[i]], color=col, lw=0.9)
        ax.plot([i, i], [o[i], c[i]], color=col, lw=2.6, solid_capstyle="butt")
    for win, col, lw in [(5, "#F79009", 1.1), (20, UP, 1.8), (60, TEAL, 1.6)]:
        if len(c) >= win:
            ma = np.convolve(c, np.ones(win) / win, mode="valid")
            ax.plot(x[win - 1:], ma, color=col, lw=lw, label=f"{win}일선")
    ax.set_title(f"{name} {stat['last']:,.2f} ({stat['chg']:+.2f}%)", loc="left",
                 fontsize=17, fontweight="bold", color=chg_color(stat["chg"]), pad=10)
    ax.legend(loc="upper left", fontsize=10.5, frameon=False, ncol=3)
    ax.grid(axis="y", color="#EEF2F6", lw=0.9); ax.set_axisbelow(True)
    for s in ["top", "right", "left"]: ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(BORDER)
    ax.tick_params(labelsize=10.5, colors=MUTED, length=0)
    ticks = list(range(0, len(rows), 22))
    ax.set_xticks(ticks)
    ax.set_xticklabels([datetime.fromtimestamp(rows[i]["ts"], KST).strftime("%m/%d")
                        for i in ticks])
    ax.margins(x=0.01, y=0.08)


def board2(d, series, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 02", "코스피 · 코스닥 일봉 (최근 110거래일)", d["asof"])
    card(ax, LEFT, 470, RIGHT - LEFT, 368); card(ax, LEFT, 84, RIGHT - LEFT, 368)
    candle_panel(fig, [0.045, 0.515, 0.935, 0.285], series["코스피"], "코스피", d["kospi"])
    candle_panel(fig, [0.045, 0.129, 0.935, 0.285], series["코스닥"], "코스닥", d["kosdaq"])
    save(fig, out)


# ---------- 장표 3: 이격 · ATR ----------
def board3(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 03", "이평선 이격률 · 변동성(ATR)", d["asof"])
    names = list(d["disparity"].keys())
    cols = ["20일", "60일", "120일", "200일", "240일"]
    x0, y0, cw, ch = 300, 688, 150, 82
    for j, cn in enumerate(cols):
        ax.text(x0 + j * cw + cw / 2, y0 + ch + 30, cn, fontsize=14, fontweight="bold",
                color=MUTED, ha="center", va="center")
    for i, name in enumerate(names):
        y = y0 - i * (ch + 10)
        ax.text(272, y + ch / 2, name, fontsize=15, fontweight="bold", color=INK,
                ha="right", va="center")
        for j, (_, v) in enumerate(d["disparity"][name]):
            x = x0 + j * cw
            inten = min(abs(v) / 24, 1)
            face = (1 - 0.45 * inten, 0.88 - 0.35 * inten, 0.88 - 0.35 * inten) if v > 0 \
                else (0.88 - 0.35 * inten, 0.92 - 0.25 * inten, 1 - 0.25 * inten)
            card(ax, x + 4, y, cw - 8, ch, face=face, edge="none")
            ax.text(x + cw / 2, y + ch / 2, f"{v:+.1f}%", fontsize=16, fontweight="bold",
                    color=chg_color(v), ha="center", va="center")
    ax.text(1108, y0 + ch + 30, "14일 ATR · 52주 고점대비", fontsize=14, fontweight="bold", color=MUTED, va="center")
    max_atr = max(a for _, a, _ in d["atr"]) or 1
    for i, (name, atr, mdd) in enumerate(d["atr"]):
        y = y0 - i * (ch + 10) + ch / 2
        ax.add_patch(FancyBboxPatch((1108, y - 17), atr / max_atr * 300, 34,
                                    boxstyle="round,pad=0,rounding_size=8", facecolor="#6941C6", edgecolor="none"))
        ax.text(1108 + atr / max_atr * 300 + 12, y, f"{atr:.2f}% ({mdd:.1f}%)",
                fontsize=13.5, color=INK, va="center")
    ax.text(LEFT, 104, "이격률 = 현재가 ÷ 이평선 − 1 · ATR = 14일 평균 일변동폭",
            fontsize=12.5, color=MUTED, va="center")
    save(fig, out)


# ---------- 장표 4: 업종 상대강도 ----------
def board4(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 04", "업종 상대강도 (20거래일)", d["asof"])
    secs = sorted(d["sectors"], key=lambda s: s[2] - d["kospi_20d"], reverse=True)[:8]
    x0, x1, y0, rh = 500, 1060, 756, 82
    max_rs = max((abs(s[2] - d["kospi_20d"]) for s in secs), default=1) or 1
    ax.plot([x0, x0], [120, 800], color=BORDER, lw=1.4)
    ax.text(x0, 812, f"코스피 20일 {d['kospi_20d']:+.1f}% 기준 초과수익 (%p)",
            fontsize=13, color=MUTED, va="center")
    for i, (name, score, r20, count) in enumerate(secs):
        rs = r20 - d["kospi_20d"]; y = y0 - i * rh
        ax.text(400, y, name, fontsize=16.5, fontweight="bold", color=INK, ha="right", va="center")
        w = abs(rs) / max_rs * (x1 - x0)
        bx = x0 if rs >= 0 else x0 - w
        ax.add_patch(FancyBboxPatch((bx, y - 21), max(w, 6), 42,
                                    boxstyle="round,pad=0,rounding_size=9",
                                    facecolor=UP if rs >= 0 else DOWN, edgecolor="none"))
        ax.text(x0 + w + 14 if rs >= 0 else x0 + 14, y, f"{rs:+.1f}%p", fontsize=15,
                fontweight="bold", color=chg_color(rs), ha="left", va="center")
        if score is not None:
            ax.text(1300, y, f"점수 {score:.0f}", fontsize=14.5, color=INK, va="center")
        if count:
            ax.text(1480, y, f"초입 {count}", fontsize=14.5, color=MUTED, va="center")
    ax.text(1300, 812, "업종 점수", fontsize=13, fontweight="bold", color=MUTED, va="center")
    ax.text(1480, 812, "초입 종목", fontsize=13, fontweight="bold", color=MUTED, va="center")
    save(fig, out)


# ---------- 장표 5: 글로벌 ----------
def board5(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 05", "글로벌 선행지표", d["asof"])
    cw, ch, gx, gy, x0, y0 = 763, 352, 18, 18, LEFT, 478
    for i, (name, val, chg) in enumerate(d["global"]):
        x = x0 + (i % 2) * (cw + gx); y = y0 - (i // 2) * (ch + gy)
        card(ax, x, y, cw, ch)
        ax.text(x + 32, y + ch - 52, name, fontsize=17, color=MUTED, va="center")
        ax.text(x + cw - 32, y + ch - 52, f"{arrow(chg)} {abs(chg):.2f}%", fontsize=18,
                fontweight="bold", color=chg_color(chg), ha="right", va="center")
        ax.text(x + 32, y + ch - 122, val, fontsize=38, fontweight="bold", color=INK, va="center")
        disp = d["disparity"].get(name)
        if disp:
            for j, (lab, v) in enumerate(disp):
                bx = x + 32 + j * 145
                ax.text(bx, y + 118, lab, fontsize=12.5, color=MUTED, va="center")
                ax.text(bx, y + 76, f"{v:+.1f}%", fontsize=17, fontweight="bold",
                        color=chg_color(v), va="center")
            ax.text(x + 32, y + 34, "이평선 이격률", fontsize=12, color=MUTED, va="center")
        else:
            ax.text(x + 32, y + 96, f"WTI {d['wti'][0]} ({d['wti'][1]:+.2f}%)",
                    fontsize=17, color=INK, va="center")
            ax.text(x + 32, y + 52, f"VIX {d['vix'][0]} ({d['vix'][1]:+.2f}%)",
                    fontsize=17, color=INK, va="center")
    save(fig, out)


# ---------- 장표 6: 초입 ----------
def board6(d, out):
    fig, ax = canvas("MOMOFORT DAILY BRIEF · 06", "초입 포착", d["asof"])
    o = d["onset"]
    groups = [("신규 진입", o["entered"], "#FEF3F2", UP),
              ("진행 전환", o["promoted"], "#ECFDF3", TEAL),
              ("경계 · 이탈", o["exited"], "#EFF8FF", DOWN)]
    cw, gx, x0, y0, ch = 506, 12, LEFT, 584, 252
    for i, (lab, items, face, col) in enumerate(groups):
        x = x0 + i * (cw + gx)
        card(ax, x, y0, cw, ch)
        ax.add_patch(FancyBboxPatch((x + 20, y0 + ch - 62), 240, 42,
                                    boxstyle="round,pad=0,rounding_size=10", facecolor=face, edgecolor="none"))
        ax.text(x + 36, y0 + ch - 41, f"{lab} ({len(items)})", fontsize=15.5,
                fontweight="bold", color=col, va="center")
        if not items:
            ax.text(x + 24, y0 + 92, "변동 없음", fontsize=15, color=MUTED, va="center")
        for j, (name, rs) in enumerate(items[:4]):
            ax.text(x + 24, y0 + ch - 104 - j * 36,
                    f"· {name}" + (f" RS {rs}" if rs else ""),
                    fontsize=16, color=INK, va="center")
        if len(items) > 4:
            ax.text(x + cw - 24, y0 + ch - 41, f"외 {len(items) - 4}종목", fontsize=13.5,
                    color=MUTED, ha="right", va="center")
    ty = 520
    ax.text(LEFT, ty, "초입 상위 (RS순)", fontsize=19, fontweight="bold", color=NAVY, va="center")
    cols = [("종목", LEFT, "left"), ("업종", 430, "left"), ("현재가", 900, "right"),
            ("등락", 1080, "right"), ("점수 /27", 1300, "right"), ("RS", 1540, "right")]
    for lab, x, ha in cols:
        ax.text(x, ty - 48, lab, fontsize=13.5, fontweight="bold", color=MUTED, ha=ha, va="center")
    ax.plot([LEFT, RIGHT], [ty - 72, ty - 72], color=BORDER, lw=1.4)
    for i, (name, sec, price, chg, score, rs) in enumerate(o["top"]):
        y = ty - 112 - i * 46
        if i % 2 == 0:
            ax.add_patch(FancyBboxPatch((16, y - 21), 1568, 42,
                                        boxstyle="round,pad=0,rounding_size=8", facecolor="#FFFFFF", edgecolor="none"))
        ax.text(LEFT, y, name, fontsize=16, fontweight="bold", color=INK, va="center")
        ax.text(430, y, sec, fontsize=14.5, color=MUTED, va="center")
        ax.text(900, y, f"{price:,}", fontsize=15.5, color=INK, ha="right", va="center")
        ax.text(1080, y, f"{chg:+.1f}%", fontsize=15.5, fontweight="bold",
                color=chg_color(chg), ha="right", va="center")
        ax.text(1300, y, f"{score:.1f}", fontsize=15.5, color=INK, ha="right", va="center")
        ax.text(1540, y, str(rs), fontsize=16, fontweight="bold", color=NAVY, ha="right", va="center")
    save(fig, out)


# ---------- 드라이한 본문 (규칙 기반, 글밥 최소) ----------
def _dir(v):
    return "상승" if v > 0.05 else "하락" if v < -0.05 else "보합"


def draft_text(d):
    """사람이 쓴 것처럼. 정형 촌철살인 나열 금지 — 판단은 한두 줄만,
    나머지는 건조한 기록. 날짜로 표현을 돌려 매일 같은 문장이 안 나오게 한다."""
    k, q = d["kospi"], d["kosdaq"]
    seed = sum(int(x) for x in d["date"].split("-"))
    pick = lambda opts: opts[seed % len(opts)]
    split = k["chg"] * q["chg"] < 0
    if split:
        title = pick(["지수만 보면 무겁고, 안쪽은 갈라진 하루",
                      "코스피는 밀리고 코스닥은 버틴 날",
                      "큰 쪽은 빠지고 작은 쪽은 들썩인 하루"])
    elif k["chg"] > 0:
        title = pick(["지수는 올랐는데 폭은 아직 모르겠다",
                      "오르긴 올랐고, 확인은 내일"])
    else:
        title = pick(["밀린 날, 버티는 쪽만 본다",
                      "지수는 아래로, 기록은 그대로"])
    top = d["onset"]["top"][:3]
    entered = ", ".join(n for n, _ in d["onset"]["entered"]) or "없음"
    secs = sorted(d["sectors"], key=lambda s: s[2], reverse=True)
    sec_line = (f"업종은 {secs[0][0]}이랑 {secs[1][0]} 쪽이 강했고 {secs[-1][0]}은 뒤쪽이었다."
                if len(secs) >= 3 else "")
    # 정배열은 본문에서도 작게, 코스피·코스닥 나눠서 한 줄로만
    if d.get("breadth_kospi") is not None and d.get("breadth_kosdaq") is not None:
        breadth = (f"(주봉 정배열은 코스피 {d['breadth_kospi']:.0f}%대, "
                   f"코스닥 {d['breadth_kosdaq']:.0f}%대. 아직 좁은 편이다.)")
    else:
        breadth = ""
    if split:
        lead = pick(["큰 손 빠진 자리에서 잔주만 들썩였다. 지수만 보면 겁나는데 안쪽은 또 다르다.",
                     "방향이 갈렸다. 이런 날은 지수 하나로 시장을 말하면 안 될거 같다."])
    elif k["chg"] > 0:
        lead = pick(["올랐다고 다 오른건 아니다. 폭이 따라오는지 봐야 한다.",
                     "일단 반등은 반등이다. 추격은 아직 이르다고 본다."])
    else:
        lead = pick(["밀리는 날일수록 버티는 이름이 먼저 보인다.",
                     "약한 장이다. 무리해서 살 자리는 아닌거 같다."])
    close = pick(["기록만 남긴다. 판단은 각자 기준대로.",
                  "오늘 숫자는 여기까지. 내일 또 본다.",
                  "숫자는 거짓말을 안하는데 해석이 늘 문제다. 기록만 해둔다."])
    lines = [
        f"코스피 {k['last']:,.0f}선 {_dir(k['chg'])}, 코스닥 {q['last']:,.0f}선 {_dir(q['chg'])}.",
        lead,
        breadth, "",
        "[CHART_1]", "[CHART_2]", "[CHART_3]", "",
        sec_line, "",
        "[CHART_4]", "[CHART_5]", "",
        f"초입 신규 진입은 {entered}.",
        "상위 RS는 " + ", ".join(f"{n} {rs}" for n, _, _, _, _, rs in top) + " 정도.",
        pick(["들어온 이름보다 버티는 이름을 봐야 한다.", "일단 지켜보는 쪽이다.", ""]),
        "", "[CHART_6]", "",
        close, "",
        "#주식일일시황 #코스피 #코스닥 #상대강도 #이평선 #ATR #모모포트 #투자일지",
    ]
    body = "\n".join(lines)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return title, body


def preview_html(title, body, img_names, path):
    parts = []
    for line in body.splitlines():
        if line.startswith("[CHART_"):
            n = int(line[7])
            parts.append(f'<figure><img src="{img_names[n-1]}" alt="장표 {n}"></figure>')
        elif line.strip():
            parts.append(f"<p>{html.escape(line)}</p>")
    doc = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<title>{html.escape(title)}</title><style>
body{{font-family:'Noto Sans CJK KR','Malgun Gothic',sans-serif;max-width:820px;margin:48px auto;padding:0 20px;color:#101828;line-height:1.75}}
h1{{font-size:27px;letter-spacing:-.02em;border-bottom:3px solid #10233F;padding-bottom:14px}}
p{{font-size:16.5px;margin:14px 0}} figure{{margin:26px 0}}
img{{width:100%;border:1px solid #E2E8F0;border-radius:14px}}
</style></head><body><h1>{html.escape(title)}</h1>{''.join(parts)}</body></html>"""
    open(path, "w", encoding="utf-8").write(doc)


def validate(d):
    errs = []
    if len(d["cards"]) < 8: errs.append("대시보드 카드 부족")
    if not d["onset"]["top"]: errs.append("초입 명단 없음")
    if len(d["sectors"]) < 3: errs.append("업종 데이터 부족")
    blob = json.dumps(d, ensure_ascii=False, default=str)
    for bad in ["N/A", "조회 실패", "미확인", "nan"]:
        if bad in blob: errs.append(f"결측 표기 노출: {bad}")
    if errs:
        raise SystemExit("검증 실패: " + "; ".join(errs))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="최근 캐시로 재생성")
    ap.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "output"))
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    today = datetime.now(KST).strftime("%Y%m%d")
    cache = os.path.join(args.out, f"cache_{today}.json")
    try:
        if args.offline:
            caches = sorted(f for f in os.listdir(args.out)
                            if f.startswith("cache_") and f.endswith(".json"))
            if not caches:
                print("캐시 없음 — 먼저 온라인으로 한 번 실행하세요.", file=sys.stderr)
                return 1
            cache = os.path.join(args.out, caches[-1])
            d, series = load_cache(cache)
        else:
            d, series = collect(cache)
    except Exception as e:
        print(f"수집 실패: {e}", file=sys.stderr)
        return 1
    if d["date"].replace("-", "") != today:
        print(f"주의: 데이터 기준일 {d['date']} (오늘 {today}) — 휴장/갱신 지연 가능")
    validate(d)
    outdir = os.path.join(args.out, d["date"].replace("-", ""))
    os.makedirs(outdir, exist_ok=True)
    names = [f"{d['date'].replace('-','')}_{i:02d}_{n}.png" for i, n in
             enumerate(["dashboard", "index_candles", "ma_atr",
                        "sector_rs", "global", "onset"], 1)]
    print(f"{d['date']} 브리프 생성 → {outdir}")
    board1(d, os.path.join(outdir, names[0]))
    board2(d, series, os.path.join(outdir, names[1]))
    board3(d, os.path.join(outdir, names[2]))
    board4(d, os.path.join(outdir, names[3]))
    board5(d, os.path.join(outdir, names[4]))
    board6(d, os.path.join(outdir, names[5]))
    title, body = draft_text(d)
    open(os.path.join(outdir, "draft.md"), "w", encoding="utf-8").write(
        f"# {title}\n\n{body}\n")
    preview_html(title, body, names, os.path.join(outdir, "preview.html"))
    print("  draft.md / preview.html 완료. 게시는 하지 않음 — 확인 후 수동 게시.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
