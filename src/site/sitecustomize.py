import importlib.util
import os
import sys

if os.environ.get("INPI_RELAY_URL") and os.environ.get("INPI_RELAY_CLAVE"):
    try:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "relay.py")
        spec = importlib.util.spec_from_file_location("relay", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["relay"] = module
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop("relay", None)
