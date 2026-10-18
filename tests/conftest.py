import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libs" / "idp-common"))
sys.path.insert(0, str(ROOT / "tools"))


def pytest_configure(config):
    config.addinivalue_line("markers", "e2e: needs the running stack (tools/run_local.sh start or docker compose up)")


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


def svc_import(service: str, modname: str):
    """Import ``app.<x>`` from one service in isolation (every service's package is called ``app``)."""
    import importlib

    def purge():
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                del sys.modules[k]

    purge()
    p = str(ROOT / "services" / service)
    sys.path.insert(0, p)
    try:
        return importlib.import_module(modname)
    finally:
        sys.path.remove(p)
        purge()


def stack_up() -> bool:
    import httpx

    try:
        return httpx.get(os.environ.get("IDP_API_URL", "http://localhost:8004") + "/ready", timeout=2).status_code == 200
    except Exception:  # noqa: BLE001
        return False
