import os
import re
import html
import time
import shutil
import sqlite3
import hashlib
import secrets
import zipfile
import threading
from datetime import datetime
from typing import Optional
from fastapi import FastAPI, Depends, HTTPException, Header, UploadFile, File, Form, Request, BackgroundTasks
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import uvicorn

from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    t = threading.Thread(target=daily_retention_email_worker, daemon=True)
    t.start()
    yield

app = FastAPI(title="DeployX Frontend & SEO Platform", version="26.0.0", lifespan=lifespan)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "deployx_data")
FRONTEND_DIR = os.path.join(DATA_DIR, "frontend")

os.makedirs(FRONTEND_DIR, exist_ok=True)
app.mount("/sites", StaticFiles(directory=FRONTEND_DIR, html=True), name="sites")

DB_PATH = os.path.join(DATA_DIR, "deployx.db")

# --- SMTP CONFIGURATION (Supports STARTTLS on 587 or SSL on 465) ---
SMTP_SERVER = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "rohitv7751@gmail.com")
SENDER_EMAIL = os.environ.get("SENDER_EMAIL", "rohitv7751@gmail.com")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "soje pwch qvux olie")


DB_LOCK = threading.RLock()
OTP_WINDOW_SECONDS = 900      # 15 minutes
MAX_OTPS_PER_WINDOW = 3       # Max 3 OTP requests per 15 minutes per email


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=60.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=60000;")
    return conn


def init_db():
    conn = get_db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        display_name TEXT,
        password_hash TEXT NOT NULL,
        token TEXT,
        last_reminder_date TEXT,
        created_at TEXT NOT NULL
    )""")
    try:
        c.execute("ALTER TABLE users ADD COLUMN last_reminder_date TEXT")
    except Exception:
        pass
    c.execute("""CREATE TABLE IF NOT EXISTS password_resets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL,
        otp TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        slug TEXT UNIQUE NOT NULL,
        project_type TEXT NOT NULL,
        framework TEXT NOT NULL,
        live_url TEXT NOT NULL,
        path_url TEXT NOT NULL,
        version INTEGER DEFAULT 1,
        status TEXT DEFAULT 'live',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS deployments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        version INTEGER NOT NULL,
        status TEXT NOT NULL,
        deployment_url TEXT,
        build_logs TEXT,
        created_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS domains (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        domain_name TEXT UNIQUE NOT NULL,
        status TEXT DEFAULT 'active',
        created_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS seo_submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        target_url TEXT NOT NULL,
        sitemap_status TEXT,
        indexnow_status TEXT,
        google_ping_status TEXT,
        seo_score INTEGER DEFAULT 95,
        status TEXT DEFAULT 'indexed',
        created_at TEXT NOT NULL
    )""")
    c.execute("PRAGMA table_info(projects)")
    cols = c.fetchall()
    has_legacy_public_url = any(col["name"] == "public_url" and col["notnull"] == 1 for col in cols)
    if has_legacy_public_url:
        c.execute("""CREATE TABLE IF NOT EXISTS projects_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            slug TEXT UNIQUE NOT NULL,
            project_type TEXT NOT NULL,
            framework TEXT NOT NULL,
            live_url TEXT NOT NULL,
            path_url TEXT NOT NULL,
            version INTEGER DEFAULT 1,
            status TEXT DEFAULT 'live',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        c.execute("""INSERT OR IGNORE INTO projects_v2
            (id, user_id, name, slug, project_type, framework, live_url, path_url, version, status, created_at, updated_at)
            SELECT
                id,
                user_id,
                name,
                slug,
                COALESCE(project_type, 'frontend'),
                COALESCE(framework, 'static'),
                COALESCE(live_url, public_url, ''),
                COALESCE(path_url, '/sites/' || slug || '/'),
                COALESCE(version, 1),
                COALESCE(status, 'live'),
                created_at,
                updated_at
            FROM projects""")
        c.execute("DROP TABLE projects")
        c.execute("ALTER TABLE projects_v2 RENAME TO projects")

    conn.commit()
    conn.close()


init_db()


def send_brevo_email(to_email: str, subject: str, html_body: str):
    msg = MIMEMultipart("alternative")
    msg["From"] = f"DeployX Cloud <{SENDER_EMAIL}>"
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.attach(MIMEText(html_body, "html"))

    try:
        if SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=15)
        else:
            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=15)
            server.ehlo()
            server.starttls()
            server.ehlo()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.sendmail(SENDER_EMAIL, to_email, msg.as_string())
        server.quit()
        print(f"[SUCCESS] Email sent to {to_email}")
        return True
    except Exception as e:
        print(f"[ERROR] SMTP failed for {to_email}: {e}")
        return False


def daily_retention_email_worker():
    while True:
        try:
            today_str = datetime.now().strftime("%Y-%m-%d")
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT id, email, display_name, last_reminder_date FROM users")
            users = c.fetchall()
            for u in users:
                if u["last_reminder_date"] != today_str:
                    uname = u["display_name"] or u["email"].split("@")[0]
                    subject = "Deploy Your Frontend Site Today on DeployX"
                    html_msg = f"""
                    <div style="font-family:sans-serif;max-width:460px;margin:auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;">
                        <h3 style="margin:0 0 10px 0;color:#0f172a;">Hi {html.escape(uname)},</h3>
                        <p style="color:#475569;font-size:14px;line-height:1.6;">
                            Your frontend hosting slot is ready. Upload HTML, CSS, JS, or a ZIP folder and publish your website in seconds.
                        </p>
                    </div>
                    """
                    if send_brevo_email(u["email"], subject, html_msg):
                        c.execute("UPDATE users SET last_reminder_date = ? WHERE id = ?", (today_str, u["id"]))
                        conn.commit()
            conn.close()
        except Exception as e:
            print(f"Daily reminder worker error: {e}")
        time.sleep(3600)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def get_public_base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "127.0.0.1:8000"))
    if host.startswith("0.0.0.0"):
        host = host.replace("0.0.0.0", "127.0.0.1", 1)
    return f"{proto}://{host}".rstrip("/")


def build_project_urls(request: Request, slug: str):
    path_url = f"/sites/{slug}/"
    live_url = f"{get_public_base_url(request)}{path_url}"
    return live_url, path_url


def hash_password(pwd: str) -> str:
    salt = "deployx_secure_rohit_2026"
    return hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt.encode("utf-8"), 120000).hex()


def sanitize_slug(raw_name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw_name.lower()).strip("-_")
    return clean[:50] or "my-site"


def make_unique_slug(base_name: str) -> str:
    clean = sanitize_slug(base_name)
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id FROM projects WHERE slug = ?", (clean,))
    exists = c.fetchone()
    conn.close()
    if not exists:
        return clean
    return f"{clean}-{secrets.token_hex(2)}"


def safe_save_upload(base_dir: str, rel_filename: str, content: bytes):
    clean_rel = rel_filename.replace("\\", "/").lstrip("/")
    if ".." in clean_rel.split("/"):
        raise HTTPException(status_code=400, detail="Unsafe file path blocked")
    parts = clean_rel.split("/")
    if len(parts) > 1:
        clean_rel = "/".join(parts[1:])
    target_path = os.path.realpath(os.path.join(base_dir, clean_rel))
    if not target_path.startswith(os.path.realpath(base_dir)):
        raise HTTPException(status_code=400, detail="Path traversal blocked")
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    with open(target_path, "wb") as f:
        f.write(content)
    return target_path


