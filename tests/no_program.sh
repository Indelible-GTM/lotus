#!/bin/sh
# What `claude` and `codex` are in the tests (_env.py): a test that gets here forgot to stub something.
echo "a test tried to run the real program: $*" >&2
[ -z "$LOTUS_TEST_REACHED" ] || echo "$*" >> "$LOTUS_TEST_REACHED"   # set it to a file to see which do
exit 1
