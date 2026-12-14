"""Download, verify, or export the standalone R15 Legal Knowledge bundle.

Run from the repository root:
  python -m scripts.knowledge pull
  python -m scripts.knowledge check
  python -m scripts.knowledge export --workbook <path/to/workbook.xlsx>
"""

import sys

from legal_checker.modules.legal_knowledge.bundle import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
