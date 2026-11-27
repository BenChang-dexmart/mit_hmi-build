#!/usr/bin/env bash
# Refuse a build whose code commits have no review verdict in the local ledger .audit/verdicts.tsv (main
# checkout; scripts/record_verdict.sh writes it). Checks the repository the caller is in, at HEAD:
#   bash scripts/check_reviewed.sh [--allow-unreviewed]
# Every non-merge commit in origin/master..HEAD that changes src/, scripts/ or packaging/ needs a reviewer
# PASS or PASS+NOTES on itself or on a later commit of the same branch (its first-parent line) that is still
# in the range. A FAIL from any reviewer on the newest code commit of a branch, or on a later commit of that
# branch, blocks too. Exit 1 lists each commit; --allow-unreviewed prints the list and goes on.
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

fails=()
if [ -f "$ledger" ]; then
    n=0
    while IFS=$'\t' read -r sha kind result _date first; do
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
if [ ${#uncovered[@]} -eq 0 ] && [ ${#fails[@]} -eq 0 ]; then
    echo "check_reviewed: all ${#code[@]} code commits in $base..HEAD are reviewed"
    exit 0
fi
{
    if [ ${#uncovered[@]} -gt 0 ]; then
        echo "check_reviewed: ${#uncovered[@]} of ${#code[@]} code commits in $base..HEAD have no reviewer PASS:"
        for c in "${uncovered[@]}"; do git log -1 --format='  %h %s' "$c"; done
    fi
    if [ ${#fails[@]} -gt 0 ]; then
        echo "check_reviewed: a FAIL names the newest code commit of a branch:"
        printf '  %s\n' "${fails[@]}"
    fi
    echo "ledger: $ledger (add verdicts with scripts/record_verdict.sh)"
} >&2
if [ "$allow" = 1 ]; then
    echo "!!! WARNING: --allow-unreviewed: building with the commits above unreviewed !!!" >&2
    exit 0
fi
exit 1
