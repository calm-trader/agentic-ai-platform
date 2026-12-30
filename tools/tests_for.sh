#!/bin/bash
# tests_for.sh <base commit>, run in the root of the checkout: the test files for a change in src.
# Files that name a changed function or class, changed test files, and always the files that
# run whole apps: they reach every function without naming it.
set -eu
base=${1:?give the base commit}
git rev-parse --verify "$base^{commit}" >/dev/null
names=$(mktemp .test-names.XXXXXX)
trap 'rm -f "$names"' EXIT
git diff -U0 "$base" -- src |
    grep -oE '^(@@.*@@ .*|[-+] *(async )?(def|class) .*)' |
    grep -oE '(def|class) [A-Za-z_][A-Za-z0-9_]*' |
    awk '{print $2}' | sort -u |
    grep -vE '^(__init__|__post_init__|run|save|start|act|end|check|test|name|main)$' |
    awk 'length>4' > "$names"
{
    git diff --name-only "$base" -- tests
    git ls-files -o --exclude-standard tests
    if [ -s "$names" ]; then
        grep -lwFf "$names" tests/test_*.py || [ "$?" = 1 ]
    fi
    printf '%s\n' tests/test_{app_starters,supervisors,conformance_apps,conformance_stores,store_codec}.py
} | grep -E '/test_[^/]*\.py$' | sort -u | while read -r file; do
    if [ -f "$file" ]; then echo "$file"; fi
done
