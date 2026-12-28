"""Local USB debug probe discovery and unified device target options."""

from dataclasses import dataclass, field
import re
import sys

SIM_PROFILES = (
    ("gimbal", "哨兵云台板"),
    ("chassis", "哨兵底盘板"),
    ("infantry", "全车步兵"),
    ("joint", "关节测试台"),
)

_DEBUGGER_VIDS = {
    "FAED": ("openocd", "interface/cmsis-dap.cfg", "CMSIS-DAP"),
    "0D28": ("openocd", "interface/cmsis-dap.cfg", "DAPLink"),
    "1366": ("jlink", "", "J-Link"),
    "C251": ("openocd", "interface/cmsis-dap.cfg", "CMSIS-DAP"),
}

_STLINK_PIDS = {"3748", "374B", "374E", "374F", "3752", "3753", "3754"}

_NAME_RULES = (
    ("CMSIS-DAP", ("openocd", "interface/cmsis-dap.cfg", "CMSIS-DAP")),
    ("DAPLINK", ("openocd", "interface/cmsis-dap.cfg", "DAPLink")),
    ("HORCO", ("openocd", "interface/cmsis-dap.cfg", "CMSIS-DAP")),
    ("ST-LINK", ("openocd", "interface/stlink.cfg", "ST-Link")),
    ("STLINK", ("openocd", "interface/stlink.cfg", "ST-Link")),
    ("J-LINK", ("jlink", "", "J-Link")),
    ("JLINK", ("jlink", "", "J-Link")),
    ("WCH-LINK", ("openocd", "interface/cmsis-dap.cfg", "WCH-Link")),
)

_GENERIC_NAMES = (
    "usb composite device",
    "usb 输入设备",
    "usb 串行设备",
    "usb 大容量存储设备",
    "符合 hid 标准的",
    "hid-compliant",
    "usb mass storage",
    "usb serial device",
)

