#!/usr/bin/env sh
# Sets up on first use, then starts the app and opens it in the browser.
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || python3 -m venv .venv
if ! cmp -s requirements.txt .venv/requirements.installed; then
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
  cp requirements.txt .venv/requirements.installed
fi
[ -f .env ] || cp .env.example .env
exec .venv/bin/python -m pid_extract serve "$@"
