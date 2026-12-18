"""Discord configuration, safe diagnostics and recoverable delivery."""
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from delivery_state import GitHubLedger, StateError, destination_key, digest_json


ID = re.compile(r"[0-9]{15,22}")
NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
WEBHOOK = re.compile(
    r"https://(?:discord\.com|discordapp\.com)/api/webhooks/"
    r"([0-9]{15,22})/([A-Za-z0-9._-]+)"
)
MAX_RATE_WAIT = 60
ATTEMPTS = 4


class SafeError(RuntimeError):
    """Only deliberately constructed, credential-free messages."""


class PostError(SafeError):
    def __init__(self, message, definitive=False):
        super().__init__(message)
        self.definitive = definitive


def retry_delay(response, attempt):
    value = None
    if response is not None:
        try:
            value = response.json().get("retry_after")
        except (ValueError, AttributeError):
            pass
        if value is None:
            value = response.headers.get("Retry-After")
    try:
        delay = float(value)
        if not 0 <= delay <= MAX_RATE_WAIT:
            return None
        return max(1.0, delay)
    except (ValueError, TypeError):
        return min(2 ** attempt, MAX_RATE_WAIT)


def retry_get(url, *, purpose, allow_redirects=False, **kwargs):
    for attempt in range(ATTEMPTS):
        response = None
        try:
            response = requests.get(url, timeout=(5, 25), allow_redirects=allow_redirects, **kwargs)
        except requests.RequestException:
            if attempt == ATTEMPTS - 1:
                raise SafeError(f"{purpose}: network request failed") from None
        else:
            status = response.status_code
            if 200 <= status < 300:
                return response
            if status != 429 and not 500 <= status < 600:
                raise SafeError(f"{purpose}: HTTP {status}")
            if attempt == ATTEMPTS - 1:
                raise SafeError(f"{purpose}: HTTP {status} after retries")
        delay = retry_delay(response, attempt)
        if delay is None:
            raise SafeError(f"{purpose}: retry delay exceeds safe wait limit")
        time.sleep(delay)
    raise SafeError(f"{purpose}: request failed")


@dataclass(frozen=True)
class Destination:
    name: str
    webhook: str
    role_id: str = ""
    guild_id: str = ""
    channel_id: str = ""
    secret_name: str = ""


def legacy_destination(name, suffix):
    return Destination(
        name,
        os.environ.get("DISCORD_WEBHOOK_URL" + suffix, "").strip(),
        os.environ.get("DISCORD_ROLE_ID" + suffix, "").strip(),
        os.environ.get("DISCORD_GUILD_ID" + suffix, "").strip(),
        os.environ.get("DISCORD_CHANNEL_ID" + suffix, "").strip(),
        "DISCORD_WEBHOOK_URL" + suffix,
    )


def load_destinations():
    destinations = [legacy_destination("primary", ""), legacy_destination("second", "_2")]
    raw = os.environ.get("DISCORD_EXTRA_DESTINATIONS", "").strip()
    if not raw:
        return destinations, ""
    try:
        extra = json.loads(raw)
        if not isinstance(extra, list):
            raise ValueError()
        names = {"primary", "second", "both", "all"}
        staged = []
        for item in extra:
            if not isinstance(item, dict):
                raise ValueError()
            values = [item.get(k, "") for k in ("name", "webhook", "role_id", "guild_id", "channel_id")]
            if not all(isinstance(v, str) for v in values):
                raise ValueError()
            name, webhook, role, guild, channel = (v.strip() for v in values)
            if not NAME.fullmatch(name) or name in names:
                raise ValueError()
            names.add(name)
            staged.append(Destination(name, webhook, role, guild, channel, "DISCORD_EXTRA_DESTINATIONS"))
        destinations.extend(staged)
    except (ValueError, TypeError):
        return destinations, "Invalid DISCORD_EXTRA_DESTINATIONS JSON or duplicate destination name"
    return destinations, ""


def webhook_id(dest):
    if not dest.webhook:
        raise SafeError(f"missing repository secret {dest.secret_name}")
    match = WEBHOOK.fullmatch(dest.webhook)
    if not match:
        raise SafeError(f"invalid Discord webhook format in {dest.secret_name}; use the plain webhook URL")
    return match.group(1)


