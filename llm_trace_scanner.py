#!/usr/bin/env python3
"""Use the llm-scan command without installing it: python3 llm_trace_scanner.py scan PROJECT"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from llmscan.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
