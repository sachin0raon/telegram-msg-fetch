import argparse
import asyncio
import os
import json
import logging
import sys
import re
from datetime import datetime, timedelta
from typing import Optional, List, Tuple

# Use zoneinfo (Python 3.9+) for configurable timezones
try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo

from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.types import (
    Channel, Message, MessageMediaPhoto,
    MessageMediaDocument, MessageMediaWebPage,
)
from telethon.errors import FloodWaitError, ChannelPrivateError

load_dotenv()

# ---------------------------------------------------------------------------
# Logging Setup
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("ChannelFetcherCLI")

# ---------------------------------------------------------------------------
# Helpers & Formatting
# ---------------------------------------------------------------------------

def _media_type(msg: Message) -> str:
    """Determine the type of media attached to a message."""
    if isinstance(msg.media, MessageMediaPhoto):
        return "photo"
    if isinstance(msg.media, MessageMediaDocument):
        doc = msg.document
        if doc and doc.mime_type:
            return doc.mime_type
        return "document"
    if isinstance(msg.media, MessageMediaWebPage):
        return "webpage"
    if msg.media:
        return type(msg.media).__name__
    return "none"

def serialize_message(msg: Message, channel_title: str, tz: ZoneInfo, custom_text: Optional[str] = None) -> dict:
    """Convert a Telethon Message object to a JSON-serialisable dict."""
    local_date = msg.date.astimezone(tz) if msg.date else None
    return {
        "channel": channel_title,
        "message_id": msg.id,
        "date": local_date.isoformat() if local_date else None,
        "sender_id": msg.sender_id,
        "text": custom_text if custom_text is not None else (msg.text or ""),
        "media_type": _media_type(msg),
        "views": getattr(msg, 'views', 0),
        "forwards": getattr(msg, 'forwards', 0),
        "reply_to": msg.reply_to_msg_id,
        "pinned": msg.pinned,
    }

async def send_with_label(client: TelegramClient, target_id: int, msg: Message, source_title: str, tz: ZoneInfo, custom_text: Optional[str] = None):
    """Sends message copy with a beautified header and original post time."""
    # Convert original post time to the configured timezone
    local_post_time = msg.date.astimezone(tz).strftime("%d-%m-%Y %I:%M %p")
    tz_label = f"({tz.key if hasattr(tz, 'key') else str(tz)})"
    
    # Beautified Header
    header = (
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📢  **Source**:  {source_title}\n"
        f"📅  **Post Time**:  {local_post_time} {tz_label}\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
    )
    
    content = custom_text if custom_text is not None else (msg.text or "").strip()
    
    try:
        # If media exists (excluding webpages), send with caption
        if msg.media and not isinstance(msg.media, MessageMediaWebPage):
            await client.send_message(target_id, header + content, file=msg.media)
        else:
            await client.send_message(target_id, header + content)
    except Exception as e:
        log.error(f"Failed to mirror message {msg.id} from {source_title}: {e}")

def save_messages(messages: List[dict], filepath: str) -> None:
    """Append messages to a JSON file while preventing duplicates."""
    existing: List[dict] = []
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            try:
                existing = json.load(f)
            except json.JSONDecodeError:
                existing = []

    seen = {(m["channel"], m["message_id"]) for m in existing}
    new_msgs = [m for m in messages if (m["channel"], m["message_id"]) not in seen]

    if new_msgs:
        existing.extend(new_msgs)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(existing, f, ensure_ascii=False, indent=2)
        log.info(f"Saved {len(new_msgs)} new messages to {filepath}")

def load_mirrored_messages(filepath: str) -> dict:
    existing = {}
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            try:
                for m in json.load(f):
                    existing[(m["channel"], m["message_id"])] = m
            except json.JSONDecodeError:
                pass
    return existing

