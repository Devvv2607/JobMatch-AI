#!/bin/sh
# Prints one hash of backend/app, backend/tests and backend/alembic as the files are on
# disk (raw bytes: no line-ending conversion), for `make test` to pass into the test
# container. tests/tree_hash.py computes the same hash inside the container; the tests
# refuse to run when they differ (the container is not running this working tree).
#
# Definition: for every file git does not ignore (tracked or untracked, not deleted),
# sorted by path, the line "<git blob sha1 of its bytes> <path relative to backend/>";
# the hash is the git blob sha1 of those lines. Needs only git and coreutils (Git for
# Windows ships both).
set -eu
# git hash-object --stdin-paths reads paths from the repository root, so work from there.
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
dirs="backend/app backend/tests backend/alembic"
# shellcheck disable=SC2086
git ls-files -co --exclude-standard -- $dirs | LC_ALL=C sort -u > "$tmp/all"
# shellcheck disable=SC2086
git ls-files -d -- $dirs | LC_ALL=C sort -u > "$tmp/deleted"
LC_ALL=C comm -23 "$tmp/all" "$tmp/deleted" > "$tmp/files"
git hash-object --no-filters --stdin-paths < "$tmp/files" > "$tmp/blobs"
sed 's#^backend/##' "$tmp/files" > "$tmp/names"
paste -d ' ' "$tmp/blobs" "$tmp/names" | git hash-object --no-filters --stdin
