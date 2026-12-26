"""Online tuning transport and independent sweep watchdog."""
from time import monotonic, time_ns

from rm_rtt_workbench.core.protocol import Frame, Msg, Status, StreamDecoder, encode_frame
from rm_rtt_workbench.io.transport_base import RttWatcher


class TuningWatcher(RttWatcher):
    _authorized = False

    def send(self, command: Msg, payload: bytes = b"") -> int:
        if command not in (Msg.SET_PARAM, Msg.RESET_PARAMS, Msg.SWEEP_START,
                           Msg.SWEEP_STOP, Msg.SET_SUBSCRIPTION):
            raise ValueError("Unsupported command from the desktop")
        with self._lock:
            if not self._authorized:
                raise ConnectionError("需要整定固件")
            if self._boot_id is None or self._halt.is_set():
                raise ConnectionError("车辆注册表尚未就绪")
            if len(self._queued) >= 64:
                raise ConnectionError("RTT 下行队列已满")
            seq = self._next_seq()
            self._queued.append(Frame(command, self._boot_id, seq, 0, payload))
            return seq

    def _boot(self, boot_id=None):
        with self._lock:
            self._authorized = boot_id is not None
            self._boot_id = boot_id
            self._queued.clear()

    def _send_link_frame(self, command, boot_id):
        with self._lock:
            frame = Frame(command, boot_id, self._next_seq(), 0)
        self.transport.write(encode_frame(frame))

    def _consume(self, storage):
        boot, uid = None, None
        sweep_seq = sweep_deadline = None
        decoder = StreamDecoder()
        heartbeat_at = request_at = last_rx = monotonic()
        while not self._halt.is_set():
            now = monotonic()
            # 上行样本中断时，下行心跳可能仍然畅通。先停扫，再让车端心跳过期。
            if sweep_deadline is not None and now > sweep_deadline:
                self._boot()
                try:
                    self._send_link_frame(Msg.SWEEP_STOP, boot)
                finally:
                    self._halt.wait(self.timeout_s + 0.001)
                raise ConnectionError("扫频采样超时，已请求停止")
            if boot is not None and now - last_rx > self.dead_s:
                self._boot()
                boot = None
                # 断流后立即重取注册表，避免等待上一轮请求的重试期限。
                request_at = now
                self.on_state("RTT 无上行数据 · 重新请求注册表")
            if boot is None and now >= request_at:
                self._send_link_frame(Msg.GET_MANIFEST, 0)
                request_at = now + max(0.5, self.interval_s)
            if boot is not None:
                if self._authorized and now >= heartbeat_at:
                    self._send_link_frame(Msg.HEARTBEAT, boot)
                    heartbeat_at = now + self.heartbeat_s
                with self._lock:
                    batch = list(self._queued)
                    self._queued.clear()
                for item in batch:
                    self.transport.write(encode_frame(item))
                    if item.msg_type == Msg.SWEEP_START and sweep_seq is None:
                        sweep_seq = item.seq
                        sweep_deadline = monotonic() + self.timeout_s
            chunk = self.transport.read(16384, min(10, max(1, int(self.heartbeat_s * 250))))
            if not chunk:
                continue
            self.rx_bytes += len(chunk)
            frames = decoder.feed(chunk)
            if not frames:
                continue
            for point, msg, data in storage.append_batch(frames, time_ns() // 1_000_000):
                last_rx = monotonic()
                if point.session_uid != uid:
                    uid = point.session_uid
                    sweep_seq = sweep_deadline = None
                    boot = None
                    self._boot()
                    request_at = last_rx
                    self.on_state("等待车辆注册表")
                if msg == Msg.MANIFEST:
                    boot = point.boot_id
                    self._boot(boot if data.get("tuning") else None)
                    heartbeat_at = last_rx
                    self.on_state("已连接")
                if sweep_seq is not None:
                    if msg == Msg.SYSID_CHUNK:
                        if "samples" in data:
                            sweep_deadline = last_rx + self.timeout_s
                        else:
                            sweep_seq = sweep_deadline = None
                    elif (msg == Msg.ACK and data["request_seq"] == sweep_seq
                          and data["command"] == Msg.SWEEP_START and data["status"] != Status.OK):
                        sweep_seq = sweep_deadline = None
                self.on_frame(point, msg, data)
