#!/usr/bin/env bash
# Refuse a build whose code commits have no review verdict in the local ledger .audit/verdicts.tsv (main
# checkout; scripts/record_verdict.sh writes it). Checks the repository the caller is in, at HEAD:
#   bash scripts/check_reviewed.sh [--allow-unreviewed]
# Every non-merge commit in origin/master..HEAD that changes src/, scripts/ or packaging/ needs a reviewer
# PASS or PASS+NOTES on itself or on a later commit of the same branch (its first-parent line) that is still
# in the range. A FAIL from any reviewer on HEAD, on the newest code commit of a branch, or on a later commit
# of that branch, blocks too, and so do uncommitted changes to those paths. Exit 1 lists each one;
# --allow-unreviewed prints the list and goes on.
set -euo pipefail
allow=0
for arg; do
    case $arg in
    --allow-unreviewed) allow=1 ;;
    *)
        echo "usage: check_reviewed.sh [--allow-unreviewed]" >&2
        exit 2
        ;;
    esac
done
cd -- "$(git rev-parse --show-toplevel)" # the pathspecs below are relative to the top
base=origin/master
ledger="$(dirname -- "$(git rev-parse --path-format=absolute --git-common-dir)")/.audit/verdicts.tsv"
git rev-parse --verify --quiet "$base^{commit}" >/dev/null || {
    echo "check_reviewed: no $base in this repository" >&2
    exit 2
}

declare -A in_range=() covered=() is_head=()
for c in $(git rev-list "$base..HEAD"); do in_range[$c]=1; done
# --full-history: without it a side branch whose merge leaves these paths as they were is skipped.
mapfile -t code < <(git rev-list --no-merges --full-history "$base..HEAD" -- src scripts packaging)
for c in "${code[@]}"; do is_head[$c]=1; done
line_of() { git rev-list --first-parent "$base..$1"; }
for c in "${code[@]}"; do
    for a in $(line_of "$c" | tail -n +2); do unset "is_head[$a]"; done
done
# HEAD itself is the build, even when it is a merge (the candidate's merges resolve conflicts too).
is_head[$(git rev-parse HEAD)]=1

fails=()
if [ -f "$ledger" ]; then
    n=0
    while IFS=$'\t' read -r sha kind result _date first || [ -n "$sha" ]; do
        n=$((n + 1))
        [[ $sha =~ ^[0-9a-f]{40}$ ]] && [ -n "$first" ] || {
            echo "check_reviewed: $ledger line $n is not <sha> <kind> <result> <date> <first line>" >&2
            exit 2
        }
        [ -n "${in_range[$sha]:-}" ] || continue
        case $kind/$result in
        reviewer/PASS | reviewer/PASS+NOTES)
            for a in $(line_of "$sha"); do covered[$a]=1; done
            ;;
        */FAIL)
            for a in $(line_of "$sha"); do
                if [ -n "${is_head[$a]:-}" ]; then
                    fails+=("$first")
                    break
                fi
            done
            ;;
        esac
    done <"$ledger"
fi

uncovered=()
for c in "${code[@]}"; do [ -n "${covered[$c]:-}" ] || uncovered+=("$c"); done
# A build takes the working tree, so changes not yet committed are unreviewed too.
dirty=$(git status --porcelain -- src scripts packaging)
if [ ${#uncovered[@]} -eq 0 ] && [ ${#fails[@]} -eq 0 ] && [ -z "$dirty" ]; then
    echo "check_reviewed: all ${#code[@]} code commits in $base..HEAD are reviewed"
    exit 0
fi
{
    if [ ${#uncovered[@]} -gt 0 ]; then
        echo "check_reviewed: ${#uncovered[@]} of ${#code[@]} code commits in $base..HEAD have no reviewer PASS:"
        for c in "${uncovered[@]}"; do git log -1 --format='  %h %s' "$c"; done
    fi
    if [ ${#fails[@]} -gt 0 ]; then
        echo "check_reviewed: a FAIL names HEAD or the newest code commit of a branch:"
        printf '  %s\n' "${fails[@]}"
    fi
    if [ -n "$dirty" ]; then
        echo "check_reviewed: uncommitted changes under src/, scripts/ or packaging/:"
        printf '%s\n' "$dirty" | sed 's/^/  /'
    fi
    echo "ledger: $ledger (add verdicts with scripts/record_verdict.sh)"
} >&2
if [ "$allow" = 1 ]; then
    echo "!!! WARNING: --allow-unreviewed: building with the commits above unreviewed !!!" >&2
    exit 0
fi
exit 1
