# GIWA Chain update monitor → Telegram

Checks for changes every ~5 minutes and posts a short summary to a Telegram group:

| Source | What triggers an alert |
|---|---|
| GitHub org [`giwa-io`](https://github.com/giwa-io) | new repo, new commits on the main branch (with commit list + files changed), new branch, new tag, new release (with release notes), repo removed |
| Docs [`docs.giwa.io/giwa-chain/en`](https://docs.giwa.io/giwa-chain/en) | new page, removed page, edited page (with sections changed + added/removed lines) |

Any alert that mentions **mainnet** is marked 🔥 **MAINNET-RELATED** so it stands out.

It runs entirely on GitHub Actions (free, no server). It uses Python with the standard library only.

## Setup (one time, ~5 minutes)

### 1. Create the Telegram bot
1. In Telegram, open **@BotFather**, send `/newbot`, and follow the steps.
2. Copy the **bot token** it gives you (looks like `123456789:AA...`).
3. Add the bot to your group. If the group has topics or restricted posting, make the bot an admin.

### 2. Get the group's chat ID
1. Send any message in the group, e.g. `/start@YourBotName`.
2. Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser.
3. Find `"chat":{"id":-100xxxxxxxxxx ...}`. That negative number is the chat ID.

### 3. Add the secrets to this GitHub repo
Go to **Settings → Secrets and variables → Actions → New repository secret** and add:
- `TELEGRAM_BOT_TOKEN`: the bot token
- `TELEGRAM_CHAT_ID`: the chat ID, e.g. `-1001234567890`

### 4. Allow the workflow to save its state
Go to **Settings → Actions → General → Workflow permissions** and choose **Read and write permissions**.

### 5. Test it
Go to **Actions → GIWA update monitor → Run workflow**, tick **"Only send a Telegram test message"**, and run it. You should get a message in the group.

Then run it once more without the tick. The first real run only records the current state. It sends a single "monitor is live" message instead of hundreds of alerts. From then on, you only get alerts for real changes.

## Notes
- **Speed:** every 5 minutes is the fastest GitHub's scheduler allows. When GitHub is busy, runs are sometimes delayed by 5–15 minutes.
- **The schedule only runs on the repo's default branch.**
- **Heartbeat:** a "🟢 still running" message is sent once a week, so you know the monitor hasn't died silently. Change this with `HEARTBEAT_DAYS` (0 turns it off).
- **Docs down:** if the docs site fails 6 checks in a row (~30 min), you get a ⚠️ alert, and a ✅ alert when it's back.
- State lives in `state/` and is committed by the workflow. Delete that folder to re-baseline.

## Customising
Set these as `env:` values in `.github/workflows/monitor.yml`:

| Variable | Default | Meaning |
|---|---|---|
| `HOT_KEYWORDS` | `mainnet` | comma-separated words that trigger the 🔥 mark |
| `GITHUB_ORG` | `giwa-io` | GitHub org to watch |
| `DOCS_ROOT` | `https://docs.giwa.io/giwa-chain/en` | docs section to watch |
| `HEARTBEAT_DAYS` | `7` | days between "still running" messages |

## Run locally
```bash
TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python3 monitor.py
```
Without the Telegram variables, messages are printed to the terminal instead.
