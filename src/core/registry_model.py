"""Manifest-indexed runtime state and online/offline edge detection."""

from .protocol import Msg


class RegistryModel:
    def __init__(self):
        self.manifest = None
        self.motors = {}
        self.motor_names = {}
        self.referee = None
        self.shooter = None
        self.supcap = None
        self.health = None
        self.params = {}

    def apply(self, msg: Msg, data) -> list[tuple[str, dict]]:
        events = []
        if msg == Msg.MANIFEST:
            if self.manifest and any(self.manifest.get(k) != data.get(k) for k in
                                     ("vehicle", "board_role", "cap_stream_mask",
                                      "motors", "params", "has_referee", "sweep")):
                self.motors.clear()
                self.params.clear()
                self.referee = self.shooter = self.supcap = self.health = None
            self.manifest = data
            self.motor_names = {motor["id"]: motor["name"] for motor in data["motors"]}
            self.motors = {key: value for key, value in self.motors.items()
                           if key in self.motor_names}
            self.params = {p["id"]: self.params.get(p["id"], p["baseline"])
                           for p in data["params"]}
            if not data["has_referee"]:
                self.referee = None
        elif msg == Msg.MOTOR_BATCH:
            for motor in data:
                key = motor["id"]
                if self.manifest is not None and key not in self.motor_names:
                    continue
                last = self.motors.get(key)
                name = self.motor_names.get(key, str(key))
                if last is not None and last["online"] != motor["online"]:
                    events.append(("MOTOR_ONLINE" if motor["online"] else "MOTOR_OFFLINE",
                                   dict(id=key, name=name, online=motor["online"])))
                if motor["fault_code"] and (last is None or last["fault_code"] != motor["fault_code"]):
                    events.append(("MOTOR_FAULT", dict(id=key, name=name, fault_code=motor["fault_code"])))
                self.motors[key] = motor
        elif msg == Msg.REFEREE and (self.manifest is None or self.manifest["has_referee"]):
            if self.referee is not None and self.referee["online"] != data["online"]:
                events.append(("REFEREE_ONLINE" if data["online"] else "REFEREE_OFFLINE",
                               dict(online=data["online"])))
            self.referee = data
        elif msg == Msg.SHOOTER:
            if self.shooter is not None:
                if data["jam_state"] != 0 and self.shooter["jam_state"] == 0:
                    events.append(("SHOOTER_JAM", dict(jam_state=data["jam_state"],
                                                       jam_count=data["jam_count"])))
                if data["fault"] != 0 and self.shooter["fault"] != data["fault"]:
                    events.append(("SHOOTER_FAULT", dict(fault=data["fault"])))
            self.shooter = data
        elif msg == Msg.SUPCAP:
            if self.supcap is not None:
                if self.supcap["online"] != data["online"]:
                    events.append(("SUPCAP_ONLINE" if data["online"] else "SUPCAP_OFFLINE",
                                   dict(online=data["online"])))
                if (data["status_flags"] & 0x7F) and (
                        (self.supcap["status_flags"] & 0x7F) != (data["status_flags"] & 0x7F)):
                    events.append(("SUPCAP_FAULT", dict(status_flags=data["status_flags"])))
            self.supcap = data
        elif msg == Msg.HEALTH:
            self.health = data
        elif msg == Msg.RECORDING_SNAPSHOT:
            self.params = dict(data["params"])
        elif msg == Msg.PARAM_SNAPSHOT:
            self.params.update(data)
        elif msg == Msg.ACK and data["command"] == Msg.SET_PARAM and data["status"] == 0:
            self.params[data["id"]] = data["effective"]
        return events
