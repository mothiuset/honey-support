"""Punto de entrada: `python -m honey_support` y el ejecutable portable."""

import sys

from honey_support.app import main

if __name__ == "__main__":
    sys.exit(main())
