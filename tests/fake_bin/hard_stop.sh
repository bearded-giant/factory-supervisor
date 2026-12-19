#!/bin/sh
[ -n "$FSUP_FAKE_LOG" ] && echo '{"prog": "hard_stop", "argv": []}' >> "$FSUP_FAKE_LOG"
echo "factory.live: true -> false"
echo "stopping syn-running-otter-AAAAAA"
echo "second pass: nothing new"
exit "${FSUP_FAKE_STOP_EXIT:-0}"
