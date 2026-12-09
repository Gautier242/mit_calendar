# mit_calendar

Weekly (Friday 5pm Boston) and daily (6pm Boston, for the next day) digest of events from calendar.mit.edu, sent to Telegram,
plus a static page at https://gautier242.github.io/mit_calendar/.

- `digest.py`: stdlib only. `python3 digest.py daily --force --dry-run` prints instead of sending.
- `config.json`: timezone, send hours, keyword/category filters.
- Secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` live in GitHub Actions secrets, never in the repo.
- Tests: `python3 test_digest.py` (no network).
