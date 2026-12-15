# Fidus – Specification

Fidus is an open-source (MIT), self-hostable personal assistant: a chat interface with a growing set of modules.

## Decisions

| Topic | Decision |
|---|---|
| Backend | Python, FastAPI, SQLAlchemy (async), Alembic |
| Frontend | SvelteKit (TypeScript), Tailwind CSS v4 and shadcn-svelte (bits-ui) components in `frontend/src/lib/components/ui` with the glass theme in `frontend/src/app.css` |
| Database | PostgreSQL with pgvector (relational data and embeddings), row-level security for user separation |
| Queue and cache | Redis |
| Gateway | Nginx, single published port |
| Frontend serving | SvelteKit Node server in its own container |
| Auth | fastapi-users, multi-user from the start, `user_id` on every user-owned table |
| Models | OpenAI and OpenRouter are resolved per user and per AI function from encrypted owner-scoped provider keys and model settings at `/api/v1/ai-settings`. Embedding model changes are dimension-checked at 1,536 before saving. Per-user reindex jobs stage replacement vectors and switch them atomically after completion, while search keeps using the active model; progress and failures appear in profile settings. Reindex batches use the user's rate limit and enforce token quotas only when the instance key is used. Defaults remain in `models.toml`; admins control whether personal keys and the instance `OPENAI_API_KEY` fallback are allowed in `/admin` and `/api/v1/admin/ai-settings`, both enabled by default. User-key usage is recorded without enforcing those quotas. Summary and vision default to the chat model until dedicated defaults are configured. User-secret encryption uses `SECRET_ENCRYPTION_KEY`; key rotation tooling is not implemented. |
| i18n | UI in German and English from the start; code, docs and repo in English |
| License | MIT |
| Deployment | Docker Compose only (gateway, frontend, backend, worker, scheduler, db, redis); local via `./start.sh` or on an own server or web hosting behind TLS |
| Registration | Open by default after the first admin; invite-only uses admin-created, single-use invitations managed in the admin screen and API; closed rejects further registrations |
| Usage | Chat requests, tokens, transcription minutes, embedded chunks and MCP calls are recorded per user and day and displayed to the user; active admins also see bounded per-user aggregate totals in the admin screen. Optional admin-set instance-wide monthly token and transcription-minute quotas apply per user and UTC calendar month; storage is not counted. |
| Clients | Web UI first; native apps (macOS, iOS, iPadOS, Windows) later as API clients |
| Integrations | Versioned REST API (`/api/v1`) and an MCP server (`/mcp`) over the same service layer |
| Architecture | See [architecture/overview.md](architecture/overview.md) |
| Reminders | In-app only (no e-mail, no push) |

## Implementation status
Files indexes PNG, JPEG and WebP uploads with one bounded chat-model request per image version for a description and visible-text transcript. Image bytes and dimensions are capped before sending; generated content is treated as untrusted text and follows normal chunking and embedding. Model tokens count toward the owner's monthly token quota. Quota exhaustion leaves the document failed and retryable.
Implemented: Docker Compose stack, authentication with registration modes and sign-out-everywhere, scheduled expired-session cleanup, module registry and sidebar, row-level security, worker with scheduled jobs, German and English UI shell, the Tasks module with in-app reminders, chat Stages 1–3 (`Refs #18`: model configuration, provider interface, conversations/messages persistence, REST routes, SSE chat completion, chat UI, self-maintained Markdown Knowledge pages with a separate About me context page, conversation history search, web search, citations, typed agent tools with ask-before-write confirmation, and a private agent activity log), and Files Stages 1–2 (`Refs #19`: private storage, folders, streamed uploads, versioning, extraction, chunking, embeddings, hybrid search, indexing status and search UI). Administration includes cross-admin invitation management, searchable paginated users, an instance audit viewer and an aggregated per-user usage overview. The audio module (`Refs #20`: browser recording and upload, worker transcription with ffmpeg segmenting, searchable transcripts, on-demand read-aloud and the audio page) is implemented; chat also supports cached assistant-message speech and long dictation (`Refs #55–#56, #107`). Personal access tokens with a settings page and an MCP server at `/mcp` exposing task, file and Knowledge page tools, file and memo transcript resources, and audited writes (`Refs #22, #48, #64`) are implemented. Usage counters, structured JSON logs, backup and restore scripts, the operations runbook and the security review (`Refs #23`) are implemented. OAuth 2.1 for MCP clients (`#69`) adds metadata discovery, dynamic public-client registration, authorization code with mandatory PKCE S256, scoped short-lived access tokens, rotating refresh tokens, revocation, and consent/grant management. Chat attachments (PDF, text, CSV, spreadsheets, presentations, e-mail and images) and follow-up turns after agent action decisions (`Refs #51–#52, #114`) are implemented; see [architecture/overview.md](architecture/overview.md) section 0 for details and known gaps.

