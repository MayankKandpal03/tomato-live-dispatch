#!/usr/bin/env bash
# ADDED: One local configuration for the quick start and CI.
set -euo pipefail
umask 077

if [[ ! -e .env ]]; then
    set -C
    db_password=$(openssl rand -hex 24)
    test_password=$(openssl rand -hex 24)
    jwt_secret=$(openssl rand -hex 32)
    webhook_secret=$(openssl rand -hex 24)
    cat > .env <<EOF
POSTGRES_PASSWORD=$db_password
POSTGRES_PORT=55432
REDIS_PORT=56379
DATABASE_URL=postgresql+asyncpg://tomato:$db_password@127.0.0.1:55432/tomato
REDIS_URL=redis://127.0.0.1:56379/0
TEST_DATABASE_URL=postgresql+asyncpg://tomato_test:$test_password@127.0.0.1:55432/tomato_test
TEST_REDIS_URL=redis://127.0.0.1:56379/15
JWT_SECRET=$jwt_secret
WEBHOOK_SECRET=$webhook_secret
EVAL_ENABLED=false
EOF
fi

# Never migrate an arbitrary URL from an existing file.
test_url=$(sed -n 's/^TEST_DATABASE_URL=//p' .env)
if [[ ! $test_url =~ ^postgresql\+asyncpg://tomato_test:([0-9a-f]+)@127\.0\.0\.1:([0-9]+)/tomato_test$ ]]; then
    echo "Expected a local tomato_test URL with a hex password in .env" >&2
    exit 1
fi
test_password=${BASH_REMATCH[1]}
port=${BASH_REMATCH[2]}
if ! grep -Eq "^DATABASE_URL=postgresql\+asyncpg://tomato:[0-9a-f]+@127\.0\.0\.1:$port/tomato$" .env; then
    echo "Expected a separate local tomato URL in .env" >&2
    exit 1
fi
docker compose up -d --wait postgres redis
if [[ $(docker compose port postgres 5432) != "127.0.0.1:$port" ]]; then
    echo "The test URL must use the local Compose PostgreSQL port" >&2
    exit 1
fi
docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U tomato -d tomato <<SQL
SELECT 'CREATE ROLE tomato_test LOGIN PASSWORD ''$test_password'''
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'tomato_test') \gexec
SELECT 'CREATE DATABASE tomato_test OWNER tomato_test'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'tomato_test') \gexec
SQL
DATABASE_URL="$test_url" uv run alembic upgrade head
