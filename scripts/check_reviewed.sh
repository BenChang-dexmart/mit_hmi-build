#!/usr/bin/env bash
# Refuse a build whose code commits have no review verdict in the local ledger .audit/verdicts.tsv (main
# checkout; scripts/record_verdict.sh writes it). Checks the repository the caller is in, at HEAD:
#   bash scripts/check_reviewed.sh [--allow-unreviewed]
# Every code commit in origin/master..HEAD needs a reviewer PASS or PASS+NOTES on itself or on a later
# commit of the same branch (its first-parent line) that is still in the range. A code commit is a
# non-merge commit that changes src/, scripts/, packaging/ or requirements*.txt, or a merge that under
# those paths differs from the merge git makes on its own. A FAIL from any reviewer on any commit in the
# range blocks too, unless a `reviewer` PASS recorded after it names a later commit of the failed commit's
# own first-parent line. Uncommitted changes to those paths block. A code commit made after the slop rule
# (user 2026-11-27 15:00 +0800, committer date) also needs a `deslop` PASS or PASS+NOTES (/deslop and
# /no-comments ran) on itself or a later commit of its line.
# Exit 1 lists each one; --allow-unreviewed prints the list and goes on. Exit 2 when a git command fails.
set -euo pipefail
g() {
    git "$@" || {
        echo "check_reviewed: git $* failed (exit $?)" >&2
        exit 2
    }
}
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
# A failure inside $(g ...) exits only the subshell, so each one is an assignment that set -e stops on.
top=$(g rev-parse --show-toplevel)
cd -- "$top" # the pathspecs below are relative to the top
base=origin/master
common=$(g rev-parse --path-format=absolute --git-common-dir)
ledger="$(dirname -- "$common")/.audit/verdicts.tsv"
git rev-parse --verify --quiet "$base^{commit}" >/dev/null || {
    echo "check_reviewed: no $base in this repository" >&2
    exit 2
}

# requirements*.txt go into the Windows exe (build_windows_exe_wine.sh); the glob is a pathspec for git.
paths=(src scripts packaging 'requirements*.txt')
declare -A in_range=() covered=() slop_done=() cleared=() passed=()
slop_rule=$(date -d '2026-11-27T15:00:00+08:00' +%s)
range=$(g rev-list "$base..HEAD")
for c in $range; do in_range[$c]=1; done
# --full-history: without it a side branch whose merge leaves these paths as they were is skipped.
listed=$(g rev-list --no-merges --full-history "$base..HEAD" -- "${paths[@]}")
code=($listed)
# A two-parent merge is code when it differs from the merge git would make on its own (remerge-diff):
# a conflict resolved by hand or by taking one side, a side's change dropped, a file added in the merge.
# --cc hides a file the merge took whole from one parent. remerge-diff handles only two-parent merges
# (git-log(1)), so an octopus that differs under these paths from any of its parents counts as code.
merges=$(g rev-list --merges "$base..HEAD")
for m in $merges; do
    parent_list=$(g show -s --format=%P "$m")
    read -r -a parents <<<"$parent_list"
    if [ ${#parents[@]} -gt 2 ]; then
        for p in "${parents[@]}"; do
            rc=0
            git diff --quiet --no-ext-diff --no-textconv "$p" "$m" -- "${paths[@]}" || rc=$?
            [ $rc -le 1 ] || {
                echo "check_reviewed: git diff failed (exit $rc)" >&2
                exit 2
            }
            [ $rc = 0 ] || {
                code+=("$m")
                break
            }
        done
        continue
    fi
    remerge=$(g -c log.showSignature=false show --no-ext-diff --no-textconv --no-color --no-notes --remerge-diff \
        --format= "$m" -- "${paths[@]}")
    [ -z "$remerge" ] || code+=("$m")
done
line_of() { g rev-list --first-parent "$base..$1"; }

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
        reviewer/PASS | reviewer/PASS+NOTES | codex/PASS | codex/PASS+NOTES)
            # The same PASS written again (a retry, a race, a hand edit) is not a new review.
            [ -z "${passed[$sha$'\t'$first]:-}" ] || continue
            passed[$sha$'\t'$first]=1
            line=$(line_of "$sha")
            for a in $line; do covered[$a]=1; done
            # The rest of the line lies before this PASS: it answers their FAILs recorded before it
            # (the ledger only grows, so the line number orders verdicts).
            for a in $(tail -n +2 <<<"$line"); do cleared[$a]=$n; done
            ;;
        deslop/PASS | deslop/PASS+NOTES)
            line=$(line_of "$sha")
            for a in $line; do slop_done[$a]=1; done
            ;;
        */FAIL) failed+=("$n $sha"$'\t'"$first") ;;
        esac
    done <"$ledger"
fi
for entry in ${failed[@]+"${failed[@]}"}; do
    at=${entry%% *} sha=${entry#* } sha=${sha%%$'\t'*}
    [ "${cleared[$sha]:-0}" -gt "$at" ] || fails+=("${entry#*$'\t'}")
done

uncovered=() unslopped=()
for c in "${code[@]}"; do
    [ -n "${covered[$c]:-}" ] || uncovered+=("$c")
    committed=$(g log -1 --format=%ct "$c")
    [ -n "${slop_done[$c]:-}" ] || [ "$committed" -lt "$slop_rule" ] || unslopped+=("$c")
done
dirty=$(g status --porcelain --untracked-files=all -- "${paths[@]}")
if [ ${#uncovered[@]} -eq 0 ] && [ ${#unslopped[@]} -eq 0 ] && [ ${#fails[@]} -eq 0 ] && [ -z "$dirty" ]; then
    echo "check_reviewed: all ${#code[@]} code commits in $base..HEAD are reviewed"
    exit 0
fi
{
    if [ ${#uncovered[@]} -gt 0 ]; then
        echo "check_reviewed: ${#uncovered[@]} of ${#code[@]} code commits in $base..HEAD have no reviewer PASS:"
        for c in "${uncovered[@]}"; do g log -1 --format='  %h %s' "$c"; done
    fi
    if [ ${#unslopped[@]} -gt 0 ]; then
        echo "check_reviewed: ${#unslopped[@]} code commits have no deslop PASS (run /deslop and /no-comments):"
        for c in "${unslopped[@]}"; do g log -1 --format='  %h %s' "$c"; done
    fi
    if [ ${#fails[@]} -gt 0 ]; then
        echo "check_reviewed: a FAIL that no later reviewer PASS answers:"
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
