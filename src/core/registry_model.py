"""Manifest-indexed runtime state and online/offline edge detection."""

from .protocol import Msg


class RegistryModel:
    def __init__(self):
        self.manifest = None
        self.motors = {}
        self.motor_names = {}
        self.referee = None
        self.health = None
        self.params = {}

    def apply(self, msg: Msg, data) -> list[tuple[str, dict]]:
        events = []
        if msg == Msg.MANIFEST:
            if self.manifest and any(self.manifest[k] != data[k] for k in
                                     ("vehicle", "motors", "params", "has_referee", "sweep")):
                self.motors.clear()
                self.params.clear()
                self.referee = self.health = None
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
        elif msg == Msg.HEALTH:
            self.health = data
        elif msg == Msg.PARAM_SNAPSHOT:
            self.params.update(data)
        elif msg == Msg.ACK and data["command"] == Msg.SET_PARAM and data["status"] == 0:
            self.params[data["id"]] = data["effective"]
        return events