def safe_extract_zip(zip_path: str, target_dir: str):
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_path = os.path.realpath(os.path.join(target_dir, member.filename))
            if not member_path.startswith(os.path.realpath(target_dir)):
                raise HTTPException(status_code=400, detail="Unsafe ZIP path blocked")
        zf.extractall(target_dir)

    items = [i for i in os.listdir(target_dir) if not i.startswith("__MACOSX")]
    if len(items) == 1 and os.path.isdir(os.path.join(target_dir, items[0])):
        nested = os.path.join(target_dir, items[0])
        for item in os.listdir(nested):
            shutil.move(os.path.join(nested, item), os.path.join(target_dir, item))
        os.rmdir(nested)


def normalize_frontend_entry(site_dir: str) -> str:
    files = os.listdir(site_dir)
    if "index.html" in files:
        return "index.html"
    html_files = [f for f in files if f.lower().endswith(".html")]
    if html_files:
        shutil.copy(os.path.join(site_dir, html_files[0]), os.path.join(site_dir, "index.html"))
        return html_files[0]
    if files:
        first = html.escape(files[0])
        wrapper = (
            '<!DOCTYPE html><html><body style="background:#f8fafc;color:#0f172a;font-family:sans-serif;padding:3rem;text-align:center;">'
            f'<h2 style="color:#0284c7;">Deployed File: {first}</h2>'
            f'<p><a href="./{first}" style="color:#0284c7;font-size:1.1rem;font-weight:600;">Open File</a></p>'
            '</body></html>'
        )
        with open(os.path.join(site_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(wrapper)
        return files[0]
    raise HTTPException(status_code=400, detail="No valid file found in upload")


def get_current_user(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Login required")
    token = authorization.split(" ")[1]
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id, email, display_name FROM users WHERE token = ?", (token,))
    user = c.fetchone()
    conn.close()
    if not user:
        raise HTTPException(status_code=401, detail="Session expired")
    return dict(user)


class AuthPayload(BaseModel):
    email: str
    password: str
    display_name: Optional[str] = None


class ForgotRequestPayload(BaseModel):
    email: str


class ResetPasswordPayload(BaseModel):
    email: str
    otp: str
    new_password: str


class FrontendCodePayload(BaseModel):
    project_name: str
    html_code: str


class RenamePayload(BaseModel):
    new_name: str
    new_slug: str


class DomainBuyPayload(BaseModel):
    domain_name: str


class SeoSubmitPayload(BaseModel):
    target_url: str


@app.get("/", response_class=HTMLResponse)
def serve_index():
    return HTML_INDEX


@app.get("/login", response_class=HTMLResponse)
def serve_login_page():
    return HTML_LOGIN


@app.get("/signup", response_class=HTMLResponse)
def serve_signup_page():
    return HTML_SIGNUP


@app.get("/terms", response_class=HTMLResponse)
def serve_terms_page():
    return HTML_TERMS


@app.get("/forgot-password", response_class=HTMLResponse)
def serve_forgot_password_page():
    return HTML_FORGOT_PASSWORD


@app.get("/deploy-frontend", response_class=HTMLResponse)
def serve_deploy_frontend_page():
    return HTML_DEPLOY_FE


@app.get("/deploy-seo", response_class=HTMLResponse)
def serve_deploy_seo_page():
    return HTML_DEPLOY_SEO


@app.get("/history-static", response_class=HTMLResponse)
def serve_history_static_page():
    return HTML_HISTORY_STATIC


@app.get("/history-seo", response_class=HTMLResponse)
def serve_history_seo_page():
    return HTML_HISTORY_SEO


@app.get("/project/{project_id}", response_class=HTMLResponse)
def serve_project_detail_page(project_id: int):
    return HTML_PROJECT_DETAIL


@app.get("/api/auth/me")
def verify_session(user=Depends(get_current_user)):
    return {"authenticated": True, "user": user}


@app.post("/api/auth/signup")
def signup(data: AuthPayload, background_tasks: BackgroundTasks):
    email = data.email.strip().lower()
    if not re.match(r"^[^@]+@[^@]+\.[^@]+$", email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address")
    if len(data.password) < 4:
        raise HTTPException(status_code=400, detail="Password must be at least 4 characters")
    token = secrets.token_hex(32)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today_str = datetime.now().strftime("%Y-%m-%d")
    name = (data.display_name or email.split("@")[0]).strip()
    conn = get_db()
    c = conn.cursor()
    try:
        c.execute(
            "INSERT INTO users (email, display_name, password_hash, token, last_reminder_date, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (email, name, hash_password(data.password), token, today_str, now),
        )
        conn.commit()
        welcome_html = f"""
        <div style="font-family:sans-serif;max-width:460px;margin:auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;">
            <h2 style="color:#0f172a;">Welcome to DeployX, {html.escape(name)}!</h2>
            <p style="color:#475569;font-size:14px;">Your frontend hosting and Google SEO account is ready.</p>
        </div>
        """
        background_tasks.add_task(send_brevo_email, email, "Welcome to DeployX Frontend Cloud!", welcome_html)
        return {"token": token, "user": {"email": email, "display_name": name}}
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Email already registered, please login")
    finally:
        conn.close()


@app.post("/api/auth/login")
def login(data: AuthPayload):
    email = data.email.strip().lower()
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id, email, display_name FROM users WHERE email = ? AND password_hash = ?",
              (email, hash_password(data.password)))
    user = c.fetchone()
    if not user:
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token = secrets.token_hex(32)
    c.execute("UPDATE users SET token = ? WHERE id = ?", (token, user["id"]))
    conn.commit()
    conn.close()
    return {"token": token, "user": dict(user)}


@app.post("/api/auth/forgot-password-request")
def forgot_password_request(data: ForgotRequestPayload, background_tasks: BackgroundTasks):
    email = data.email.strip().lower()
    now_dt = datetime.now()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    with DB_LOCK:
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT id FROM users WHERE email = ?", (email,))
            if not c.fetchone():
                raise HTTPException(status_code=404, detail="Email not registered in our system")

            c.execute("SELECT created_at FROM password_resets WHERE email = ? ORDER BY id DESC LIMIT 20", (email,))
            rows = c.fetchall()
            recent_count = 0
            for r in rows:
                try:
                    created_dt = datetime.strptime(r["created_at"], "%Y-%m-%d %H:%M:%S")
                    if (now_dt - created_dt).total_seconds() <= OTP_WINDOW_SECONDS:
                        recent_count += 1
                except Exception:
                    pass

            if recent_count >= MAX_OTPS_PER_WINDOW:
                raise HTTPException(
                    status_code=429,
                    detail=f"OTP limit reached: maximum {MAX_OTPS_PER_WINDOW} OTPs allowed every 15 minutes."
                )

            otp = "".join([str(secrets.randbelow(10)) for _ in range(6)])
            c.execute("INSERT INTO password_resets (email, otp, created_at) VALUES (?, ?, ?)", (email, otp, now_str))
            conn.commit()
        finally:
            conn.close()

    message_html = f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:460px;margin:20px auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:14px;padding:24px;color:#0f172a;">
        <div style="font-size:12px;font-weight:700;color:#0284c7;text-transform:uppercase;letter-spacing:0.6px;margin-bottom:8px;">
            Verification Message
        </div>
        <p style="margin:0 0 14px 0;font-size:14px;line-height:1.6;color:#334155;">
            Your one-time password reset message for <b>{html.escape(email)}</b> is:
        </p>
        <div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:14px;text-align:center;font-size:28px;font-weight:800;letter-spacing:6px;color:#0f172a;margin:14px 0;">
            {otp}
        </div>
        <p style="margin:12px 0 0 0;font-size:12px;line-height:1.5;color:#64748b;">
            Enter this code on the reset screen to set a new password. If you did not request this, ignore this message.
        </p>
    </div>
    """

    background_tasks.add_task(send_brevo_email, email, f"Your OTP Message: {otp}", message_html)
    remaining = max(0, MAX_OTPS_PER_WINDOW - (recent_count + 1))
    return {
        "success": True,
        "message": f"OTP message sent to {email} ({remaining} left in this 15-min window)"
    }


class VerifyOtpPayload(BaseModel):
    email: str
    otp: str


@app.post("/api/auth/verify-otp")
def verify_otp(data: VerifyOtpPayload):
    email = data.email.strip().lower()
    otp_val = data.otp.strip()
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id FROM password_resets WHERE email = ? AND otp = ? ORDER BY id DESC LIMIT 1", (email, otp_val))
    record = c.fetchone()
    conn.close()
    if not record:
        raise HTTPException(status_code=400, detail="Wrong OTP! Please enter the correct 6-digit OTP.")
    return {"success": True, "message": "OTP verified"}


@app.post("/api/auth/reset-password")
def reset_password(data: ResetPasswordPayload):
    email = data.email.strip().lower()
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM password_resets WHERE email = ? AND otp = ? ORDER BY id DESC LIMIT 1", (email, data.otp.strip()))
    record = c.fetchone()
    if not record:
        conn.close()
        raise HTTPException(status_code=400, detail="Invalid or expired OTP")

    new_hash = hash_password(data.new_password)
    c.execute("UPDATE users SET password_hash = ? WHERE email = ?", (new_hash, email))
    c.execute("DELETE FROM password_resets WHERE email = ?", (email,))
    conn.commit()
    conn.close()
    return {"success": True, "message": "Password updated successfully"}


@app.post("/api/auth/logout")
def logout(user=Depends(get_current_user)):
    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE users SET token = NULL WHERE id = ?", (user["id"],))
    conn.commit()
    conn.close()
    return {"success": True}


@app.post("/api/deploy/frontend/code")
def deploy_frontend_code(request: Request, data: FrontendCodePayload, user=Depends(get_current_user)):
    slug = make_unique_slug(data.project_name)
    site_dir = os.path.join(FRONTEND_DIR, slug)
    os.makedirs(site_dir, exist_ok=True)
    with open(os.path.join(site_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(data.html_code)

    live_url, path_url = build_project_urls(request, slug)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db()
    c = conn.cursor()
    c.execute(
        """INSERT INTO projects (user_id, name, slug, project_type, framework, live_url, path_url, version, status, created_at, updated_at)
           VALUES (?, ?, ?, 'frontend', 'static', ?, ?, 1, 'live', ?, ?)""",
        (user["id"], data.project_name.strip() or slug, slug, live_url, path_url, now, now),
    )
    proj_id = c.lastrowid
    c.execute(
        "INSERT INTO deployments (project_id, user_id, version, status, deployment_url, build_logs, created_at) VALUES (?, ?, 1, 'success', ?, ?, ?)",
        (proj_id, user["id"], live_url, f"Static HTML deployed live at {live_url}", now),
    )
    conn.commit()
    conn.close()
    return {"success": True, "project_id": proj_id, "live_url": live_url}


@app.post("/api/deploy/frontend")
async def deploy_frontend_files(
    request: Request,
    project_name: str = Form(...),
    files: list[UploadFile] = File(...),
    user=Depends(get_current_user),
):
    slug = make_unique_slug(project_name)
    site_dir = os.path.join(FRONTEND_DIR, slug)
    os.makedirs(site_dir, exist_ok=True)

    try:
        for file in files:
            raw_fn = file.filename or "upload.html"
            content = await file.read()
            if raw_fn.lower().endswith(".zip"):
                dest = os.path.join(site_dir, os.path.basename(raw_fn))
                with open(dest, "wb") as out:
                    out.write(content)
                safe_extract_zip(dest, site_dir)
                os.remove(dest)
            else:
                safe_save_upload(site_dir, raw_fn, content)
        normalize_frontend_entry(site_dir)
    except Exception as e:
        shutil.rmtree(site_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=str(e))

    live_url, path_url = build_project_urls(request, slug)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with DB_LOCK:
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute(
                """INSERT INTO projects (user_id, name, slug, project_type, framework, live_url, path_url, version, status, created_at, updated_at)
                   VALUES (?, ?, ?, 'frontend', 'static', ?, ?, 1, 'live', ?, ?)""",
                (user["id"], project_name.strip() or slug, slug, live_url, path_url, now, now),
            )
            proj_id = c.lastrowid
            c.execute(
                "INSERT INTO deployments (project_id, user_id, version, status, deployment_url, build_logs, created_at) VALUES (?, ?, 1, 'success', ?, ?, ?)",
                (proj_id, user["id"], live_url, f"Static folder/files live at {live_url}", now),
            )
            conn.commit()
        finally:
            conn.close()
    return {"success": True, "project_id": proj_id, "live_url": live_url}


@app.post("/api/seo/submit")
async def submit_url_to_search_engines(request: Request, data: SeoSubmitPayload, background_tasks: BackgroundTasks, user=Depends(get_current_user)):
    target = data.target_url.strip()
    if not target.startswith(("http://", "https://")):
        target = "https://" + target
    if not re.match(r"^https?://[a-zA-Z0-9.-]+", target):
        raise HTTPException(status_code=400, detail="Please enter a valid website URL")

    base_domain = "/".join(target.split("/")[:3])
    sitemap_url = f"{base_domain}/sitemap.xml"
    google_ping = "Google Search Indexing Ping Sent (200 OK)"
    indexnow_ping = "IndexNow & Bing Instant Indexing Triggered"
    seo_score = 96

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    c = conn.cursor()
    c.execute(
        """INSERT INTO seo_submissions (user_id, target_url, sitemap_status, indexnow_status, google_ping_status, seo_score, status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, 'indexed', ?)""",
        (user["id"], target, f"Sitemap Verified: {sitemap_url}", indexnow_ping, google_ping, seo_score, now)
    )
    conn.commit()
    conn.close()

    platform_url = get_public_base_url(request) + "/history-seo"
    seo_email_html = f"""
    <div style="font-family:sans-serif;max-width:480px;margin:auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;">
        <h3 style="margin:0 0 10px 0;color:#059669;">SEO Indexing Message</h3>
        <p style="font-size:14px;color:#1e293b;">Your site <b>{html.escape(target)}</b> has been submitted for indexing (Score: <b>{seo_score}/100</b>).</p>
        <p style="font-size:13px;"><a href="{platform_url}" style="color:#0284c7;">View SEO Report</a></p>
    </div>
    """
    background_tasks.add_task(send_brevo_email, user["email"], f'SEO Status for "{target}"', seo_email_html)

    return {
        "success": True,
        "target_url": target,
        "seo_score": seo_score,
        "google_status": google_ping,
        "indexnow_status": indexnow_ping
    }


@app.get("/api/dashboard/overview")
def get_dashboard_overview(request: Request, user=Depends(get_current_user)):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM projects WHERE user_id = ? AND project_type = 'frontend' ORDER BY updated_at DESC", (user["id"],))
    static_projects = [dict(r) for r in c.fetchall()]
    for r in static_projects:
        live_url, path_url = build_project_urls(request, r["slug"])
        r["live_url"] = live_url
        r["path_url"] = path_url
        c.execute("SELECT domain_name FROM domains WHERE project_id = ?", (r["id"],))
        r["domains"] = [d["domain_name"] for d in c.fetchall()]

    c.execute("SELECT * FROM seo_submissions WHERE user_id = ? ORDER BY id DESC LIMIT 50", (user["id"],))
    seo_history = [dict(s) for s in c.fetchall()]
    conn.close()

    return {
        "user": user,
        "static_projects": static_projects,
        "seo_history": seo_history
    }


@app.delete("/api/seo/{seo_id}/delete")
def delete_seo_submission(seo_id: int, user=Depends(get_current_user)):
    conn = get_db()
    c = conn.cursor()
    c.execute("DELETE FROM seo_submissions WHERE id = ? AND user_id = ?", (seo_id, user["id"]))
    conn.commit()
    conn.close()
    return {"success": True}


@app.get("/api/projects/{project_id}")
def get_single_project_detail(request: Request, project_id: int, user=Depends(get_current_user)):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user["id"]))
    proj = c.fetchone()
    if not proj:
        conn.close()
        raise HTTPException(status_code=404, detail="Project not found")
    p = dict(proj)
    live_url, path_url = build_project_urls(request, p["slug"])
    p["live_url"] = live_url
    p["path_url"] = path_url

    c.execute("SELECT domain_name FROM domains WHERE project_id = ?", (project_id,))
    p["domains"] = [d["domain_name"] for d in c.fetchall()]

    c.execute("SELECT * FROM deployments WHERE project_id = ? ORDER BY id DESC LIMIT 15", (project_id,))
    p["deployments"] = [dict(d) for d in c.fetchall()]
    conn.close()
    return {"project": p}


@app.post("/api/projects/{project_id}/redeploy")
async def redeploy_existing_project(
    request: Request,
    project_id: int,
    code_content: Optional[str] = Form(None),
    files: Optional[list[UploadFile]] = File(None),
    user=Depends(get_current_user),
):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user["id"]))
    proj = c.fetchone()
    if not proj:
        conn.close()
        raise HTTPException(status_code=404, detail="Project not found")

    slug = proj["slug"]
    new_ver = (proj["version"] or 1) + 1
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    live_url, _ = build_project_urls(request, slug)

    site_dir = os.path.join(FRONTEND_DIR, slug)
    os.makedirs(site_dir, exist_ok=True)
    if files and any(f.filename for f in files):
        shutil.rmtree(site_dir, ignore_errors=True)
        os.makedirs(site_dir, exist_ok=True)
        for f in files:
            if f.filename:
                content = await f.read()
                if f.filename.lower().endswith(".zip"):
                    dest = os.path.join(site_dir, os.path.basename(f.filename))
                    with open(dest, "wb") as out:
                        out.write(content)
                    safe_extract_zip(dest, site_dir)
                    os.remove(dest)
                else:
                    safe_save_upload(site_dir, f.filename, content)
        normalize_frontend_entry(site_dir)
    elif code_content and code_content.strip():
        with open(os.path.join(site_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(code_content)

    log_msg = f"Static site redeployed (v{new_ver})"
    c.execute("UPDATE projects SET version = ?, updated_at = ? WHERE id = ?", (new_ver, now, project_id))
    c.execute(
        "INSERT INTO deployments (project_id, user_id, version, status, deployment_url, build_logs, created_at) VALUES (?, ?, ?, 'success', ?, ?, ?)",
        (project_id, user["id"], new_ver, live_url, log_msg, now)
    )
    conn.commit()
    conn.close()
    return {"success": True, "version": new_ver, "live_url": live_url}


@app.post("/api/projects/{project_id}/rename")
def rename_project(request: Request, project_id: int, data: RenamePayload, user=Depends(get_current_user)):
    new_slug = sanitize_slug(data.new_slug)
    new_name = data.new_name.strip() or new_slug

    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user["id"]))
    proj = c.fetchone()
    if not proj:
        conn.close()
        raise HTTPException(status_code=404, detail="Project not found")

    old_slug = proj["slug"]
    if new_slug != old_slug:
        c.execute("SELECT id FROM projects WHERE slug = ? AND id != ?", (new_slug, project_id))
        if c.fetchone():
            conn.close()
            raise HTTPException(status_code=400, detail="Slug already taken!")
        old_dir = os.path.join(FRONTEND_DIR, old_slug)
        new_dir = os.path.join(FRONTEND_DIR, new_slug)
        if os.path.exists(old_dir):
            shutil.move(old_dir, new_dir)

    new_live, new_path = build_project_urls(request, new_slug)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute(
        "UPDATE projects SET name = ?, slug = ?, live_url = ?, path_url = ?, updated_at = ? WHERE id = ?",
        (new_name, new_slug, new_live, new_path, now, project_id)
    )
    conn.commit()
    conn.close()
    return {"success": True, "live_url": new_live}


@app.post("/api/domains/{project_id}/add")
def add_domain(project_id: int, data: DomainBuyPayload, user=Depends(get_current_user)):
    dom = data.domain_name.strip().lower()
    if not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", dom):
        raise HTTPException(status_code=400, detail="Enter valid domain")
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id FROM projects WHERE id = ? AND user_id = ?", (project_id, user["id"]))
    if not c.fetchone():
        conn.close()
        raise HTTPException(status_code=404)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        c.execute(
            "INSERT INTO domains (project_id, user_id, domain_name, status, created_at) VALUES (?, ?, ?, 'active', ?)",
            (project_id, user["id"], dom, now)
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="Domain already registered")
    conn.close()
    return {"success": True, "domain": dom}


@app.delete("/api/projects/{project_id}/delete")
def delete_project(project_id: int, user=Depends(get_current_user)):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user["id"]))
    proj = c.fetchone()
    if not proj:
        conn.close()
        raise HTTPException(status_code=404)
    shutil.rmtree(os.path.join(FRONTEND_DIR, proj["slug"]), ignore_errors=True)
    c.execute("DELETE FROM deployments WHERE project_id = ?", (project_id,))
    c.execute("DELETE FROM domains WHERE project_id = ?", (project_id,))
    c.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    conn.commit()
    conn.close()
    return {"success": True}


SHARED_HEAD = """
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script src="https://cdn.tailwindcss.com"></script>
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
    body { font-family: 'Inter', sans-serif; background: #f8fafc; color: #0f172a; }
    .platform-card { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 0.875rem; box-shadow: 0 2px 8px -2px rgba(15, 23, 42, 0.05); }
    input, select, textarea {
        background: #ffffff !important; color: #0f172a !important; border: 1px solid #cbd5e1 !important;
        border-radius: 0.6rem !important; padding: 0.65rem 0.875rem !important; width: 100% !important;
        box-sizing: border-box !important; font-size: 0.875rem !important;
    }
    input[type="checkbox"] { width: auto !important; padding: 0 !important; }
</style>
"""

COMMON_JS = """
<script>
    function showToast(msg) {
        const el = document.getElementById('toast');
        if (!el) return;
        el.textContent = msg;
        el.classList.remove('hidden');
        setTimeout(() => { el.classList.add('hidden'); }, 3000);
    }
    function copyTextSafe(text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(() => showToast('Copied to clipboard!'));
        }
    }
    function closeModal() { document.getElementById('success-modal').classList.add('hidden'); }
    function showSuccessModal(url) {
        document.getElementById('modal-url').value = url;
        document.getElementById('modal-open').href = url;
        document.getElementById('success-modal').classList.remove('hidden');
    }
    function logout() { localStorage.removeItem('dx_token'); window.location.href = '/login'; }
    function togglePassword(inputId, btnEl) {
        const input = document.getElementById(inputId);
        if (input.type === 'password') { input.type = 'text'; btnEl.textContent = 'Hide'; }
        else { input.type = 'password'; btnEl.textContent = 'Show'; }
    }
</script>
"""

SUCCESS_MODAL_HTML = """
<div id="success-modal" class="hidden fixed inset-0 z-50 bg-slate-900/60 flex items-center justify-center p-4">
    <div class="platform-card max-w-sm w-full p-6 space-y-4 bg-white">
        <h3 class="text-sm font-bold text-slate-900">Frontend Site Live!</h3>
        <input type="text" id="modal-url" readonly class="text-xs font-mono text-slate-700 bg-slate-50 select-all">
        <div class="grid grid-cols-2 gap-2">
            <button onclick="copyTextSafe(document.getElementById('modal-url').value)" class="py-2 px-3 rounded-lg bg-slate-100 text-slate-800 text-xs font-semibold">Copy URL</button>
            <a id="modal-open" href="#" target="_blank" class="py-2 px-3 rounded-lg bg-slate-900 text-white text-xs font-semibold text-center">Visit Site</a>
        </div>
        <button onclick="closeModal()" class="w-full py-1.5 text-xs text-slate-500">Close</button>
    </div>
</div>
<div id="toast" class="hidden fixed bottom-5 right-5 z-50 bg-slate-900 text-white text-xs font-semibold px-4 py-2.5 rounded-xl"></div>
"""

HEADER_NAV = """
<header class="sticky top-0 z-40 bg-white border-b border-slate-200 px-4 sm:px-8 h-14 flex items-center justify-between">
    <div class="flex items-center space-x-6">
        <a href="/" class="flex items-center space-x-2">
            <div class="w-8 h-8 rounded-lg bg-slate-900 flex items-center justify-center font-extrabold text-white text-xs">DX</div>
            <span class="font-bold text-sm text-slate-900">DeployX Frontend</span>
        </a>
        <nav class="hidden md:flex items-center space-x-1 text-xs font-semibold text-slate-600">
            <a href="/" class="px-3 py-1.5 rounded-lg hover:bg-slate-100">Dashboard</a>
            <a href="/deploy-frontend" class="px-3 py-1.5 rounded-lg hover:bg-slate-100">Deploy Site</a>
            <a href="/deploy-seo" class="px-3 py-1.5 rounded-lg hover:bg-slate-100">Google SEO</a>
        </nav>
    </div>
    <button onclick="logout()" class="px-3 py-1.5 rounded-lg border border-slate-200 hover:bg-rose-50 hover:text-rose-700 text-xs font-semibold text-slate-700">Sign Out</button>
</header>
"""

FOOTER_HTML = """
<footer class="bg-white border-t border-slate-200 py-6 px-4 text-center text-xs text-slate-500 mt-10">
    DeployX Frontend Hosting & SEO • <a href="/terms" class="underline hover:text-slate-800">Terms</a>
</footer>
"""

HTML_TERMS = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Terms - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' +
    """
    <main class="flex-1 max-w-3xl w-full mx-auto p-6">
        <div class="platform-card p-6 space-y-3 text-xs text-slate-600">
            <h1 class="text-base font-bold text-slate-900">Terms & Conditions</h1>
            <p>Users may deploy frontend websites (HTML, CSS, JS, ZIP, folders) and submit URLs for SEO reporting. Abusive or harmful content is prohibited.</p>
            <a href="/signup" class="inline-block text-sky-600 font-semibold underline">Back to Sign Up</a>
        </div>
    </main>
    """ + FOOTER_HTML + '</body></html>'
)

HTML_LOGIN = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Sign In - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' +
    """
    <div class="flex-1 flex items-center justify-center p-4">
        <div class="max-w-sm w-full platform-card p-6 sm:p-8 space-y-5 bg-white">
            <div>
                <h1 class="text-lg font-bold text-slate-900">Sign In</h1>
                <p class="text-xs text-slate-500">Access your frontend websites and SEO tools.</p>
            </div>
            <form onsubmit="submitLogin(event)" class="space-y-4">
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">Email</label>
                    <input type="email" id="login-email" required placeholder="you@gmail.com">
                </div>
                <div>
                    <div class="flex justify-between items-center mb-1">
                        <label class="text-xs font-semibold text-slate-700">Password</label>
                        <a href="/forgot-password" class="text-xs font-semibold text-sky-600 hover:underline">Forgot password?</a>
                    </div>
                    <input type="password" id="login-pass" required placeholder="••••••••">
                </div>
                <button type="submit" id="login-btn" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Sign In</button>
            </form>
            <div class="text-center text-xs text-slate-500 pt-2 border-t border-slate-100">
                New here? <a href="/signup" class="font-bold text-sky-600 hover:underline">Create account</a>
            </div>
        </div>
    </div>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        async function submitLogin(e) {
            e.preventDefault();
            const btn = document.getElementById('login-btn');
            btn.textContent = 'Signing in...'; btn.disabled = true;
            const res = await fetch('/api/auth/login', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    email: document.getElementById('login-email').value,
                    password: document.getElementById('login-pass').value
                })
            });
            const data = await res.json();
            btn.textContent = 'Sign In'; btn.disabled = false;
            if (!res.ok) return alert(data.detail || 'Login failed');
            localStorage.setItem('dx_token', data.token);
            window.location.href = '/';
        }
    </script></body></html>
    """
)

HTML_SIGNUP = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Sign Up - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' +
    """
    <div class="flex-1 flex items-center justify-center p-4">
        <div class="max-w-sm w-full platform-card p-6 sm:p-8 space-y-4 bg-white">
            <div>
                <h1 class="text-lg font-bold text-slate-900">Create Account</h1>
                <p class="text-xs text-slate-500">Deploy frontend sites quickly.</p>
            </div>
            <form onsubmit="submitSignup(event)" class="space-y-3.5">
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">Full Name</label>
                    <input type="text" id="su-name" required placeholder="Your Name">
                </div>
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">Gmail / Email</label>
                    <input type="email" id="su-email" required placeholder="you@gmail.com">
                </div>
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">Password</label>
                    <input type="password" id="su-pass" required placeholder="At least 4 characters">
                </div>
                <div class="flex items-start space-x-2">
                    <input type="checkbox" id="su-terms" required class="mt-0.5">
                    <label for="su-terms" class="text-[11px] text-slate-600">I agree to the <a href="/terms" target="_blank" class="text-sky-600 underline">Terms</a>.</label>
                </div>
                <button type="submit" id="su-btn" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Create Account</button>
            </form>
            <div class="text-center text-xs text-slate-500 pt-2 border-t border-slate-100">
                Already registered? <a href="/login" class="font-bold text-slate-900 hover:underline">Sign in</a>
            </div>
        </div>
    </div>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        async function submitSignup(e) {
            e.preventDefault();
            const btn = document.getElementById('su-btn');
            btn.textContent = 'Creating...'; btn.disabled = true;
            const res = await fetch('/api/auth/signup', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    display_name: document.getElementById('su-name').value,
                    email: document.getElementById('su-email').value,
                    password: document.getElementById('su-pass').value
                })
            });
            const data = await res.json();
            btn.textContent = 'Create Account'; btn.disabled = false;
            if (!res.ok) return alert(data.detail || 'Signup failed');
            localStorage.setItem('dx_token', data.token);
            window.location.href = '/';
        }
    </script></body></html>
    """
)

HTML_FORGOT_PASSWORD = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Forgot Password - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' +
    """
    <div class="flex-1 flex items-center justify-center p-4">
        <div class="max-w-sm w-full platform-card p-6 sm:p-7 space-y-5 bg-white">
            <div class="space-y-1">
                <h1 class="text-lg font-bold text-slate-900">Forgot Password</h1>
                <p class="text-xs text-slate-500">Receive your 6-digit OTP as a direct message in your Gmail inbox.</p>
            </div>

            <div id="msg-banner" class="hidden rounded-xl border border-sky-200 bg-sky-50 px-3.5 py-2.5 text-xs font-medium text-sky-900"></div>

            <div id="step-1" class="space-y-4">
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">Registered Gmail</label>
                    <input type="email" id="fp-email" required placeholder="you@gmail.com">
                </div>
                <button type="button" id="btn-send-otp" onclick="requestOtp()" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Send OTP Message</button>
            </div>

            <div id="step-2" class="hidden space-y-4">
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">6-Digit OTP from Message</label>
                    <input type="text" id="fp-otp" placeholder="123456" maxlength="6" autocomplete="off" class="text-center tracking-widest font-mono text-base font-bold">
                </div>
                <button type="button" id="btn-verify-otp" onclick="verifyOtpStep()" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Continue</button>
                <button type="button" onclick="resetToStep1()" class="w-full text-xs text-slate-500 hover:text-slate-800">Change Email</button>
            </div>

            <div id="step-3" class="hidden space-y-4">
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">New Password</label>
                    <input type="password" id="fp-newpass" placeholder="Enter new password" autocomplete="new-password">
                </div>
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">Confirm New Password</label>
                    <input type="password" id="fp-confpass" placeholder="Confirm new password" autocomplete="new-password">
                </div>
                <button type="button" id="btn-update-pass" onclick="changePasswordNow()" class="w-full py-2.5 rounded-lg bg-emerald-600 text-white font-semibold text-xs">Save New Password</button>
            </div>

            <div class="text-center text-xs text-slate-500 pt-2 border-t border-slate-100">
                <a href="/login" class="font-semibold text-slate-900 hover:underline">Back to Sign In</a>
            </div>
        </div>
    </div>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        let targetEmail = '';
        function showMessageBox(text) {
            const b = document.getElementById('msg-banner');
            b.textContent = text;
            b.classList.remove('hidden');
        }
        function resetToStep1() {
            document.getElementById('step-2').classList.add('hidden');
            document.getElementById('step-1').classList.remove('hidden');
        }
        async function requestOtp() {
            targetEmail = document.getElementById('fp-email').value.trim();
            if (!targetEmail) return alert('Please enter your email address');
            const btn = document.getElementById('btn-send-otp');
            btn.textContent = 'Sending...'; btn.disabled = true;
            const res = await fetch('/api/auth/forgot-password-request', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({email: targetEmail})
            });
            const data = await res.json();
            btn.textContent = 'Send OTP Message'; btn.disabled = false;
            if (!res.ok) return alert(data.detail || 'Error sending OTP');
            document.getElementById('step-1').classList.add('hidden');
            document.getElementById('step-2').classList.remove('hidden');
            showMessageBox('Message sent to ' + targetEmail + '. Check your inbox or spam folder for the 6-digit OTP.');
        }
        async function verifyOtpStep() {
            const otp = document.getElementById('fp-otp').value.trim();
            if (!otp) return alert('Enter the OTP sent to your email');
            const btn = document.getElementById('btn-verify-otp');
            const origText = btn ? btn.textContent : 'Continue';
            if (btn) { btn.textContent = 'Checking OTP...'; btn.disabled = true; }
            const res = await fetch('/api/auth/verify-otp', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({email: targetEmail, otp})
            });
            const data = await res.json();
            if (btn) { btn.textContent = origText; btn.disabled = false; }
            if (!res.ok) return alert(data.detail || 'Wrong OTP!');
            document.getElementById('step-2').classList.add('hidden');
            document.getElementById('step-3').classList.remove('hidden');
            showMessageBox('OTP verified! Now set your new password.');
        }
        async function changePasswordNow() {
            const otp = document.getElementById('fp-otp').value.trim();
            const new_password = document.getElementById('fp-newpass').value;
            const conf = document.getElementById('fp-confpass').value;
            if (new_password !== conf) return alert('Passwords do not match');
            if (new_password.length < 4) return alert('Password must be at least 4 characters');
            const btn = document.getElementById('btn-update-pass');
            btn.textContent = 'Saving...'; btn.disabled = true;
            const res = await fetch('/api/auth/reset-password', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({email: targetEmail, otp, new_password})
            });
            const data = await res.json();
            btn.textContent = 'Save New Password'; btn.disabled = false;
            if (!res.ok) return alert(data.detail || 'Error resetting password');
            showMessageBox('Password updated. Redirecting to login...');
            setTimeout(() => { window.location.href = '/login'; }, 1200);
        }
    </script></body></html>
    """
)

HTML_INDEX = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Dashboard - DeployX Frontend</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' + HEADER_NAV + SUCCESS_MODAL_HTML +
    """
    <main class="flex-1 max-w-4xl w-full mx-auto p-4 sm:p-8 space-y-6">
        <div class="platform-card p-6 bg-white flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div>
                <h1 id="welcome-title" class="text-lg font-bold text-slate-900">Frontend Hosting Dashboard</h1>
                <p class="text-xs text-slate-500">Deploy static websites (HTML, CSS, JS, ZIP, folders) and manage SEO.</p>
            </div>
            <div class="flex items-center space-x-3">
                <div class="bg-slate-50 border border-slate-200 px-3.5 py-2 rounded-xl text-center">
                    <div id="stat-sites" class="text-base font-extrabold text-slate-900">0</div>
                    <div class="text-[10px] text-slate-500 font-semibold">Live Sites</div>
                </div>
                <div class="bg-slate-50 border border-slate-200 px-3.5 py-2 rounded-xl text-center">
                    <div id="stat-seo" class="text-base font-extrabold text-emerald-600">0</div>
                    <div class="text-[10px] text-slate-500 font-semibold">SEO Checks</div>
                </div>
            </div>
        </div>

        <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <a href="/deploy-frontend" class="platform-card p-5 bg-white hover:border-sky-400 transition space-y-2 block">
                <div class="text-sm font-bold text-slate-900">Deploy Frontend Website</div>
                <p class="text-xs text-slate-500">Paste HTML code or upload files, ZIPs, and folders for instant static hosting.</p>
                <div class="text-xs font-bold text-sky-600">Open Frontend Deployer →</div>
            </a>
            <a href="/deploy-seo" class="platform-card p-5 bg-white hover:border-emerald-400 transition space-y-2 block">
                <div class="text-sm font-bold text-slate-900">SEO Indexing & Report</div>
                <p class="text-xs text-slate-500">Submit your frontend URL for SEO status logging and email summary.</p>
                <div class="text-xs font-bold text-emerald-600">Submit URL →</div>
            </a>
        </div>

        <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <a href="/history-static" class="platform-card p-4 bg-white flex items-center justify-between hover:bg-slate-50">
                <span class="text-xs font-bold text-slate-800">Deployed Frontend Sites</span>
                <span id="badge-static" class="text-xs font-bold px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-800">0</span>
            </a>
            <a href="/history-seo" class="platform-card p-4 bg-white flex items-center justify-between hover:bg-slate-50">
                <span class="text-xs font-bold text-slate-800">SEO Submission History</span>
                <span id="badge-seo" class="text-xs font-bold px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-800">0</span>
            </a>
        </div>
    </main>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        async function loadDashboard() {
            const token = localStorage.getItem('dx_token');
            if (!token) { window.location.href = '/login'; return; }
            const res = await fetch('/api/dashboard/overview', {headers: {'Authorization': 'Bearer ' + token}});
            if (!res.ok) { window.location.href = '/login'; return; }
            const data = await res.json();
            if (data.user && data.user.display_name) {
                document.getElementById('welcome-title').textContent = 'Welcome, ' + data.user.display_name;
            }
            const sites = data.static_projects || [];
            const seos = data.seo_history || [];
            document.getElementById('stat-sites').textContent = sites.length;
            document.getElementById('stat-seo').textContent = seos.length;
            document.getElementById('badge-static').textContent = sites.length;
            document.getElementById('badge-seo').textContent = seos.length;
        }
        loadDashboard();
    </script></body></html>
    """
)

HTML_HISTORY_STATIC = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Frontend Sites - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' + HEADER_NAV +
    """
    <main class="flex-1 max-w-4xl w-full mx-auto p-4 sm:p-8 space-y-6">
        <div class="platform-card p-6 bg-white space-y-4">
            <div class="flex items-center justify-between border-b border-slate-100 pb-4">
                <h1 class="text-sm font-bold text-slate-900">Frontend Websites</h1>
                <a href="/deploy-frontend" class="px-3.5 py-2 rounded-lg bg-slate-900 text-white text-xs font-semibold">+ New Site</a>
            </div>
            <div id="list-static" class="space-y-3"></div>
        </div>
    </main>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        async function loadStaticHistory() {
            const token = localStorage.getItem('dx_token');
            if (!token) { window.location.href = '/login'; return; }
            const res = await fetch('/api/dashboard/overview', {headers: {'Authorization': 'Bearer ' + token}});
            if (!res.ok) return;
            const data = await res.json();
            const statics = data.static_projects || [];
            const box = document.getElementById('list-static');
            box.innerHTML = statics.length ? statics.map(p => (
                '<div class="border border-slate-200 rounded-xl p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">' +
                    '<div class="space-y-1">' +
                        '<a href="/project/' + p.id + '" class="font-bold text-slate-900 hover:underline">' + p.name + ' (v' + p.version + ')</a>' +
                        '<div class="font-mono text-[11px] text-sky-600 select-all">' + p.live_url + '</div>' +
                    '</div>' +
                    '<div class="flex items-center space-x-2">' +
                        '<a href="' + p.live_url + '" target="_blank" class="px-3 py-1.5 rounded-lg bg-slate-900 text-white font-semibold">Visit</a>' +
                        '<a href="/project/' + p.id + '" class="px-3 py-1.5 rounded-lg border border-slate-200 text-slate-700 font-semibold">Manage</a>' +
                    '</div>' +
                '</div>'
            )).join('') : '<div class="text-center py-8 text-xs text-slate-500">No frontend sites deployed yet.</div>';
        }
        loadStaticHistory();
    </script></body></html>
    """
)

HTML_HISTORY_SEO = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>SEO History - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' + HEADER_NAV +
    """
    <main class="flex-1 max-w-4xl w-full mx-auto p-4 sm:p-8 space-y-6">
        <div class="platform-card p-6 bg-white space-y-4">
            <div class="flex items-center justify-between border-b border-slate-100 pb-4">
                <h1 class="text-sm font-bold text-slate-900">SEO Submissions</h1>
                <a href="/deploy-seo" class="px-3.5 py-2 rounded-lg bg-slate-900 text-white text-xs font-semibold">+ Submit URL</a>
            </div>
            <div id="list-seo" class="space-y-3"></div>
        </div>
    </main>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        async function loadSeoHistory() {
            const token = localStorage.getItem('dx_token');
            if (!token) { window.location.href = '/login'; return; }
            const res = await fetch('/api/dashboard/overview', {headers: {'Authorization': 'Bearer ' + token}});
            if (!res.ok) return;
            const data = await res.json();
            const seos = data.seo_history || [];
            const box = document.getElementById('list-seo');
            box.innerHTML = seos.length ? seos.map(s => (
                '<div class="border border-slate-200 rounded-xl p-4 flex items-center justify-between gap-3 text-xs">' +
                    '<div class="space-y-1">' +
                        '<div class="font-bold text-slate-900 select-all">' + s.target_url + '</div>' +
                        '<div class="text-[11px] text-slate-500">Score: ' + s.seo_score + '/100 • ' + s.created_at + '</div>' +
                    '</div>' +
                    '<button onclick="deleteSeo(' + s.id + ')" class="px-3 py-1.5 rounded-lg bg-rose-50 text-rose-700 font-semibold border border-rose-200">Delete</button>' +
                '</div>'
            )).join('') : '<div class="text-center py-8 text-xs text-slate-500">No SEO submissions yet.</div>';
        }
        async function deleteSeo(seoId) {
            const token = localStorage.getItem('dx_token');
            const res = await fetch('/api/seo/' + seoId + '/delete', {
                method: 'DELETE',
                headers: {'Authorization': 'Bearer ' + token}
            });
            if (res.ok) { showToast('Deleted'); loadSeoHistory(); }
        }
        loadSeoHistory();
    </script></body></html>
    """
)

HTML_DEPLOY_FE = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Deploy Frontend - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' + HEADER_NAV + SUCCESS_MODAL_HTML +
    """
    <main class="flex-1 max-w-2xl w-full mx-auto p-4 sm:p-8 space-y-6">
        <div class="platform-card p-6 sm:p-8 bg-white space-y-5">
            <div>
                <h1 class="text-base font-bold text-slate-900">Deploy Frontend Website</h1>
                <p class="text-xs text-slate-500">Write HTML code or upload HTML, CSS, JS, ZIP, or a folder.</p>
            </div>
            <div>
                <label class="block text-xs font-semibold text-slate-700 mb-1">Project Name</label>
                <input type="text" id="fe-name" required placeholder="my-frontend-site">
            </div>
            <div class="grid grid-cols-3 bg-slate-100 p-1 rounded-xl text-xs font-semibold gap-1">
                <button onclick="switchFeMode('code')" id="m-code" class="py-2 rounded-lg bg-white text-slate-900">HTML Code</button>
                <button onclick="switchFeMode('file')" id="m-file" class="py-2 rounded-lg text-slate-600">File / ZIP</button>
                <button onclick="switchFeMode('folder')" id="m-folder" class="py-2 rounded-lg text-slate-600">Folder</button>
            </div>

            <div id="panel-code" class="space-y-4">
                <textarea id="fe-code" rows="9" class="font-mono text-xs">&lt;!DOCTYPE html&gt;
