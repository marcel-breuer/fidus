# Contributing to Fidus

Fidus is MIT-licensed. Contributions to code, documentation, tests and accessibility are welcome.

## Before you begin
- Read [README.md](README.md), [AGENTS.md](AGENTS.md) and [docs/SPEC.md](docs/SPEC.md).
- Search existing issues; open an issue before implementing larger features or changing module contracts.
- Never include credentials, private instance details or personal data in commits, screenshots, issues or PRs.

## Workflow
1. Branch from `main`: `feat/issue-N-description`, `fix/issue-N-description`, `test/issue-N-description` or `docs/issue-N-description`.
2. Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) for commits and PR titles.
3. Open one focused PR per issue, describing behavior, implementation, tests and risk.
4. Merge only with green required checks and no bypass of branch protection.
5. Update docs and tests together with behavior changes.

## Local start
```sh
./start.sh
```
The script checks Docker, creates `.env` with fresh secrets, builds and starts the stack. Set `OPENAI_API_KEY` in `.env` to use the assistant.

## Validation
Run the pipeline steps locally before opening a PR:
```sh
docker compose --env-file .env.example config --quiet
docker compose exec backend pytest
docker compose run --rm frontend-dev npm test
docker compose run --rm frontend-dev npm run check
docker compose run --rm frontend-dev npm run build
./scripts/api-client.sh check
```

## Frontend, API client and dependencies
The frontend UI is built from [shadcn-svelte](https://shadcn-svelte.com) components (Tailwind CSS v4, bits-ui) under `frontend/src/lib/components/ui`, themed with the glass design in `frontend/src/app.css` (accent `#A4DDF5`, dark mode follows the system setting). New UI elements come from shadcn-svelte first: `cd frontend && npx shadcn-svelte add <component>` (see `components.json`), then adjust the glass classes if needed. The generated imports use the `#lib` alias. App-specific compositions built on those components (sidebar navigation, reminder banner, module icons, `ConfirmDialog` for destructive actions) live in `frontend/src/lib/components/app`. The glass look comes from the `glass-panel`, `glass-chrome`, `glass-inset`, `glass-control` and `glass-dialog` utility classes and the `--glass-*` tokens in `app.css`; the `markdown` class styles rendered chat Markdown.

The frontend uses a shared typed `openapi-fetch` client for browser and server API requests; its schema types come from `frontend/src/lib/api/schema.d.ts`. After changing backend API models, run `./scripts/api-client.sh` to regenerate `frontend/openapi.json` (exported from the backend) and `frontend/src/lib/api/schema.d.ts` (types generated from it) and commit both. `./scripts/api-client.sh check` regenerates them and fails if they differ from the committed files; CI runs it.

The backend tests create a scratch database named `<POSTGRES_DB>_test` and never touch the data database. They need the Postgres role in `DATABASE_OWNER_URL` to be allowed to create databases and roles (the bundled `db` service qualifies).

`BACKEND_INSTALL_DEV=false` in `.env` builds the backend image without pytest.

Backend dependencies are pinned with hashes in `backend/requirements.lock` (runtime) and `backend/requirements-dev.lock` (runtime plus tests); the image and CI install exactly those. After changing `backend/pyproject.toml`, run `./scripts/update-python-lock.sh` (needs Docker), review the diff and commit the lock files with the change.

## License
By submitting a contribution you agree it may be distributed under the [MIT License](LICENSE).
