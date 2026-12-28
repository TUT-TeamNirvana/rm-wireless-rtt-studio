"""OpenOCD RTT TCP, with optional ownership of the OpenOCD child."""

from collections import deque
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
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


def _serial_candidates(serial: str) -> list[str]:
    candidates = [serial]
    for variant in (serial.lower(), serial.upper()):
        if variant and variant not in candidates:
            candidates.append(variant)
    return candidates


def _drain_stream(stream, sink: deque):
    try:
        for raw in stream:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                sink.append(line)
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


class OpenOcdTransport(TcpRttTransport):
    def __init__(self, config: dict):
        super().__init__(config["host"], config["rtt_port"])
        self.config = dict(config)
        self.command = openocd_command(config) if config["auto_launch"] else None
        self.process = None
        self._stderr_lines = deque(maxlen=24)

    def _spawn(self, cmd: list[str]):
        kwargs = dict(stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL,
                      stderr=subprocess.PIPE)
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._stderr_lines = deque(maxlen=24)
        proc = subprocess.Popen(cmd, **kwargs)
        drainer = Thread(target=_drain_stream, args=(proc.stderr, self._stderr_lines), daemon=True)
        drainer.start()
        deadline = monotonic() + 0.8
        while monotonic() < deadline:
            if proc.poll() is not None:
                drainer.join(timeout=0.2)
                return proc, False
            sleep(0.05)
        return proc, True

    def _last_error(self) -> str:
        for line in reversed(self._stderr_lines):
            if "Error:" in line or "error" in line.lower():
                return line
        return self._stderr_lines[-1] if self._stderr_lines else ""

    def connect(self):
        if self.command is not None:
            if self.process is None or self.process.poll() is not None:
                try:
                    super().connect()
                    return
                except OSError:
                    pass
                serial = str(self.config.get("adapter_serial", "")).strip()
                commands = []
                if serial:
                    for cand in _serial_candidates(serial):
                        cfg = {**self.config, "adapter_serial": cand}
                        commands.append((cand, openocd_command(cfg)))
                else:
                    commands.append(("", self.command))
                last_code = None
                last_err = ""
                for cand, cmd in commands:
                    proc, alive = self._spawn(cmd)
                    if alive:
                        self.process = proc
                        self.command = cmd
                        if cand:
                            self.config["adapter_serial"] = cand
                        break
                    last_code = proc.returncode
                    last_err = self._last_error()
                else:
                    self.process = None
                    hint = f" ({serial})" if serial else ""
                    detail = f" · {last_err}" if last_err else f"，退出码 {last_code}"
                    raise ConnectionError(f"OpenOCD 启动失败{hint}{detail}")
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
