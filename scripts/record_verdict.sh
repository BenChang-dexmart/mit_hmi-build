#!/usr/bin/env bash
# Append one review verdict to the local ledger .audit/verdicts.tsv in the main checkout, which
# scripts/check_reviewed.sh reads before a build. Run it in the repository (any worktree) after each review:
#   bash scripts/record_verdict.sh <sha> <reviewer|codex|gemini|deslop> '<first line of the verdict>'
#   bash scripts/record_verdict.sh --date 2026-11-26 <sha> <kind> '<first line>'   # a verdict given earlier
# A deslop line reads 'deslop+no-comments (head <sha7>): PASS', after both ran on that head.
# The first line names the kind and `head <sha7>` and ends in ': PASS', ': PASS+NOTES' or ': FAIL', as the PR comments do.
set -euo pipefail
die() {
    echo "record_verdict: $*" >&2
    exit 1
}
date=$(date -u +%F)
if [ "${1:-}" = --date ]; then
    date=${2:?--date needs YYYY-MM-DD}
    shift 2
    [[ $date =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die "date must be YYYY-MM-DD: $date"
fi
[ $# -eq 3 ] || die "usage: record_verdict.sh [--date YYYY-MM-DD] <sha> <reviewer|codex|gemini|deslop> <first line>"
ref=$1 kind=$2 line=$3
sha=$(git rev-parse --verify --quiet "$ref^{commit}") || die "not a commit: $ref"
case $kind in
reviewer | codex | gemini | deslop) ;;
*) die "kind must be reviewer, codex, gemini or deslop: $kind" ;;
esac
case $line in
*$'\t'* | *$'\n'* | *$'\r'*) die "the first line must not hold a tab, a newline or a carriage return" ;;
esac
shopt -s nocasematch
[[ $line == *"$kind"* ]] || die "the first line does not name $kind: $line"
shopt -u nocasematch
# The result is the text after the last colon, so a line that only mentions FAIL is not a verdict.
result=${line##*[:：]}
result=${result#"${result%%[![:space:]]*}"}
result=${result%"${result##*[![:space:]]}"}
case $result in
PASS | PASS+NOTES | FAIL) ;;
*) die "the first line must end in PASS, PASS+NOTES or FAIL: $line" ;;
esac
case ${line%[:：]*} in
*PASS* | *FAIL*) die "PASS or FAIL before the last colon makes the result ambiguous: $line" ;;
esac
[[ $line =~ head\ ([0-9a-f]{7,40})([^0-9A-Za-z]|$) ]] || die "the first line names no 'head <sha7>': $line"
[[ $sha == "${BASH_REMATCH[1]}"* ]] || die "the first line names head ${BASH_REMATCH[1]}, not $ref ($sha)"

ledger="$(dirname -- "$(git rev-parse --path-format=absolute --git-common-dir)")/.audit/verdicts.tsv"
mkdir -p -- "$(dirname -- "$ledger")"
# A PASS already in the ledger is a retry, not a new review, so it must not clear a FAIL recorded since.
# A FAIL repeated after a PASS still blocks, so only a repeat of the last line is skipped.
if [ -f "$ledger" ]; then
    if [ "$result" = FAIL ]; then seen=$(tail -n 1 -- "$ledger"); else seen=$(<"$ledger"); fi
    # Not grep -q in a pipe: it quits at the first match, and cut's SIGPIPE fails the test under pipefail.
    if grep -qxF -- "$sha"$'\t'"$kind"$'\t'"$line" < <(cut -f1,2,5 <<<"$seen"); then
        echo "already in $ledger: ${sha:0:7} $kind $result"
        exit 0
    fi
fi
printf '%s\t%s\t%s\t%s\t%s\n' "$sha" "$kind" "$result" "$date" "$line" >>"$ledger"
echo "recorded in $ledger: ${sha:0:7} $kind $result"
