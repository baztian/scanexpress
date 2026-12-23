#!/bin/sh
# Preserve an explicit scanner target; otherwise use the scanbd action name.
case "${SCANBD_TARGET:-}" in
    *[![:space:]]*) ;;
    *) SCANBD_TARGET=${SCANBD_ACTION:-} ;;
esac
export SCANBD_TARGET

exec /usr/bin/python3 "$(dirname "$0")/scanbd_event_adapter.py"
