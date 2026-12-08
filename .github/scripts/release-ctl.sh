#!/usr/bin/env bash
# Drive the GitHub Release for a tag: create a draft, attach assets, publish.
# Used by .github/workflows/release.yml (needs the `gh` CLI and GH_TOKEN /
# GH_REPO in the environment).
#
#   release-ctl.sh draft   TAG            create the DRAFT release if it is missing
#   release-ctl.sh upload  TAG FILE...    attach assets to the release (--clobber)
#   release-ctl.sh publish TAG            check every expected asset is attached,
#                                         then publish (draft -> public)
#
# Pre-releases: a TAG containing '-' (v0.6.0-rc1, v0.6.0-beta.2, ...) is
# flagged --prerelease and --latest=false, so it never becomes "Latest" and
# the Flathub external-data-checker (which follows releases/latest) ignores it.
# A plain vX.Y.Z tag keeps GitHub's default "Latest" behaviour.
#
# Every subcommand is safe to re-run ("Re-run failed jobs"):
#   draft   leaves an existing release (draft or published) untouched;
#   upload  overwrites same-named assets;
#   publish is a no-op edit when the release is already public.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

# Assets every release must carry before it is published: one of each kind per
# architecture (x86_64 + aarch64). Matched by suffix so pre-release package
# names (nfpm rewrites 0.6.0-rc1 to 0.6.0~rc1) do not matter.
EXPECTED_PATTERNS=('\.AppImage$' '\.AppImage\.zsync$' '\.deb$' '\.rpm$')
EXPECTED_PER_KIND=2

usage() {
  echo "usage: release-ctl.sh draft TAG | upload TAG FILE... | publish TAG" >&2
  exit 2
}

[ "$#" -ge 2 ] || usage
cmd="$1"
tag="$2"
shift 2

prerelease=false
[[ "$tag" == *-* ]] && prerelease=true

case "$cmd" in
  draft)
    if gh release view "$tag" >/dev/null 2>&1; then
      state="$(gh release view "$tag" --json isDraft --jq 'if .isDraft then "draft" else "published" end')"
      echo "==> release ${tag} already exists (${state}); leaving it as is"
      exit 0
    fi
    notes_file="$(mktemp)"
    trap 'rm -f "$notes_file"' EXIT
    python3 "${ROOT}/.github/scripts/release-notes-from-metainfo.py" >"$notes_file"
    flags=(--draft)
    if [ "$prerelease" = true ]; then
      flags+=(--prerelease --latest=false)
      echo "==> ${tag} contains '-': creating a pre-release (never Latest)"
    fi
    echo "==> creating draft release ${tag}"
    gh release create "$tag" "${flags[@]}" \
      --title "Ready2Rip ${tag#v}" \
      --notes-file "$notes_file" \
      --target "${GITHUB_SHA:?GITHUB_SHA is required}"
    ;;

  upload)
    [ "$#" -ge 1 ] || usage
    for f in "$@"; do
      [ -f "$f" ] || { echo "error: asset not found: $f" >&2; exit 1; }
    done
    echo "==> uploading $# asset(s) to ${tag}"
    gh release upload "$tag" "$@" --clobber
    ;;

  publish)
    names="$(gh release view "$tag" --json assets --jq '.assets[].name')"
    echo "==> assets on ${tag}:"
    printf '%s\n' "$names" | sed 's/^/    /'
    missing=0
    for pattern in "${EXPECTED_PATTERNS[@]}"; do
      count="$(grep -c -E -- "$pattern" <<<"$names" || true)"
      if [ "$count" -lt "$EXPECTED_PER_KIND" ]; then
        echo "error: expected at least ${EXPECTED_PER_KIND} assets matching /${pattern}/, found ${count}" >&2
        missing=1
      fi
    done
    [ "$missing" -eq 0 ] || exit 1
    flags=(--draft=false)
    if [ "$prerelease" = true ]; then
      flags+=(--prerelease --latest=false)
      echo "==> publishing ${tag} as a pre-release (not Latest)"
    else
      flags+=(--prerelease=false)
      echo "==> publishing ${tag}"
    fi
    gh release edit "$tag" "${flags[@]}"
    gh release view "$tag" --json url,isDraft,isPrerelease,assets \
      --jq '{url, isDraft, isPrerelease, assets: (.assets | length)}'
    ;;

  *) usage ;;
esac
