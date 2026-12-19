# TransferThat

An open-source service for temporarily transferring text between devices and Telegram.

TransferThat starts with text sharing and is designed to grow into a broader content-transfer platform.

Create a share on the website or by sending text to the Telegram bot, then retrieve it with a private link or a short numeric code.

## Features

- No user accounts or registration.
- One sharing service and one Redis database.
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
               ├── Share service ─── Upstash Redis
Telegram bot ──┘
```

Both interfaces use the same sharing service and storage.

## Telegram behavior

The bot automatically recognizes three types of input.

| Incoming message | Result |
| --- | --- |
| Ordinary text | Create a share and return its link and code |
| Our website's share link | Delete the incoming message and retrieve the text |
| Standalone numeric code | Delete the incoming message and retrieve the text |

External URLs are treated as ordinary content.

The bot works through private chats. Users do not need commands or custom buttons for normal transfers.

Short retrieved text is returned as a formatted Telegram message with a native Copy text button when it is 256 characters or fewer. Longer text is delivered as a `.txt` document.

Forwarded text and text captions are supported. Media files themselves are not transferred in this first release.

## Technology

- Python 3.12
- FastAPI
- Uvicorn
- HTML, CSS and JavaScript
- Upstash Redis REST API
- Telegram Bot API webhooks
- Render

Share records are stored in Redis rather than Render's local filesystem.

## Configuration

The application uses environment variables.

Important settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| `CODE_LENGTH` | `4` | Newly generated code length, 4–12 digits |
| `SHARE_TTL_SECONDS` | `3600` | Share lifetime |
| `MAX_TEXT_LENGTH` | `20000` | Maximum text length |
| `UPSTASH_REDIS_REST_URL` | — | Redis REST endpoint |
| `UPSTASH_REDIS_REST_TOKEN` | — | Redis access token |
| `TELEGRAM_BOT_TOKEN` | — | Telegram bot token |
| `TELEGRAM_WEBHOOK_SECRET` | — | Webhook verification secret |
| `APP_SECRET` | — | Application secret |

Changing `CODE_LENGTH` affects newly created codes. Existing 6–12 digit codes remain retrievable.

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

The application automatically registers the Telegram webhook when the required settings are available.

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
| POST | `/api/shares` | Create a share |
| GET | `/api/shares/{token}` | Retrieve by link |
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
