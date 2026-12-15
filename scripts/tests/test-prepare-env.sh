#!/bin/sh

set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT HUP INT TERM

mkdir -p "$test_dir/scripts"
cp "$repo_root/scripts/prepare-env.sh" "$test_dir/scripts/prepare-env.sh"
cp "$repo_root/.env.example" "$test_dir/.env.example"
printf 'SECRET_KEY=preserve-this-value\nAPP_PORT=18080' > "$test_dir/.env"
chmod 640 "$test_dir/.env"

output=$(cd "$test_dir" && sh scripts/prepare-env.sh)
key=$(sed -n 's/^SECRET_ENCRYPTION_KEY=//p' "$test_dir/.env")
[ -n "$key" ]
[ "$(stat -c '%a' "$test_dir/.env")" = 640 ]
[ "$(grep -c '^SECRET_ENCRYPTION_KEY=' "$test_dir/.env")" -eq 1 ]
grep -Fxq 'SECRET_KEY=preserve-this-value' "$test_dir/.env"
grep -Fxq 'APP_PORT=18080' "$test_dir/.env"
[ "$output" = 'Added SECRET_ENCRYPTION_KEY to existing .env.' ]
case "$output" in
    *"$key"*)
        printf '%s\n' 'prepare-env printed the encryption key.' >&2
        exit 1
        ;;
esac

cp "$test_dir/.env" "$test_dir/.env.before"
output=$(cd "$test_dir" && sh scripts/prepare-env.sh)
cmp -s "$test_dir/.env" "$test_dir/.env.before"
[ "$output" = 'Found .env with SECRET_ENCRYPTION_KEY; leaving it unchanged.' ]

printf '%s\n' 'prepare-env legacy .env upgrade checks passed.'
