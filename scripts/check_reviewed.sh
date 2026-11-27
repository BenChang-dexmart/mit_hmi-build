#!/usr/bin/env bash
# Refuse a build whose code commits have no review verdict in the local ledger .audit/verdicts.tsv (main
# checkout; scripts/record_verdict.sh writes it). Checks the repository the caller is in, at HEAD:
#   bash scripts/check_reviewed.sh [--allow-unreviewed]
# Every code commit in origin/master..HEAD needs a reviewer PASS or PASS+NOTES on itself or on a later
# commit of the same branch (its first-parent line) that is still in the range. A code commit is a
# non-merge commit that changes src/, scripts/, packaging/ or requirements*.txt, or a merge that under
# those paths differs from the merge git makes on its own. A FAIL from any reviewer on HEAD, on the newest
# code commit of a branch, or on a later commit of that branch, blocks too, unless a `reviewer` PASS
# recorded after it names a later commit of the failed commit's own first-parent line. Uncommitted changes
# to those paths block. A code commit made after the slop rule (user 2026-11-27 15:00 +0800, committer
# date) also needs a `deslop` PASS or PASS+NOTES (/deslop and /no-comments ran) on itself or a later commit of its line.
# Exit 1 lists each one; --allow-unreviewed prints the list and goes on.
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

# requirements*.txt go into the Windows exe (build_windows_exe_wine.sh); the glob is a pathspec for git.
paths=(src scripts packaging 'requirements*.txt')
declare -A in_range=() covered=() slop_done=() cleared=() is_head=()
slop_rule=$(date -d '2026-11-27T15:00:00+08:00' +%s)
for c in $(git rev-list "$base..HEAD"); do in_range[$c]=1; done
# --full-history: without it a side branch whose merge leaves these paths as they were is skipped.
mapfile -t code < <(git rev-list --no-merges --full-history "$base..HEAD" -- "${paths[@]}")
# A two-parent merge is code when it differs from the merge git would make on its own (remerge-diff):
# a conflict resolved by hand or by taking one side, a side's change dropped, a file added in the merge.
# --cc misses the ones that keep a parent's whole file. git skips remerge-diff for an octopus merge, so
# one that changes these paths against its first parent counts as code.
for m in $(git rev-list --merges "$base..HEAD"); do
    parents=$(git rev-list --parents -n 1 "$m" | wc -w)
    if [ "$parents" -gt 3 ]; then
        git diff --quiet "$m^1" "$m" -- "${paths[@]}" || code+=("$m")
    elif [ -n "$(git -c log.showSignature=false show --no-ext-diff --no-color --no-notes --remerge-diff \
        --format= "$m" -- "${paths[@]}")" ]; then
        code+=("$m")
    fi
done
for c in "${code[@]}"; do is_head[$c]=1; done
line_of() { git rev-list --first-parent "$base..$1"; }
for c in "${code[@]}"; do
    for a in $(line_of "$c" | tail -n +2); do unset "is_head[$a]"; done
done
# HEAD itself is the build, even when it is a merge (the candidate's merges resolve conflicts too).
is_head[$(git rev-parse HEAD)]=1

failed=() fails=()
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
            first_pass=1
            for a in $(line_of "$sha"); do
                covered[$a]=1
                # The rest of the line lies before this PASS: it answers their FAILs recorded before it
                # (the ledger only grows, so the line number orders verdicts).
                [ -n "$first_pass" ] || cleared[$a]=$n
                first_pass=
            done
            ;;
        deslop/PASS | deslop/PASS+NOTES) for a in $(line_of "$sha"); do slop_done[$a]=1; done ;;
        */FAIL) failed+=("$n $sha"$'\t'"$first") ;;
        esac
    done <"$ledger"
fi
for entry in ${failed[@]+"${failed[@]}"}; do
    at=${entry%% *} sha=${entry#* } sha=${sha%%$'\t'*}
    [ "${cleared[$sha]:-0}" -le "$at" ] || continue
    for a in $(line_of "$sha"); do
        if [ -n "${is_head[$a]:-}" ]; then
            fails+=("${entry#*$'\t'}")
            break
        fi
    done
done

uncovered=() unslopped=()
for c in "${code[@]}"; do
    [ -n "${covered[$c]:-}" ] || uncovered+=("$c")
    [ -n "${slop_done[$c]:-}" ] || [ "$(git log -1 --format=%ct "$c")" -lt "$slop_rule" ] || unslopped+=("$c")
done
# A build takes the working tree, so changes not yet committed are unreviewed too.
dirty=$(git status --porcelain -- "${paths[@]}")
if [ ${#uncovered[@]} -eq 0 ] && [ ${#unslopped[@]} -eq 0 ] && [ ${#fails[@]} -eq 0 ] && [ -z "$dirty" ]; then
    echo "check_reviewed: all ${#code[@]} code commits in $base..HEAD are reviewed"
    exit 0
fi
{
    if [ ${#uncovered[@]} -gt 0 ]; then
        echo "check_reviewed: ${#uncovered[@]} of ${#code[@]} code commits in $base..HEAD have no reviewer PASS:"
        for c in "${uncovered[@]}"; do git log -1 --format='  %h %s' "$c"; done
    fi
    if [ ${#unslopped[@]} -gt 0 ]; then
        echo "check_reviewed: ${#unslopped[@]} code commits have no deslop PASS (run /deslop and /no-comments):"
        for c in "${unslopped[@]}"; do git log -1 --format='  %h %s' "$c"; done
    fi
    if [ ${#fails[@]} -gt 0 ]; then
        echo "check_reviewed: a FAIL names HEAD or the newest code commit of a branch:"
        printf '  %s\n' "${fails[@]}"
    fi
    if [ -n "$dirty" ]; then
        echo "check_reviewed: uncommitted changes under src/, scripts/, packaging/ or requirements*.txt:"
        printf '%s\n' "$dirty" | sed 's/^/  /'
    fi
    echo "ledger: $ledger (add verdicts with scripts/record_verdict.sh)"
} >&2
if [ "$allow" = 1 ]; then
    echo "!!! WARNING: --allow-unreviewed: building with the commits above unreviewed !!!" >&2
    exit 0
fi
exit 1
