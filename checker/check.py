#!/usr/bin/env python3
import html
import json
import os
import re
import time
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
STORE_NAMES = {"psdirect": "PS Direct", "target": "Target", "amazon": "Amazon"}
TRANSIENT = {"error", "blocked"}
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
PSDIRECT_API = "https://api.direct.playstation.com/commercewebservices/ps-direct-{region}/users/anonymous/products/productList"
TARGET_KEY = "9f36aeafbe60771e321a7cc95a78140772ab3e96"
TARGET_FULFILLMENT = "https://redsky.target.com/redsky_aggregations/v1/web/product_fulfillment_and_variation_hierarchy_v1"
TARGET_PDP = "https://redsky.target.com/redsky_aggregations/v1/web/pdp_client_v1"
TARGET_STATUS = {
    "IN_STOCK": "inStock",
    "LIMITED_STOCK": "lowStock",
    "PRE_ORDER_SELLABLE": "inStock",
    "OUT_OF_STOCK": "outOfStock",
    "PRE_ORDER_UNSELLABLE": "outOfStock",
    "UNAVAILABLE": "outOfStock",
    "DISCONTINUED": "outOfStock",
}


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


def check_target_one(product, settings):
    location = {
        "zip": settings["zip"],
        "state": settings["state"],
        "latitude": settings["latitude"],
        "longitude": settings["longitude"],
    }
    headers = {"Origin": "https://www.target.com", "Referer": product["url"]}
    fulfillment = http_json(
        f"{TARGET_FULFILLMENT}?{urllib.parse.urlencode({'key': TARGET_KEY, 'tcin': product['id'], **location})}", headers
    )
    item = (fulfillment.get("data") or {}).get("product") or {}
    shipping = (item.get("fulfillment") or {}).get("shipping_options") or {}
    raw_status = shipping.get("availability_status")
    if raw_status is None:
        raise StoreError("error", "Target response had no shipping status")
    result = {"status": TARGET_STATUS.get(raw_status, "outOfStock")}
    try:
        pdp = http_json(f"{TARGET_PDP}?{urllib.parse.urlencode({'key': TARGET_KEY, 'tcin': product['id']})}", headers)
        details = (pdp.get("data") or {}).get("product") or {}
        result["name"] = ((details.get("item") or {}).get("product_description") or {}).get("title")
        result["price"] = (details.get("price") or {}).get("formatted_current_price")
    except StoreError:
        pass
    if result.get("name"):
        result["name"] = html.unescape(result["name"])
    return result


def check_target(products, settings):
    results = {}
    for product in products:
        try:
            results[product["id"]] = check_target_one(product, settings)
        except StoreError as error:
            results[product["id"]] = {"status": error.status, "error": str(error)}
        time.sleep(1)
    return results


def first_match(pattern, body):
    match = re.search(pattern, body, re.S)
    return html.unescape(re.sub(r"\s+", " ", match.group(1))).strip() if match else None


def check_amazon_one(product):
    body = http_get(product["url"], {"Accept": "text/html,application/xhtml+xml"})
    if "/errors/validateCaptcha" in body or "api-services-support@amazon.com" in body:
        raise StoreError("blocked", "Amazon showed a robot check")
    name = first_match(r'id="productTitle"[^>]*>(.*?)</span>', body)
    if name is None:
        raise StoreError("error", "Could not read the Amazon page")
    price = first_match(r'class="a-price[^"]*"[^>]*>\s*<span class="a-offscreen">([^<]+)</span>', body)
    buybox = first_match(r'id="(?:tabular-buybox|merchantInfoFeature_feature_div|offerDisplayFeatures_desktop)"(.*?)</div>\s*</div>', body) or ""
    has_cart = 'id="add-to-cart-button"' in body or 'id="buy-now-button"' in body
    sold_by_amazon = "Amazon.com" in re.sub(r"<[^>]+>", " ", buybox) or "Amazon.com" in (first_match(r'id="merchant-info"[^>]*>(.*?)</div>', body) or "")
    if not has_cart:
        status = "outOfStock"
    elif sold_by_amazon:
        status = "inStock"
    else:
        status = "thirdPartyOnly"
    return {"status": status, "name": name, "price": price}


def check_amazon(products, settings):
    results = {}
    for product in products:
        try:
            results[product["id"]] = check_amazon_one(product)
        except StoreError as error:
            results[product["id"]] = {"status": error.status, "error": str(error)}
        time.sleep(3)
    return results


CHECKERS = {"psdirect": check_psdirect, "target": check_target, "amazon": check_amazon}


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
