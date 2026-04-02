# TelegramMsgFetch

A Python-based Telegram bot utility built using [Telethon](https://docs.telethon.dev/) that seamlessly fetches and monitors messages from private and public Channels as well as Groups (Supergroups). It supports advanced filtering with regular expressions and intelligently persists structured logs of mirrored matches.

## Core Features

- **Historical Fetching**: Ingest backlogs of messages given specific time windows, dates (`--daily`, `--since`, `--hours`), or capacity limits.
- **Live Mirroring Mode**: Constantly polls and evaluates incoming stream data in real-time.
- **Intelligent Regex Filtering**: Granular content targeting relying on python's `re` module.
- **Reply Preservation**: Automatically retains contextual replies connected to previously matched results. Newly mirrored replies will blockquote the source message natively.
- **Media Support**: Automatically detects and mirrors media types like photos or document footprints across matched datasets.

## Requirements

- Python 3.9+
- `telethon`
- `python-dotenv`

*(If using Python versions below 3.9, the backported zoneinfo `backports.zoneinfo` must be installed)*

## Environment Configuration

Create a `.env` file containing your Telegram API credentials and channel specifications depending on your deployment strategy:

```env
TELEGRAM_API_ID=your_api_id
TELEGRAM_API_HASH=your_api_hash
TELEGRAM_PHONE=+1234567890
# (Optional) Provide pre-authorized session string, avoiding interactive login prompt
TELEGRAM_SESSION_STRING=your_string_session

# Defaults for filters & channels
CHANNEL_IDS=target_channel_identifier_or_id
FORWARD_TO=your_mirror_destination_id
REGEX_PATTERN="(?i)your_pattern_here"

# Default constraints
FETCH_LIMIT=100
TIMEZONE=Asia/Kolkata
DAILY_MODE=false
LIVE_MODE=true
```

## Quick Start

### 1. Identify Channels & Groups
Get a list of all your currently accessible broadcast channels and groups along with their IDs to define your `CHANNEL_IDS` targets.
```bash
python message_fetcher.py --list
```

### 2. Generate a String Session
Generate an authenticated session string to inject securely if deploying headless securely via docker environments.
```bash
python message_fetcher.py --get-session
```

### 3. Run Historical Scan
Fetch the most recent 500 messages that match your pattern from a channel and forward them to your target endpoint.
```bash
python message_fetcher.py --ids "-10012345678" --forward-to "-10087654321" --limit 500 --regex "ALERT|IMPORTANT"
```

### 4. Continuous Live Mode
Scan dynamically matching configured `.env` thresholds as they hit channel streams.
```bash
python message_fetcher.py --live
```
