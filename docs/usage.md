# Usage

## Keyboard shortcuts

Use `g` followed by `c`, `a`, `f`, `t`, `r` or `s` to open Chat, Audio, Files, Tasks, Routines or Settings when the corresponding module is available. Press `n` on Chat, Files, Tasks or Routines to start a new item, and `/` to focus the page search or chat composer. Press `?` or use the visible **Keyboard shortcuts** button to see the shortcuts available on this account. The command palette opens with `⌘ K` on macOS and `Ctrl K` elsewhere. In conversation, file, task, routine and search-result lists, use the arrow keys to move and Enter to open; Delete requests confirmation for deletable items. The chat composer sends with Enter and stops a running answer with Escape. These shortcuts are inactive while entering text.

## Request limits

Redis enforces configurable per-user request limits for chat (`CHAT_RATE_LIMIT_*`), file uploads (`FILE_UPLOAD_RATE_LIMIT_*`) and audio transcription uploads or chat dictation (`TRANSCRIPTION_RATE_LIMIT_*`). Requests above a limit return HTTP 429 with `Retry-After`; limits fail open if Redis is unavailable. The scheduler retries memos left pending or transcribing longer than `MEMO_TRANSCRIPTION_TIMEOUT_SECONDS` (default 30 minutes).

## Monthly quotas

Admins can set optional monthly limits in `/admin`; blank values leave a category unlimited. Chat tokens and transcription minutes are counted per user on the UTC calendar month. Reaching a limit blocks new chat turns, dictation and memo transcription until the next month. Turns already in progress may exceed the limit. No quota environment variables are required.

## Task change feed

Native clients can fetch task changes with `GET /api/v1/tasks?updated_since=<ISO 8601 timestamp with offset>`. Follow all cursor pages, then request again from slightly before the highest `updated_at` seen and de-duplicate by id. Deleted tasks appear in this feed with `deleted_at`; regular task lists and MCP `list_tasks` omit them.
