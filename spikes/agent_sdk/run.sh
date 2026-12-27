#!/bin/sh
# Real Haiku calls, under one cent. Needs `make up` and the key file of the gateway.
cd "$(dirname "$0")/../.." && exec .venv/bin/python -m spikes.agent_sdk.run
