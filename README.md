# PS Direct Stock Watch

GitHub Actions checks PlayStation Direct's public product API about every 5 minutes and publishes the result to a GitHub Pages dashboard. Telegram alerts are optional.

## How it works

- `checker/check.py` asks `api.direct.playstation.com` for the product codes in `config.json` and reads `stock.stockLevelStatus` (`inStock` / `outOfStock`).
- `.github/workflows/check.yml` runs it on a 5-minute schedule, commits `docs/status.json` and `docs/events.json` only when a status changes, and redeploys the site on every run.
- `docs/index.html` is the dashboard. It reloads the status every minute and can beep and show a browser notification while the tab is open.

## Setup

1. Settings → Pages → Source: **GitHub Actions**.
2. Optional Telegram alerts: create a bot with @BotFather, message it once, get your chat ID from `https://api.telegram.org/bot<TOKEN>/getUpdates`, then add repository secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
3. Actions → Check PS Direct stock → Run workflow.

## Changing what it watches

Edit `config.json`. To find a product code, open the product page with DevTools → Network, filter for `productList`, and copy the number after `productCodes=`.

## Limits

- GitHub runs scheduled workflows on a best-effort basis; 5 minutes is the minimum and runs are often 5–15 minutes late.
- PS Direct may block GitHub's servers. If the dashboard shows "HTTP 403", run the checker from your own computer instead.
- GitHub pauses scheduled workflows in a repository with no activity for 60 days. Re-enable it from the Actions tab.
