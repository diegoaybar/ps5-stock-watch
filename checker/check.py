#!/usr/bin/env python3
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
STATUS_PATH = ROOT / "docs" / "status.json"
EVENTS_PATH = ROOT / "docs" / "events.json"
MAX_EVENTS = 300
API = "https://api.direct.playstation.com/commercewebservices/ps-direct-{region}/users/anonymous/products/productList"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://direct.playstation.com",
    "Referer": "https://direct.playstation.com/",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path, fallback):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return fallback


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def fetch(region, codes):
    query = urllib.parse.urlencode({"fields": "BASIC", "productCodes": ",".join(codes)})
    request = urllib.request.Request(f"{API.format(region=region)}?{query}", headers=HEADERS)
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.load(response).get("products", [])


def format_price(raw):
    price = raw.get("price") or {}
    if price.get("formattedValue"):
        return price["formattedValue"]
    if price.get("basePrice"):
        return f"{price.get('currencySymbol', '$')}{price['basePrice']}.{price.get('decimalPrice', '00')}"
    if price.get("value") is not None:
        return f"${price['value']:.2f}"
    return None


def telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        urllib.request.urlopen(request, timeout=15).read()
    except urllib.error.URLError as error:
        print(f"Telegram send failed: {error}")


def set_output(name, value):
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as handle:
            handle.write(f"{name}={value}\n")


def check(config, previous):
    checked_at = now_iso()
    previous_products = {p["code"]: p for p in previous.get("products", [])}
    configured = {p["code"]: p for p in config["products"]}
    products = []
    error = None

    try:
        found = {p.get("code"): p for p in fetch(config["region"], list(configured))}
    except urllib.error.HTTPError as http_error:
        found = None
        error = f"PS Direct answered HTTP {http_error.code}"
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as other:
        found = None
        error = f"Request failed: {other}"

    for code, entry in configured.items():
        before = previous_products.get(code, {})
        if found is None:
            product = {**before, "code": code, "label": entry["label"], "url": entry["url"]}
            product.setdefault("status", "unknown")
        else:
            raw = found.get(code)
            if raw is None:
                status, name, price = "notFound", before.get("name"), before.get("price")
            else:
                status = (raw.get("stock") or {}).get("stockLevelStatus", "unknown")
                name = raw.get("name")
                price = format_price(raw)
            product = {
                "code": code,
                "label": entry["label"],
                "url": entry["url"],
                "name": name,
                "price": price,
                "status": status,
                "since": before.get("since") if before.get("status") == status else checked_at,
            }
        products.append(product)

    return {"checkedAt": checked_at, "error": error, "products": products}


def main():
    config = read_json(CONFIG_PATH, None)
    previous = read_json(STATUS_PATH, {})
    events = read_json(EVENTS_PATH, [])

    current = check(config, previous)
    old = {p["code"]: p.get("status") for p in previous.get("products", [])}
    changed = current["error"] != previous.get("error")

    for product in current["products"]:
        before = old.get(product["code"])
        after = product["status"]
        print(f"{product.get('name') or product['label']}: {after}")
        if current["error"] is None and before != after:
            changed = True
            events.append({
                "time": current["checkedAt"],
                "code": product["code"],
                "name": product.get("name") or product["label"],
                "from": before,
                "to": after,
                "price": product.get("price"),
            })
            if after == "inStock":
                telegram(f"*** {product.get('name') or product['label']} in stock at {product.get('price')}. Go now!\n{product['url']}")

    if current["error"]:
        print(current["error"])

    write_json(STATUS_PATH, current)
    write_json(EVENTS_PATH, events[-MAX_EVENTS:])
    set_output("changed", "true" if changed else "false")


if __name__ == "__main__":
    main()
