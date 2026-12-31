#!/bin/sh
set -eu
exec python3 -B "$ACCEPTANCE/test_acceptance.py" -v
