#!/usr/bin/env bash
# Build the Ubuntu integration image and run the suite against live GitHub releases.
# Usage: GITHUB_TOKEN=$(gh auth token) tests/integration/run.sh [pytest args...]
set -euo pipefail

if [[ -z "${GITHUB_TOKEN:-}" ]]; then
    echo "GITHUB_TOKEN is required (GitHub allows 60 unauthenticated API calls per hour)." >&2
    echo "Example: GITHUB_TOKEN=\$(gh auth token) $0" >&2
    exit 2
fi

cd "$(dirname "$0")/../.."
image="${GITNEST_INTEGRATION_IMAGE:-gitnest-integration}"

# An explicit tar context keeps the build small and works with or without BuildKit.
tar --create --exclude=__pycache__ pyproject.toml README.md LICENSE src tests/integration \
    | docker build --platform linux/amd64 --file tests/integration/Dockerfile --tag "$image" -

# Each run starts from a fresh container: empty HOME, APP_DIR, and launcher directory.
# Pass a value-less -e so the token stays out of the process list.
exec docker run --rm --platform linux/amd64 -e GITHUB_TOKEN ${GITNEST_INTEGRATION_TTY:+-it} "$image" "$@"
