#!/usr/bin/env python3
"""Open the scanner in the browser without installing it: python3 app.py [PROJECT]"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from llmscan.server import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
