#!/bin/sh
# One-time sign-in, done by the account owner himself in the browser
# window this opens. No password passes through the bot or chat.
cd "$(dirname "$0")" || exit 1
export GFLOW_CLI_HOME="$PWD/gflow-home"
export GFLOW_CLI_TELEMETRY=0 DO_NOT_TRACK=1 GFLOW_CLI_UPDATE_CHECK=0
export CHROME_BINARY=/opt/hatch/bin/hatch-chromium-sandbox
mkdir -p gflow-home && chmod 700 gflow-home
exec vendor/gflow-venv/bin/gflow auth login --browser chrome
