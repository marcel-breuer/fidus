# Fidus

Open-source, self-hostable personal assistant: a chat interface with a growing set of modules (chat, files, tasks, later calendar). Multi-user, FastAPI + SvelteKit + PostgreSQL/pgvector, powered by a single OpenAI API key.

The app includes sign-up and sign-in with registration modes and an admin screen, the module sidebar, row-level security, a background worker, Tasks with reminders and a REST change feed with soft-delete tombstones, chat (streaming chat with a versioned Markdown Knowledge base, web search, citations, attachments, confirmed agent actions, read-aloud for assistant messages, short-clip dictation and a private agent activity log), Files (folder and file browser, versioned uploads, downloads, indexing and hybrid search), the audio module (recording or upload, transcription in the worker with ffmpeg, searchable transcripts, read-aloud), personal access tokens and OAuth 2.1 for MCP clients at `/mcp`, per-user usage counters and structured JSON logs. Admins can search and paginate users, share invitation management, review instance audit metadata, view per-user usage aggregates and set optional monthly chat-token and transcription-minute quotas. MCP exposes scoped task, file and chat tools plus file and memo transcript resources. `ask_assistant` runs one non-streaming chat turn for the token owner; actions under ask-before-write policy await approval in the web UI. See [docs/SPEC.md](docs/SPEC.md) for scope and decisions.

Native clients can fetch task changes with `GET /api/v1/tasks?updated_since=<ISO 8601 timestamp with offset>`. Follow all cursor pages, then request again from slightly before the highest `updated_at` seen and de-duplicate by id. Deleted tasks appear in this feed with `deleted_at`; regular task lists and MCP `list_tasks` omit them.

## Keyboard navigation
Use `g` followed by `c`, `a`, `f`, `t`, `r` or `s` to open Chat, Audio, Files, Tasks, Routines or Settings when the corresponding module is available. Press `n` on Chat, Files, Tasks or Routines to start a new item, and `/` to focus the page search or chat composer. Press `?` or use the visible **Keyboard shortcuts** button to see the shortcuts available on this account. The command palette opens with `⌘ K` on macOS and `Ctrl K` elsewhere. In conversation, file, task, routine and search-result lists, use the arrow keys to move and Enter to open; Delete requests confirmation for deletable items. The chat composer sends with Enter and stops a running answer with Escape. These shortcuts are inactive while entering text.

Requirements: Docker with the Compose plugin and an OpenAI API key. Deployment is supported only through the provided Docker configuration.

## Quick start
```sh
git clone https://github.com/marcel-breuer/fidus
cd fidus
./start.sh
```
`start.sh` checks Docker, creates `.env` with fresh secrets, builds and starts the stack, then prints the address (default `http://localhost:8080`). The first account you register becomes the admin. `REGISTRATION_MODE` (`open`, `invite-only`, `closed`) is the default for registration afterwards; admins can change the mode at runtime in `/admin`. Users can choose OpenAI or OpenRouter and configure a key and model per AI function in settings. `OPENAI_API_KEY` in `.env` is an optional instance-key fallback.

Redis enforces configurable per-user request limits for chat (`CHAT_RATE_LIMIT_*`), file uploads (`FILE_UPLOAD_RATE_LIMIT_*`) and audio transcription uploads or chat dictation (`TRANSCRIPTION_RATE_LIMIT_*`). Requests above a limit return HTTP 429 with `Retry-After`; limits fail open if Redis is unavailable. The scheduler retries memos left pending or transcribing longer than `MEMO_TRANSCRIPTION_TIMEOUT_SECONDS` (default 30 minutes).

Admins can set optional monthly limits in `/admin`; blank values leave a category unlimited. Chat tokens and transcription minutes are counted per user on the UTC calendar month. Reaching a limit blocks new chat turns, dictation and memo transcription until the next month. Turns already in progress may exceed the limit. No quota environment variables are required.

### Behind a reverse proxy
Set `TRUSTED_PROXIES` in `.env` to the comma-separated IPs or CIDRs of the proxy hops that connect to the gateway. Leave it empty when the gateway is directly exposed. The gateway resolves forwarded client addresses only through those trusted proxies.

### On a server
Put a TLS-terminating reverse proxy in front of the gateway, set `APP_URL` to the public `https://` address and `COOKIE_SECURE=true`, and consider `REGISTRATION_MODE=invite-only` or `closed`: with open registration every account can use your OpenAI key. The [runbook](docs/runbook.md) covers backup and restore (`scripts/backup.sh`, `scripts/restore.sh`), upgrade and rollback, secret rotation, logs and troubleshooting.

### Backups
```sh
scripts/backup.sh                                  # database dump + files volume into ./backups
scripts/restore.sh backups/fidus-<timestamp>       # refuses to overwrite a stack that holds data
scripts/restore.sh backups/fidus-<timestamp> --force
```
Backups contain private data and not `.env`; store both safely. `.env` contains `SECRET_ENCRYPTION_KEY`; losing it makes stored provider keys unreadable, so back it up securely with the application backups. Details in the [runbook](docs/runbook.md).

## Development
```sh
docker compose exec backend pytest                                   # backend tests
docker compose exec backend ruff check .                              # backend lint
docker compose run --rm frontend-dev npm test                            # frontend tests
docker compose run --rm frontend-dev sh -c "npm run check && npm run build"
```
The frontend UI is built from [shadcn-svelte](https://shadcn-svelte.com) components (Tailwind CSS v4, bits-ui) under `frontend/src/lib/components/ui`, themed with the glass design in `frontend/src/app.css` (accent `#A4DDF5`, dark mode follows the system setting). New UI elements come from shadcn-svelte first: `cd frontend && npx shadcn-svelte add <component>` (see `components.json`), then adjust the glass classes if needed. The generated imports use the `#lib` alias. App-specific compositions built on those components (sidebar navigation, reminder banner, module icons, `ConfirmDialog` for destructive actions) live in `frontend/src/lib/components/app`. The glass look comes from the `glass-panel`, `glass-chrome`, `glass-inset`, `glass-control` and `glass-dialog` utility classes and the `--glass-*` tokens in `app.css`; the `markdown` class styles rendered chat Markdown.

The frontend uses a shared typed `openapi-fetch` client for browser and server API requests; its schema types come from `frontend/src/lib/api/schema.d.ts`. After changing backend API models, run `./scripts/api-client.sh` to regenerate `frontend/openapi.json` (exported from the backend) and `frontend/src/lib/api/schema.d.ts` (types generated from it) and commit both. `./scripts/api-client.sh check` regenerates them and fails if they differ from the committed files; CI runs it.

The backend tests create a scratch database named `<POSTGRES_DB>_test` and never touch the data database. They need the Postgres role in `DATABASE_OWNER_URL` to be allowed to create databases and roles (the bundled `db` service qualifies).

`BACKEND_INSTALL_DEV=false` in `.env` builds the backend image without pytest.

Backend dependencies are pinned with hashes in `backend/requirements.lock` (runtime) and `backend/requirements-dev.lock` (runtime plus tests); the image and CI install exactly those. After changing `backend/pyproject.toml`, run `./scripts/update-python-lock.sh` (needs Docker), review the diff and commit the lock files with the change.

## Documentation
- [Specification](docs/SPEC.md)
- [Architecture](docs/architecture/overview.md)
- [Operations runbook](docs/runbook.md)
- [Security review](docs/security-review.md)
- [Contributing](CONTRIBUTING.md)
- [Repository rules](AGENTS.md)
- [Releases](docs/releases.md)

## License
[MIT](LICENSE)
