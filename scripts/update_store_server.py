#!/usr/bin/env python3
"""새 서버(hwasim-cs)에서 하루 1번: 커머스API로 스마트스토어 상품을 받아
hwasim-ig-feed 저장소의 store_config.json을 갱신하고, scripts/fetch_store.py로
docs/store.json·store-img를 만든 뒤 변경이 있으면 커밋·푸시한다.

키: /etc/hwasim-cs/commerce.env (root:hwcs 640) 의 NAVER_COMMERCE_ID, NAVER_COMMERCE_SECRET.
저장소: /opt/hwasim-cs/hwasim-ig-feed (배포 키로 clone).
규칙: 이미 목록에 있는 상품은 이미지·품절만 갱신(이름·영문명은 사람이 정한 값 유지).
새 상품은 이름에 '미라온'/'MIRAON'이면 miraon, '개화'면 gaehwa에 맨 앞에 추가. 그 외는 무시하고 로그만 남김.
판매중지·삭제 상품은 목록에서 빼지 않는다(사람이 정리).
"""
import base64, json, os, pathlib, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
import bcrypt

API = "https://api.commerce.naver.com/external"
STORE = "https://smartstore.naver.com/hwasimjujo/products/"
REPO = pathlib.Path(os.environ.get("FEED_REPO", "/opt/hwasim-cs/hwasim-ig-feed"))
STATUSES = ["SALE", "OUTOFSTOCK"]


def call(path, data, token=None):
    headers = {"Content-Type": "application/json"}
    body = json.dumps(data).encode()
    if token is None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urllib.parse.urlencode(data).encode()
    else:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(API + path, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit("HTTP %s %s: %s" % (e.code, path, e.read().decode("utf-8", "replace")[:300]))


def token():
    cid, sec = os.environ["NAVER_COMMERCE_ID"].strip(), os.environ["NAVER_COMMERCE_SECRET"].strip()
    ts = str(int(time.time() * 1000))
    sign = base64.b64encode(bcrypt.hashpw((cid + "_" + ts).encode(), sec.encode())).decode()
    return call("/v1/oauth2/token", {"client_id": cid, "timestamp": ts, "client_secret_sign": sign,
                                     "grant_type": "client_credentials", "type": "SELF"})["access_token"]


def products(tok):
    out, page = [], 1
    while True:
        data = call("/v1/products/search", {"productStatusTypes": STATUSES, "page": page, "size": 100, "orderType": "REG_DATE"}, tok)
        for c in data.get("contents", []):
            for ch in c.get("channelProducts", []):
                if ch.get("channelServiceType") != "STOREFARM":
                    continue
                out.append({"id": str(ch["channelProductNo"]), "name": ch.get("name", ""),
                            "status": ch.get("statusType"),
                            "display": ch.get("channelProductDisplayStatusType"),
                            "image": (ch.get("representativeImage") or {}).get("url", "")})
        if data.get("last", True) or page >= data.get("totalPages", 1):
            return out
        page += 1


def brand_of(name):
    n = name.upper()
    if "미라온" in name or "MIRAON" in n:
        return "miraon"
    if "개화" in name:
        return "gaehwa"
    return None


def dump_cfg(cfg):
    """기존 store_config.json 모양(상품 한 줄에 하나)을 유지해 변경 내역을 읽기 쉽게 한다."""
    head = {k: v for k, v in cfg.items() if k != "products"}
    lines = ["{"]
    for k, v in head.items():
        lines.append(" %s: %s," % (json.dumps(k), json.dumps(v, ensure_ascii=False)))
    lines.append(' "products": {')
    brands = list(cfg["products"].items())
    for bi, (b, plist) in enumerate(brands):
        tail = "," if bi < len(brands) - 1 else ""
        if not plist:
            lines.append("  %s: []%s" % (json.dumps(b), tail))
            continue
        lines.append("  %s: [" % json.dumps(b))
        for i, item in enumerate(plist):
            lines.append("   " + json.dumps(item, ensure_ascii=False) + ("," if i < len(plist) - 1 else ""))
        lines.append("  ]" + tail)
    lines.append(" }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def git(*args):
    subprocess.run(["git", "-C", str(REPO), *args], check=True)


def main():
    git("pull", "--ff-only", "-q")
    cfg_path = REPO / "store_config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    known = {p["id"]: p for plist in cfg["products"].values() for p in plist}
    for p in products(token()):
        soldout = p["status"] == "OUTOFSTOCK"
        if p["id"] in known:
            k = known[p["id"]]
            if p["image"]:
                k["image"] = p["image"]
            if soldout:
                k["soldout"] = True
            else:
                k.pop("soldout", None)
            continue
        if p["display"] != "ON":
            print("skip (not displayed):", p["id"], p["name"])
            continue
        b = brand_of(p["name"])
        if not b:
            print("skip (brand unknown):", p["id"], p["name"])
            continue
        item = {"id": p["id"], "name": p["name"], "link": STORE + p["id"], "image": p["image"]}
        if soldout:
            item["soldout"] = True
        cfg["products"].setdefault(b, []).insert(0, item)
        print("added", b, p["id"], p["name"])
    cfg_path.write_text(dump_cfg(cfg), encoding="utf-8")
    subprocess.run([sys.executable, str(REPO / "scripts" / "fetch_store.py")], check=True, cwd=REPO)
    git("add", "store_config.json", "docs/store.json", "docs/store-img")
    if subprocess.run(["git", "-C", str(REPO), "diff", "--cached", "--quiet"]).returncode:
        git("-c", "user.name=hwasim-store-bot", "-c", "user.email=hwasim-store-bot@users.noreply.github.com",
            "commit", "-q", "-m", "Update store products (server)")
    else:
        print("no change")
    ahead = subprocess.run(["git", "-C", str(REPO), "rev-list", "--count", "@{u}..HEAD"],
                           capture_output=True, text=True).stdout.strip()
    if ahead and ahead != "0":
        git("push", "-q")
        print("pushed", ahead, "commit(s)")


if __name__ == "__main__":
    main()
