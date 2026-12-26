"""OpenOCD RTT TCP, with optional ownership of the OpenOCD child."""

import subprocess
import sys
from time import sleep
from .transport_base import TcpRttTransport


def openocd_command(config: dict) -> list[str]:
    address = config["rtt_Block_address"]
    size = config["rtt_search_size"]
    channel, port = config["rtt_channel"], config["rtt_port"]
    poll_interval = config.get("rtt_polling_interval")
    poll_cmd = f"rtt polling_interval {int(poll_interval)}; " if poll_interval else ""
    rtt = f"rtt setup {address} {size:#x} {{SEGGER RTT}}; {poll_cmd}rtt start; rtt server start {port} {channel}"
    cmd = [config["executable"]]
    scripts_dir = config.get("scripts_dir")
    if scripts_dir:
        cmd.extend(["-s", scripts_dir])
    cmd.extend(["-f", config["interface_cfg"]])
    pre = []
    if config.get("cmsis_dap_usb_bulk"):
        pre.append("cmsis-dap backend usb_bulk")
    if config.get("transport"):
        pre.append(f"transport select {config['transport']}")
    if config.get("adapter_serial"):
        pre.append(f"adapter serial {config['adapter_serial']}")
    if pre:
        cmd.extend(["-c", "; ".join(pre)])
    cmd.extend(["-f", config["target_cfg"]])
    # Tcl, telnet and gdb are unnecessary for the managed RTT-only instance.
    init = ["bindto 127.0.0.1", "gdb_port disabled", "tcl_port disabled", "telnet_port disabled"]
    if config.get("adapter_speed"):
        init.append(f"adapter speed {int(config['adapter_speed'])}")
    if config.get("cmsis_dap_quirk"):
        init.append("cmsis-dap quirk enable")
    init.extend(["init", "poll", rtt])
    cmd.extend(["-c", "; ".join(init)])
    return cmd


class OpenOcdTransport(TcpRttTransport):
    def __init__(self, config: dict):
        super().__init__(config["host"], config["rtt_port"])
        self.command = openocd_command(config) if config["auto_launch"] else None
        self.process = None

    def connect(self):
        if self.command is not None:
            try:
                super().connect()
                return
            except OSError:
                pass
            if self.process is None or self.process.poll() is not None:
                kwargs = dict(stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                self.process = subprocess.Popen(self.command, **kwargs)
                sleep(0.8)
        super().connect()

    def close(self):
        # Keep a running server available across socket reconnect attempts.
        super().close()

    def shutdown(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None
