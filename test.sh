#!/usr/bin/env bash
# Unit and CLI tests run in-process in test.py; this script adds a smoke
# test of the real stdin/stdout pipeline.

set -euo pipefail
cd "$(dirname "$0")"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

python3 ./test.py

tar -C test_assets -c database.sql package.json uploads/test.jpg | ./wpressarc -f > "$tmp/t.wpress"
expected="database.sql package.json uploads/ uploads/test.jpg"

# Seekable stdin (redirected from a file).
files="$(./wpressarc -t < "$tmp/t.wpress" | tar -t | sort | xargs echo)"
test "$files" = "$expected"

# Non-seekable stdin (a real pipe).
# shellcheck disable=SC2002
files="$(cat "$tmp/t.wpress" | ./wpressarc -t | tar -t | sort | xargs echo)"
test "$files" = "$expected"

echo 'Everything looks OK !!!'
