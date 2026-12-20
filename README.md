# TransferThat

An open-source service for temporarily transferring text and files between devices and Telegram.

TransferThat starts with text sharing and is designed to grow into a broader content-transfer platform.

Create a share on the website or by sending text to the Telegram bot, then retrieve it with a private link or a short numeric code.

## Features

- No user accounts or registration.
- Text sharing with private links and numeric retrieval codes.
- Website and Telegram file uploads up to 20 MB.
- Direct browser downloads from a private Supabase Storage bucket.
- Telegram file retrieval delivered in-chat with progress and cancellation.
- One sharing service and one Redis database for share metadata.
- Short, random sharing links.
- Four-digit numeric retrieval codes by default (configurable from 4 to 12 digits).
- One-hour automatic expiration by default.
- Unlimited retrieval until expiration.
- Automatic Telegram message recognition.
- Automatic deletion of recognized retrieval messages.
- Mobile-friendly website.
- Light and dark appearance.
- Open-source implementation.

## How it works

```text
Website ───────┐
               ├── Share service ─── Upstash Redis (metadata)
Telegram bot ──┘                  └── Supabase Storage (file bytes)
```

Both interfaces use the same sharing service and Redis metadata. File bytes are stored in a private Supabase Storage bucket; browsers download from Supabase using short-lived signed URLs.

## Telegram behavior

The bot automatically recognizes three types of input.

| Incoming message | Result |
| --- | --- |
| Ordinary text | Create a share and return its link and code |
| Our website's share link | Delete the incoming message and retrieve the text |
| Standalone numeric code | Delete the incoming message and retrieve the text or file |

External URLs are treated as ordinary content.

Private-chat file uploads create the same temporary file shares as website uploads. Created-share confirmations reply to the submitted message and include a native **Copy link** button. When a user retrieves a file share through the bot, the bot shows a **Download to Telegram** button. Clicking it downloads the private file, shows an in-message progress bar with a Cancel button, and sends the file back into the same chat. Cancelling stops the in-progress transfer and edits the status message in place.

The bot works through private chats. Users do not need commands or custom buttons for normal transfers.

Short retrieved text is returned as a formatted Telegram message with a native Copy text button when it is 256 characters or fewer. Longer text is delivered as a `.txt` document.

Forwarded text and text captions are supported. The bot can transfer documents, photos, videos, audio, animations, voice messages and video notes within the shared 20 MB limit.

## Technology

- Python 3.12
- FastAPI
- Uvicorn
- HTML, CSS and JavaScript
- Upstash Redis REST API
- Supabase Storage (private bucket and signed download URLs)
- Telegram Bot API webhooks
- Render

Share metadata and file-expiry entries are stored in Redis. File bytes are stored in Supabase Storage rather than Redis or Render's local filesystem.

## Configuration

The application uses environment variables.

Important settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| `CODE_LENGTH` | `4` | Newly generated code length, 4–12 digits |
| `SHARE_TTL_SECONDS` | `3600` | Share lifetime |
| `MAX_TEXT_LENGTH` | `20000` | Maximum text length |
| `SUPABASE_URL` | — | Supabase project URL |
| `SUPABASE_SECRET_KEY` | — | Server-side Supabase secret key |
| `SUPABASE_STORAGE_BUCKET` | `transferthat-files` | Private Storage bucket |
| `MAX_FILE_SIZE_MB` | `20` | Maximum file size (1–20 MB) |
| `FILE_UPLOAD_DAILY_LIMIT` | `10` | Global file shares per 24-hour rate-limit window |
| `FILE_DOWNLOAD_MONTHLY_LIMIT` | `200` | Global file download authorizations per 30-day rate-limit window |
| `UPSTASH_REDIS_REST_URL` | — | Redis REST endpoint |
| `UPSTASH_REDIS_REST_TOKEN` | — | Redis access token |
| `TELEGRAM_BOT_TOKEN` | — | Telegram bot token |
| `TELEGRAM_WEBHOOK_SECRET` | — | Webhook verification secret |
| `APP_SECRET` | — | Application secret |

Changing `CODE_LENGTH` affects newly created codes. Existing 6–12 digit codes remain retrievable.

### Enable file sharing

