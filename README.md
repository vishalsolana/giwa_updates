# GIWA Chain update monitor → Telegram

Checks for changes every ~5 minutes and posts a short summary to a Telegram group:

| Source | What triggers an alert |
|---|---|
| GitHub org [`giwa-io`](https://github.com/giwa-io) | new repo, new commits on **any branch** (with commit list + files changed), new branch, new tag, new release (with release notes), repo removed |
| Upstream repos (`ethereum-optimism/superchain-ops`, `superchain-registry`, `optimism`, `ethereum-lists/chains`) | new pull request mentioning **GIWA**, and when it is merged or closed |
| **Ethereum L1** (on-chain) | an OP Stack chain deployed with chain ID **9134**; its batcher starting to post; first ETH bridged in; batcher changes; deposit and ETH milestones |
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

## Make it fast: trigger every minute (recommended)

GitHub's own schedule is unreliable: runs set for "every 5 minutes" are often delayed by an hour or more. To get alerts within 1–2 minutes, have a free external cron service start the workflow every minute.

**A. Create a GitHub token that can only start this workflow**
1. Go to GitHub → profile picture → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. Fill in:
   - Name: `giwa-monitor-trigger`
   - Expiration: 1 year
   - Repository access: **Only select repositories** → `giwa_updates`
   - Permissions → Repository permissions → **Actions: Read and write** (nothing else)
3. Click **Generate token** and copy it (`github_pat_...`).

**B. Create the cron job at [cron-job.org](https://cron-job.org) (free)**
1. Sign up, then click **Create cronjob**.
2. Fill in:
   - Title: `GIWA monitor`
   - URL: `https://api.github.com/repos/vishalsolana/giwa_updates/actions/workflows/monitor.yml/dispatches`
   - Execution schedule: **Every 1 minute**
3. Open the **Advanced** tab:
   - Request method: **POST**
   - Headers (add three):
     - `Authorization` = `Bearer github_pat_...` (your token)
     - `Accept` = `application/vnd.github+json`
     - `Content-Type` = `application/json`
   - Request body: `{"ref":"claude/compassionate-mccarthy-rdej6u"}`
4. Save, then click **Test run**. The response should be **204**, and a new run should appear in the Actions tab.

The GitHub schedule stays on as a backup.

## Notes
- **Speed:** with the external trigger above, about 1–2 minutes. With only GitHub's own schedule, anywhere from 5 minutes to over an hour.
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
| `L1_CHAIN_IDS` | `9134` | chain IDs to watch for on Ethereum (comma-separated) |
| `L1_RPC` | `https://ethereum-rpc.publicnode.com` | Ethereum RPC endpoint |

### How the on-chain watcher works
Each run reads every new Ethereum block. A transaction whose input contains a watched chain ID is checked further. It counts as a deployment only if it created an `OptimismPortal` (via the OP Stack `ProxyCreation` event) and that portal's `SystemConfig.l2ChainId()` returns the watched chain ID. For each deployment found, the bot watches the batcher's transaction count and the portal's `TransactionDeposited` events. The block cursor is stored in the Actions cache, not in git.

## Run locally
```bash
TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python3 monitor.py
```
Without the Telegram variables, messages are printed to the terminal instead.
