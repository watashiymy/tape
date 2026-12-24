"""照 baostock 协议回话的本机假服务器，用来模拟「登录不回」「取到一半不回」「断开」。"""
import json
import socket
import threading
import zlib
from datetime import date, timedelta

LOGIN, LOGOUT, FACTORS, CALENDAR, ALL_STOCK, BASIC, KLINES, SNAPSHOT = (
    "00", "02", "15", "33", "35", "45", "95", "98")
_COMPRESSED = {KLINES}
PAGE = 2000


def _days(start: str, end: str) -> list[date]:
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


class FakeBaostock:
    """faults：请求类型 → 一串毛病，每来一次这种请求用掉一个；写成单个字符串就是每次都这样。"""

    def __init__(self, faults=None, trickle_s: float = 0.05):
        self.faults = dict(faults or {})
        self.trickle_s = trickle_s
        self.requests: list[str] = []
        self._closing = threading.Event()
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._closing.set()
        self._server.close()

    def count(self, kind: str) -> int:
        return self.requests.count(kind)

    def _accept(self):
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn:
            buffer = b""
            while not self._closing.is_set():
                try:
                    chunk = conn.recv(8192)
                    if not chunk:
                        return
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if not self._answer(conn, line.decode()):
                            return
                except OSError:
                    return

    def _next_fault(self, kind: str) -> str | None:
        fault = self.faults.get(kind)
        if isinstance(fault, list):
            return fault.pop(0) if fault else None
        return fault

    def _answer(self, conn, request: str) -> bool:
        kind, body = request[:21].split("\1")[1], request[21:].split("\1")
        self.requests.append(kind)
        fault = self._next_fault(kind)
        if fault == "silent":
            self._closing.wait()
            return False
        if fault == "close":
            return False
        reply = self._reply(kind, body)
        if fault == "half":
            conn.sendall(reply[:len(reply) // 2])
            self._closing.wait()
            return False
        if fault == "trickle":
            for i in range(0, len(reply), max(1, len(reply) // 10)):
                conn.sendall(reply[i:i + max(1, len(reply) // 10)])
                self._closing.wait(self.trickle_s)
            return True
        conn.sendall(reply)
        return True

    def _reply(self, kind: str, body: list[str]) -> bytes:
        text = "\1".join(self._payload(kind, body)) + "\1"
        payload = text.encode()
        if kind in _COMPRESSED:
            payload = zlib.compress(payload)
        header = f"00.9.40\1{int(kind) + 1:02d}\1{len(payload):010d}"
        return header.encode() + payload + b"<![CDATA[]]>\n"

    def _payload(self, kind: str, body: list[str]) -> list[str]:
        head = ["0", "success", body[0], "anonymous"]
        if kind in (LOGIN, LOGOUT):
            return head
        page = body[2]
        if kind == CALENDAR:
            rows = [[str(d), "1" if d.weekday() < 5 else "0"] for d in _days(body[4], body[5])]
            return [*head, page, str(PAGE), self._page(rows, page), body[4], body[5],
                    "calendar_date,is_trading_day"]
        if kind == KLINES:
            fields = body[5].split(",")
            rows = [[self._cell(f, d) for f in fields]
                    for d in _days(body[6], body[7]) if d.weekday() < 5]
            return [*head, page, str(PAGE), self._page(rows, page), body[4], body[5],
                    body[6], body[7], body[8], body[9]]
        if kind == FACTORS:
            return [*head, page, str(PAGE), json.dumps({"record": []}), body[4], body[5], body[6],
                    "code,dividOperateDate,foreAdjustFactor,backAdjustFactor,adjustFactor"]
        raise AssertionError(f"假服务器不认识请求 {kind}")

    @staticmethod
    def _page(rows: list, page: str) -> str:
        at = (int(page) - 1) * PAGE
        return json.dumps({"record": rows[at:at + PAGE]})

    @staticmethod
    def _cell(field: str, day: date) -> str:
        return {"date": str(day), "volume": "1000000", "amount": "100000000",
                "tradestatus": "1", "isST": "0"}.get(field, "10.0")
