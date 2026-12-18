"""Pretend PLC for testing "plc" mode on your own PC.
Run:  python fake_plc.py   then set ip 127.0.0.1 and port 5020 for a machine in config.json."""
import socketserver
import struct
import time

START = time.time()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        request = self.request.recv(12)
        tid, _, _, unit, function, _, count = struct.unpack(">HHHBBHH", request)
        seconds = int(time.time() - START)
        running = 0 if seconds % 60 >= 45 else 1        # stops 15 s every minute
        values = [running, seconds // 4 % 65536, seconds // 120, 0 if running else 1]
        body = struct.pack(f">BB{count}H", function, count * 2, *values[:count])
        self.request.sendall(struct.pack(">HHHB", tid, 0, len(body) + 1, unit) + body)


print("Fake PLC on port 5020. Press Ctrl+C to stop.")
socketserver.ThreadingTCPServer(("127.0.0.1", 5020), Handler).serve_forever()