Scheduled assistant routines (`#110`) are an independent module with owner-scoped schedules and run history, local-time daily/weekly/weekdays schedules, optional five-field cron expressions, editable templates, and per-routine web-search settings. Scheduled and manual runs open a new chat conversation through the shared chat service, so the owner's master prompt, available tools, write policy, usage counters and quotas apply. Pending writes remain in the conversation for approval. Completed runs are linked from the routines page and delivered in a dismissible in-app banner.

The command palette (`#138`) opens with Cmd+K or Ctrl+K on authenticated pages. Its localized action registry lists enabled module pages and actions, and its debounced global search returns owner-scoped file, Knowledge, conversation and task matches. Knowledge page content is embedded for the query when embeddings are configured; without an embedder, title matches remain available. The search API is rate limited and returns bounded snippets, never complete file content.

## MVP scope

### Chat module
- Multiple conversations (sidebar list, rename, delete)
- Streaming responses with Markdown and code rendering
- Source references (documents and web links): implemented
- File attachments on messages (PDF, text and images): implemented; 10 MiB per file and 5 files per message. Extracted text is passed as untrusted context; images are sent through the configured chat provider.
- Knowledge: a versioned Markdown knowledge base under `Knowledge/`, a separate bounded About me page, a bounded index of topic titles and opening lines in the assistant context, automatic retrieval of relevant indexed files, Knowledge pages and memos for sufficiently long chat messages, conversation history search and web search are implemented. Automatic retrieval uses the configured score and passage limits, escapes passages inside an untrusted-data delimiter, and keeps numbered citations in the existing chat citation flow. Chat attachments are filed into topic `Sources/` folders, indexed through Files, deduplicated by content hash per topic and linked from the topic page and chat.
- Long conversations: chat history uses at most 100,000 characters, further bounded by the selected model's configured context window at two characters per token; unknown model IDs use an 8,192-token fallback. Older messages are summarized after the SSE response completes, stored per owner with the last covered message, and included as bounded untrusted context. Original messages remain in storage.

Chat Stage 3 (`Refs #18`) implements conversation history search, web search through a provider interface, numbered citations for file passages, earlier messages and web results, and typed agent tools (`search_knowledge`, `search_conversations`, `web_search`, `list_knowledge_pages`, `read_knowledge_page`, `update_knowledge_page`, `file_chat_attachments`, `create_task`, `create_file`, `update_file`). User-owned Markdown pages live in the Files tree under `Knowledge/`; topic folders contain `<Topic>.md` and a `Sources/` folder. `About me.md` is separate from the editable master prompt and is injected as bounded, escaped untrusted data. Knowledge writes use a dedicated automatic policy and can be disabled per user to follow the normal ask/allow policy. Chat attachment filing always requires confirmation when automatic Knowledge writes are disabled. Writes create file versions and are audited with the triggering conversation. Chat attachments are copied and indexed through the Files service, deduplicated by content hash within a topic, summarized on the topic page with direct source links, and reported in chat with links to the topic page and files. The assistant's fixed system rules cover untrusted content, citations, tools, approvals and answer language; each user can edit a 5,000-character master prompt for persona and working style at `/settings`. New users receive the critical but helpful sparring-partner default, and reset restores it. Other agent writes use the existing ask/allow policy. Rejected actions and master-prompt changes are recorded in the user's audit log, viewable at `/chat/audit`. Existing durable memories are migrated once into About me and topic pages, then the old table, API, `remember` tool and `/chat/memories` page are removed. Attachments are stored privately, and approving or rejecting an action starts a follow-up assistant turn. Dropped stream recovery is unavailable because partial assistant output is not persisted.