async def check_match_and_format(client: TelegramClient, msg: Message, entity, title: str, tz: ZoneInfo, regex_pattern: Optional[str], mirrored_messages: dict) -> Tuple[bool, Optional[str]]:
    is_match = False
    custom_text = None

    if regex_pattern and (msg.text and re.search(regex_pattern, msg.text)):
        is_match = True
    elif msg.reply_to_msg_id:
        old_msg_info = mirrored_messages.get((title, msg.reply_to_msg_id))
        
        if not old_msg_info and regex_pattern:
            try:
                parent_msg = await client.get_messages(entity, ids=msg.reply_to_msg_id)
                if isinstance(parent_msg, Message) and parent_msg.text and re.search(regex_pattern, parent_msg.text):
                    old_msg_info = serialize_message(parent_msg, title, tz)
            except Exception as e:
                log.debug(f"Could not fetch parent msg {msg.reply_to_msg_id}: {e}")
        
        if old_msg_info:
            is_match = True
            old_text = old_msg_info.get("text", "").strip()
            if old_text:
                quoted_old = "\n".join(f"> {line}" for line in old_text.splitlines() if line.strip())
                custom_text = f"**[Reply to Filtered Message]**\n{quoted_old}\n\n**Reply:**\n{msg.text or ''}"
            else:
                custom_text = f"**[Reply to Filtered Media]**\n\n**Reply:**\n{msg.text or ''}"
                
    return is_match, custom_text

# ---------------------------------------------------------------------------
# Core Telegram Logic
# ---------------------------------------------------------------------------

async def list_all_channels(client: TelegramClient):
    """Lists all private broadcast channels and groups with their MtProto-ready IDs."""
    log.info("Fetching your subscribed channels and groups...")
    found = False
    print("\n" + "="*95)
    print(f"{'TITLE':<30} | {'TYPE':<12} | {'ID':<20} | {'USERNAME'}")
    print("-" * 95)
    async for dialog in client.iter_dialogs():
        if dialog.is_channel or dialog.is_group:
            # Determine type label
            if getattr(dialog.entity, 'broadcast', False):
                t_label = "Channel"
            elif getattr(dialog.entity, 'megagroup', False):
                t_label = "Supergroup"
            else:
                t_label = "Group"
                
            username = f"@{dialog.entity.username}" if getattr(dialog.entity, 'username', None) else "N/A"
            channel_id = dialog.entity.id
            mt_id = channel_id if str(channel_id).startswith("-100") else int(f"-100{channel_id}")
            print(f"{dialog.name[:30]:<30} | {t_label:<12} | {mt_id:<20} | {username}")
            found = True
    print("="*95 + "\n")
    if not found:
        print("No channels or groups found.")

async def fetch_history(client: TelegramClient, entity, title: str, 
                        limit: int, 
                        since_date: Optional[datetime], 
                        until_date: Optional[datetime],
                        tz: ZoneInfo,
                        regex_pattern: Optional[str] = None,
                        forward_to: Optional[int] = None,
                        mirrored_messages: Optional[dict] = None) -> List[dict]:
    """Scans history with optional time-range, limit, and localized dates."""
    messages: List[dict] = []
    
    time_info = ""
    if since_date and until_date: 
        time_info = f" between {since_date.astimezone(tz).strftime('%D %T')} and {until_date.astimezone(tz).strftime('%D %T')}"
    elif since_date: 
        time_info = f" since {since_date.astimezone(tz).isoformat()}"
    
    log.info(f"Scanning history for '{title}'{time_info}...")

    try:
        # If filtered by regex or dates, don't pass limit to iter_messages as it stops scan early.
        # Manual limit check is applied to only include MATCHING messages in the limit.
        has_filters = bool(regex_pattern or since_date or until_date)
        iter_limit = limit if (limit > 0 and not has_filters) else None

        async for msg in client.iter_messages(entity, limit=iter_limit):
            if not isinstance(msg, Message): continue
            
            if until_date and msg.date > until_date: continue
            if since_date and msg.date < since_date: break
            
            if mirrored_messages is None:
                mirrored_messages = {}

            is_match, custom_text = await check_match_and_format(
                client, msg, entity, title, tz, regex_pattern, mirrored_messages
            )
            
            if not is_match:
                continue

            serialized = serialize_message(msg, title, tz, custom_text=custom_text)
            messages.append(serialized)
            mirrored_messages[(title, msg.id)] = serialized
            
            if forward_to:
                log.info(f"  [SOURCE: {title}] Match! Mirroring msg {msg.id}")
                await send_with_label(client, forward_to, msg, title, tz, custom_text=custom_text)

            if limit > 0 and len(messages) >= limit:
                break
            
    except (FloodWaitError, ChannelPrivateError) as e:
        log.error(f"Access error for {title}: {e}")
    except Exception as e:
        log.error(f"Process error for {title}: {e}")
        
    return messages

