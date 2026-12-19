import subprocess

from fsup import clipboard


class FakeApp:
    def __init__(self):
        self.got = None

    def copy_to_clipboard(self, text):
        self.got = text


def test_first_working_command_wins(monkeypatch):
    ran = []
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: name in ("wl-copy", "xclip"))
    monkeypatch.setattr(clipboard.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    assert clipboard.copy("x") == "wl-copy" and ran == [["wl-copy"]]


def test_failing_command_falls_through_to_osc52(monkeypatch):
    def boom(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(clipboard.shutil, "which", lambda name: name == "pbcopy")
    monkeypatch.setattr(clipboard.subprocess, "run", boom)
    app = FakeApp()
    assert clipboard.copy("hello", app) == "osc 52" and app.got == "hello"
    assert clipboard.copy("hello") == "nothing"
