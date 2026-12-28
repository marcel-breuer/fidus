# Fidus

[![Quality gates](https://github.com/marcel-breuer/fidus/actions/workflows/quality-gates.yml/badge.svg)](https://github.com/marcel-breuer/fidus/actions/workflows/quality-gates.yml)
[![Release](https://img.shields.io/github/v/release/marcel-breuer/fidus)](https://github.com/marcel-breuer/fidus/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Fidus is a self-hosted personal assistant that brings chat, tasks, files, and audio notes together. The chat can search your files and transcripts, remember what matters to you, and manage tasks for you.

Fidus supports several users on one server. AI requests go to OpenAI or OpenRouter with your own API key.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/chat-dark.webp">
  <img src="docs/images/chat-light.webp" alt="Fidus chat answering a question about a trip from open tasks and two files, with the sources listed below the answer">
</picture>

## Features

- **Chat:** streaming answers with sources, web search, attachments, dictation, and read-aloud. Under the ask-before-write policy, the assistant waits for your approval before it changes anything.
- **Knowledge:** a versioned Markdown knowledge base that the assistant uses as memory.
- **Files:** folders, versioned uploads, and search by keyword and meaning.
- **Audio:** record or upload a memo and get a searchable transcript.
- **Tasks:** to-dos with reminders in the app.
- **Routines:** assistant tasks that run on a schedule.
- **Administration:** registration modes, invitations, usage overview, and optional monthly quotas.
- **Integrations:** a versioned REST API, and an MCP server with OAuth 2.1 or personal access tokens.

The interface is available in English and German.

## Screenshots

All screenshots show demo data.

| Approve changes | Search files | Manage tasks |
| --- | --- | --- |
| [![Chat asking for confirmation before it creates a task](docs/images/approval.webp)](docs/images/approval.webp) | [![File search listing matching passages from several Markdown files](docs/images/files.webp)](docs/images/files.webp) | [![Task list with notes, due dates, and a form for new tasks](docs/images/tasks.webp)](docs/images/tasks.webp) |

## Quick start

You need Docker with the Compose plugin and an API key from OpenAI or OpenRouter.

```sh
git clone https://github.com/marcel-breuer/fidus.git
cd fidus
./start.sh
```

The script creates `.env` with new secrets, builds and starts the stack, and prints the address, `http://localhost:8080` by default. The first account you register becomes the administrator.

Each user adds an API key and chooses models in the settings. Alternatively, set `OPENAI_API_KEY` in `.env` as a fallback for everyone.

## Running Fidus on a server

Docker Compose is the only supported deployment. Put a reverse proxy with HTTPS in front of the gateway and set these values in `.env`:

| Setting | Value |
| --- | --- |
| `APP_URL` | Public `https://` address |
| `COOKIE_SECURE` | `true` |
| `TRUSTED_PROXIES` | IP addresses or CIDR ranges of the proxies that connect to the gateway, separated by commas. Leave it empty without a proxy. |
| `REGISTRATION_MODE` | `invite-only` or `closed` |

> [!WARNING]
> With open registration, anyone who creates an account can use a shared `OPENAI_API_KEY`.

Administrators can change the registration mode later at `/admin`.

### Backups

```sh
scripts/backup.sh                              # database and files, stored in ./backups
scripts/restore.sh backups/fidus-<timestamp>   # stops if the stack already holds data
```

Backups contain private data but not `.env`. Store a copy of `.env` separately and securely: without its `SECRET_ENCRYPTION_KEY`, saved provider keys cannot be read.

The [operations runbook](docs/runbook.md) covers upgrades, rollback, secret rotation, and troubleshooting.

## Documentation

- [Usage](docs/usage.md): keyboard shortcuts, limits, quotas, and the task change feed
- [Specification](docs/SPEC.md) and [architecture](docs/architecture/overview.md)
- [Operations runbook](docs/runbook.md)
- [Security review](docs/security-review.md)
- [Releases](docs/releases.md)

## Development

The backend uses FastAPI and PostgreSQL with pgvector, and the frontend uses SvelteKit. Run the checks in the containers:

```sh
docker compose exec backend pytest
docker compose exec backend ruff check .
docker compose run --rm frontend-dev npm test
docker compose run --rm frontend-dev sh -c "npm run check && npm run build"
```

## Contributing

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains the workflow, the frontend components, the generated API client, and dependency updates.

## License

[MIT](LICENSE)
