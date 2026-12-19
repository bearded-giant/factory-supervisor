import shutil
import subprocess

COMMANDS = (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"])


def copy(text: str, app=None) -> str:
    for cmd in COMMANDS:
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, input=text.encode(), check=True, timeout=5)
            return cmd[0]
        except (OSError, subprocess.SubprocessError):
            continue
    if app is not None:
        app.copy_to_clipboard(text)
        return "osc 52"
    return "nothing"
