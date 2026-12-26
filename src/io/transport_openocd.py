"""OpenOCD RTT TCP, with optional ownership of the OpenOCD child."""

import subprocess
from .transport_base import TcpRttTransport


def openocd_command(config: dict) -> list[str]:
    address = config["rtt_Block_address"]
    size = config["rtt_search_size"]
    channel, port = config["rtt_channel"], config["rtt_port"]
    rtt = f"rtt setup {address} {size:#x} {{SEGGER RTT}}; rtt start; rtt server start {port} {channel}"
    # Tcl and telnet are unnecessary for the managed RTT-only instance.
    init = "bindto 127.0.0.1; tcl_port disabled; telnet_port disabled; init; "
    return [config["executable"], "-f", config["interface_cfg"], "-f", config["target_cfg"],
            "-c", init + rtt]


class OpenOcdTransport(TcpRttTransport):
    def __init__(self, config: dict):
        super().__init__(config["host"], config["rtt_port"])
        self.command = openocd_command(config) if config["auto_launch"] else None
        self.process = None

    def connect(self):
        if self.command is not None:
            if self.process is None or self.process.poll() is not None:
                self.process = subprocess.Popen(self.command, stdin=subprocess.DEVNULL)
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
