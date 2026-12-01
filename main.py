import os
import json
import random
import smtplib
import threading
import time
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import quote
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel
import pytz

app = FastAPI(title="OneGoal Focus Engine")

# ================= CONFIGURATION =================
IST = pytz.timezone("Asia/Kolkata")
GMAIL_USER = "rohitv7751@gmail.com"
GMAIL_APP_PASSWORD = "soje pwch qvux olie"
APP_URL = os.getenv("APP_URL", "http://127.0.0.1:8000")
STATE_FILE = "goal_state.json"

# Optional Twilio AI Voice Call Settings (Set in environment variables to enable live calls)
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER", "")
USER_PHONE_NUMBER = os.getenv("USER_PHONE_NUMBER", "")

# ================= EMBEDDED HTML FRONTEND =================
HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>OneGoal</title>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@600;700;800&display=swap" rel="stylesheet">
  <style>
    * {
      margin: 0;
      padding: 0;
      box-sizing: border-box;
      font-family: 'Plus Jakarta Sans', sans-serif;
    }

    body {
      min-height: 100vh;
      width: 100vw;
      overflow: hidden;
      display: flex;
      align-items: center;
      justify-content: center;
      background: linear-gradient(-45deg, #e0f2fe, #f8fafc, #ede9fe, #dbeafe);
      background-size: 400% 400%;
      animation: gradientShift 14s ease infinite;
      position: relative;
      color: #0f172a;
    }

    @keyframes gradientShift {
      0% { background-position: 0% 50%; }
      50% { background-position: 100% 50%; }
      100% { background-position: 0% 50%; }
    }

    .orb {
      position: absolute;
      border-radius: 50%;
      filter: blur(75px);
      z-index: 0;
      animation: orbFloat 11s infinite alternate ease-in-out;
    }
    .orb-1 {
      width: 340px;
      height: 340px;
      background: rgba(59, 130, 246, 0.32);
      top: -80px;
      left: -60px;
    }
    .orb-2 {
      width: 380px;
      height: 380px;
      background: rgba(139, 92, 246, 0.30);
      bottom: -90px;
      right: -70px;
      animation-delay: 2.5s;
    }
    .orb-3 {
      width: 240px;
      height: 240px;
      background: rgba(14, 165, 233, 0.25);
      top: 40%;
      left: 55%;
      animation-delay: 4s;
    }

    @keyframes orbFloat {
      0% { transform: translate(0, 0) scale(1); }
      100% { transform: translate(35px, -30px) scale(1.12); }
    }

    #splash {
      position: fixed;
      inset: 0;
      background: rgba(255, 255, 255, 0.88);
      backdrop-filter: blur(28px);
      -webkit-backdrop-filter: blur(28px);
      z-index: 999;
      display: flex;
      align-items: center;
      justify-content: center;
      transition: opacity 0.55s ease, visibility 0.55s ease;
    }

    #splash.hide {
      opacity: 0;
      visibility: hidden;
    }

    .splash-mark {
      width: 84px;
      height: 84px;
      border-radius: 26px;
      background: linear-gradient(135deg, #2563eb, #7c3aed);
      color: #ffffff;
      font-size: 38px;
      font-weight: 800;
      display: flex;
      align-items: center;
      justify-content: center;
      box-shadow: 0 22px 45px rgba(37, 99, 235, 0.28);
      animation: logoPop 1.3s infinite ease-in-out;
    }

    @keyframes logoPop {
      0%, 100% { transform: scale(1); }
      50% { transform: scale(1.09); }
    }

    .dashboard {
      position: relative;
      z-index: 10;
      width: 92vw;
      max-width: 780px;
      min-height: 78vh;
      background: rgba(255, 255, 255, 0.62);
      backdrop-filter: blur(26px);
      -webkit-backdrop-filter: blur(26px);
      border: 1.5px solid rgba(255, 255, 255, 0.92);
      border-radius: 36px;
      padding: 44px 32px;
      box-shadow: 0 28px 70px rgba(15, 23, 42, 0.08);
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      animation: enterGlass 0.75s cubic-bezier(0.16, 1, 0.3, 1);
    }

    @keyframes enterGlass {
      from { opacity: 0; transform: scale(0.95) translateY(20px); }
      to { opacity: 1; transform: scale(1) translateY(0); }
    }

    #setup-screen {
      display: none;
      width: 100%;
      max-width: 520px;
      flex-direction: column;
      gap: 24px;
    }

    .goal-input {
      width: 100%;
      padding: 22px 24px;
      font-size: 20px;
      font-weight: 700;
      color: #0f172a;
      background: rgba(255, 255, 255, 0.88);
      border: 2px solid rgba(37, 99, 235, 0.25);
      border-radius: 22px;
      outline: none;
      text-align: center;
      transition: all 0.3s ease;
    }

    .goal-input:focus {
      border-color: #2563eb;
      box-shadow: 0 0 0 6px rgba(37, 99, 235, 0.12);
    }

    .btn-lock {
      padding: 20px 32px;
      font-size: 18px;
      font-weight: 800;
      color: #ffffff;
      background: linear-gradient(135deg, #2563eb, #4f46e5);
      border: none;
      border-radius: 20px;
      cursor: pointer;
      box-shadow: 0 14px 30px rgba(37, 99, 235, 0.28);
      transition: transform 0.2s ease;
    }

    .btn-lock:active {
      transform: scale(0.97);
    }

    #goal-screen {
      display: none;
      width: 100%;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 36px;
    }

    .hero-goal {
      font-size: clamp(36px, 8vw, 68px);
      font-weight: 800;
      line-height: 1.15;
      letter-spacing: -1.5px;
      background: linear-gradient(135deg, #0f172a 15%, #2563eb 85%);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
      animation: pulseText 4s ease-in-out infinite alternate;
      word-break: break-word;
      padding: 0 10px;
    }

    @keyframes pulseText {
      0% { transform: translateY(0px) scale(1); }
      100% { transform: translateY(-10px) scale(1.02); }
    }

    .hero-goal.done {
      background: none;
      -webkit-text-fill-color: #059669;
      text-decoration: line-through;
      opacity: 0.75;
    }

    .btn-done {
      padding: 16px 34px;
      font-size: 16px;
      font-weight: 800;
      color: #059669;
      background: rgba(16, 185, 129, 0.14);
      border: 2px solid rgba(16, 185, 129, 0.35);
      border-radius: 50px;
      cursor: pointer;
      transition: all 0.25s ease;
    }

    .btn-done:hover {
      background: #10b981;
      color: #ffffff;
    }
  </style>
</head>
<body>

  <div class="orb orb-1"></div>
  <div class="orb orb-2"></div>
  <div class="orb orb-3"></div>

  <div id="splash">
    <div class="splash-mark">1</div>
  </div>

  <div class="dashboard">
    <div id="setup-screen">
      <input
        type="text"
        id="goal-input"
        class="goal-input"
        placeholder="Today's Goal..."
        autocomplete="off"
      />
      <button class="btn-lock" id="set-btn" onclick="submitGoal()">Set Goal</button>
    </div>

    <div id="goal-screen">
      <div class="hero-goal" id="goal-text"></div>
      <button class="btn-done" id="done-btn" onclick="completeGoal()">✓ Completed</button>
    </div>
  </div>

  <script>
    let isSubmitting = false;

    function applyViewState(hasGoal, goal, completed) {
      const setupScreen = document.getElementById('setup-screen');
      const goalScreen = document.getElementById('goal-screen');
      const textEl = document.getElementById('goal-text');
      const btnEl = document.getElementById('done-btn');

      if (hasGoal && goal && goal.trim().length > 0) {
        setupScreen.style.display = 'none';
        goalScreen.style.display = 'flex';
        textEl.innerText = goal;

        if (completed === true) {
          textEl.classList.add('done');
          btnEl.style.display = 'none';
        } else {
          textEl.classList.remove('done');
          btnEl.style.display = 'inline-block';
        }
      } else {
        setupScreen.style.display = 'flex';
        goalScreen.style.display = 'none';
        textEl.innerText = '';
        textEl.classList.remove('done');
      }
    }

    async function loadState() {
      try {
        const res = await fetch('/api/status?t=' + Date.now(), { cache: 'no-store' });
        const data = await res.json();
        applyViewState(Boolean(data.has_goal), data.goal || '', Boolean(data.completed));
      } catch (e) {
        applyViewState(false, '', false);
      }
    }

    async function submitGoal() {
      if (isSubmitting) return;
      const input = document.getElementById('goal-input');
      const setBtn = document.getElementById('set-btn');
      const goal = input.value.trim();

      if (!goal) {
        input.style.borderColor = '#ef4444';
        return;
      }

      isSubmitting = true;
      setBtn.disabled = true;

      try {
        const res = await fetch('/api/set-goal', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ goal })
        });

        if (res.ok) {
          input.value = '';
          applyViewState(true, goal, false);
        }
      } finally {
        isSubmitting = false;
        setBtn.disabled = false;
      }
    }

    async function completeGoal() {
      const btnEl = document.getElementById('done-btn');
      btnEl.disabled = true;
      try {
        const res = await fetch('/api/complete-goal', { method: 'POST' });
        if (res.ok) {
          const currentGoal = document.getElementById('goal-text').innerText;
          applyViewState(true, currentGoal, true);
        }
      } finally {
        btnEl.disabled = false;
      }
    }

    document.addEventListener('DOMContentLoaded', () => {
      const input = document.getElementById('goal-input');
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          submitGoal();
        }
      });

      // Immediately show setup or saved goal before splash fades so there is zero flash
      loadState().finally(() => {
        setTimeout(() => {
          document.getElementById('splash').classList.add('hide');
        }, 1200);
      });
    });
  </script>
