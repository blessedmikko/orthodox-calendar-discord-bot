
"""Holy Trinity Orthodox Calendar -> Discord webhook.

Fetch commemorations, readings, and hymns in independent requests
so that hymns cannot accidentally be appended to Scripture readings.
"""

import argparse
import json
import re
import time
import unicodedata
from functools import lru_cache
from pathlib import Path
from datetime import date, datetime, timezone

from bs4 import BeautifulSoup, NavigableString
from ftfy import fix_text

from delivery import run_delivery, retry_get

CALENDAR_URL = "https://www.holytrinityorthodox.com/calendar/calendar.php"
PUBLIC_URL = "https://www.holytrinityorthodox.com/htc/orthodox-calendar/"

COLOUR = 0x8C733B
DESCRIPTION_LIMIT = 3500


@lru_cache(maxsize=1)
def source_corrections() -> dict[str, str]:
    """Only explicitly reviewed literal corrections; no spellchecking."""
    path = Path(__file__).with_name("text_corrections.json")
    corrections = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(corrections, dict) or any(
        not isinstance(k, str) or not k or not isinstance(v, str)
        for k, v in corrections.items()
    ):
        raise ValueError("Invalid text_corrections.json")
    return corrections


def decode_calendar(raw: bytes, content_type: str = "") -> str:
    """Prefer valid UTF-8, then explicit charset, then documented Windows-1251."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass

    charset = re.compile(r"""charset\s*=\s*["']?\s*([a-zA-Z0-9_-]+)""", re.I)
    candidates = []
    for declaration in (raw[:8192].decode("ascii", errors="ignore"), content_type):
        match = charset.search(declaration)
        if match:
            encoding = match.group(1).lower()
            # Generic ISO-8859-1 is often an HTTP default rather than a declaration.
            if encoding not in ("iso-8859-1", "latin-1", "latin1"):
                candidates.append(encoding)
    candidates.extend(("windows-1251", "windows-1252"))
    for encoding in dict.fromkeys(candidates):
        try:
            return raw.decode(encoding, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
    raise ValueError("Calendar source encoding could not be decoded safely.")


def clean_source_text(text: str) -> str:
    # Repair mojibake conservatively, retaining typography, ligatures and script.
    text = fix_text(
        text, unescape_html=False, uncurl_quotes=False,
        fix_character_width=False, fix_latin_ligatures=False, normalization="NFC",
    )
    text = text.replace("\u00a0", " ").replace("\u202f", " ")
    text = text.replace("\u200b", "").replace("\ufeff", "").replace("\u00ad", "")
    text = "".join(
        char for char in text
        if unicodedata.category(char) != "Cc" or char in "\n\t\r"
    )
    text = re.sub(r"[ \t]+([,.;:!?])", r"\1", text)
    for old, new in source_corrections().items():
        text = text.replace(old, new)
    if "\ufffd" in text:
        raise ValueError("Calendar source contains an undecodable replacement character.")
    return text


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "head"]):
        tag.decompose()

    # HTML source indentation is not a visible line break in a browser.
    # Preserve explicit <br> and block breaks added below instead.
    for node in soup.find_all(string=True):
        if type(node) is NavigableString:
            node.replace_with(re.sub(r"[ \t\r\f\v\n]+", " ", str(node)))

    for tag in soup.find_all(
        ["br", "p", "div", "li", "h1", "h2", "h3", "h4", "tr",
         "section", "article", "blockquote", "hr"]
    ):
        if tag.name in ("br", "hr"):
            tag.replace_with("\n")
        else:
            tag.insert_before("\n")
            tag.insert_after("\n")
    for tag in soup.find_all(["td", "th"]):
        tag.insert_after(" ")

    # Do not insert artificial spaces between inline tags and punctuation.
    text = clean_source_text(soup.get_text("", strip=False))
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip()
             for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def calendar_request(
    day: date,
    *,
    dt=0,
    header=0,
    lives=0,
    trp=0,
    scripture=0,
) -> str:

    params = {
        "month": day.month,
        "today": day.day,
        "year": day.year,
        "dt": dt,
        "header": header,
        "lives": lives,
        "trp": trp,
        "scripture": scripture,
    }

    response = retry_get(
        CALENDAR_URL, params=params,
        headers={"User-Agent": "OrthodoxCalendarDiscordBot/4.0"},
        purpose="Calendar source", allow_redirects=True,
    )
    return html_to_text(decode_calendar(response.content, response.headers.get("Content-Type", "")))


def fetch_calendar(day: date) -> tuple[str, str, str]:
    """Make independent requests for the three sections."""

    commemorations = calendar_request(
        day,
        dt=1,
        header=1,
        lives=3,
    )

    readings = calendar_request(
        day,
        scripture=1,
    )

    hymns = calendar_request(
        day,
        trp=1,
    )

    if any(re.search(r"(?:502 bad gateway|503 service unavailable|504 gateway timeout|access denied|cloudflare ray id)", section, re.I) for section in (commemorations, readings, hymns)):
        raise ValueError("Calendar source returned an error page.")

    if len(commemorations) < 20:
        raise ValueError(
            "Calendar commemorations incomplete; refusing to post."
        )

    if len(readings) < 10 or not re.search(
        r"\b(?:scripture|reading|gospel|epistle|"
        r"matthew|mark|luke|john|romans)\b",
        readings,
        re.I,
    ):
        raise ValueError(
            "Scripture readings missing; refusing to post."
        )

    if not hymns.strip():
        print("Warning: the source supplied no hymns for this date.")
    return commemorations, readings, hymns


