#!/bin/sh
# Start the channel service with the token from the local settings file.
#
# The token is the only gate on the service, so it is written once, in
# `[channel] token` in cli.local.toml. scripts/channel-token.sh reads it and
# this script hands it to the service in FOO_AI_CHANNEL_TOKEN, which keeps it
# out of `ps`. Run it by hand, or use the container in services/channel.
#
#   scripts/serve-channel.sh                        # 127.0.0.1:8832
#   CHANNEL_PORT=0 scripts/serve-channel.sh         # ask for a free port
#   scripts/serve-channel.sh --file /tmp/q.jsonl    # flags reach foo_ai.channel
#
# CHANNEL_CONFIG names the settings file; it defaults to cli.local.toml beside
# this script's parent directory. CHANNEL_HOST and CHANNEL_PORT default to
# 127.0.0.1 and 8832, not the module's own 8765, so this service does not sit
# on a port another tool may already use. PYTHON names the interpreter,
# defaulting to this directory's .venv, then python3.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)

python=${PYTHON:-"$root/.venv/bin/python"}
[ -x "$python" ] || python=python3

token=$("$root/scripts/channel-token.sh")

cd "$root"
FOO_AI_CHANNEL_TOKEN=$token
export FOO_AI_CHANNEL_TOKEN
exec "$python" -m foo_ai.channel \
    --host "${CHANNEL_HOST:-127.0.0.1}" \
    --port "${CHANNEL_PORT:-8832}" \
    "$@"