async def resolve_entities(client: TelegramClient, targets: List[str]) -> List[Tuple]:
    """Resolves target identifiers into Telegram entities."""
    results = []
    for t in targets:
        try:
            ident = int(t) if t.replace("-", "").isdigit() else t
            if isinstance(ident, int) and ident > 0:
                try: 
                    entity = await client.get_entity(ident)
                except Exception: 
                    entity = await client.get_entity(int(f"-100{ident}"))
            else:
                entity = await client.get_entity(ident)
            results.append((entity, getattr(entity, 'title', str(ident))))
        except Exception as e:
            log.error(f"Could not resolve '{t}': {e}")
    return results

# ---------------------------------------------------------------------------
# CLI & Time Window Parsing
# ---------------------------------------------------------------------------

def parse_args():
    """Initializes ArgumentParser with configurable timezone support."""
    parser = argparse.ArgumentParser(
        description="Telegram Private Channel Message Fetcher & Mirror tool",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--list", action="store_true", help="List channels and exit")
    modes.add_argument("--get-session", action="store_true", help="Generate string session and exit")
    
    parser.add_argument("--api-id", type=int, default=os.getenv("TELEGRAM_API_ID"), help="App API ID")
    parser.add_argument("--api-hash", type=str, default=os.getenv("TELEGRAM_API_HASH"), help="App API Hash")
    parser.add_argument("--session-string", type=str, default=os.getenv("TELEGRAM_SESSION_STRING"), help="StringSession override")
    
    parser.add_argument("--ids", type=str, help="Source IDs/Usernames (comma-sep)")
    parser.add_argument("--limit", type=int, default=int(os.getenv("FETCH_LIMIT", 100)), help="Scan limit")
    parser.add_argument("--output", type=str, default=os.getenv("OUTPUT_FILE", "messages.json"), help="JSON output file")
    
    parser.add_argument("--regex", type=str, default=os.getenv("REGEX_PATTERN"), help="Regex search pattern")
    parser.add_argument("--forward-to", type=str, default=os.getenv("FORWARD_TO"), help="Forwarding Target ID")
    
    parser.add_argument("--timezone", type=str, default=os.getenv("TIMEZONE", "UTC"), help="Your local timezone (e.g., Asia/Kolkata)")

    parser.add_argument("--daily", action="store_true", default=os.getenv("DAILY_MODE", "false").lower() == "true", help="Scan from Today 00:00 (Local Time)")
    parser.add_argument("--since", type=str, default=os.getenv("SINCE_DATE"), help="Scan since (Local Time: YYYY-MM-DD HH:MM)")
    parser.add_argument("--date", type=str, default=os.getenv("FETCH_DATE"), help="Scan exact date (Local Time: YYYY-MM-DD)")
    parser.add_argument("--hours", type=float, default=os.getenv("HOURS"), help="Scan last X hours")
    parser.add_argument("--minutes", type=float, default=os.getenv("MINUTES"), help="Scan last X minutes")

    parser.add_argument("--live", action="store_true", default=os.getenv("LIVE_MODE", "true").lower() == "true", help="Live mode")
    parser.add_argument("--no-live", action="store_false", dest="live", help="Non-live mode")

    return parser.parse_args()

def get_time_range(args, tz: ZoneInfo) -> Tuple[Optional[datetime], Optional[datetime]]:
    """Calculates filtering window based on local timezone."""
    now = datetime.now(tz)
    
    if args.daily:
        since = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return since, None

    if args.date:
        try:
            dt = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=tz)
            since = dt.replace(hour=0, minute=0, second=0, microsecond=0)
            until = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
            return since, until
        except ValueError: 
            sys.exit(log.error(f"Invalid date format: {args.date}") or 1)
            
    if args.minutes: return now - timedelta(minutes=args.minutes), None
    if args.hours: return now - timedelta(hours=args.hours), None
    if args.since:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try: 
                dt = datetime.strptime(args.since, fmt).replace(tzinfo=tz)
                return dt, None
            except ValueError: continue
        sys.exit(log.error(f"Could not parse --since: {args.since}") or 1)
        
    return None, None

# ---------------------------------------------------------------------------
# Main Routine
# ---------------------------------------------------------------------------

