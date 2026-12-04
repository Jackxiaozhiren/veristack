#!/bin/sh
set -eu
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/verifiable-ds-guardrails" && pwd)
for target in "$HOME/.claude/skills" "$HOME/.cursor/skills"; do
  mkdir -p "$target/verifiable-ds-guardrails"
  cp -R "$SRC/." "$target/verifiable-ds-guardrails/"
  printf 'installed %s\n' "$target/verifiable-ds-guardrails"
done
