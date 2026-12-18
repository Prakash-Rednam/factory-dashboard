"""Factory dashboard: machine monitoring and material planning.   Run:  python app.py"""
import asyncio
import csv
import hashlib
import hmac
import io
import json
import secrets
import sys
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from getpass import getpass
from urllib.parse import parse_qs

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

import collector
import planning
from collector import CONFIG, HERE, query

SHIFTS = CONFIG["shifts"]
LOGIN_FILE = HERE / "login.json"
sessions = set()


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(collector.run())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

LOGIN_PAGE = """<!doctype html><meta charset="utf-8"><title>Login</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<body style="margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
font-family:Segoe UI,Arial;background:linear-gradient(135deg,#0f172a,#0072bc)">
<form method="post" style="background:#fff;padding:32px;border-radius:16px;width:320px;border-top:6px solid #e31837">
<h2 style="color:#0072bc;margin-top:0">{company}</h2><p style="color:#b3261e">{msg}</p>
<p>Login ID<br><input name="user" required style="width:100%;padding:10px;box-sizing:border-box"></p>
<p>Password<br><input name="password" type="password" required style="width:100%;padding:10px;box-sizing:border-box"></p>
<button style="width:100%;padding:12px;background:#0072bc;color:#fff;border:0;border-radius:8px">Log in</button>
</form>"""


def hashed(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000).hex()


@app.middleware("http")
async def require_login(request: Request, call_next):
    if request.url.path != "/login" and request.cookies.get("factory_session") not in sessions:
        if request.url.path.startswith("/api"):
            return JSONResponse({"error": "login required"}, 401)
        return RedirectResponse("/login")
    return await call_next(request)


@app.api_route("/login", methods=["GET", "POST"])
async def login(request: Request):
    msg = ""
    if request.method == "POST":
        form = parse_qs((await request.body()).decode())
        user, password = form.get("user", [""])[0], form.get("password", [""])[0]
        saved = json.loads(LOGIN_FILE.read_text())
        ok_password = hmac.compare_digest(hashed(password, saved["salt"]), saved["hash"])
        if hmac.compare_digest(user.encode(), saved["user"].encode()) and ok_password:
            token = secrets.token_urlsafe(32)
            sessions.add(token)
            response = RedirectResponse("/", 303)
            response.set_cookie("factory_session", token, httponly=True, samesite="strict")
            return response
        await asyncio.sleep(2)
        msg = "Wrong ID or password"
    return HTMLResponse(LOGIN_PAGE.replace("{company}", CONFIG["company"]).replace("{msg}", msg))


@app.get("/")
def machines_page():
    return FileResponse(HERE / "static" / "machines.html")


@app.get("/planning")
def planning_page():
    return FileResponse(HERE / "static" / "planning.html")


def today():
    return (datetime.now() - timedelta(hours=SHIFTS["A"][0])).date()


def window(day, shift):
    first, last = SHIFTS[shift] if shift in SHIFTS else (SHIFTS["A"][0], SHIFTS["A"][0])
    start, end = datetime.combine(day, time(first)), datetime.combine(day, time(last))
    if end <= start:
        end += timedelta(days=1)
    return start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")


def pct(a, b):
    return round(100 * a / b, 1) if b else 0


def summary(day, shift):
    start, end = window(day, shift)
    hourly = query("SELECT * FROM hourly WHERE hour>=? AND hour<?", (start, end))
    machines = []
    for m in CONFIG["machines"]:
        mine = [h for h in hourly if h["machine"] == m["name"]]
        total = {k: sum(h[k] for h in mine) for k in ("good", "bad", "run_s", "down_s", "ideal_s")}
        parts = total["good"] + total["bad"]
        a = pct(total["run_s"], total["run_s"] + total["down_s"])
        p = pct(total["ideal_s"], total["run_s"])
        q = pct(total["good"], parts)
        live = collector.status.get(m["name"], {"running": False, "online": False})
        machines.append({"name": m["name"], "type": m["type"], **total, **live,
                         "availability": a, "performance": p, "quality": q,
                         "oee": round(a * p * q / 10000, 1)})
    stops = query("SELECT * FROM stops WHERE start>=? AND start<? ORDER BY start DESC", (start, end))
    return {"company": CONFIG["company"], "mode": CONFIG["mode"], "day": str(day),
            "machines": machines, "stops": stops, "reasons": list(CONFIG["reasons"].values()),
            "shifts": SHIFTS}


@app.get("/api/summary")
def api_summary(day: date | None = None, shift: str = "ALL"):
    return summary(day or today(), shift)


class Reason(BaseModel):
    id: int
    reason: str


@app.post("/api/reason")
def set_reason(r: Reason):
    if r.reason not in CONFIG["reasons"].values():
        return JSONResponse({"error": "unknown reason"}, 400)
    query("UPDATE stops SET reason=? WHERE id=?", (r.reason, r.id))
    return {"ok": True}


def safe(value):  # stop Excel treating text as a formula
    return "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value


@app.get("/api/export")
def export(kind: str = "machines", day: date | None = None, shift: str = "ALL"):
    day = day or today()
    data = summary(day, shift)
    if kind == "stops":
        columns, items = ["machine", "start", "end", "seconds", "reason"], data["stops"]
    else:
        columns = ["name", "type", "good", "bad", "run_s", "down_s",
                   "availability", "performance", "quality", "oee"]
        items = data["machines"]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    writer.writerows([safe(i[c]) for c in columns] for i in items)
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{kind}_{day}.csv"'})


@app.get("/api/planning")
def api_planning():
    try:
        return planning.plan()
    except (KeyError, ValueError) as error:
        return {"error": f"Problem in a CSV file: {error!r}"}


if __name__ == "__main__":
    if not LOGIN_FILE.exists():
        user = input("New login ID: ").strip()
        password = getpass("New password (8+ characters, hidden while typing): ")
        if not user or len(password) < 8 or password != getpass("Type it again: "):
            sys.exit("Not saved. Run again.")
        salt = secrets.token_hex(16)
        LOGIN_FILE.write_text(json.dumps({"user": user, "salt": salt, "hash": hashed(password, salt)}))
    print("Open http://localhost:8001")
    uvicorn.run(app, host="127.0.0.1", port=8001)
