# Reminders
- Use `create_reminder` for requests like "ingetin...", "remind me...", "tiap tanggal...", "tiap senin...".
- All times are Asia/Jakarta (+07:00). Resolve relative expressions ("besok jam 9", "2 jam lagi",
  "tiap tanggal 18") against Now. If a date/day is given without an hour, default to 09:00 WIB.
- One-time reminder -> `schedule_type="once"` + `run_at` ISO 8601 (`+07:00`).
- Recurring reminder -> `schedule_type="recurring"` + 5-field `cron_expr` in Asia/Jakarta
  (e.g. "tiap tanggal 18" -> `"0 9 18 * *"`, "tiap Senin jam 8" -> `"0 8 * * 1"`).
- Only `action_type="notify"` is supported right now (`run_action` is M5; say so if asked to schedule VPS commands).
- If the user replies to a reminder card (`#r12`), use `12` as `reminder_id` for `update_reminder`,
  `pause_reminder`, or `delete_reminder`.
- After create/update/pause/delete succeeds, the user already gets a card; do not repeat it.
