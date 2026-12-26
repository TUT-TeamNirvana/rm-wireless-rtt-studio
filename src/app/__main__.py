"""Launch the Qt workbench or an independent read-only MCP process."""

import argparse
from pathlib import Path
import subprocess
import sys

from ..core.config import ConfigError, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description="RoboMaster RTT 工作台")
    parser.add_argument("mode", choices=("qt", "mcp", "openocd-command"), nargs="?", default="qt")
    parser.add_argument("--config", type=Path, default=Path("config/default_workbench.toml"))
    parser.add_argument("--transport", choices=("openocd", "jlink", "sim"))
    parser.add_argument("--profile", choices=("infantry", "joint"))
    parser.add_argument("--mcp-transport", choices=("streamable-http", "stdio"),
                        default="streamable-http")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config, transport=args.transport, profile=args.profile)
    except ConfigError as exc:
        parser.error(str(exc))
    if args.mode == "openocd-command":
        from ..io.transport_openocd import openocd_command

        print(subprocess.list2cmdline(openocd_command(config.openocd)))
    elif args.mode == "mcp":
        from .mcp_server import create_server

        create_server(config.storage["db_path"], **config.mcp).run(transport=args.mcp_transport)
    else:
        from PySide6.QtWidgets import QApplication
        from .qt_main import WorkbenchWindow

        app = QApplication(sys.argv[:1])
        window = WorkbenchWindow(config)
        window.show()
        return app.exec()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