Create a **private** Supabase Storage bucket named `transferthat-files` (or set `SUPABASE_STORAGE_BUCKET` to your bucket name). Keep the bucket private and set its file-size limit to 20 MB. In the Supabase Dashboard, open **Settings → API Keys → Publishable and secret API keys** and copy the project's **secret key** (it starts with `sb_secret_`). In Render, add the project URL to `SUPABASE_URL` and the secret key to `SUPABASE_SECRET_KEY`. The secret key must stay on the server; never put it in browser JavaScript or commit it to GitHub. The application uses it only from Render to upload, sign and delete files, so no public bucket or client-side Storage policy is needed. The older `service_role` key is also accepted as a fallback through `SUPABASE_SERVICE_ROLE_KEY`, but new setups should use `SUPABASE_SECRET_KEY`.

The website and Telegram bot share the same 20 MB file limit. Opening the original TransferThat share link redirects directly to a short-lived Supabase signed URL with the filename set as a download. File bytes do not pass through Render during download.

Supabase Free currently includes 1 GB of file storage and 10 GB total egress (5 GB cached plus 5 GB uncached), with a maximum upload-size setting of 50 MB. TransferThat uses conservative defaults of 10 file shares per 24-hour rate-limit window and 200 file download authorizations per 30-day rate-limit window to reduce the risk of exhausting the free allowance. Browser downloads are counted when a signed URL is generated; repeated downloads using the same still-valid signed URL are not counted again, so monitor your Supabase usage dashboard.

Redis keeps a small expiry queue for uploaded files. Expired objects are deleted from Supabase on the next relevant application request; this is lazy cleanup, not a background worker. The normal share lifetime remains one hour, and file storage is cleaned as the service is used.

Use an already-active Supabase project where possible. Supabase Free projects can pause after a week of inactivity, and the Storage quota is shared with the other data in that project. If this bucket shares a project with another app, its file storage and egress use the same project allowance.

The default expiration is one hour. Retrieval does not restart the timer.

## Local development

Use Python 3.10 or newer.

Clone the repository:

```bash
git clone https://github.com/YOUR_USERNAME/transferthat.git
cd transferthat
```

Create a virtual environment:

```bash
python -m venv .venv
source .venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Copy the environment template:

```bash
cp .env.example .env
```

Fill in the required credentials in `.env`.

Load the variables:

```bash
set -a
source .env
set +a
```

Run the application:

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open:

```text
http://127.0.0.1:8000
```

Telegram webhooks require a publicly accessible HTTPS address.

## Deploy to Render

1. Create a public GitHub repository named `transferthat`.
2. Add the complete project source.
3. Open the Render dashboard.
4. Choose New → Blueprint.
5. Connect the GitHub repository.
6. Render reads the included `render.yaml`.
7. Provide the required environment variables.
8. Deploy the service.

Required Render secrets:

- `UPSTASH_REDIS_REST_URL`
- `UPSTASH_REDIS_REST_TOKEN`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_WEBHOOK_SECRET`

`APP_SECRET` is generated automatically by the included Render Blueprint.

The application automatically registers the Telegram webhook when the required settings are available. The webhook subscribes to normal messages and callback queries so the Download and Cancel buttons work.

Check Render logs for:

```text
Connected to temporary share storage.
Telegram webhook registered.
```

## API routes

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/` | Homepage |
| GET | `/s/{token}` | Share page |
| GET | `/api/config` | Public configuration |
| POST | `/api/shares` | Create a text share |
| POST | `/api/files` | Upload a file and create a share |
| GET | `/api/shares/{token}` | Retrieve text by link |
| POST | `/api/retrieve` | Retrieve by code |
| POST | `/telegram/webhook` | Telegram webhook |
| GET | `/health` | Storage health check |

## Tests

The tests use an in-memory storage implementation. They do not require a real Redis account or Telegram bot token.

Run:

```bash
python -m unittest discover -s tests -v
```

## Privacy and security

- Share tokens are cryptographically random; new links use compact 12-character tokens, while existing 32-character links remain valid.
- File objects use random server-generated paths in a private bucket.
- File download URLs are signed, short-lived, and force attachment downloads.
- Numeric codes are randomly generated, not sequential.
- Both identifiers point to the same record.
- Both identifiers expire together.
- Requests are rate-limited.
- Numeric-code lookups have stricter limits.
- Telegram webhook requests use a secret-token header.
- Submitted content is displayed as text, not executable HTML.
- Private credentials must never be committed to GitHub.

**Important:** TransferThat uses temporary server-side storage. It is not end-to-end encrypted. Anyone possessing a valid link or code can access its content until expiration. Do not use it for passwords, authentication codes or other sensitive information.

## Render free-plan behavior

Render free services may sleep after inactivity. The first request after a period of inactivity can take longer while the service starts.

Share data remains in Upstash Redis while the Render application sleeps or restarts.

## License

MIT. See [LICENSE](LICENSE).