</body>
</html>"""

# ================= STATE MANAGEMENT =================
def clean_reset_state():
    return {
        "goal": "",
        "set_at": None,
        "expires_at": None,
        "completed": False,
        "last_email_sent": None,
        "last_call_sent": None
    }

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                # Ensure completed is strictly boolean False unless explicitly marked true
                data["completed"] = bool(data.get("completed", False))
                return data
        except Exception:
            pass
    return clean_reset_state()

def save_state(state):
    tmp_file = STATE_FILE + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp_file, STATE_FILE)

def get_active_state():
    state = load_state()
    goal = (state.get("goal") or "").strip()
    set_at_str = state.get("set_at")
    expires_at_str = state.get("expires_at")

    if not goal or not set_at_str or not expires_at_str:
        return clean_reset_state()

    now = datetime.now(IST)
    try:
        set_at = datetime.fromisoformat(set_at_str)
        expires_at = datetime.fromisoformat(expires_at_str)
        if set_at.tzinfo is None:
            set_at = IST.localize(set_at)
        if expires_at.tzinfo is None:
            expires_at = IST.localize(expires_at)
    except Exception:
        reset = clean_reset_state()
        save_state(reset)
        return reset

    # Rule 1: 6-hour auto-expiry check
    if now >= expires_at:
        reset = clean_reset_state()
        save_state(reset)
        return reset

    # Rule 2: Morning 4:00 AM IST reset check
    today_4am = now.replace(hour=4, minute=0, second=0, microsecond=0)
    if now >= today_4am and set_at < today_4am:
        reset = clean_reset_state()
        save_state(reset)
        return reset

    return state

# ================= RANDOM HTML EMAIL TEMPLATES =================
def build_random_email_html(goal_text: str) -> tuple[str, str]:
    templates_list = [
        (
            f"🎯 Focus Check: {goal_text}",
            f"""
            <div style="font-family: 'Segoe UI', Arial, sans-serif; background: #eff6ff; padding: 36px 20px;">
              <div style="max-width: 560px; margin: auto; background: #ffffff; border-radius: 24px; padding: 36px; border: 2px solid #bfdbfe; box-shadow: 0 12px 30px rgba(37,99,235,0.12); text-align: center;">
                <span style="display:inline-block; background:#dbeafe; color:#1d4ed8; font-weight:800; font-size:12px; padding:6px 14px; border-radius:50px; letter-spacing:1px;">MISSION REMINDER</span>
                <h1 style="font-size: 32px; color: #0f172a; margin: 22px 0 14px; line-height: 1.25;">{goal_text}</h1>
                <p style="font-size: 16px; color: #475569; margin-bottom: 28px;">Kya aapka ye target complete hua? Focus banaye rakho!</p>
                <a href="{APP_URL}" style="display: inline-block; background: linear-gradient(135deg, #2563eb, #4f46e5); color: #ffffff; text-decoration: none; font-size: 17px; font-weight: 700; padding: 15px 32px; border-radius: 14px;">Go to the App →</a>
              </div>
            </div>
            """
        ),
        (
            f"⚡ Progress Update: {goal_text}",
            f"""
            <div style="font-family: 'Segoe UI', Arial, sans-serif; background: #ecfdf5; padding: 36px 20px;">
              <div style="max-width: 560px; margin: auto; background: #ffffff; border-radius: 24px; padding: 36px; border-left: 8px solid #10b981; box-shadow: 0 12px 28px rgba(16,185,129,0.12);">
                <div style="font-size: 13px; font-weight: 800; color: #059669; text-transform: uppercase; letter-spacing: 1.2px;">30-Min Check-In</div>
                <h1 style="font-size: 34px; color: #064e3b; margin: 16px 0; line-height: 1.2;">{goal_text}</h1>
                <p style="font-size: 16px; color: #374151; margin-bottom: 26px;">Distraction se bacho. Abhi apna dashboard check karo aur task finish karo.</p>
                <a href="{APP_URL}" style="display: inline-block; background: #059669; color: #ffffff; text-decoration: none; font-size: 16px; font-weight: 700; padding: 14px 30px; border-radius: 12px;">Go to the App</a>
              </div>
            </div>
            """
        ),
        (
            f"🔥 Lock In: {goal_text}",
            f"""
            <div style="font-family: 'Segoe UI', Arial, sans-serif; background: linear-gradient(135deg, #f5f3ff, #e0e7ff); padding: 36px 20px;">
              <div style="max-width: 560px; margin: auto; background: #ffffff; border-radius: 28px; padding: 40px 30px; text-align: center; border: 1px solid #ddd6fe;">
                <h2 style="margin: 0; font-size: 14px; color: #7c3aed; letter-spacing: 1.5px; text-transform: uppercase;">Your Task Completed?</h2>
                <h1 style="font-size: 36px; color: #1e1b4b; margin: 18px 0 24px; font-weight: 800; line-height: 1.2;">{goal_text}</h1>
                <a href="{APP_URL}" style="display: inline-block; background: #7c3aed; color: #ffffff; text-decoration: none; font-size: 17px; font-weight: 700; padding: 16px 34px; border-radius: 50px; box-shadow: 0 8px 20px rgba(124,58,237,0.3);">Go to the App 🚀</a>
              </div>
            </div>
            """
        ),
        (
            f"⏰ Reminder: {goal_text}",
            f"""
            <div style="font-family: 'Segoe UI', Arial, sans-serif; background: #fffbeb; padding: 36px 20px;">
              <div style="max-width: 560px; margin: auto; background: #ffffff; border-radius: 22px; padding: 34px; border: 2px solid #fde68a; text-align: center;">
                <div style="font-size: 13px; font-weight: 800; color: #d97706; letter-spacing: 1px;">ACTIVE GOAL ALERT</div>
                <h1 style="font-size: 33px; color: #111827; margin: 18px 0; line-height: 1.25;">{goal_text}</h1>
                <p style="font-size: 15px; color: #6b7280; margin-bottom: 26px;">Har minute count hota hai. Task complete hote hi app par mark karein.</p>
                <a href="{APP_URL}" style="display: inline-block; background: #f59e0b; color: #ffffff; text-decoration: none; font-size: 17px; font-weight: 800; padding: 14px 30px; border-radius: 14px;">Go to the App →</a>
              </div>
            </div>
            """
        )
    ]
    return random.choice(templates_list)

def send_smtp_reminder(goal_text: str):
    try:
        subject, html_body = build_random_email_html(goal_text)
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"OneGoal Focus <{GMAIL_USER}>"
        msg["To"] = GMAIL_USER
        msg.attach(MIMEText(html_body, "html"))

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_USER, GMAIL_USER, msg.as_string())
        print(f"[SMTP] Email sent successfully for goal: {goal_text}")
    except Exception as e:
        print(f"[SMTP ERROR] {e}")

# ================= HOURLY AI VOICE CALL ENGINE (TWILIO) =================
def trigger_hourly_ai_call(goal_text: str):
    """
    Places an automated voice call every 1 hour using Twilio when credentials are configured.
    Speaks clear, calm Hindi/English coaching script about the active goal.
    """
    if not (TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER and USER_PHONE_NUMBER):
        print(f"[AI CALL SKIPPED] Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER, USER_PHONE_NUMBER to call for: {goal_text}")
        return

    try:
        import urllib.request
        import urllib.parse
        import base64

        twiml_url = f"{APP_URL.rstrip('/')}/api/voice-script?goal={quote(goal_text)}"
        api_url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Calls.json"
        payload = urllib.parse.urlencode({
            "To": USER_PHONE_NUMBER,
            "From": TWILIO_FROM_NUMBER,
            "Url": twiml_url
        }).encode("utf-8")

        auth_header = base64.b64encode(f"{TWILIO_ACCOUNT_SID}:{TWILIO_AUTH_TOKEN}".encode("utf-8")).decode("utf-8")
        req = urllib.request.Request(api_url, data=payload, method="POST")
        req.add_header("Authorization", f"Basic {auth_header}")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")

        with urllib.request.urlopen(req, timeout=15) as resp:
            print(f"[AI CALL] Call triggered successfully. Status: {resp.status}")
    except Exception as e:
        print(f"[AI CALL ERROR] {e}")

@app.get("/api/voice-script")
async def voice_script(goal: str = "aaj ka goal"):
    safe_goal = goal.replace("&", "and").replace("<", "").replace(">", "")
    spoken_message = (
        f"Namaste Rohit. Yeh aapka hourly focus check-in hai. "
        f"Aapka aaj ka goal hai: {safe_goal}. "
        f"Kripya shant aur saaf focus ke saath apna kaam aage badhayein. "
        f"Agar goal poora ho gaya hai, to app mein completed mark karein. All the best!"
    )
    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say voice="Polly.Aditi" language="hi-IN">{spoken_message}</Say>
  <Pause length="1"/>
  <Gather input="speech dtmf" timeout="4" numDigits="1" action="/api/voice-reply">
    <Say voice="Polly.Aditi" language="hi-IN">Kya aap abhi is goal par kaam kar rahe hain? Press 1 for yes, or speak now.</Say>
  </Gather>
  <Say voice="Polly.Aditi" language="hi-IN">Thik hai, focus banaye rakhiye. Milte hain agle ghante.</Say>
</Response>"""
    return Response(content=twiml, media_type="application/xml")

