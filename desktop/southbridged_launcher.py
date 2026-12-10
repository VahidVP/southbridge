"""PyInstaller entry point that imports the application as a package."""

import sys

from southbridged.__main__ import main


if __name__ == "__main__":
    sys.exit(main())
