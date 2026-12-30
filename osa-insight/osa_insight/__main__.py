"""模块入口：python -m osa_insight scan --repo <path> --out <dir> --stage collect"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
