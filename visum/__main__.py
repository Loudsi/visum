"""Allow running `python3 -m visum`."""
import sys

from .cli import main

sys.exit(main())