def inspect_destination(dest, expected_webhook_id):
    for value, key in ((dest.guild_id, "guild_id"), (dest.channel_id, "channel_id")):
        if value and not ID.fullmatch(value):
            raise SafeError(f"invalid expected {key}")
    response = retry_get(dest.webhook, purpose="Discord webhook lookup")
    try:
        info = response.json()
        guild, channel = info.get("guild_id"), info.get("channel_id")
        if (info.get("id") != expected_webhook_id or info.get("type") != 1
                or not isinstance(guild, str) or not ID.fullmatch(guild)
                or not isinstance(channel, str) or not ID.fullmatch(channel)):
            raise ValueError()
    except (ValueError, AttributeError, TypeError):
        raise SafeError("Discord returned unexpected webhook metadata") from None
    if dest.guild_id and guild != dest.guild_id:
        raise SafeError("webhook belongs to a different server than configured")
    if dest.channel_id and channel != dest.channel_id:
        raise SafeError("webhook belongs to a different channel than configured")
    key = destination_key(guild, channel)
    print(f"{dest.name}: webhook authenticated; destination fingerprint {key[:12]}")
    if dest.guild_id and dest.channel_id:
        print(f"{dest.name}: expected server and channel verified")
    elif dest.guild_id:
        print(f"{dest.name}: expected server verified; channel ID not configured")
    elif dest.channel_id:
        print(f"{dest.name}: expected channel verified; server ID not configured")
    else:
        print(f"{dest.name}: set expected server/channel IDs for explicit destination verification")
    return key, channel


def post_one(webhook, payload, channel):
    for attempt in range(ATTEMPTS):
        try:
            response = requests.post(webhook, params={"wait": "true"}, json=payload,
                                     timeout=(5, 35), allow_redirects=False)
        except requests.RequestException:
            raise PostError("Discord connection outcome uncertain; check the channel") from None
        status = response.status_code
        if status == 429:
            delay = retry_delay(response, attempt)
            if attempt < ATTEMPTS - 1 and delay is not None:
                time.sleep(delay)
                continue
            raise PostError("Discord HTTP 429; retry later", definitive=True)
        if 200 <= status < 300:
            try:
                data = response.json()
                message_id = data.get("id")
                if (not isinstance(message_id, str) or not ID.fullmatch(message_id)
                        or data.get("channel_id") != channel):
                    raise ValueError()
            except (ValueError, AttributeError, TypeError):
                raise PostError("Discord accepted the request but did not confirm the expected message/channel") from None
            return
        # Definitive request rejection can be retried later. Server errors/timeouts
        # are ambiguous: Discord might have accepted the message before the error.
        definite = 400 <= status < 500 and status not in (408, 425)
        raise PostError(f"Discord HTTP {status}" + ("" if definite else "; delivery outcome uncertain"),
                        definitive=definite)
    raise PostError("Discord rate-limit attempts exhausted", definitive=True)


def deliver_payloads(day, dest, key, channel, make_payloads, ledger, force=False):
    record, sha = ledger.load(day, key)
    if record and not force:
        if record["next"] == record["total"]:
            return f"SKIPPED: already delivered {record['total']} embed(s) for {day.isoformat()}"
        if record["pending"]:
            raise SafeError("an earlier message has an uncertain outcome; inspect Discord before an intentional force repost")

    payloads = make_payloads()
    digest = digest_json(payloads)
    if record and not force and record["next"] > 0:
        if record["digest"] != digest or record["total"] != len(payloads):
            raise SafeError("calendar changed since a partial delivery; inspect Discord before an intentional force repost")
    else:
        record = {"version": 1, "digest": digest, "total": len(payloads),
                  "next": 0, "pending": False}
        # Establish or deliberately replace a checkpoint before any messages.
        sha = ledger.save(day, key, record, sha)

    if record["next"]:
        print(f"{dest.name}: resuming at embed {record['next'] + 1}/{record['total']}")
    if force:
        print(f"{dest.name}: intentional repost; duplicates are possible")
    for index in range(record["next"], len(payloads)):
        record["pending"] = True
        sha = ledger.save(day, key, record, sha)
        try:
            post_one(dest.webhook, payloads[index], channel)
        except PostError as exc:
            if exc.definitive:
                record["pending"] = False
                ledger.save(day, key, record, sha)
            raise
        record["next"] = index + 1
        record["pending"] = False
        sha = ledger.save(day, key, record, sha)
        print(f"{dest.name}: confirmed embed {index + 1}/{len(payloads)}")
    return f"SUCCESS: delivered {len(payloads)} embed(s)"


