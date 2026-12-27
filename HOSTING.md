# Independent hosting — bot generates in Vids itself

Two packages, no secrets inside either:

- **Railway / Docker (full bot, recommended):** `Dockerfile` +
  `railway.json` + `entrypoint.sh`. Runs the whole bot with its own
  Chromium (reaches Google), Flow via gflow-cli (telemetry off),
  Google Vids generation, assembly, `/closeall`, MCP server file.
- **GitHub Actions (render only):** `.github/workflows/render.yml`.
  Ephemeral with public logs, so no Google sign-in session lives
  there; it renders a map and sends the video to Telegram.

## Railway steps (owner)

1. New project → Deploy from GitHub repo (or upload this folder).
2. Variables (set them yourself, never in chat):
   `TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEY`,
   `LOGIN_WORKER_URL`, `LOGIN_PROXY_KEY` (sign-in relay),
   `DATA_DIR=/data`.
3. Add a Volume mounted at `/data` — Vids/Flow sessions and the
   queue survive redeploys.
4. Deploy, then in Telegram: «حسابي» → «🔐 دخول Vids عند البوت»,
   sign in once yourself. After that the bot generates alone.
5. Stop the old hosted copy so two bots do not poll the same token.

## GitHub Actions steps (owner)

Public repo `nour-motion-bot`, upload this package, then
Settings → Secrets and variables → Actions:
`TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEY`.
Test: Actions → Render motion map → Run workflow.
Maps never enter the repo; run logs and the 1-day artifact are public.

## Honest limits

- Vids/Flow automation is unofficial: Google may change its UI or
  restrict the account. Each scene is attempted once, recorded
  before Generate, so a crash cannot double-charge.
- Free hosting limits still apply (Railway credit/RAM, Gemini quota,
  Pro balance). Nothing here is unlimited.
