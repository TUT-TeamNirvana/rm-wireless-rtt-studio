"""Binary RTT TCP stream exposed by an external J-Link session."""

from .transport_base import TcpRttTransport


class JLinkTransport(TcpRttTransport):
    def __init__(self, host="127.0.0.1", rtt_port=19021):
        super().__init__(host, rtt_port)
