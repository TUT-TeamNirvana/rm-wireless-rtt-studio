"""Validate the complete preset before starting any transport or server."""

from dataclasses import dataclass
import math
from pathlib import Path
import re
import tomllib


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    transport: str
    openocd: dict
    jlink: dict
    sim: dict
    watcher: dict
    safety: dict
    storage: dict
    mcp: dict
    devices: tuple = ()


def load_config(path: str | Path, *, transport: str | None = None,
                profile: str | None = None) -> Config:
    path = Path(path).resolve()
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, ValueError) as exc:
        raise ConfigError(str(exc)) from exc

    def check_finite(tree, prefix=""):
        if isinstance(tree, dict):
            for key, value in tree.items():
                check_finite(value, prefix + key + ".")
        elif isinstance(tree, list):
            for value in tree:
                check_finite(value, prefix)
        elif isinstance(tree, float) and not math.isfinite(tree):
            raise ConfigError(f"{prefix.rstrip('.')} must be finite")

    def field(table, key, kind, condition=lambda value: True):
        section = data.get(table, {}) if table else data
        value = section.get(key) if isinstance(section, dict) else None
        if type(value) not in kind or not condition(value):
            raise ConfigError(f"Invalid or missing {table + '.' if table else ''}{key}")
        return value

    check_finite(data)
    nonempty = lambda value: bool(value.strip()) and not any(c in value for c in "\x00\r\n")
    positive = lambda value: value > 0
    port = lambda value: 1 <= value <= 65535
    options = ("openocd", "jlink", "sim")
    selected = field("", "transport", (str,), lambda value: value in options)
    for name in ("openocd", "jlink", "mcp"):
        field(name, "host", (str,), nonempty)
        field(name, "port" if name == "mcp" else "rtt_port", (int,), port)
    field("mcp", "host", (str,), lambda host: host in ("127.0.0.1", "::1", "localhost"))
    for key in ("executable", "interface_cfg", "target_cfg"):
        field("openocd", key, (str,), nonempty)
    field("openocd", "auto_launch", (bool,))
    field("openocd", "rtt_Block_address", (str,),
          lambda value: re.fullmatch(r"0x[0-9a-fA-F]{1,8}", value) is not None)
    field("openocd", "rtt_search_size", (int,), lambda value: 0 < value <= 0xFFFFFFFF)
    field("openocd", "rtt_channel", (int,), lambda value: 0 <= value < 256)
    field("watcher", "reconnect_interval_ms", (int,), positive)
    interval = field("safety", "heartbeat_interval_ms", (int,), positive)
    timeout = field("safety", "heartbeat_timeout_ms", (int,), lambda value: value == 200)
    if interval >= timeout:
        raise ConfigError("Heartbeat interval must be smaller than the MCU timeout")
    profiles = ("infantry", "gimbal", "chassis", "joint")
    field("sim", "profile", (str,), lambda value: value in profiles)
    field("sim", "delay_ms", (int, float), lambda value: value == 2)
    field("sim", "gyro_white_std_rad_s", (int, float), positive)
    field("sim", "seed", (int,), lambda value: 0 <= value < 2**32)
    db_path = field("storage", "db_path", (str,), nonempty)
    if transport is not None and transport not in options:
        raise ConfigError(f"Unknown transport {transport!r}")
    if profile is not None and profile not in profiles:
        raise ConfigError(f"Unknown simulator profile {profile!r}")
    raw_devices = data.get("devices", [])
    if not isinstance(raw_devices, list):
        raise ConfigError("devices must be an array of tables")
    parsed_devices = []
    for idx, entry in enumerate(raw_devices):
        if not isinstance(entry, dict):
            raise ConfigError(f"devices[{idx}] must be a table")
        dev_name = entry.get("name")
        dev_transport = entry.get("transport")
        if not isinstance(dev_name, str) or not nonempty(dev_name):
            raise ConfigError(f"Invalid or missing devices[{idx}].name")
        if dev_transport not in options:
            raise ConfigError(f"Invalid devices[{idx}].transport: {dev_transport!r}")
        cleaned = {"name": dev_name.strip(), "transport": dev_transport}
        for key in ("adapter_serial", "interface_cfg", "target_cfg", "host", "transport_mode", "profile"):
            if key in entry:
                val = entry[key]
                if not isinstance(val, str) or not nonempty(val):
                    raise ConfigError(f"Invalid devices[{idx}].{key}")
                if key == "profile" and val not in profiles:
                    raise ConfigError(f"Invalid devices[{idx}].profile: {val!r}")
                cleaned[key] = val.strip()
        for key in ("rtt_port", "adapter_speed", "rtt_channel", "rtt_polling_interval"):
            if key in entry:
                val = entry[key]
                if type(val) is not int or val <= 0:
                    raise ConfigError(f"Invalid devices[{idx}].{key}")
                if key == "rtt_port" and not port(val):
                    raise ConfigError(f"Invalid devices[{idx}].rtt_port")
                cleaned[key] = val
        if "auto_launch" in entry:
            if type(entry["auto_launch"]) is not bool:
                raise ConfigError(f"Invalid devices[{idx}].auto_launch")
            cleaned["auto_launch"] = entry["auto_launch"]
        parsed_devices.append(cleaned)
    data["storage"]["db_path"] = (path.parent / db_path).resolve()
    if profile:
        data["sim"]["profile"] = profile
    return Config(transport or selected, **{name: data[name] for name in (
        "openocd", "jlink", "sim", "watcher", "safety", "storage", "mcp")},
        devices=tuple(parsed_devices))
