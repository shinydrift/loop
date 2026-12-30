#!/bin/sh
# Node reserves far more memory than it uses, which the usual limit for a process forbids.
ulimit -S -v "$(ulimit -H -v)"
exec /opt/node --max-old-space-size=512 "$@"
