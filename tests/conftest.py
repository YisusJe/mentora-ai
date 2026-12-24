"""No test ever opens a real console or VS Code."""
import subprocess
import types

import pytest


def _refuse(*args, **kwargs):
    raise RuntimeError("tests never open real windows")


@pytest.fixture(autouse=True)
def _never_open_real_windows(monkeypatch):
    import app.classes.workspace as ws

    monkeypatch.setattr(ws.os, "startfile", _refuse, raising=False)
    # A copy of the module only for workspace: subprocess.run in the rest of the app stays intact.
    guarded = types.SimpleNamespace(**{name: getattr(subprocess, name) for name in dir(subprocess)})
    guarded.Popen = _refuse
    monkeypatch.setattr(ws, "subprocess", guarded)
