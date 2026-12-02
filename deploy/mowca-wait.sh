#!/bin/sh
# Before the voice loop at power-on: wait for a route to the LAN and the reSpeaker, up to a
# minute. Then start regardless, and let Mowca's log say what is missing.
i=0
while [ "$i" -lt 60 ]; do
    if [ -n "$(ip route show default)" ] && [ -e /proc/asound/Array ]; then
        exit 0
    fi
    i=$((i + 1))
    sleep 1
done
echo "mowca-wait: after 60 s, route: '$(ip route show default)'; sound cards:" >&2
cat /proc/asound/cards >&2
exit 0
