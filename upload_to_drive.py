#!/usr/bin/env python3
"""momofort_daily.py 검증 통과 산출물(장표 6장 + draft.md + preview.html + 검증 로그)을
Google Apps Script 웹훅을 통해 구글 드라이브(주식_블로그_글감/YYYYMMDD)에 업로드합니다.

안전장치
- verification_log_YYYYMMDD.json 이 존재하고 status == "PASSED" 인 폴더만 업로드 허용.
- 종가 확정본(priceSession == "CLOSED") 여부와 폴더 날짜 == priceDate 일치 재확인.
- 업로드 실패 시 텔레그램 알림(선택) + 종료코드 1.
"""
import argparse
import base64
import json
import mimetypes
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

KST = ZoneInfo("Asia/Seoul")
ALLOWED_EXTS = {".png", ".md", ".html", ".json"}


def send_telegram_alert(msg: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    print(f"[업로드 중단] {msg}", file=sys.stderr)
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": f"[MOMOFORT 업로드 중단] {msg}"},
            timeout=15,
        )
    except Exception:
        pass


def find_today_or_latest_dir(base_out: str, expected_ymd: str | None = None) -> str:
    if not os.path.isdir(base_out):
        raise FileNotFoundError(f"출력 폴더가 없습니다: {base_out}")
    if expected_ymd:
        cand = os.path.join(base_out, expected_ymd)
        if os.path.isdir(cand):
            return cand
        raise FileNotFoundError(f"목표 날짜({expected_ymd}) 산출물 폴더가 없습니다: {cand}")
    subdirs = sorted(
        d for d in os.listdir(base_out)
        if os.path.isdir(os.path.join(base_out, d)) and d.isdigit() and len(d) == 8
    )
    if not subdirs:
        raise FileNotFoundError(f"날짜별 산출물 폴더(YYYYMMDD)가 없습니다: {base_out}")
    return os.path.join(base_out, subdirs[-1])


def assert_verification_passed(target_dir: str, allow_intraday: bool = False) -> dict:
    sub_name = os.path.basename(os.path.abspath(target_dir))
    log_path = os.path.join(target_dir, f"verification_log_{sub_name}.json")
    if not os.path.isfile(log_path):
        raise RuntimeError(f"검증 로그 누락으로 업로드 차단: {log_path}")
    log = json.load(open(log_path, encoding="utf-8"))
    if log.get("status") != "PASSED":
        raise RuntimeError(f"검증 미통과(status={log.get('status')}) — 업로드 차단")
    meta = log.get("meta") or {}
    price_ymd = str(meta.get("priceDate") or "").replace("-", "")
    if price_ymd != sub_name:
        raise RuntimeError(f"폴더 날짜({sub_name}) != 데이터 기준일({price_ymd}) — 업로드 차단")
    if not allow_intraday and str(meta.get("priceSession") or "").upper() != "CLOSED":
        raise RuntimeError(f"종가 확정본 아님(priceSession={meta.get('priceSession')}) — 업로드 차단")
    return log


def upload_dir(target_dir: str, webhook_url: str, token: str,
               subfolder: str | None = None, allow_intraday: bool = False) -> None:
    assert_verification_passed(target_dir, allow_intraday=allow_intraday)
    sub_name = subfolder or os.path.basename(os.path.abspath(target_dir))
    files = sorted(
        f for f in os.listdir(target_dir)
        if os.path.isfile(os.path.join(target_dir, f))
        and os.path.splitext(f)[1].lower() in ALLOWED_EXTS
    )
    if not files:
        raise RuntimeError(f"업로드할 파일이 없습니다: {target_dir}")

    print(f"[업로드 시작] 대상 폴더: 주식_블로그_글감/{sub_name} ({len(files)}개 파일)")
    for fname in files:
        fpath = os.path.join(target_dir, fname)
        mime_type, _ = mimetypes.guess_type(fpath)
        if fname.endswith(".md"):
            mime_type = "text/markdown"
        elif fname.endswith(".json"):
            mime_type = "application/json"
        elif not mime_type:
            mime_type = "application/octet-stream"

        with open(fpath, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")

        payload = {
            "token": token,
            "subfolder": sub_name,
            "filename": fname,
            "mimeType": mime_type,
            "contentBase64": b64,
        }
        res = requests.post(webhook_url, json=payload, timeout=60)
        res.raise_for_status()
        body = res.json()
        if not body.get("ok"):
            raise RuntimeError(f"{fname} 업로드 실패: {body.get('error')}")
        print(f"  OK  {fname} -> {body.get('folder')}")

    print("[업로드 완료]")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="output", help="momofort_daily.py 기본 출력 폴더")
    ap.add_argument("--dir", default=None, help="직접 지정할 날짜 폴더 경로")
    ap.add_argument("--date", default=None, help="업로드 대상 날짜(YYYYMMDD, 미지정 시 오늘 KST)")
    ap.add_argument("--subfolder", default=None, help="드라이브 하위 폴더명 (기본: YYYYMMDD)")
    ap.add_argument("--allow-intraday", action="store_true", help="장중본 업로드 명시 허용")
    args = ap.parse_args()

    webhook_url = os.environ.get("DRIVE_WEBHOOK_URL", "").strip()
    token = os.environ.get("DRIVE_WEBHOOK_TOKEN", "").strip()
    if not webhook_url or not token:
        send_telegram_alert("DRIVE_WEBHOOK_URL 또는 DRIVE_WEBHOOK_TOKEN 환경변수가 없습니다.")
        return 1

    try:
        expected_ymd = args.date or (None if args.dir else datetime.now(KST).strftime("%Y%m%d"))
        if not args.dir and expected_ymd:
            cand_dir = os.path.join(args.out, expected_ymd)
            fail_dir = os.path.join(args.out, "failed", expected_ymd)
            if not os.path.isdir(cand_dir) and not os.path.isdir(fail_dir):
                print(f"[업로드 스킵] {expected_ymd} 산출물 없음(장중 종가 미확정 스킵) — 정상 종료")
                return 0
        target_dir = args.dir or find_today_or_latest_dir(args.out, expected_ymd=expected_ymd)
        upload_dir(target_dir, webhook_url, token, args.subfolder, allow_intraday=args.allow_intraday)
        return 0
    except Exception as e:
        send_telegram_alert(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
