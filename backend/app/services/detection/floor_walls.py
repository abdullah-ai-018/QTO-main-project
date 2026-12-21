"""Old import path kept on purpose: the module now lives in app.trades.drywall.detection.floor_walls.

This file makes both names point to the SAME module object, so `import app.services.detection.floor_walls`, patching its attributes in tests
and every existing caller behave exactly as before."""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("app.trades.drywall.detection.floor_walls")
