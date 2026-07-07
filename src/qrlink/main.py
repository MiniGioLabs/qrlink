"""
qrlink — Instant QR codes with scan tracking. No accounts.
"""
import io
import hashlib
import base64
import time
from datetime import datetime, timezone
from pathlib import Path

import qrcode
import aiosqlite
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

app = FastAPI(title="qrlink")

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DB_PATH = BASE_DIR / "qrlink.db"
TEMPLATES_DIR = BASE_DIR / "templates"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------
async def get_db():
    db = await aiosqlite.connect(str(DB_PATH))
    db.row_factory = aiosqlite.Row
    return db

async def init_db(db):
    await db.execute("""
        CREATE TABLE IF NOT EXISTS links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE NOT NULL,
            url TEXT NOT NULL,
            created_at TEXT NOT NULL,
            qr_svg TEXT
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS scans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link_id INTEGER NOT NULL,
            scanned_at TEXT NOT NULL,
            user_agent TEXT,
            ip TEXT
        )
    """)
    await db.commit()

@app.on_event("startup")
async def startup():
    db = await get_db()
    await init_db(db)
    await db.close()

def make_token(url: str) -> str:
    """Deterministic short token from URL + timestamp to avoid collisions."""
    raw = f"{url}:{time.time()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:8]

def qr_svg_data_uri(url: str) -> str:
    """Generate QR code as inline SVG data URI."""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="white", back_color="transparent")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/png;base64,{b64}"

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(request, "index.html")

@app.post("/create", response_class=HTMLResponse)
async def create_link(request: Request, url: str = Form(...)):
    url = url.strip()
    if not url:
        return HTMLResponse('<p class="text-red-400 text-sm mt-2">Please enter a URL</p>')

    # Auto-add https if missing
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    token = make_token(url)
    db = await get_db()
    try:
        await db.execute(
            "INSERT INTO links (token, url, created_at) VALUES (?, ?, ?)",
            (token, url, datetime.now(timezone.utc).isoformat())
        )
        await db.commit()
    except Exception:
        # Token collision — regenerate with a different seed
        token = make_token(url + str(time.time_ns()))
        await db.execute(
            "INSERT INTO links (token, url, created_at) VALUES (?, ?, ?)",
            (token, url, datetime.now(timezone.utc).isoformat())
        )
        await db.commit()

    link_id = db.total_changes  # rough, but good enough
    await db.close()

    short_url = f"https://qrlink.minigio.dev/{token}" if "minigio.dev" in str(request.base_url) else str(request.base_url) + token
    qr_data = qr_svg_data_uri(short_url)

    return HTMLResponse(f"""
    <div id="result" class="mt-6 space-y-4">
        <div class="bg-zinc-800 border border-zinc-700 rounded-2xl p-5 flex flex-col items-center">
            <img src="{qr_data}" alt="QR Code" class="w-56 h-56 rounded-xl bg-white p-2">
            <p class="text-zinc-400 text-xs mt-3">Scan to open link</p>
        </div>
        <div class="bg-zinc-800 border border-zinc-700 rounded-2xl p-4">
            <p class="text-zinc-400 text-xs mb-1">Short link</p>
            <div class="flex items-center gap-2">
                <code class="flex-1 min-w-0 bg-zinc-900 text-indigo-400 px-3 py-2 rounded-lg text-sm truncate">{short_url}</code>
                <button onclick="navigator.clipboard.writeText('{short_url}')"
                        class="shrink-0 bg-indigo-600 hover:bg-indigo-500 text-white text-xs px-3 py-2 rounded-lg transition">
                    Copy
                </button>
            </div>
        </div>
        <div class="flex gap-2">
            <a href="/s/{token}" class="flex-1 text-center bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-300 text-sm py-2.5 rounded-xl transition">
                View stats →
            </a>
        </div>
    </div>
    """)

