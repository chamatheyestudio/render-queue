#!/bin/bash
# Mac and Linux: run Render Queue from the source files (needs Python 3.10+).
cd "$(dirname "$0")"
python3 -c "import zstandard" 2>/dev/null || python3 -m pip install --user -r requirements.txt
python3 app.py "$@"
