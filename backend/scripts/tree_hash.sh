#!/bin/sh
# Prints one hash of the backend files `make test` mounts into the test container
# (backend/app, backend/tests, backend/alembic, backend/pyproject.toml,
# backend/alembic.ini) as they are on disk. tests/tree_hash.py computes the same hash
# inside the container; the tests refuse to run when the two differ (the container is
# not running this working tree).
#
# Definition: every regular file (not a symlink) in those folders except __pycache__/
# and *.pyc, plus the two files, sorted by path (byte order); for each, the line
# "<git blob sha1 of its raw bytes> <path relative to backend/>"; the hash is the git blob
# sha1 of those lines. Files git ignores are included: the container sees them too. Needs
# git (only for hash-object; no repository required) and find/sort/sed/paste (Git for
# Windows ships them; run under its sh).
set -eu
# git hash-object --stdin-paths reads paths from the repository root (or the current
# folder outside one), so work from backend/'s parent.
cd "$(dirname "$0")/../.."
FIND=/usr/bin/find # not Windows' find.exe
[ -x "$FIND" ] || FIND=find
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
{
    "$FIND" backend/app backend/tests backend/alembic -type f \
        ! -path '*/__pycache__/*' ! -name '*.pyc'
    printf '%s\n' backend/pyproject.toml backend/alembic.ini
} | LC_ALL=C sort > "$tmp/files"
git hash-object --no-filters --stdin-paths < "$tmp/files" > "$tmp/blobs"
sed 's#^backend/##' "$tmp/files" > "$tmp/names"
paste -d ' ' "$tmp/blobs" "$tmp/names" | git hash-object --no-filters --stdin