@app.get("/s/{token}", response_class=HTMLResponse)
async def link_stats(request: Request, token: str):
    db = await get_db()
    row = await db.execute_fetchall("SELECT id, url, created_at FROM links WHERE token = ?", (token,))
    if not row:
        raise HTTPException(status_code=404, detail="Link not found")

    link_id, url, created_at = row[0]

    scans = await db.execute_fetchall(
        "SELECT scanned_at, user_agent, ip FROM scans WHERE link_id = ? ORDER BY scanned_at DESC LIMIT 50",
        (link_id,)
    )
    total_scans = await db.execute_fetchall(
        "SELECT COUNT(*) FROM scans WHERE link_id = ?", (link_id,)
    )
    await db.close()

    scan_count = total_scans[0][0]

    # Parse user agents for display
    scan_rows = []
    for s in scans:
        ua = s[1] or "Unknown"
        # Shorten common UAs
        if "iPhone" in ua:
            ua_short = "📱 iPhone"
        elif "Android" in ua:
            ua_short = "📱 Android"
        elif "Macintosh" in ua or "Mac OS" in ua:
            ua_short = "💻 Mac"
        elif "Windows" in ua:
            ua_short = "🖥 Windows"
        elif "Linux" in ua:
            ua_short = "🐧 Linux"
        elif "bot" in ua.lower() or "crawler" in ua.lower():
            ua_short = "🤖 Bot"
        else:
            ua_short = ua[:50]
        scan_rows.append({
            "time": s[0],
            "ua": ua_short,
            "ip": (s[2] or "?")[:15]
        })

    return templates.TemplateResponse(request, "stats.html", {
        "token": token,
        "url": url,
        "created_at": created_at,
        "scan_count": scan_count,
        "scans": scan_rows
    })

@app.get("/api/stats/{token}")
async def api_stats(token: str):
    """htmx endpoint for live stats refresh."""
    db = await get_db()
    row = await db.execute_fetchall("SELECT id FROM links WHERE token = ?", (token,))
    if not row:
        raise HTTPException(status_code=404)
    link_id = row[0][0]
    total = await db.execute_fetchall("SELECT COUNT(*) FROM scans WHERE link_id = ?", (link_id,))
    scans = await db.execute_fetchall(
        "SELECT scanned_at, user_agent, ip FROM scans WHERE link_id = ? ORDER BY scanned_at DESC LIMIT 50",
        (link_id,)
    )
    await db.close()

    scan_rows = []
    for s in scans:
        ua = s[1] or "Unknown"
        if "iPhone" in ua:
            ua_short = "📱 iPhone"
        elif "Android" in ua:
            ua_short = "📱 Android"
        elif "Macintosh" in ua or "Mac OS" in ua:
            ua_short = "💻 Mac"
        elif "Windows" in ua:
            ua_short = "🖥 Windows"
        elif "Linux" in ua:
            ua_short = "🐧 Linux"
        elif "bot" in ua.lower() or "crawler" in ua.lower():
            ua_short = "🤖 Bot"
        else:
            ua_short = ua[:50]
        scan_rows.append({
            "time": s[0],
            "ua": ua_short
        })

    items = "".join(
        f'<div class="flex items-center justify-between py-2 border-b border-zinc-800 last:border-0">'
        f'<span class="text-zinc-400 text-xs">{r["time"][:16].replace("T"," ")}</span>'
        f'<span class="text-zinc-300 text-xs">{r["ua"]}</span>'
        f'</div>'
        for r in scan_rows
    )
    return HTMLResponse(f"""
    <span class="text-3xl font-bold text-indigo-400">{total[0][0]}</span>
    <span class="text-zinc-500 text-sm ml-2">total scans</span>
    <div class="mt-3 space-y-0" id="scan-list">{items}</div>
    """)


@app.get("/{token}", response_class=RedirectResponse)
async def redirect_link(request: Request, token: str):
    db = await get_db()
    row = await db.execute_fetchall("SELECT id, url FROM links WHERE token = ?", (token,))
    if not row:
        raise HTTPException(status_code=404, detail="Link not found")
    link_id = row[0][0]
    target_url = row[0][1]

    # Log the scan
    ua = request.headers.get("user-agent", "")
    ip = request.client.host if request.client else ""
    await db.execute(
        "INSERT INTO scans (link_id, scanned_at, user_agent, ip) VALUES (?, ?, ?, ?)",
        (link_id, datetime.now(timezone.utc).isoformat(), ua, ip)
    )
    await db.commit()
    await db.close()

    return RedirectResponse(url=target_url, status_code=302)
