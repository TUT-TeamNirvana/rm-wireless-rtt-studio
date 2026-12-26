"""Background RTT connection lifecycle and generation-scoped commands."""

from abc import ABC, abstractmethod
from collections import deque
import socket
from threading import Event, Lock, Thread
from time import monotonic, time_ns

from ..core.protocol import Frame, Msg, StreamDecoder, encode_frame
from .storage_sqlite import SQLiteStorage


class RttTransport(ABC):
    @abstractmethod
    def connect(self):
        """Establish the stream, or raise OSError."""

    @abstractmethod
    def read(self, max_bytes: int, timeout_ms: int) -> bytes:
        """Read bytes. A timeout returns empty bytes. A lost stream raises OSError."""

    @abstractmethod
    def write(self, data: bytes):
        """Send all bytes or raise OSError."""

    @abstractmethod
    def close(self):
        """Release the stream and any owned resources."""


class TcpRttTransport(RttTransport):
    def __init__(self, host: str, port: int):
        self.host, self.port = host, port
        self.socket = None

    def connect(self):
        conn = socket.create_connection((self.host, self.port), timeout=0.3)
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            conn.close()
            raise
        self.socket = conn

    def read(self, max_bytes, timeout_ms):
        self.socket.settimeout(timeout_ms / 1000.0)
        try:
            data = self.socket.recv(max_bytes)
        except TimeoutError:
            return b""
        if not data:
            raise ConnectionError("RTT TCP stream closed")
        return data

    def write(self, data):
        self.socket.settimeout(0.15)
        self.socket.sendall(data)

    def close(self):
        if self.socket is not None:
            self.socket.close()
            self.socket = None


class RttWatcher:
    def __init__(self, transport: RttTransport, db_path, *, reconnect_interval_ms=150,
                 heartbeat_interval_ms=50, heartbeat_timeout_ms=200,
                 on_frame=lambda *args: None, on_state=lambda *args: None):
        self.transport = transport
        self.db_path = db_path
        self.interval_s = reconnect_interval_ms / 1000.0
        self.heartbeat_s = heartbeat_interval_ms / 1000.0
        # 200 ms 是扫频安全看门狗；普通只读无线监控链路允许最高 1.5 s 无线抖动再判重连。
        self.dead_s = max(1.5, heartbeat_timeout_ms / 1000.0)
        self.on_frame = on_frame
        self.on_state = on_state
        self._halt = Event()
        self._lock = Lock()
        self._queued = deque()
        self._boot_id = None
        self._seq = 0
        self.rx_bytes = 0
        self._thread = Thread(target=self._run, name="RTT capture", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._halt.set()
        self._thread.join()

    def _next_seq(self):
        self._seq = ((self._seq + 1) & 0xffffffff) or 1
        return self._seq

    def send(self, command: Msg, payload: bytes = b"") -> int:
        if command not in (Msg.SET_PARAM, Msg.RESET_PARAMS, Msg.SWEEP_START,
                           Msg.SWEEP_STOP, Msg.SET_SUBSCRIPTION):
            raise ValueError("Unsupported command from the desktop")
        with self._lock:
            if self._boot_id is None or self._halt.is_set():
                raise ConnectionError("车辆注册表尚未就绪")
            if len(self._queued) >= 64:
                raise ConnectionError("RTT 下行队列已满")
            seq = self._next_seq()
            self._queued.append(Frame(command, self._boot_id, seq, 0, payload))
            return seq

    def _boot(self, boot_id=None):
        with self._lock:
            self._boot_id = boot_id
            self._queued.clear()

    def _send_link_frame(self, command, boot_id):
        with self._lock:
            frame = Frame(command, boot_id, self._next_seq(), 0)
        self.transport.write(encode_frame(frame))

    def _run(self):
        storage = None
        try:
            storage = SQLiteStorage(self.db_path)
            while not self._halt.is_set():
                try:
                    self.transport.connect()
                    self.on_state("等待车辆注册表")
                    self._consume(storage)
                except OSError as exc:
                    if not self._halt.is_set():
                        self.on_state(f"等待车辆 · {exc}")
                finally:
                    self._boot()
                    self.transport.close()
                self._halt.wait(self.interval_s)
        except Exception as exc:
            self.on_state(f"采集失败 · {exc}")
        finally:
            if storage:
                storage.close()

    def _consume(self, storage):
        boot, uid = None, None
        decoder = StreamDecoder()
        heartbeat_at = request_at = last_rx = monotonic()
        while not self._halt.is_set():
            now = monotonic()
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
                if now >= heartbeat_at:
                    self._send_link_frame(Msg.HEARTBEAT, boot)
                    heartbeat_at = now + self.heartbeat_s
                with self._lock:
                    batch = list(self._queued)
                    self._queued.clear()
                for item in batch:
                    self.transport.write(encode_frame(item))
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
                    boot = None
                    self._boot()
                    request_at = last_rx
                    self.on_state("等待车辆注册表")
                if msg == Msg.MANIFEST:
                    if boot != point.boot_id:
                        boot = point.boot_id
                        self._boot(boot)
                    heartbeat_at = last_rx
                    self.on_state("已连接")
                self.on_frame(point, msg, data)