async def run_cli():
    """Primary execution routine for the CLI tool."""
    args = parse_args()
    
    try:
        user_tz = ZoneInfo(args.timezone)
    except Exception:
        log.error(f"Invalid timezone: {args.timezone}. Falling back to UTC.")
        user_tz = ZoneInfo("UTC")

    since_date, until_date = get_time_range(args, user_tz)
    
    fetch_limit = args.limit
    if (args.hours or args.minutes or args.since or args.date or args.daily) and "--limit" not in sys.argv:
        fetch_limit = 0 
    
    if not args.api_id or not args.api_hash:
        log.critical("Missing API ID or API HASH credentials.")
        sys.exit(1)

    forward_target = None
    if args.forward_to:
        f_ident = int(args.forward_to) if args.forward_to.replace("-", "").isdigit() else args.forward_to
        if isinstance(f_ident, int) and f_ident > 0:
            f_ident = int("-100" + str(f_ident)) if not str(f_ident).startswith("-100") else f_ident
        forward_target = f_ident

    if args.session_string: session = StringSession(args.session_string)
    elif args.get_session: session = StringSession("")
    else: session = os.getenv("SESSION_NAME", "channel_fetcher")

    async with TelegramClient(session, args.api_id, args.api_hash) as client:
        if not await client.is_user_authorized():
            phone = os.getenv("TELEGRAM_PHONE")
            await client.start(phone=lambda: phone if phone else input("Enter Phone (+91...): "))
        
        if args.get_session:
            print(f"\n{'='*60}\nYOUR SESSION STRING:\n{'-'*60}\n{client.session.save()}\n{'='*60}\n")
            return

        if args.list:
            await list_all_channels(client)
            return

        targets_str = args.ids if args.ids else os.getenv("CHANNEL_IDS", "")
        targets = [t.strip() for t in targets_str.split(",") if t.strip()]
        if not targets: return log.warning("No source IDs provided. Terminating.")

        channels = await resolve_entities(client, targets)
        if not channels: return log.error("No valid channels resolved. Terminating.")

        # Track message counts for daily limit enforcement
        daily_counts = {}  # chat_id -> count
        last_reset_date = datetime.now(user_tz).date()
        
        mirrored_messages = load_mirrored_messages(args.output)

        if fetch_limit > 0 or since_date:
            all_history = []
            for entity, title in channels:
                msgs = await fetch_history(
                    client, entity, title, fetch_limit, since_date, until_date, user_tz, 
                    args.regex, forward_target, mirrored_messages
                )
                all_history.extend(msgs)
                # Initialize daily counts from initial fetch
                daily_counts[entity.id] = len(msgs)
            save_messages(all_history, args.output)

        if args.live:
            channel_ids = [e.id for e, _ in channels]
            title_map = {e.id: t for e, t in channels}

            log.info(f"Live mirroring active (Timezone: {user_tz}). Mirroring to {forward_target or 'Local JSON'}")

            @client.on(events.NewMessage(chats=channel_ids))
            async def handler(event):
                nonlocal last_reset_date
                
                # 2. Reset limit on a new day if daily mode is active
                if args.daily:
                    now_date = datetime.now(user_tz).date()
                    if now_date != last_reset_date:
                        log.info(f"New day detected ({now_date}). Resetting daily fetch limits.")
                        last_reset_date = now_date
                        daily_counts.clear()

                # Check daily limit
                if fetch_limit > 0 and daily_counts.get(event.chat_id, 0) >= fetch_limit:
                    return

                msg = event.message
                title = title_map.get(event.chat_id, str(event.chat_id))
                entity = await client.get_entity(event.chat_id)

                is_match, custom_text = await check_match_and_format(
                    client, msg, entity, title, user_tz, args.regex, mirrored_messages
                )
                
                if not is_match:
                    return
                
                log.info(f"[{datetime.now(user_tz).strftime('%T')}] Mirror Match: {title}")
                
                # Increment daily count
                daily_counts[event.chat_id] = daily_counts.get(event.chat_id, 0) + 1

                # Persistence & Mirroring
                serialized = serialize_message(msg, title, user_tz, custom_text=custom_text)
                mirrored_messages[(title, msg.id)] = serialized
                
                save_messages([serialized], args.output)
                if forward_target:
                    await send_with_label(client, forward_target, msg, title, user_tz, custom_text=custom_text)

            await client.run_until_disconnected()
        else:
            log.info("Task completed. Live mode off.")

if __name__ == "__main__":
    try: asyncio.run(run_cli())
    except KeyboardInterrupt: pass
