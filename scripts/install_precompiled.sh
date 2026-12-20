#!/usr/bin/env bash
set -euo pipefail

uv sync --locked --compile-bytecode
.venv/bin/python -m compileall -q packages/skilllint