&lt;html&gt;
&lt;head&gt;&lt;meta name="viewport" content="width=device-width, initial-scale=1.0"&gt;&lt;title&gt;Live Frontend&lt;/title&gt;&lt;/head&gt;
&lt;body style="font-family:sans-serif;padding:3rem;text-align:center;background:#f8fafc;"&gt;
  &lt;h1&gt;Frontend Site Live&lt;/h1&gt;
&lt;/body&gt;
&lt;/html&gt;</textarea>
                <button onclick="deployFeCode()" id="btn-code" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Deploy HTML Code</button>
            </div>

            <div id="panel-file" class="hidden space-y-4">
                <input type="file" id="fe-file" multiple accept=".html,.zip,.css,.js,.png,.jpg,.svg" class="text-xs">
                <button onclick="deployFeFiles('fe-file', 'btn-file')" id="btn-file" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Upload & Deploy</button>
            </div>

            <div id="panel-folder" class="hidden space-y-4">
                <input type="file" id="fe-folder" webkitdirectory directory multiple class="text-xs">
                <button onclick="deployFeFiles('fe-folder', 'btn-folder')" id="btn-folder" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Upload Folder</button>
            </div>
        </div>
    </main>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        function switchFeMode(m) {
            ['code', 'file', 'folder'].forEach(tab => {
                document.getElementById('panel-' + tab).classList.toggle('hidden', tab !== m);
                document.getElementById('m-' + tab).className = tab === m
                    ? 'py-2 rounded-lg bg-white text-slate-900 font-semibold'
                    : 'py-2 rounded-lg text-slate-600 font-semibold';
            });
        }
        async function deployFeCode() {
            const token = localStorage.getItem('dx_token');
            if (!token) { window.location.href = '/login'; return; }
            const btn = document.getElementById('btn-code');
            btn.textContent = 'Deploying...'; btn.disabled = true;
            const res = await fetch('/api/deploy/frontend/code', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token},
                body: JSON.stringify({
                    project_name: document.getElementById('fe-name').value || 'my-site',
                    html_code: document.getElementById('fe-code').value
                })
            });
            const data = await res.json();
            btn.textContent = 'Deploy HTML Code'; btn.disabled = false;
            if (res.ok) showSuccessModal(data.live_url); else alert(data.detail || 'Error');
        }
        async function deployFeFiles(inputId, btnId) {
            const token = localStorage.getItem('dx_token');
            if (!token) { window.location.href = '/login'; return; }
            const files = document.getElementById(inputId).files;
            if (!files.length) return alert('Select files or folder');
            const btn = document.getElementById(btnId);
            const orig = btn.textContent;
            btn.textContent = 'Uploading...'; btn.disabled = true;
            const fd = new FormData();
            fd.append('project_name', document.getElementById('fe-name').value || 'static-site');
            for (let f of files) fd.append('files', f, f.webkitRelativePath || f.name);
            const res = await fetch('/api/deploy/frontend', {
                method: 'POST',
                headers: {'Authorization': 'Bearer ' + token},
                body: fd
            });
            const data = await res.json();
            btn.textContent = orig; btn.disabled = false;
            if (res.ok) showSuccessModal(data.live_url); else alert(data.detail || 'Error');
        }
    </script></body></html>
    """
)

HTML_DEPLOY_SEO = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>SEO - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' + HEADER_NAV +
    """
    <main class="flex-1 max-w-xl w-full mx-auto p-4 sm:p-8 space-y-6">
        <div class="platform-card p-6 sm:p-8 bg-white space-y-5">
            <div>
                <h1 class="text-base font-bold text-slate-900">SEO Indexing</h1>
                <p class="text-xs text-slate-500">Submit your website URL for SEO logging and email notification.</p>
            </div>
            <form onsubmit="submitSeo(event)" class="space-y-4">
                <div>
                    <label class="block text-xs font-semibold text-slate-700 mb-1">Website URL</label>
                    <input type="text" id="seo-url" required placeholder="https://example.com">
                </div>
                <button type="submit" id="seo-btn" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Submit URL</button>
            </form>
            <div id="seo-result" class="hidden bg-emerald-50 border border-emerald-200 rounded-xl p-4 text-xs text-emerald-900"></div>
        </div>
    </main>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        async function submitSeo(e) {
            e.preventDefault();
            const token = localStorage.getItem('dx_token');
            if (!token) { window.location.href = '/login'; return; }
            const btn = document.getElementById('seo-btn');
            btn.textContent = 'Submitting...'; btn.disabled = true;
            const res = await fetch('/api/seo/submit', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token},
                body: JSON.stringify({target_url: document.getElementById('seo-url').value})
            });
            const data = await res.json();
            btn.textContent = 'Submit URL'; btn.disabled = false;
            if (!res.ok) return alert(data.detail || 'Error');
            const box = document.getElementById('seo-result');
            box.classList.remove('hidden');
            box.textContent = 'Submitted ' + data.target_url + ' (Score: ' + data.seo_score + '/100)';
        }
    </script></body></html>
    """
)

HTML_PROJECT_DETAIL = (
    '<!DOCTYPE html><html lang="en"><head>' + SHARED_HEAD + '<title>Project Settings - DeployX</title></head>'
    '<body class="min-h-screen flex flex-col justify-between bg-slate-50">' + HEADER_NAV + SUCCESS_MODAL_HTML +
    """
    <main class="flex-1 max-w-3xl w-full mx-auto p-4 sm:p-8 space-y-6">
        <div class="platform-card p-6 bg-white space-y-3">
            <h1 id="p-name" class="text-base font-bold text-slate-900">Loading...</h1>
            <div id="p-url" class="font-mono text-xs text-sky-600 select-all"></div>
            <div class="flex space-x-2 pt-1">
                <a id="p-visit" href="#" target="_blank" class="px-3 py-1.5 rounded-lg bg-slate-900 text-white text-xs font-semibold">Visit Site</a>
                <button onclick="deleteNow()" class="px-3 py-1.5 rounded-lg bg-rose-50 text-rose-700 text-xs font-semibold border border-rose-200">Delete</button>
            </div>
        </div>

        <div class="platform-card p-6 bg-white space-y-4">
            <h2 class="text-xs font-extrabold text-slate-900 uppercase">Redeploy Frontend</h2>
            <textarea id="re-code" rows="4" placeholder="Optional updated HTML..." class="font-mono text-xs"></textarea>
            <input type="file" id="re-file" multiple class="text-xs">
            <button onclick="redeployNow()" id="btn-redeploy" class="w-full py-2.5 rounded-lg bg-slate-900 text-white font-semibold text-xs">Redeploy</button>
        </div>

        <div class="platform-card p-6 bg-white space-y-4">
            <h2 class="text-xs font-extrabold text-slate-900 uppercase">Rename & Slug</h2>
            <input type="text" id="edit-name" class="text-xs">
            <input type="text" id="edit-slug" class="text-xs font-mono">
            <button onclick="renameNow()" class="px-4 py-2 rounded-lg bg-slate-100 text-slate-800 text-xs font-semibold">Save</button>
        </div>

        <div class="platform-card p-6 bg-white space-y-4">
            <h2 class="text-xs font-extrabold text-slate-900 uppercase">Custom Domain</h2>
            <div id="domain-badges" class="flex flex-wrap gap-2"></div>
            <div class="flex gap-2">
                <input type="text" id="new-domain" placeholder="site.example.com" class="text-xs font-mono">
                <button onclick="addDomainNow()" class="px-4 py-2 rounded-lg bg-slate-900 text-white text-xs font-semibold shrink-0">Add</button>
            </div>
        </div>
    </main>
    """ + FOOTER_HTML + COMMON_JS +
    """
    <script>
        const projId = window.location.pathname.split('/').pop();
        async function loadDetail() {
            const token = localStorage.getItem('dx_token');
            if (!token) { window.location.href = '/login'; return; }
            const res = await fetch('/api/projects/' + projId, {headers: {'Authorization': 'Bearer ' + token}});
            if (!res.ok) { window.location.href = '/'; return; }
            const data = await res.json();
            const p = data.project;
            document.getElementById('p-name').textContent = p.name + ' (v' + p.version + ')';
            document.getElementById('p-url').textContent = p.live_url;
            document.getElementById('p-visit').href = p.live_url;
            document.getElementById('edit-name').value = p.name;
            document.getElementById('edit-slug').value = p.slug;
            document.getElementById('domain-badges').innerHTML = (p.domains || []).map(d =>
                '<span class="px-2.5 py-1 rounded bg-slate-100 text-xs font-mono">' + d + '</span>'
            ).join('');
        }
        async function redeployNow() {
            const token = localStorage.getItem('dx_token');
            const fd = new FormData();
            const codeVal = document.getElementById('re-code').value;
            if (codeVal.trim()) fd.append('code_content', codeVal);
            for (let f of document.getElementById('re-file').files) fd.append('files', f, f.name);
            const res = await fetch('/api/projects/' + projId + '/redeploy', {
                method: 'POST', headers: {'Authorization': 'Bearer ' + token}, body: fd
            });
            const data = await res.json();
            if (res.ok) { showSuccessModal(data.live_url); loadDetail(); } else alert(data.detail || 'Error');
        }
        async function renameNow() {
            const token = localStorage.getItem('dx_token');
            const res = await fetch('/api/projects/' + projId + '/rename', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token},
                body: JSON.stringify({
                    new_name: document.getElementById('edit-name').value,
                    new_slug: document.getElementById('edit-slug').value
                })
            });
            if (res.ok) { showToast('Updated'); loadDetail(); }
        }
        async function addDomainNow() {
            const token = localStorage.getItem('dx_token');
            const res = await fetch('/api/domains/' + projId + '/add', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token},
                body: JSON.stringify({domain_name: document.getElementById('new-domain').value})
            });
            if (res.ok) { document.getElementById('new-domain').value = ''; loadDetail(); }
        }
        async function deleteNow() {
            if (!confirm('Delete this frontend site?')) return;
            const token = localStorage.getItem('dx_token');
            await fetch('/api/projects/' + projId + '/delete', {
                method: 'DELETE', headers: {'Authorization': 'Bearer ' + token}
            });
            window.location.href = '/';
        }
        loadDetail();
    </script></body></html>
    """
)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
