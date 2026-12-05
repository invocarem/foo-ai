#!/bin/sh
# Print the channel token from the local settings file.
#
# `[channel] token` in cli.local.toml is the one place the token is written.
# scripts/serve-channel.sh hands it to a bare service, and a `docker run`
# hands it to the container, both in FOO_AI_CHANNEL_TOKEN, so neither puts it
# in `ps`. An empty value exits 1 with a sentence on standard error.
#
# CHANNEL_CONFIG names the settings file; it defaults to cli.local.toml beside
# this script's parent directory. PYTHON names the interpreter, defaulting to
# this directory's .venv, then python3.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
config=${CHANNEL_CONFIG:-"$root/cli.local.toml"}

python=${PYTHON:-"$root/.venv/bin/python"}
[ -x "$python" ] || python=python3

token=$(cd "$root" && "$python" -c '
import sys
from pathlib import Path

from foo_ai.config import ConfigError, load_channel_settings

try:
    print(load_channel_settings(Path(sys.argv[1]))["token"])
except ConfigError as exc:
    sys.stderr.write(f"{exc}\n")
    raise SystemExit(1)
' "$config")

if [ -z "$token" ]; then
    echo "no [channel] token in $config" >&2
    exit 1
fi

printf '%s\n' "$token"
