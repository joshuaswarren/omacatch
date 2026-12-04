"""Load the standalone server script (server/ lives outside the package)."""

import importlib.machinery
import importlib.util
import os


def load_server_module():
    path = os.path.join(os.path.dirname(__file__), "..", "server", "omacatch_sync.py")
    loader = importlib.machinery.SourceFileLoader("omacatch_sync", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module
