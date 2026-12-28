"""Launch the Qt workbench or an independent read-only MCP process."""

import argparse
from multiprocessing import freeze_support
from pathlib import Path
import subprocess
import sys

from ..core.config import ConfigError, load_config


def _default_config_path() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for name in ("sentry_workbench.toml", "default_workbench.toml"):
            exe_cfg = exe_dir / "config" / name
            if exe_cfg.exists():
                return exe_cfg
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            for name in ("sentry_workbench.toml", "default_workbench.toml"):
                bundled = Path(meipass) / "config" / name
                if bundled.exists():
                    return bundled
    local = Path("config/default_workbench.toml")
    if local.exists():
        return local
    return local


def _app_icon_path() -> Path | None:
    candidates = [
        Path("config/rm_studio.ico"),
        Path(__file__).resolve().parents[2] / "config" / "rm_studio.ico",
    ]
    if getattr(sys, "frozen", False):
        candidates.insert(0, Path(sys.executable).resolve().parent / "config" / "rm_studio.ico")
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.insert(0, Path(meipass) / "config" / "rm_studio.ico")
    for path in candidates:
        if path.exists():
            return path
    return None


def main(argv=None):
    freeze_support()
    parser = argparse.ArgumentParser(description="RoboMaster RTT 工作台")
    parser.add_argument("mode", choices=("qt", "mcp", "openocd-command"), nargs="?", default="qt")
    parser.add_argument("--config", type=Path, default=_default_config_path())
    parser.add_argument("--transport", choices=("openocd", "jlink", "sim"))
    parser.add_argument("--profile", choices=("infantry", "gimbal", "chassis", "joint"))
    parser.add_argument("--autoconnect", action="store_true",
                        help="Launch connected immediately instead of waiting for device selection")
    parser.add_argument("--mcp-transport", choices=("streamable-http", "stdio"),
                        default="streamable-http")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config, transport=args.transport, profile=args.profile)
    except ConfigError as exc:
        parser.error(str(exc))
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass and str(config.storage["db_path"]).startswith(str(Path(meipass).resolve())):
            config.storage["db_path"] = Path(sys.executable).resolve().parent / "workbench.sqlite3"
    if args.mode == "openocd-command":
        from ..io.transport_openocd import openocd_command

        print(subprocess.list2cmdline(openocd_command(config.openocd)))
    elif args.mode == "mcp":
        from .mcp_server import create_server

        create_server(config.storage["db_path"], **config.mcp).run(transport=args.mcp_transport)
    else:
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication
        from .qt_main import WorkbenchWindow

        app = QApplication(sys.argv[:1])
        icon_path = _app_icon_path()
        if icon_path is not None:
            icon = QIcon(str(icon_path))
            app.setWindowIcon(icon)
        autostart = bool(args.autoconnect or args.transport == "sim")
        window = WorkbenchWindow(config, autostart=autostart)
        if icon_path is not None:
            window.setWindowIcon(QIcon(str(icon_path)))
        window.show()
        return app.exec()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
