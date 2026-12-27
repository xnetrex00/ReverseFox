"""``python -m sourcefinder`` and the entry point of the packaged app."""

import sys

from sourcefinder.app import main

if __name__ == "__main__":
    sys.exit(main())
