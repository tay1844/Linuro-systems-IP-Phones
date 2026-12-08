#!/bin/sh
cd "$(dirname "$0")"
if [ ! -f .venv/ready.txt ]; then
  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && touch .venv/ready.txt || exit 1
fi
exec .venv/bin/python app.py
