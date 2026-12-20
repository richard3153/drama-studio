"""P19 冒烟小工具：p19_api.py <method> <path> [json]"""
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8766"


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            raw = r.read().decode("utf-8")
            return r.status, raw
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


if __name__ == "__main__":
    m = sys.argv[1]
    p = sys.argv[2]
    b = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
    st, raw = call(m, p, b)
    print("HTTP", st)
    try:
        print(json.dumps(json.loads(raw), ensure_ascii=False, indent=1)[:4000])
    except Exception:
        print(raw[:4000])