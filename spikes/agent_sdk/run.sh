#!/bin/sh
# Real Haiku calls, under one cent. Needs `make up`, and BAP_KEY_FILE for the gateway.
cd "$(dirname "$0")/../.." && exec .venv/bin/python -m spikes.agent_sdk.run
