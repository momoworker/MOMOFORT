#!/usr/bin/env python3
"""momofort_daily.py 산출물(장표 6장 + draft.md + preview.html)을
Google Apps Script 웹훅을 통해 구글 드라이브(주식_블로그_글감/YYYYMMDD)에 업로드합니다.

필수 환경변수:
  DRIVE_WEBHOOK_URL   : Apps Script 웹 앱 배포 URL
  DRIVE_WEBHOOK_TOKEN : Apps Script에 설정한 SECRET_TOKEN
"""
import argparse
import base64
import mimetypes
import os
import sys
import requests

ALLOWED_EXTS = {".png", ".md", ".html"}


def find_latest_output_dir(base_out: str) -> str:
    if not os.path.isdir(base_out):
        raise FileNotFoundError(f"출력 폴더가 없습니다: {base_out}")
    subdirs = sorted(
        d for d in os.listdir(base_out)
        if os.path.isdir(os.path.join(base_out, d)) and d.isdigit() and len(d) == 8
    )
    if not subdirs:
        raise FileNotFoundError(f"날짜별 산출물 폴더(YYYYMMDD)가 없습니다: {base_out}")
    return os.path.join(base_out, subdirs[-1])


def upload_dir(target_dir: str, webhook_url: str, token: str, subfolder: str | None = None) -> None:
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
    ap.add_argument("--dir", default=None, help="직접 지정할 날짜 폴더 경로 (예: output/20261215)")
    ap.add_argument("--subfolder", default=None, help="드라이브 하위 폴더명 (기본: YYYYMMDD)")
    args = ap.parse_args()

    webhook_url = os.environ.get("DRIVE_WEBHOOK_URL", "").strip()
    token = os.environ.get("DRIVE_WEBHOOK_TOKEN", "").strip()
    if not webhook_url or not token:
        print("오류: DRIVE_WEBHOOK_URL 또는 DRIVE_WEBHOOK_TOKEN 환경변수가 없습니다.", file=sys.stderr)
        return 1

    target_dir = args.dir or find_latest_output_dir(args.out)
    upload_dir(target_dir, webhook_url, token, args.subfolder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
