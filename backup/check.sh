#!/bin/bash
# Checks when backup.sh makes a copy and which ones it deletes, without a database. CI runs it.
set -euo pipefail
BACKUPS=$(mktemp -d)
BACKUP_DAYS=3
source "$(dirname "$0")/backup.sh"

fail() { echo "FAILED: $*"; exit 1; }
only() {
    rm -f "${BACKUPS:?}"/*.dump
    for name in "$@"; do touch "$BACKUPS/$name.dump"; done
}
ago() { date -u -d "-$1 days" +"$NAME"; }

only
is_due 2026-12-28T12-00-00 || fail "the first copy is due at once"
only 2026-12-28T09-59-59
is_due 2026-12-28T10-00-00 || fail "one is due at 10:00"
only 2026-12-28T10-00-01
! is_due 2026-12-29T09-59-59 || fail "none is due before the next 10:00"
is_due 2027-01-01T03-00-00 || fail "one is due after days of sleep"

only "$(ago 5)" "$(ago 4)" "$(ago 2)" "$(ago 1)" "$(ago 0)"
kept=$(copies | tail -3)
drop_old
[[ $(copies) == "$kept" ]] || fail "deletes what is older than three days"
only "$(ago 32)" "$(ago 31)" "$(ago 30)" "$(ago 1)"
kept=$(copies | tail -3)
drop_old
[[ $(copies) == "$kept" ]] || fail "never leaves fewer than three"

only "$(ago 1)"
is_healthy || fail "healthy after a copy yesterday"
only "$(ago 3)"
! is_healthy || fail "unhealthy after three days without one"
DAYS=0
is_healthy || fail "healthy when turned off"
echo "all as expected"
