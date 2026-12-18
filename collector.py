"""Reads each machine's PLC (Modbus TCP, READ ONLY) and saves counts and stoppages.

Four holding registers per machine, starting at "address" in config.json:
  +0 running (1 = running, 0 = stopped)
  +1 good part counter
  +2 bad part counter
  +3 stop reason code (0 = not given)
"""
import asyncio
import json
import random
import socket
import sqlite3
import struct
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
DB = HERE / f"machines_{CONFIG['mode']}.db"   # test data and real data stay separate
REASONS = CONFIG["reasons"]
status = {}   # latest reading of each machine
_last = {}    # previous reading, used to work out the change
_sim = {}


def query(sql, params=()):
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        with con:
            return [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def init_db():
    query("""CREATE TABLE IF NOT EXISTS hourly(machine TEXT, hour TEXT, good INTEGER,
             bad INTEGER, run_s REAL, down_s REAL, ideal_s REAL, PRIMARY KEY(machine, hour))""")
    query("""CREATE TABLE IF NOT EXISTS stops(id INTEGER PRIMARY KEY, machine TEXT,
             start TEXT, end TEXT, seconds REAL, reason TEXT, open INTEGER)""")
    query("UPDATE stops SET open=0")


def _receive(sock, n):
    data = b""
    while len(data) < n:
        part = sock.recv(n - len(data))
        if not part:
            raise OSError("PLC closed the connection")
        data += part
    return data


def read_registers(ip, port, unit, address, count=4):
    """Modbus function 3: read holding registers."""
    with socket.create_connection((ip, port), timeout=1.5) as sock:
        sock.sendall(struct.pack(">HHHBBHH", 1, 0, 6, unit, 3, address, count))
        _, _, length, _ = struct.unpack(">HHHB", _receive(sock, 7))
        body = _receive(sock, length - 1)
    if body[0] != 3 or body[1] != count * 2:
        raise OSError(f"PLC error reply: {body.hex()}")
    return struct.unpack(f">{count}H", body[2:])


def simulate(m):
    s = _sim.setdefault(m["name"], [1, 0, 0, 0])
    if s[0] and random.random() < 0.03:
        s[0], s[3] = 0, random.randint(0, 9)
    elif not s[0] and random.random() < 0.15:
        s[0], s[3] = 1, 0
    if s[0] and random.random() < CONFIG["poll_seconds"] / m["ideal_cycle_s"]:
        s[2 if random.random() < 0.02 else 1] += 1
    return tuple(s)


def change(new, old):
    if new >= old:
        return new - old
    if old > 60000:          # 16-bit counter rolled over
        return new + 65536 - old
    return new               # counter was reset on the machine


def record(m, values, now):
    """Save what happened since the previous reading."""
    name = m["name"]
    running, good, bad, code = values
    previous = _last.get(name)
    _last[name] = (now, good, bad)
    status[name] = {"running": bool(running), "online": True}
    if previous is None:     # first reading only sets the starting point
        return
    seconds = min(now - previous[0], CONFIG["poll_seconds"] * 3)
    d_good, d_bad = change(good, previous[1]), change(bad, previous[2])
    stamp = datetime.fromtimestamp(now).isoformat(timespec="seconds")
    query("""INSERT INTO hourly VALUES(?,?,?,?,?,?,?) ON CONFLICT(machine, hour) DO UPDATE SET
             good=good+excluded.good, bad=bad+excluded.bad, run_s=run_s+excluded.run_s,
             down_s=down_s+excluded.down_s, ideal_s=ideal_s+excluded.ideal_s""",
          (name, stamp[:13] + ":00:00", d_good, d_bad, seconds if running else 0,
           0 if running else seconds, (d_good + d_bad) * m["ideal_cycle_s"]))

    stop = (query("SELECT * FROM stops WHERE machine=? AND open=1", (name,)) or [None])[0]
    if running:
        if stop:
            query("UPDATE stops SET open=0, end=? WHERE id=?", (stamp, stop["id"]))
        return
    reason = REASONS.get(str(code), "Not entered" if code == 0 else f"Code {code}")
    # long stops are split every hour, so each shift gets its own share
    if stop and stop["start"][:13] != stamp[:13]:
        query("UPDATE stops SET open=0 WHERE id=?", (stop["id"],))
        reason = stop["reason"] if stop["reason"] != "Not entered" else reason
        stop = None
    if not stop:
        query("INSERT INTO stops(machine,start,end,seconds,reason,open) VALUES(?,?,?,?,?,1)",
              (name, stamp, stamp, seconds, reason))
    else:
        query("UPDATE stops SET end=?, seconds=seconds+?, reason=? WHERE id=?",
              (stamp, seconds, stop["reason"] if stop["reason"] != "Not entered" else reason, stop["id"]))


async def poll(m):
    while True:
        try:
            if CONFIG["mode"] == "sim":
                values = simulate(m)
            else:
                values = await asyncio.to_thread(
                    read_registers, m["ip"], m["port"], m["unit"], m["address"])
            record(m, values, time.time())
        except (OSError, struct.error, IndexError) as error:
            status[m["name"]] = {"running": False, "online": False}
            if _last.pop(m["name"], None):
                print(f"{m['name']}: no signal ({error})")
        except sqlite3.Error as error:
            print(f"Database error: {error}")
        await asyncio.sleep(CONFIG["poll_seconds"])


async def run():
    init_db()
    await asyncio.gather(*(poll(m) for m in CONFIG["machines"]))
