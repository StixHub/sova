#!/bin/sh
# Double-click on macOS, or use ./sova from a terminal.
cd -P "$(dirname "$0")" || exit 1
exec ./sova start
