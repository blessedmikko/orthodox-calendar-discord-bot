# Orthodox Calendar → Discord (10:00 UTC)

Daily Old Style Orthodox calendar: major commemorations, readings, troparia and any kontakia supplied by the Holy Trinity Russian Orthodox Church calendar. No additional hosting required.

## Timing

The daily job starts setup at 09:57 UTC and waits until 10:00 UTC before contacting Discord. GitHub Actions can delay or drop scheduled events. Backup checks run at 13 minutes past each hour and at 10:37 UTC. Checks before 09:57 UTC exit without sending, even if a previous day's event arrives after midnight. Each eligible run uses the current UTC date and skips completed channels before fetching source text.

If an entire UTC day is missed, use a manual run with the missing date after checking Discord. Manual runs bypass the clock and retain duplicate protection. A definitively rejected first message can be retried with corrected text. Once any message is confirmed, the rest must match the original calendar.

## Configure

Create one incoming Discord webhook per destination channel. In GitHub **Settings → Secrets and variables → Actions**, save repository secrets (not variables or environment secrets):

| Secret | Purpose |
|---|---|
| DISCORD_WEBHOOK_URL | First server (primary) |
| DISCORD_WEBHOOK_URL_2 | Second server (second) |
| DISCORD_EXTRA_DESTINATIONS | Optional JSON array of additional destinations |

Do not commit or share webhook URLs. GitHub hides stored values. Optional repository variables DISCORD_ROLE_ID and DISCORD_ROLE_ID_2 control one role mention per calendar. Invalid role IDs produce a warning and suppress the ping, not the calendar. Discord permissions and role mentionability still apply.

For explicit destination verification, set repository variables DISCORD_GUILD_ID / DISCORD_CHANNEL_ID for the first server and DISCORD_GUILD_ID_2 / DISCORD_CHANNEL_ID_2 for the second. Copy the server and channel IDs with Discord Developer Mode enabled. The bot refuses to post if the expected IDs do not match. The public logs show only a destination fingerprint, not server/channel names or IDs.

For further servers, set the optional DISCORD_EXTRA_DESTINATIONS secret to a JSON array like this (replace placeholders locally):
```json
[
  {"name":"third","webhook":"https://discord.com/api/webhooks/ID/TOKEN","role_id":"","guild_id":"","channel_id":""}
]
```
Use unique lowercase names and distinct webhook channels. The schedule targets both legacy destinations and all extras; `both` and `all` are synonyms. This supports ordinary incoming webhooks, not forum thread query URLs. Both legacy destinations are required when targeting all. Practical limits depend on API quotas and workflow duration.

## Testing

Open **Actions → Daily Orthodox Calendar → Run workflow**, on main.

- To diagnose: check **Check webhooks only**, enter `second` (or `both`) as target, leave send unchecked. The bot verifies the URL and Discord metadata without posting or fetching the calendar. This checks authentication and destination, not permission to send actual messages.
- To preview: leave send and diagnostics unchecked. The calendar is printed to the log, no messages posted.
- To post: check **Actually send to Discord?**, enter `second`, `primary`, `both` or an extra destination name. Leave force unchecked. A blank date uses today's UTC date.
- **Override duplicate protection** is only for intentional reposts after checking Discord. It may produce duplicates.

The Actions summary and log contain individual results for each destination. If only one server fails, test that server alone.

## Duplicate protection and reliability

A dedicated branch, `calendar-delivery-state`, stores checkpoints keyed by date and hashed server/channel IDs. The posting job requires GitHub token contents-write access and must be able to update this branch. The code refuses to post without a writable checkpoint; do not delete or manually edit the branch. State is public metadata (date, hashed destination, payload digest and progress), not webhook credentials or calendar text.

Each message is marked pending before sending and confirmed after Discord returns a message ID in the expected channel. Completed days are skipped. Definitively rejected messages can be retried from the last confirmed checkpoint; an uncertain network/server error or interruption blocks automatic reposting until you inspect the Discord channel. If the source changed after partial delivery, the bot also stops instead of mixing versions. Force deliberately starts a new delivery and may duplicate messages. This protects new deliveries; messages sent before checkpoints were introduced cannot be detected retroactively. No distributed system can promise exactly-once delivery here.

Calendar and webhook lookups retry temporary failures with bounded backoff. Discord 429 responses honour the server's retry delay within a 60-second limit; ambiguous POST errors are not automatically retried. One destination's failure does not prevent other valid destinations from attempting delivery. GitHub scheduling is best-effort, not exact.

## Source text

The parish's [PHP integration documentation](https://www.holytrinityorthodox.com/htc/orthodox-calendar/for-webmasters/5-integration-with-php/) specifies Windows-1251 for its example, and lives=3 for major saints. The bot prefers valid UTF-8, then explicit charset declarations, then Windows-1251. It repairs common mojibake, HTML entities and spurious whitespace without general spellchecking or altering liturgical terminology. Genuine source typos can be corrected via reviewed exact string replacements in `text_corrections.json`; the default file is empty. Unrecoverable replacement characters cause a safe failure.

The website may omit hymns or kontakia on particular dates; no hymns are invented.

## Development

```sh
pip install -r requirements.txt
python -m unittest discover -v
python calendar_bot.py --date 2026-11-29
python calendar_bot.py --diagnose --target second
```

Diagnostics need the appropriate webhook environment variables. Live posting also needs GITHUB_REPOSITORY and GITHUB_TOKEN for the state branch. CI runs mocked tests without Discord or calendar calls.

Source: https://www.holytrinityorthodox.com/htc/orthodox-calendar/