### Audio
- Browser recording (MediaRecorder) and file upload on the audio page; when chat is enabled, a ready memo can open a new chat with its transcript prefilled, shortened to the 20,000-character composer limit when needed
- Audio upload as memo: transcribe, store transcript as a searchable document
- Stale transcriptions are requeued after a configurable timeout; duplicate transcription jobs are ignored while a memo is already being processed
- Long files: ffmpeg segmenting and asynchronous processing (transcription API limit: 25 MB per file; uploads up to 100 MB)
- Text-to-speech on demand for memo transcripts and assistant chat messages, cached per memo/message
- Chat dictation records up to 100 MB in the browser, displays elapsed recording time, and inserts the reviewed transcript into the composer without sending it. Clips up to 60 seconds use synchronous transcription; longer clips are transcribed by the worker with segment progress. Temporary dictation audio is discarded after transcription, and no memo is created.

### Files module
- Folder and file browser, files created by the user or by the agent
- Content feeds the RAG index

Stage 1 (`Refs #19`) implements the user-facing file tree, local volume storage, streamed uploads, versions and downloads. Stage 2 (`Refs #19, #114`) implements plain text, Markdown, PDF, DOCX, XLSX, CSV, PPTX, EML and MSG extraction; overlap-aware chunks and configured embeddings; per-user document/chunk tables; a background indexing job with retry; hybrid vector/full-text retrieval with file/version/position/snippet citations; and localized indexing status plus search in the Files page. Spreadsheet rows and columns, presentation slides and ZIP archive expansion are capped. E-mail attachments are extracted one supported file level deep. Extracted content remains untrusted. Markdown and text files can be edited with a rendered preview; saves use optimistic version checks, add a version, and queue indexing. Earlier text versions can be restored as a new, user-audited version. Agent-created files, citations in chat answers and chat attachments are implemented.

Knowledge pages share the versioned Files storage and indexing pipeline. The chat agent uses dedicated list/read/update tools scoped to this root; page content is always treated as untrusted, page and per-turn write limits are enforced, and generic agent file tools cannot write under `Knowledge/`.

### Tasks module
- Implemented: user-scoped tasks with notes, due date, reminder time, completion/reopen, soft deletion and open/done/all filtering.
- The chat agent can list a bounded set of tasks by status and optional due date, and propose task completion by id and the exact title returned by `list_tasks`. The title must still match when completion runs. Completion follows the user's write-confirmation policy and is audited.
- Implemented: persistent in-app reminders surfaced in the localized UI and dismissible by the user.
- No e-mail or push reminders.

### Routines module
- Users create, edit, pause, run now and delete private routines. A routine stores its prompt, IANA timezone and either a daily, weekly, weekdays-at-time or five-field cron schedule.
- The scheduler creates one run per due instant and workers invoke the shared chat service. A run uses the owner's master prompt, enabled tools, write-confirmation policy, chat rate limit and monthly token quota; quota-exhausted runs are recorded as skipped.
- Run history links to its new conversation, where pending agent writes wait for approval. Completed runs appear in an in-app banner. Morning briefing, Weekly review and Explore ideas further are editable presets; only Explore ideas further enables web search by default.
- Schedules honor daylight-saving transitions: repeated local times run once in the first fold, and nonexistent local times move to the first valid minute after the gap. Inactive users are skipped. Disabling the routines module blocks the API and scheduler; queued work is checked again by the worker.

