#!/bin/sh

set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
env_file="$repo_root/.env"
example_file="$repo_root/.env.example"

if [ -f "$env_file" ]; then
    if grep -Eq '^SECRET_ENCRYPTION_KEY=[^[:space:]]+' "$env_file"; then
        printf '%s\n' "Found .env with SECRET_ENCRYPTION_KEY; leaving it unchanged."
        exit 0
    fi

    if ! command -v openssl >/dev/null 2>&1; then
        printf '%s\n' "OpenSSL is required to add SECRET_ENCRYPTION_KEY to .env." >&2
        exit 1
    fi

    secret_encryption_key=$(openssl rand -base64 32)
    printf '\nSECRET_ENCRYPTION_KEY=%s\n' "$secret_encryption_key" >> "$env_file"
    printf '%s\n' "Added SECRET_ENCRYPTION_KEY to existing .env."
    exit 0
fi

if ! command -v openssl >/dev/null 2>&1; then
    printf '%s\n' "OpenSSL is required to generate local secrets." >&2
    exit 1
fi

if [ ! -f "$example_file" ]; then
    printf '%s\n' ".env.example is missing." >&2
    exit 1
fi

secret_key=$(openssl rand -hex 32)
secret_encryption_key=$(openssl rand -base64 32)
db_password=$(openssl rand -hex 32)
app_db_password=$(openssl rand -hex 32)
temporary_file=$(mktemp "$repo_root/.env.XXXXXX")
trap 'rm -f "$temporary_file"' EXIT HUP INT TERM

umask 077
sed \
    -e "s|^SECRET_KEY=.*|SECRET_KEY=$secret_key|" \
    -e "s|^SECRET_ENCRYPTION_KEY=.*|SECRET_ENCRYPTION_KEY=$secret_encryption_key|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$db_password|" \
    -e "s|^APP_DB_PASSWORD=.*|APP_DB_PASSWORD=$app_db_password|" \
    "$example_file" > "$temporary_file"
chmod 600 "$temporary_file"
mv "$temporary_file" "$env_file"
trap - EXIT HUP INT TERM

printf '%s\n' "Created .env with fresh secrets (mode 600). Set OPENAI_API_KEY in .env before using the assistant."
