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
STORE_NAMES = {"psdirect": "PS Direct"}
TRANSIENT = {"error", "blocked"}
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
PSDIRECT_API = "https://api.direct.playstation.com/commercewebservices/ps-direct-{region}/users/anonymous/products/productList"


class StoreError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path, fallback):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return fallback


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def http_get(url, headers):
    request = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9", **headers})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        raise StoreError("blocked" if error.code in (403, 429, 503) else "error", f"HTTP {error.code}") from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise StoreError("error", f"Request failed: {error}") from error


def http_json(url, headers):
    body = http_get(url, {"Accept": "application/json", **headers})
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        raise StoreError("error", "Response was not JSON") from error


def psdirect_price(raw):
    price = raw.get("price") or {}
    if price.get("formattedValue"):
        return price["formattedValue"]
    if price.get("basePrice"):
        return f"{price.get('currencySymbol', '$')}{price['basePrice']}.{price.get('decimalPrice', '00')}"
    if price.get("value") is not None:
        return f"${price['value']:.2f}"
    return None


def check_psdirect(products, settings):
    query = urllib.parse.urlencode({"fields": "BASIC", "productCodes": ",".join(p["id"] for p in products)})
    data = http_json(
        f"{PSDIRECT_API.format(region=settings.get('region', 'us'))}?{query}",
        {"Origin": "https://direct.playstation.com", "Referer": "https://direct.playstation.com/"},
    )
    found = {p.get("code"): p for p in data.get("products", [])}
    results = {}
    for product in products:
        raw = found.get(product["id"])
        if raw is None or raw.get("validProductCode") is False:
            results[product["id"]] = {"status": "notFound"}
            continue
        results[product["id"]] = {
            "status": (raw.get("stock") or {}).get("stockLevelStatus", "unknown"),
            "name": raw.get("name"),
            "price": psdirect_price(raw),
        }
    return results


CHECKERS = {"psdirect": check_psdirect}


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


def run_checks(config):
    results = {}
    for store, checker in CHECKERS.items():
        products = [p for p in config["products"] if p["store"] == store]
        if not products:
            continue
        try:
            store_results = checker(products, config.get(store, {}))
        except StoreError as error:
            store_results = {p["id"]: {"status": error.status, "error": str(error)} for p in products}
        for product_id, result in store_results.items():
            results[f"{store}:{product_id}"] = result
    return results


def main():
    config = read_json(CONFIG_PATH, None)
    previous = {p["key"]: p for p in read_json(STATUS_PATH, {}).get("products", []) if "key" in p}
    events = read_json(EVENTS_PATH, [])
    checked_at = now_iso()
    results = run_checks(config)
    changed = False
    products = []

    for entry in config["products"]:
        key = f"{entry['store']}:{entry['id']}"
        before = previous.get(key, {})
        result = results.get(key, {"status": "error", "error": "No result"})
        status = result["status"]
        error = result.get("error")

        if status in TRANSIENT:
            product = {**before, "error": error or status}
            product.setdefault("status", "unknown")
        else:
            product = {
                "name": result.get("name") or before.get("name"),
                "price": result.get("price") or before.get("price"),
                "status": status,
                "since": before.get("since") if before.get("status") == status else checked_at,
                "error": None,
            }
        product.update({"key": key, "store": entry["store"], "storeName": STORE_NAMES[entry["store"]], "id": entry["id"], "label": entry["label"], "url": entry["url"]})
        products.append(product)

        name = product.get("name") or entry["label"]
        print(f"{product['storeName']} | {name}: {status}{f' ({error})' if error else ''}")

        if (before.get("error") is None) != (product.get("error") is None):
            changed = True
        if status not in TRANSIENT and before.get("status") != status:
            changed = True
            events.append({
                "time": checked_at,
                "key": key,
                "store": product["storeName"],
                "name": name,
                "from": before.get("status"),
                "to": status,
                "price": product.get("price"),
            })
            if status in ("inStock", "lowStock"):
                telegram(f"*** {name} in stock at {product['storeName']} for {product.get('price') or 'see page'}. Go now!\n{entry['url']}")

    write_json(STATUS_PATH, {"checkedAt": checked_at, "products": products})
    write_json(EVENTS_PATH, events[-MAX_EVENTS:])
    set_output("changed", "true" if changed else "false")


if __name__ == "__main__":
    main()