_VID_PID_RE = re.compile(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", re.IGNORECASE)


@dataclass(frozen=True)
class DeviceOption:
    key: str
    label: str
    transport: str
    params: dict = field(default_factory=dict)
    detected: bool = False
    preset: bool = False


def _is_generic_name(name: str) -> bool:
    low = name.strip().lower()
    return not low or any(low.startswith(prefix) for prefix in _GENERIC_NAMES)


def _classify_usb(vid: str, pid: str, name: str):
    vid_u, pid_u, name_u = vid.upper(), pid.upper(), name.upper()
    if vid_u == "0483" and pid_u in _STLINK_PIDS:
        return ("openocd", "interface/stlink.cfg", "ST-Link")
    if vid_u in _DEBUGGER_VIDS:
        return _DEBUGGER_VIDS[vid_u]
    for keyword, info in _NAME_RULES:
        if keyword in name_u:
            return info
    return None


def _extract_serial(instance_id: str) -> str:
    parts = instance_id.split("\\")
    if len(parts) < 3:
        return ""
    candidate = parts[-1].strip()
    # Windows synthetic instance IDs contain '&' (e.g. 8&12381f6&0&0000); real USB serials do not.
    if not candidate or "&" in candidate:
        return ""
    return candidate


def _discover_windows_usb_probes() -> list[dict]:
    import ctypes
    from ctypes import wintypes

    DIGCF_PRESENT = 0x00000002
    DIGCF_ALLCLASSES = 0x00000004
    SPDRP_DEVICEDESC = 0x00000000
    SPDRP_FRIENDLYNAME = 0x0000000C
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("ClassGuid", ctypes.c_byte * 16),
            ("DevInst", wintypes.DWORD),
            ("Reserved", ctypes.c_void_p),
        ]

    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    cfgmgr32 = ctypes.WinDLL("cfgmgr32", use_last_error=True)

    setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD
    ]
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiEnumDeviceInfo.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(SP_DEVINFO_DATA)
    ]
    setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
    setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
        wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
    ]
    setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD)
    ]
    setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    cfgmgr32.CM_Get_Parent.argtypes = [
        ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.ULONG
    ]
    cfgmgr32.CM_Get_Device_IDW.argtypes = [
        wintypes.DWORD, wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG
    ]

    def get_prop(hdev, devinfo, prop: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        req = wintypes.DWORD()
        if setupapi.SetupDiGetDeviceRegistryPropertyW(
            hdev, ctypes.byref(devinfo), prop, None, buf, ctypes.sizeof(buf), ctypes.byref(req)
        ):
            return buf.value.strip()
        return ""

    hdev = setupapi.SetupDiGetClassDevsW(None, "USB", None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if not hdev or hdev == INVALID_HANDLE_VALUE:
        return []

    grouped: dict[str, dict] = {}
    try:
        idx = 0
        devinfo = SP_DEVINFO_DATA()
        devinfo.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
        while setupapi.SetupDiEnumDeviceInfo(hdev, idx, ctypes.byref(devinfo)):
            idx += 1
            iid_buf = ctypes.create_unicode_buffer(512)
            if not setupapi.SetupDiGetDeviceInstanceIdW(
                hdev, ctypes.byref(devinfo), iid_buf, 512, None
            ):
                continue
            iid = iid_buf.value
            match = _VID_PID_RE.search(iid)
            if not match:
                continue
            vid, pid = match.group(1).upper(), match.group(2).upper()
            name = get_prop(hdev, devinfo, SPDRP_FRIENDLYNAME) or get_prop(
                hdev, devinfo, SPDRP_DEVICEDESC
            )
            classified = _classify_usb(vid, pid, name)
            if classified is None:
                continue
            root_id = iid
            if "&MI_" in iid.upper():
                parent = wintypes.DWORD()
                if cfgmgr32.CM_Get_Parent(ctypes.byref(parent), devinfo.DevInst, 0) == 0:
                    pbuf = ctypes.create_unicode_buffer(512)
                    if cfgmgr32.CM_Get_Device_IDW(parent.value, pbuf, 512, 0) == 0:
                        root_id = pbuf.value
            serial = _extract_serial(root_id) or _extract_serial(iid)
            # Windows SetupAPI always uppercases InstanceId serials, while Horco CMSIS-DAP
            # USB descriptors use lowercase hex strings (OpenOCD matches case-sensitively).
            if vid == "FAED" and serial:
                serial = serial.lower()
            key = f"{vid}:{pid}:{serial or root_id}".upper()
            transport, interface_cfg, family = classified
            entry = grouped.get(key)
            if entry is None:
                grouped[key] = dict(
                    name=name if not _is_generic_name(name) else family,
                    family=family,
                    serial=serial,
                    vid=vid,
                    pid=pid,
                    transport=transport,
                    interface_cfg=interface_cfg,
                )
            elif _is_generic_name(entry["name"]) and not _is_generic_name(name):
                entry["name"] = name
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return sorted(grouped.values(), key=lambda item: (item["transport"], item["serial"], item["name"]))


def discover_usb_probes() -> list[dict]:
    """Return currently attached USB debug probes without spawning external processes."""
    if sys.platform != "win32":
        return []
    try:
        return _discover_windows_usb_probes()
    except OSError:
        return []


def build_device_options(
    config,
    discovered_probes: list[dict] | None = None,
    *,
    include_sim: bool | None = None,
) -> list[DeviceOption]:
    """Merge live-discovered USB probes, TOML presets, and J-Link TCP (sim only when transport=='sim')."""
    show_sim = (config.transport == "sim") if include_sim is None else bool(include_sim)
    probes = discover_usb_probes() if discovered_probes is None else list(discovered_probes)
    options: list[DeviceOption] = []
    seen_keys: set[str] = set()
    matched_serials: set[str] = set()

    probes_by_serial = {
        p["serial"].upper(): p for p in probes if p.get("serial")
    }
    has_online_jlink = any(p.get("transport") == "jlink" for p in probes)

    # 1. Configured [[devices]] presets (merged with online status if detected)
    for preset in getattr(config, "devices", ()):
        transport = preset["transport"]
        if transport == "sim" and not show_sim:
            continue
        name = preset["name"]
        params = {k: v for k, v in preset.items() if k not in ("name", "transport")}
        if transport == "openocd":
            serial = str(params.get("adapter_serial", "")).strip()
            serial_u = serial.upper()
            online = bool(serial_u and serial_u in probes_by_serial)
            if online:
                matched_serials.add(serial_u)
                if "interface_cfg" not in params and probes_by_serial[serial_u].get("interface_cfg"):
                    params["interface_cfg"] = probes_by_serial[serial_u]["interface_cfg"]
            key = f"openocd:{serial_u or name}"
            tag = "● " if online else "○ "
            suffix = f" [{serial}]" if serial and serial not in name else ""
            label = f"{tag}{name}{suffix}"
        elif transport == "jlink":
            host = params.get("host", config.jlink["host"])
            port = params.get("rtt_port", config.jlink["rtt_port"])
            key = f"jlink:{host}:{port}"
            tag = "● " if has_online_jlink else ""
            label = f"{tag}{name} ({host}:{port})"
            online = has_online_jlink
        else:
            profile = params.get("profile", config.sim["profile"])
            key = f"sim:{profile}"
            label = f"仿真 · {name}"
            online = False
        if key not in seen_keys:
            seen_keys.add(key)
            options.append(DeviceOption(key, label, transport, params, detected=online, preset=True))

    # 2. Live-discovered USB probes not already covered by a preset
    for probe in probes:
        transport = probe["transport"]
        serial = str(probe.get("serial", "")).strip()
        serial_u = serial.upper()
        if transport == "openocd":
            if serial_u and serial_u in matched_serials:
                continue
            key = f"openocd:{serial_u or probe['name']}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            params = {}
            if serial:
                params["adapter_serial"] = serial
            if probe.get("interface_cfg"):
                params["interface_cfg"] = probe["interface_cfg"]
            label = f"● {probe['name']}" + (f" [{serial}]" if serial else "")
            options.append(DeviceOption(key, label, "openocd", params, detected=True, preset=False))
        elif transport == "jlink":
            key = f"jlink:{config.jlink['host']}:{config.jlink['rtt_port']}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            label = f"● {probe['name']}" + (f" [{serial}]" if serial else "")
            options.append(DeviceOption(key, label, "jlink", dict(config.jlink), detected=True, preset=False))

    # 3. Fallback default OpenOCD target from [openocd] if not already represented
    default_serial = str(config.openocd.get("adapter_serial", "")).strip()
    default_key = f"openocd:{default_serial.upper() or 'default'}"
    if default_key not in seen_keys:
        seen_keys.add(default_key)
        params = {"adapter_serial": default_serial} if default_serial else {}
        label = f"○ OpenOCD 默认" + (f" [{default_serial}]" if default_serial else f" ({config.openocd['host']}:{config.openocd['rtt_port']})")
        options.append(DeviceOption(default_key, label, "openocd", params, detected=False, preset=False))

    # 4. Fallback J-Link TCP target
    jlink_key = f"jlink:{config.jlink['host']}:{config.jlink['rtt_port']}"
    if jlink_key not in seen_keys:
        seen_keys.add(jlink_key)
        options.append(
            DeviceOption(
                jlink_key,
                f"J-Link · {config.jlink['host']}:{config.jlink['rtt_port']}",
                "jlink",
                dict(config.jlink),
                detected=False,
                preset=False,
            )
        )

    # 5. Built-in simulator profiles (hidden in real hardware desktop mode)
    if show_sim:
        for profile, title in SIM_PROFILES:
            key = f"sim:{profile}"
            if key not in seen_keys:
                seen_keys.add(key)
                options.append(
                    DeviceOption(key, f"仿真 · {title}", "sim", {"profile": profile}, detected=False, preset=False)
                )

    # Sort detected hardware probes first while preserving relative order inside each tier
    options.sort(key=lambda item: (0 if item.detected else (1 if item.transport != "sim" else 2)))
    return options
