from __future__ import annotations

import platform
import shutil
import subprocess


def _commands() -> list[list[str]]:
    system = platform.system()
    if system == "Darwin":
        return [["pbcopy"]]
    if system == "Linux":
        return [
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ]
    if system == "Windows":
        return [["clip"]]
    raise OSError(f"Clipboard copying is not supported on {system!r}")


def copy_to_clipboard(text: str) -> None:
    if not isinstance(text, str):
        raise ValueError("text must be a string")

    commands = _commands()
    for command in commands:
        if not shutil.which(command[0]):
            continue
        try:
            subprocess.run(command, input=text, text=True, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError(f"Clipboard command {command[0]} failed: {exc}") from exc
        return

    tools = ", ".join(command[0] for command in commands)
    raise OSError(f"No clipboard tool found; tried: {tools}")
