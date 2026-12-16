"""Send CI and Pi update results without depending on a running Portal."""
import argparse
import http.client
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit


def push(base, key, payload):
    url = urlsplit(base)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise ValueError("Invalid Bark HTTPS base URL")
    connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=5)
    try:
        connection.request("POST", url.path.rstrip("/") + "/push",
                           json.dumps(dict(payload, device_key=key)).encode(),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        return (200 <= response.status < 300
                and json.loads(response.read(65536)).get("code") == 200)
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("event", choices=["ci", "deploy"])
    parser.add_argument("result", choices=["success", "failure", "cancelled", "skipped"])
    parser.add_argument("revision")
    parser.add_argument("detail")
    parser.add_argument("--url")
    args = parser.parse_args()
    if args.event == "deploy":
        try:
            from dotenv import load_dotenv
        except ImportError:
            pass  # Environment variables still work without the virtualenv.
        else:
            load_dotenv(Path(__file__).resolve().parents[1] / "backend/.env")
    key = os.getenv("BARK_DEVICE_KEY", "").strip()
    if not key:
        print("Bark skipped: BARK_DEVICE_KEY is missing.", file=sys.stderr)
        return 2
    label = "CI" if args.event == "ci" else "树莓派部署"
    status = {"success": "成功", "failure": "失败", "cancelled": "取消", "skipped": "跳过"}
    payload = {
        "title": f"Pi Portal · {label}{status[args.result]}",
        "body": f"{args.revision[:8]} · {args.detail}",
        "group": "pi-" + args.event,
        "level": {"success": "passive", "failure": "timeSensitive"}.get(args.result, "active"),
    }
    if args.url:
        payload["url"] = args.url
    try:
        if push(os.getenv("BARK_BASE_URL", "").strip() or "https://api.day.app", key, payload):
            return 0
    except Exception:
        # Never print provider responses, request data or credentials in CI logs.
        pass
    print("Bark delivery not confirmed.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
