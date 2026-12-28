#!/bin/bash
# Backs up loop's database, in a container of its own next to Postgres.
#
# backup.sh                    once a day, for as long as it runs
# backup.sh now                once, right away
# backup.sh list               which copies there are, oldest first
# backup.sh restore [<copy>]   with loop stopped; without a copy, the newest
#
# A copy is one file, made by pg_dump while loop goes on. PGHOST, PGUSER, PGPASSWORD and PGDATABASE
# say which database.
set -uo pipefail
# Only the owner may read a copy. It holds what people wrote.
umask 077
# No "does not exist, skipping".
export PGOPTIONS="--client-min-messages=warning"

BACKUPS=${BACKUPS:-/backups}
DAYS=${BACKUP_DAYS:-7}
# In UTC, as for Loom's data. It is night in America then.
HOUR=10
# A backup must not take the last space on a disk that others need too.
ROOM=$((1024 ** 3))
# In this form, sorting by name is sorting by time.
NAME=%Y-%m-%dT%H-%M-%S

say() { echo "$*"; }

ask() { psql --dbname "${2:-postgres}" --no-psqlrc -qtAX -v ON_ERROR_STOP=1 -c "$1"; }

copies() {
    find "$BACKUPS" -maxdepth 1 -name '????-??-??T??-??-??.dump' -printf '%f\n' \
        | sed 's/\.dump$//' | sort
}

# One at a time. What an earlier one left half done is of no use.
lock() {
    exec 9> "$BACKUPS/.lock" || return 1
    flock --timeout 600 9 || { say "another backup is still running"; return 1; }
    rm -f "${BACKUPS:?}"/*.part
}

# Prints the name of the new copy.
back_up() {
    local name size free part
    size=$(ask "select pg_database_size('$PGDATABASE')") || return 1
    free=$(df --output=avail -B1 "$BACKUPS" | tail -1) || return 1
    if ((free - size < ROOM)); then
        say "the disk is nearly full" >&2
        return 1
    fi
    name=$(date -u +"$NAME")
    part=${BACKUPS:?}/$name.part
    # The second command reads all of the copy, so a damaged one does not count.
    if pg_dump --format custom --file "$part" && pg_restore --file /dev/null "$part" \
        && sync "$part" && mv "$part" "$BACKUPS/$name.dump"; then
        echo "$name"
    else
        rm -f "${BACKUPS:?}/$name.part"
        return 1
    fi
}

# Deletes what is older than DAYS, but always leaves that many copies. So none is lost only because
# the computer was off for a while.
drop_old() {
    local oldest name
    oldest=$(date -u -d "-$DAYS days" +"$NAME")
    copies | head -n "-$DAYS" | while read -r name; do
        if [[ $name < $oldest ]]; then rm -f "${BACKUPS:?}/$name.dump"; fi
    done
}

run() (
    lock || exit 1
    # Before loop has set up its tables, an empty copy would pass for the newest.
    if [[ $(ask "select to_regclass('runs') is not null" "$PGDATABASE") != t ]]; then
        say "could not back up: the database is out of reach or has no tables yet"
        exit 1
    fi
    if ! name=$(back_up); then
        say "could not back up"
        exit 1
    fi
    say "backed up as $name"
    if ((DAYS)); then drop_old; fi
)

# Whether there is no copy since the last time that it was HOUR. So a computer that was asleep then
# catches up, and what failed is tried again.
is_due() {
    local now=${1:-$(date -u +"$NAME")} last
    last=${now%T*}T$HOUR-00-00
    if [[ $last > $now ]]; then last=$(date -u -d "${now%T*} -1 day" +%Y-%m-%d)T$HOUR-00-00; fi
    [[ $(copies | tail -1) < $last ]]
}

is_healthy() {
    ((DAYS == 0)) || [[ $(copies | tail -1) > $(date -u -d "-2 days" +"$NAME") ]]
}

is_in_use() {
    local others
    for _ in 1 2 3 4 5; do
        others=$(ask "select count(*) from pg_stat_activity where datname = '$PGDATABASE'") \
            || return 0
        # Postgres's own health check looks in for a moment.
        if ((others == 0)); then return 1; fi
        sleep 1
    done
}

# The copy is unpacked next to the database, and takes its place only once all of it is there.
restore() (
    lock || exit 1
    name=${1:-$(copies | tail -1)}
    file=$BACKUPS/$name.dump
    if [[ -z $name || ! -f $file ]]; then
        say "Nothing was restored: there is no such copy. See \"list\"."
        exit 1
    fi
    if is_in_use; then
        say "Nothing was restored: loop still uses the database, or it is out of reach. Stop loop first."
        exit 1
    fi
    if ! { ask "drop database if exists loop_restoring" \
        && ask "create database loop_restoring template template0" \
        && pg_restore --exit-on-error --no-owner --dbname loop_restoring "$file"; }; then
        ask "drop database if exists loop_restoring"
        say "Nothing was restored: the copy could not be unpacked."
        exit 1
    fi
    # So that a wrong restore can be taken back. A second later, as copies are named by the second.
    sleep 1
    before=$(back_up) || before=
    old=loop_before_$(date -u +%Y%m%d%H%M%S)
    if ! ask "begin; alter database \"$PGDATABASE\" rename to $old;
        alter database loop_restoring rename to \"$PGDATABASE\"; commit"; then
        ask "drop database if exists loop_restoring"
        say "Nothing was restored: the databases could not be swapped."
        exit 1
    fi
    say "restored $name"
    if [[ $before ]]; then
        ask "drop database $old"
        say "What was there before is now the copy $before."
    else
        say "What was there before could not be copied. It is still in Postgres, as $old."
    fi
)

main() {
    if ! [[ $DAYS =~ ^(0|[1-9][0-9]{0,3})$ ]]; then
        say "LOOP_BACKUP_DAYS has to be a whole number, not \"$DAYS\""
        return 2
    fi
    case "${1:-}" in
        "")
            if ((DAYS == 0)); then
                say "no backups, as LOOP_BACKUP_DAYS is 0"
                exec sleep infinity
            fi
            say "backs up every day at $HOUR:00 UTC, keeps $DAYS days"
            while true; do
                # First, so that the tables are there when everything starts together.
                sleep 60
                if is_due && ! run; then
                    say "tries again in an hour"
                    sleep 3600
                fi
            done
            ;;
        now) run ;;
        list) copies ;;
        healthy) is_healthy ;;
        restore) restore "${2:-}" ;;
        *)
            sed -n '2,/^set/{/^#/s/^# \?//p}' "$0"
            return 2
            ;;
    esac
}

# check.sh only wants the parts.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
    exit
fi