@app.post("/api/voice-reply")
async def voice_reply(request: Request):
    form = await request.form()
    speech = form.get("SpeechResult", "")
    digits = form.get("Digits", "")
    if digits == "1" or "haan" in str(speech).lower() or "yes" in str(speech).lower():
        reply_text = "Bahut achha. Isi tarah clear aur steady pace se kaam karte rahiye."
    else:
        reply_text = "Koi baat nahi, ek deep breath lo aur agle kuch minute sirf apne goal par focus karo."

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say voice="Polly.Aditi" language="hi-IN">{reply_text}</Say>
</Response>"""
    return Response(content=twiml, media_type="application/xml")

# ================= BACKGROUND SCHEDULER (30-MIN EMAIL + 1-HR AI CALL) =================
def background_worker():
    while True:
        time.sleep(30)
        state = get_active_state()
        if state.get("goal") and not state.get("completed"):
            now = datetime.now(IST)
            changed = False

            # 1. Every 30 minutes (1800 sec) -> Send HTML Gmail
            last_email_str = state.get("last_email_sent")
            should_email = False
            if not last_email_str:
                should_email = True
            else:
                try:
                    last_email = datetime.fromisoformat(last_email_str)
                    if last_email.tzinfo is None:
                        last_email = IST.localize(last_email)
                    if (now - last_email).total_seconds() >= 1800:
                        should_email = True
                except Exception:
                    should_email = True

            if should_email:
                send_smtp_reminder(state["goal"])
                state["last_email_sent"] = now.isoformat()
                changed = True

            # 2. Every 1 hour (3600 sec) -> Trigger AI Voice Call
            last_call_str = state.get("last_call_sent")
            should_call = False
            if not last_call_str:
                should_call = True
            else:
                try:
                    last_call = datetime.fromisoformat(last_call_str)
                    if last_call.tzinfo is None:
                        last_call = IST.localize(last_call)
                    if (now - last_call).total_seconds() >= 3600:
                        should_call = True
                except Exception:
                    should_call = True

            if should_call:
                trigger_hourly_ai_call(state["goal"])
                state["last_call_sent"] = now.isoformat()
                changed = True

            if changed:
                save_state(state)

@app.on_event("startup")
def start_background_thread():
    t = threading.Thread(target=background_worker, daemon=True)
    t.start()

# ================= API ROUTES =================
class GoalPayload(BaseModel):
    goal: str

@app.get("/", response_class=HTMLResponse)
async def home():
    return HTMLResponse(content=HTML_PAGE, headers={"Cache-Control": "no-store"})

@app.get("/api/status")
async def get_status():
    state = get_active_state()
    has_goal = bool((state.get("goal") or "").strip())
    return JSONResponse(
        {
            "has_goal": has_goal,
            "goal": state.get("goal", "") if has_goal else "",
            "completed": bool(state.get("completed", False)) if has_goal else False
        },
        headers={"Cache-Control": "no-store"}
    )

@app.post("/api/set-goal")
async def set_goal(payload: GoalPayload):
    goal_text = payload.goal.strip()
    if not goal_text:
        return JSONResponse({"error": "Goal cannot be empty"}, status_code=400)

    now = datetime.now(IST)
    expires_at = now + timedelta(hours=6)

    # Explicitly set completed to False so a newly set goal is NEVER marked completed
    new_state = {
        "goal": goal_text,
        "set_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
        "completed": False,
        "last_email_sent": now.isoformat(),
        "last_call_sent": now.isoformat()
    }
    save_state(new_state)

    threading.Thread(target=send_smtp_reminder, args=(goal_text,), daemon=True).start()
    threading.Thread(target=trigger_hourly_ai_call, args=(goal_text,), daemon=True).start()

    return JSONResponse({"status": "locked", "goal": goal_text, "completed": False})

@app.post("/api/complete-goal")
async def complete_goal():
    state = get_active_state()
    if (state.get("goal") or "").strip():
        state["completed"] = True
        save_state(state)
    return JSONResponse({"status": "completed", "completed": True})

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
