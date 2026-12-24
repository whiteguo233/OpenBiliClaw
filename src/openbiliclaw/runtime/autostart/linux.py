"""Linux XDG desktop autostart manager."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .command import build_launch_spec

if TYPE_CHECKING:
    from openbiliclaw.config import Config

_XDG_EXEC_RESERVED = frozenset(" \t\n\"'\\><~|&;$*?#()`")


def _reject_control_chars(value: str, *, field_name: str) -> str:
    if "\n" in value or "\r" in value or "\x00" in value:
        raise ValueError(f"XDG desktop {field_name} must not contain newline or NUL characters")
    return value


def _xdg_escape_exec_arg(arg: str) -> str:
    """Quote and escape one ``Exec=`` argument per the XDG Desktop Entry spec.

    XDG Desktop Entry uses double-quote escaping (not POSIX single-quote
    ``shlex.quote``) and requires literal ``%`` to be doubled as ``%%``.
    """
    _reject_control_chars(arg, field_name="Exec argument")
    escaped_percent = arg.replace("%", "%%")
    needs_quotes = not escaped_percent or any(ch in _XDG_EXEC_RESERVED for ch in escaped_percent)
    if not needs_quotes:
        return escaped_percent
    escaped = (
        escaped_percent.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )
    return f'"{escaped}"'


def _xdg_escape_string_value(value: str, *, field_name: str) -> str:
    """Escape a Desktop Entry ``string`` value such as ``Path=``."""
    _reject_control_chars(value, field_name=field_name)
    return value.replace("\\", "\\\\")


class LinuxXdgAutostartManager:
    """Manage the user's XDG autostart ``.desktop`` entry."""

    mechanism = "xdg_autostart"

    def __init__(self, *, home: Path | None = None) -> None:
        self._home = home or Path.home()

    @property
    def desktop_path(self) -> Path:
        return self._home / ".config" / "autostart" / "openbiliclaw.desktop"

    def register(self, config: Config) -> None:
        spec = build_launch_spec(config)
        self.desktop_path.parent.mkdir(parents=True, exist_ok=True)
        env_parts = [_xdg_escape_exec_arg(f"{key}={value}") for key, value in spec.env.items()]
        argv_parts = [_xdg_escape_exec_arg(part) for part in spec.argv]
        exec_tokens = ["env", *env_parts, *argv_parts]
        working_dir = _xdg_escape_string_value(str(spec.working_dir), field_name="Path")
        self.desktop_path.write_text(
            "\n".join(
                [
                    "[Desktop Entry]",
                    "Type=Application",
                    "Name=OpenBiliClaw",
                    f"Path={working_dir}",
                    f"Exec={' '.join(exec_tokens)}",
                    "X-GNOME-Autostart-enabled=true",
                    "Hidden=false",
                    "",
                ]
            ),
            encoding="utf-8",
        )

    def unregister(self) -> None:
        if self.desktop_path.exists():
            self.desktop_path.unlink()

    def is_registered(self) -> bool:
        return self.desktop_path.exists()
