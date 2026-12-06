"""Entry point for `python -m ratefold_for_ynab ...`"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