def publish_summary(results, diagnostic):
    heading = "Webhook diagnostics (no Discord posts)" if diagnostic else "Calendar delivery"
    print(f"\n{heading} summary:")
    for name, result in results.items():
        print(f"{name}: {result}")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        try:
            with Path(path).open("a", encoding="utf-8") as stream:
                stream.write(f"## {heading}\n\n")
                stream.write("| Destination | Result |\n|---|---|\n")
                for name, result in results.items():
                    stream.write(f"| {name} | {result.replace('|', '/')} |\n")
        except OSError:
            print("Warning: could not write GitHub step summary.")


def run_delivery(day, target, diagnostic, force, fetch_calendar, build_payloads,
                 ledger_factory=GitHubLedger):
    destinations, extra_error = load_destinations()
    all_targets = target in ("both", "all")
    selected = [d for d in destinations if all_targets or d.name == target]
    results = {}
    if extra_error and (all_targets or not selected):
        results["configuration"] = "FAILED: " + extra_error
    if not selected:
        results["selection"] = "FAILED: unknown destination name"
    ready = []
    seen_ids = set()
    seen_channels = set()

    # Check webhook identity across configured destinations, including a targeted
    # test. Earlier configured destinations take precedence over duplicates.
    first_names = {}
    for dest in destinations:
        try:
            first_names.setdefault(webhook_id(dest), dest.name)
        except SafeError:
            pass

    for dest in selected:
        try:
            wid = webhook_id(dest)
            if wid in seen_ids or first_names[wid] != dest.name:
                raise SafeError("duplicate webhook ID; use a distinct webhook")
            seen_ids.add(wid)
            key, channel = inspect_destination(dest, wid)
            if key in seen_channels:
                raise SafeError("another selected webhook points to the same Discord channel")
            seen_channels.add(key)
            role = dest.role_id
            if role and not ID.fullmatch(role):
                print(f"{dest.name}: invalid role ID; calendar will be sent without a ping")
                role = ""
            elif not role:
                print(f"{dest.name}: no role configured; calendar will be sent without a ping")
            if diagnostic:
                results[dest.name] = f"SUCCESS: webhook verified; destination {key[:12]} (no messages sent)"
            else:
                ready.append((dest, key, channel, role))
        except SafeError as exc:
            results[dest.name] = f"FAILED: {exc}"
        except Exception as exc:
            results[dest.name] = f"FAILED: {type(exc).__name__} during webhook verification"

    if ready and not diagnostic:
        try:
            ledger = ledger_factory()
        except (SafeError, StateError) as exc:
            for dest, _, _, _ in ready:
                results[dest.name] = f"FAILED: {exc}"
        except Exception as exc:
            for dest, _, _, _ in ready:
                results[dest.name] = f"FAILED: {type(exc).__name__} during calendar preparation"
        else:
            calendar = None
            preparation_error = None

            def payloads_for(role):
                nonlocal calendar, preparation_error
                if preparation_error:
                    raise preparation_error
                if calendar is None:
                    try:
                        calendar = fetch_calendar(day)
                    except SafeError as exc:
                        preparation_error = exc
                        raise
                    except Exception as exc:
                        preparation_error = SafeError(f"{type(exc).__name__} during calendar preparation")
                        raise preparation_error from None
                return build_payloads(day, *calendar, role)

            for dest, key, channel, role in ready:
                try:
                    results[dest.name] = deliver_payloads(
                        day, dest, key, channel, lambda role=role: payloads_for(role), ledger, force
                    )
                except (SafeError, StateError) as exc:
                    results[dest.name] = f"FAILED: {exc}"
                except Exception as exc:
                    results[dest.name] = f"FAILED: {type(exc).__name__}; inspect delivery checkpoint"
    publish_summary(results, diagnostic)
    failures = [name for name, result in results.items() if result.startswith("FAILED")]
    if failures:
        raise RuntimeError("Calendar operation failed for: " + ", ".join(failures))
