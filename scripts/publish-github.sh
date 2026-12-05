#!/usr/bin/env bash
# Publish the current GitLab main to the public GitHub remote.
#
# The GitHub repo carries a separate, cleaned history (root 55c3577, no common base with
# the private history on GitLab). So we never push private commits there. Instead we make
# ONE new commit whose tree is exactly origin/main's tree and whose parent is github/main,
# and push it as a fast-forward. No force-push, ever: if github/main is not an ancestor of
# the new commit, git refuses and so do we.
#
# Pushing to github main triggers .github/workflows/build-edge-artifact.yml, which rebuilds,
# signs and republishes the edge-latest release.
#
# Usage: scripts/publish-github.sh            # dry run: builds the commit, prints it, pushes nothing
#        scripts/publish-github.sh --push     # also pushes it to github main
set -euo pipefail

PUSH=0
[[ "${1:-}" == "--push" ]] && PUSH=1
[[ $# -gt 1 || ( $# -eq 1 && $PUSH -eq 0 ) ]] && { echo "usage: $0 [--push]" >&2; exit 2; }

PRIVATE="${PRIVATE_REMOTE:-origin}"
PUBLIC="${PUBLIC_REMOTE:-github}"
die() { echo "publish-github: $*" >&2; exit 1; }

cd "$(git rev-parse --show-toplevel)"
git fetch -q "$PRIVATE" main
git fetch -q "$PUBLIC" main

SRC="$(git rev-parse "$PRIVATE/main")"
BASE="$(git rev-parse "$PUBLIC/main")"
TREE="$(git rev-parse "$SRC^{tree}")"

# Publish only what is already on GitLab main, so the public tree always has a private twin.
[[ "$(git rev-parse HEAD)" == "$SRC" ]] || die "HEAD is not $PRIVATE/main ($SRC); push to $PRIVATE first"
[[ -z "$(git status --porcelain)" ]] || die "working tree is dirty"

if [[ "$(git rev-parse "$BASE^{tree}")" == "$TREE" ]]; then
  echo "publish-github: $PUBLIC/main already has tree $TREE; nothing to publish"
  exit 0
fi

# The public tree must not leak local paths or key-shaped strings.
if git grep -nIE '/Users/[A-Za-z]|/home/[a-z]+/|sk-or-v1-[A-Za-z0-9]{20,}' "$SRC" -- . ':!scripts/publish-github.sh'; then
  die "tree contains a home path or key-shaped string (above); refusing"
fi

SUBJECT="$(git log -1 --format=%s "$SRC")"
NEW="$(git commit-tree "$TREE" -p "$BASE" -m "publish: ${SRC:0:7} ${SUBJECT}

Tree of private main ${SRC}, squashed onto the public history.")"

git merge-base --is-ancestor "$BASE" "$NEW" || die "internal: $NEW does not descend from $BASE"
[[ "$(git rev-parse "$NEW^{tree}")" == "$TREE" ]] || die "internal: tree mismatch"
git branch -f public-main "$NEW" >/dev/null

echo "publish-github: $NEW (parent ${BASE:0:7}, tree = ${SRC:0:7})"
if [[ $PUSH -eq 1 ]]; then
  git push "$PUBLIC" "$NEW:refs/heads/main"   # plain push: fast-forward or fail
  echo "publish-github: pushed. Watch: gh run list -R marchdown/free-llm-harness -L 3"
else
  echo "publish-github: dry run; re-run with --push to publish"
fi