### API and MCP
- Every capability is a typed service operation exposed through REST, the chat agent and MCP
- `GET /api/v1/tasks?updated_since=<ISO 8601 timestamp with offset>` returns this user's changed tasks, including soft-deleted tombstones, in ascending `(updated_at, id)` order with cursor pagination. Because `updated_at` comes from the transaction clock, clients should request again from slightly before the highest `updated_at` seen after consuming every page, then de-duplicate by id. The regular task list and MCP `list_tasks` continue to omit deleted tasks.
- Implemented: personal access tokens (hashed, scoped, revocable, 90-day default expiry) managed in the settings page, and an MCP server at `/mcp` for task, knowledge-search, Knowledge-page list/read/update, conversation-search, chat-turn and text-file create/update tools, plus file and memo transcript resources. `ask_assistant` requires `chat:use`, runs one non-streaming turn for the token owner through the chat service, and returns the conversation and assistant message ids, text, stored citations, Knowledge updates and pending write actions. Pending actions require approval in the web UI. Chat rate limits, monthly token quotas, usage counting and the configured write policy apply. File writes require `files:write`; file resources require `files:read`; memo resources require `audio:read`. Token changes and MCP writes are recorded in the audit log.
- MCP also exposes `list_routines` and `run_routine` with `chat:use`; both operate on the token owner's routines through the shared service layer, and run requests enqueue a new conversation-backed worker run.
- Implemented: OAuth 2.1 for MCP clients with RFC 9728 protected-resource and RFC 8414 authorization-server metadata, RFC 8707 resource indicators, RFC 7591 public-client registration, exact registered redirect URI matching (HTTPS or loopback HTTP), authorization code with mandatory PKCE S256, cookie-session consent, 15-minute access tokens and rotating 30-day refresh tokens. Tokens are stored only as hashes and bound to the canonical `APP_URL/mcp` resource; OAuth access tokens use the same MCP bearer authentication and scopes as personal access tokens, and users can list or revoke grants in settings. Client ID Metadata Documents are not supported. OAuth for native apps remains later work.

### Module system
- Backend module registry and sidebar entries are generated from enabled entries; admins manage instance-wide module enablement from `/admin`
- Disabled modules are hidden and can be blocked at their API and worker entry points; module data remains stored
- Routines are independent of tasks and files; those modules can enrich routine answers when enabled. Running a routine requires chat, and queued work is skipped if chat is disabled before execution.
- Later modules (e.g. calendar) plug in without changing the core

### Administration
- Admins create, list and revoke invitations and set their expiry from `/admin`; all active admins can see and revoke invitations, and invitation tokens are shown once with a registration link
- Admins can enable or disable registered modules for the instance
- Admins search and cursor-paginate users, deactivate and reactivate them, and change roles from `/admin`; they cannot deactivate or demote themselves, and the last active admin is protected
- Admins view cursor-paginated instance audit metadata from `/admin`; audit rows remain owner-scoped in RLS and the view is exposed only through reviewed admin-checked database functions
- Admins view per-user usage totals for a selected 7, 30 or 90 day period, measured by UTC dates; the reviewed database function returns only email and aggregated counters, with opaque base64url email cursors
- Admins change the registration mode (open, invite-only, closed) at runtime; it overrides `REGISTRATION_MODE`, which stays the default
- Admins set optional monthly chat-token and transcription-minute limits per user; a reached limit returns HTTP 429 before provider use
- Admins control whether personal AI provider keys and the instance key fallback are allowed; both settings default to enabled and changes are audited
- Administrative actions are recorded in the audit log

## Out of scope for the MVP
- Multiple LLM providers, per-user model selection
- Native apps and full offline synchronization
- E-mail or push reminders
- Calendar integration

## Open points
- Exact model IDs: verify against current OpenAI documentation when implementing
- Storage counters