def split_at_lines(
    text: str,
    limit: int = DESCRIPTION_LIMIT,
) -> list[str]:

    parts = []
    current = ""

    for line in text.splitlines():

        while len(line) > limit:

            if current:
                parts.append(current)
                current = ""

            cut = line.rfind(" ", 0, limit + 1)

            if cut < limit // 2:
                cut = limit

            parts.append(line[:cut].rstrip())
            line = line[cut:].lstrip()

        candidate = (
            current + "\n" + line
            if current
            else line
        )

        if len(candidate) > limit:
            parts.append(current)
            current = line
        else:
            current = candidate

    if current:
        parts.append(current)

    return parts


HYMN_HEADING = re.compile(
    r"^(?:(?:the )?"
    r"(troparion|troparia|kontakion|kontakia)\b|"
    r"(?:tone\s+[\w-]+\s*[:.–-]\s*)"
    r"(troparion|troparia|kontakion|kontakia)\b)",
    re.I,
)


def separate_hymns(text: str) -> list[tuple[str, str]]:
    """Separate clearly identified troparia and kontakia."""

    if not text.strip():
        return []

    groups = []
    pending = []
    current_kind = None

    def flush():
        if pending and any(x.strip() for x in pending):
            groups.append(
                (
                    current_kind or "hymns",
                    "\n".join(pending).strip(),
                )
            )

    for raw in text.splitlines():

        match = HYMN_HEADING.match(raw.strip())

        if match:
            flush()

            found = (
                match.group(1) or match.group(2)
            ).lower()

            current_kind = (
                "kontakion"
                if found.startswith("kontak")
                else "troparion"
            )

            pending = [raw.strip()]

        else:
            pending.append(raw)

    flush()

    titles = {
        "troparion": "🎶 Troparion",
        "kontakion": "🕊️ Kontakion",
        "hymns": "🎼 Liturgical hymns",
    }

    return [
        (titles[kind], body)
        for kind, body in groups
    ]


def build_payloads(
    day: date,
    commemorations: str,
    readings: str,
    hymns: str,
    role_id: str = "",
) -> list[dict]:

    if role_id and not re.fullmatch(
        r"[0-9]{15,22}", role_id
    ):
        raise ValueError(
            "DISCORD_ROLE_ID must be a numeric Discord role ID."
        )

    sections = [
        (
            "☦ Principal commemorations",
            commemorations,
        ),
        (
            "📖 Scripture readings",
            readings,
        ),
    ]

    sections.extend(separate_hymns(hymns))

    embeds = []

    for heading, body in sections:

        for i, part in enumerate(split_at_lines(body)):

            embeds.append(
                {
                    "title": (
                        heading
                        if i == 0
                        else heading + " (continued)"
                    ),
                    "description": part,
                    "color": COLOUR,
                    "footer": {
                        "text": (
                            "Holy Trinity Orthodox Calendar "
                            "· Old Style (Julian)"
                        )
                    },
                    "url": PUBLIC_URL,
                }
            )

    embeds[0]["author"] = {
        "name": (
            f"Daily Orthodox Calendar "
            f"· {day:%d %B %Y} (UTC)"
        )
    }

    payloads = []

    for idx, embed in enumerate(embeds):

        mention_role = idx == 0 and bool(role_id)

        payloads.append(
            {
                "username": "☦ Orthodox Calendar",
                "content": (
                    f"<@&{role_id}>"
                    if mention_role
                    else ""
                ),
                "embeds": [embed],
                "allowed_mentions": {
                    "parse": [],
                    "roles": (
                        [role_id]
                        if mention_role
                        else []
                    ),
                },
            }
        )

    return payloads


def scheduled_day():
    """Use the actual UTC clock even for delayed and re-run jobs."""
    now = datetime.now(timezone.utc)
    target = now.replace(hour=10, minute=0, second=0, microsecond=0)
    remaining = (target - now).total_seconds()
    if 0 < remaining <= 180:
        time.sleep(remaining)
        now = datetime.now(timezone.utc)
    if now.hour < 10:
        print("Before 10:00 UTC. Skipping scheduled delivery.")
        return None
    print(f"Scheduled delivery check at {now.isoformat()}")
    return now.date()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="Gregorian YYYY-MM-DD; default today UTC")
    parser.add_argument("--post", action="store_true", help="Send to Discord")
    parser.add_argument("--diagnose", action="store_true",
                        help="Check webhooks and destinations without posting")
    parser.add_argument("--target", default="both",
                        help="both/all, primary, second, or an extra destination name")
    parser.add_argument("--force", action="store_true",
                        help="Intentionally repost, overriding duplicate protection")
    parser.add_argument("--scheduled", action="store_true",
                        help="Apply the 10:00 UTC gate to scheduled posts")
    args = parser.parse_args()
    if args.scheduled:
        if not args.post or args.force or args.diagnose or args.date:
            parser.error("--scheduled requires --post without --force, --diagnose or --date")
        day = scheduled_day()
        if day is None:
            return
    else:
        day = date.fromisoformat(args.date) if args.date else datetime.now(timezone.utc).date()

    if args.force and (not args.post or args.diagnose):
        parser.error("--force requires live posting, not diagnostics")

    if args.diagnose or args.post:
        run_delivery(day, args.target, args.diagnose, args.force,
                     fetch_calendar, build_payloads)
    else:
        commemorations, readings, hymns = fetch_calendar(day)
        payloads = build_payloads(day, commemorations, readings, hymns)
        print(f"{day}: {len(payloads)} embed(s).")
        print("PREVIEW ONLY — nothing posted, no role ping")
        for i, payload in enumerate(payloads, 1):
            embed = payload["embeds"][0]
            print(f"\n--- Embed {i}: {embed['title']} ---\n{embed['description']}")


if __name__ == "__main__":
    main()
