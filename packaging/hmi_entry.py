"""PyInstaller entry point: dexmart_hmi/__main__.py uses relative imports, which a frozen top-level script
cannot do, so the exe starts here."""

import sys

from dexmart_hmi.__main__ import main

sys.exit(main())
