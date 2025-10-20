import os
import smtplib
import asyncio
import locale
from pathlib import Path
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Optional, Tuple, List

from dotenv import load_dotenv
from playwright.async_api import async_playwright, TimeoutError as PWTimeout, Page, Frame, BrowserContext

# -------------------- ENV / Pfade --------------------
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

READER_URL = "https://reader.sueddeutsche.de"
OUTDIR = BASE_DIR / "out"; OUTDIR.mkdir(exist_ok=True)

HEADLESS    = os.getenv("HEADLESS", "1") not in ("0", "false", "False", "no")
SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.mailbox.org")
SMTP_PORT   = int(os.getenv("SMTP_PORT", "587"))   # wird unten auf 465/SSL gesetzt
SMTP_USER   = os.getenv("SMTP_USER")
SMTP_PASS   = os.getenv("SMTP_PASS")
KINDLE_MAIL = os.getenv("KINDLE_MAIL") or os.getenv("KINDLE_ADDR")
FROM_MAIL   = (os.getenv("FROM_MAIL") or SMTP_USER or "").strip()
CC_EMAIL    = (os.getenv("CC_EMAIL") or "").strip()

SZ_USER   = os.getenv("SZ_USER")
SZ_PASS   = os.getenv("SZ_PASS")
SZ_COOKIE = (os.getenv("SZ_COOKIE") or "").strip()

# HTTP-ähnliche Defaults
BASE_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0"

# Dummy-Erkennung
DUMMY_SNIPPETS = [
    b"Die gew\xc3\xa4hlte Ausgabe steht Ihnen nicht zur Verf\xc3\xbcgung",
    b"nicht verf\xc3\xbcgbar", b"nicht zur Verf\xc3\xbcgung",
]

# -------------------- Utils --------------------
def save_cookie_to_dotenv(cookie_value: str):
    env = BASE_DIR / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    key = "SZ_COOKIE="; updated = False
    for i, ln in enumerate(lines):
        if ln.startswith(key):
            lines[i] = f"{key}{cookie_value}"; updated = True; break
    if not updated: lines.append(f"{key}{cookie_value}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("✅ SZ_COOKIE in .env aktualisiert.")

def format_german_date(date_str: str) -> str:
    """Konvertiert YYYY-MM-DD zu 'SZ vom DD. Monat YYYY'"""
    try:
        date_obj = datetime.strptime(date_str, "%Y-%m-%d")
        months = [
            "Januar", "Februar", "März", "April", "Mai", "Juni",
            "Juli", "August", "September", "Oktober", "November", "Dezember"
        ]
        month_name = months[date_obj.month - 1]
        return f"SZ vom {date_obj.day}. {month_name} {date_obj.year}"
    except:
        return f"SZ_{date_str}"

def dates_to_try() -> List[str]:
    t = datetime.now().date()
    return [t.isoformat(), (t - timedelta(days=1)).isoformat()]

def is_already_sent(date_str: str) -> bool:
    """Prüft, ob für das Datum bereits eine Ausgabe verschickt wurde."""
    sent_log = BASE_DIR / "sent.log"
    if not sent_log.exists():
        return False

    german_date = format_german_date(date_str)
    filename = f"{german_date}.epub"

    try:
        log_content = sent_log.read_text(encoding="utf-8")
        return filename in log_content
    except Exception as e:
        print(f"⚠️ Fehler beim Lesen der sent.log: {e}")
        return False

def versions_to_try() -> List[int]:
    return [6,5,4,3,2,1]

def build_cookie_list_from_header(cookie_header: str):
    cookies = []
    for part in [p.strip() for p in cookie_header.split(";") if "=" in p]:
        name, value = part.split("=", 1)
        cookies.append({
            "name": name.strip(),
            "value": value,
            "domain": ".sueddeutsche.de",
            "path": "/",
            "httpOnly": False,
            "secure": True,
            "sameSite": "Lax",
        })
    return cookies

# -------------------- Playwright Bootstrapping --------------------
async def start_context(headless: bool=True) -> Tuple:
    p = await async_playwright().start()
    browser = await p.chromium.launch(headless=headless, args=["--no-sandbox"])
    context = await browser.new_context(user_agent=BASE_UA)
    page = await context.new_page()
    return p, browser, context, page

async def stop_context(p, browser, context):
    try:
        await context.close()
    except: pass
    try:
        await browser.close()
    except: pass
    try:
        await p.stop()
    except: pass

async def _dismiss_consent(page: Page):
    for t in ["Zustimmen", "Einverstanden", "Akzeptieren", "Alle akzeptieren"]:
        try:
            loc = page.locator(f"text={t}")
            if await loc.count():
                await loc.first.click()
                await page.wait_for_timeout(300)
                break
        except: pass

async def _open_login_modal(page: Page):
    try:
        btn = page.locator("#js-login")
        if await btn.count():
            await btn.first.click(); await page.wait_for_timeout(400)
    except: pass
    try:
        await page.evaluate("window.login && window.login()")
    except: pass

async def _find_login_context(page: Page, total_wait_ms=25000) -> Tuple[Optional[Frame|Page], bool]:
    # sicherstellen, dass der Dialog offen ist
    await _open_login_modal(page)
    waited = 0; step = 500
    while waited < total_wait_ms:
        # IFRAME suchen
        for fr in page.frames:
            if ("auth.sueddeutsche.de/id/" in fr.url) or ("piano-id-" in (fr.name or "")):
                return fr, True
        # Fallback: Felder im Hauptdokument
        email_sel = 'input[type="email"], input[name="email"], input[id*="email"], input[placeholder*="E-Mail"], input[placeholder*="Email"]'
        if await page.locator(email_sel).count():
            if await page.locator(email_sel).first.is_visible():
                return page, False
        await page.wait_for_timeout(step); waited += step
    return None, False

# -------------------- Login & Download --------------------
async def playwright_login(headless: bool=True, timeout: int=120000) -> Tuple[Optional[str], Optional[BrowserContext]]:
    if not SZ_USER or not SZ_PASS:
        print("⚠️ Kein SZ_USER/SZ_PASS in .env – Autologin nicht möglich."); return None, None

    print("🔐 Starte Playwright (Autologin)…")
    p, browser, context, page = await start_context(headless=headless)
    try:
        await page.goto(READER_URL, timeout=timeout)
        await page.wait_for_timeout(800)
        await _dismiss_consent(page)

        ctx, is_frame = await _find_login_context(page, total_wait_ms=25000)
        if not ctx: raise PWTimeout("Login-Dialog nicht gefunden")

        email_sel  = 'input[type="email"], input[name="email"], input[id*="email"], input[placeholder*="E-Mail"], input[placeholder*="Email"]'
        pass_sel   = 'input[type="password"], input[name="password"], input[id*="pass"], input[placeholder*="Passwort"]'
        submit_sel = 'button[type="submit"], button:has-text("Einloggen"), button:has-text("Anmelden"), text=Einloggen'

        await ctx.wait_for_selector(email_sel, state="visible", timeout=20000)
        await ctx.fill(email_sel, SZ_USER)
        await ctx.fill(pass_sel, SZ_PASS)
        try:
            await ctx.click(submit_sel, timeout=6000)
        except:
            try: await ctx.locator(pass_sel).press("Enter")
            except: pass

        await page.wait_for_timeout(3500)

        # Optionaler Probeaufruf
        try:
            today = datetime.now().date().isoformat()
            probe = f"{READER_URL}/epub/download?path=digitalEdition/{today}-v3.epub"
            await page.goto(probe, timeout=8000); await page.wait_for_timeout(600)
        except: pass

        cookies = await context.cookies()
        pairs = [f"{c['name']}={c['value']}" for c in cookies if "sueddeutsche.de" in c.get("domain","")]
        cookie_header = "; ".join(pairs) if pairs else ""
        if cookie_header:
            print("🔑 Neue SZ-Cookies erhalten.")
            return cookie_header, context  # Context bleibt offen für Download
        print("⚠️ Keine gültigen Cookies gefunden.")
        await stop_context(p, browser, context); return None, None

    except Exception as e:
        try:
            (BASE_DIR / "debug_login.html").write_text(await page.content(), encoding="utf-8")
            await page.screenshot(path=str(BASE_DIR / "debug_login.png"), full_page=True)
            print("🧩 Debug gespeichert: debug_login.html / debug_login.png")
        except: pass
        await stop_context(p, browser, context)
        print(f"⏱️ Playwright Fehler/Timeout: {e}")
        return None, None

async def context_from_cookie(cookie_header: str, headless: bool=True) -> Tuple:
    p, browser, context, page = await start_context(headless=headless)
    # Cookie-Header in Browser-Cookies umwandeln
    try:
        cookies = build_cookie_list_from_header(cookie_header)
        await context.add_cookies(cookies)
    except Exception as e:
        print(f"⚠️ Konnte Cookies nicht setzen: {e}")
    return p, browser, context, page

async def download_with_context(context: BrowserContext) -> Optional[Path]:
    req = context.request
    dates = dates_to_try()
    today = dates[0]

    for d in dates:
        for v in versions_to_try():
            url = f"{READER_URL}/epub/download?path=digitalEdition/{d}-v{v}.epub"
            resp = await req.get(url, headers={"Referer": READER_URL + "/"})
            body = await resp.body()
            ctype = resp.headers.get("content-type","?")
            print(f"📥 (PW) {url} → HTTP {resp.status}, {len(body)/1024:.1f} KB, {ctype}")
            if resp.ok and ("epub" in ctype or len(body) > 200_000) and not any(sig in body for sig in DUMMY_SNIPPETS):
                # Prüfe, ob diese Ausgabe bereits verschickt wurde
                if is_already_sent(d):
                    print(f"⏭️  Ausgabe vom {d} wurde bereits verschickt.")
                    # Wenn es nicht die heutige Ausgabe ist, erstelle Info-Datei
                    if d != today:
                        info_file = OUTDIR / "SZ-Info.txt"
                        info_text = f"""Süddeutsche Zeitung - Info

Die heutige Ausgabe ({format_german_date(today)}) ist noch nicht verfügbar.

Die Ausgabe vom {format_german_date(d)} wurde bereits an Ihren Kindle gesendet.

Bitte versuchen Sie es später erneut.

---
Automatisch generiert am {datetime.now().strftime('%d.%m.%Y um %H:%M Uhr')}
"""
                        info_file.write_text(info_text, encoding="utf-8")
                        print(f"ℹ️  Info-Datei erstellt: {info_file}")
                        return info_file
                    return None

                filename = f"{format_german_date(d)}.epub"
                out = OUTDIR / filename; out.write_bytes(body)
                print(f"✅ EPUB gespeichert: {out}")
                return out
    return None

# -------------------- Mail --------------------
def send_to_kindle(file_path: Path):
    if not (SMTP_SERVER and SMTP_USER and SMTP_PASS and KINDLE_MAIL):
        print("⚠️ Mailversand nicht konfiguriert – Datei bleibt lokal."); return

    envelope_from = FROM_MAIL or SMTP_USER
    to_addr = KINDLE_MAIL
    subject = os.getenv("KINDLE_SUBJECT", "").strip() or file_path.stem

    # Dateitype bestimmen
    is_txt = file_path.suffix.lower() == ".txt"
    mime_main = "text" if is_txt else "application"
    mime_sub = "plain" if is_txt else "epub+zip"

    msg = EmailMessage()
    msg["From"] = envelope_from
    msg["To"] = to_addr
    if CC_EMAIL:
        msg["Cc"] = CC_EMAIL
    msg["Subject"] = subject
    msg["Date"] = datetime.now().strftime("%a, %d %b %Y %H:%M:%S %z")
    msg["Message-ID"] = f"<{datetime.now().timestamp()}@{SMTP_SERVER}>"
    msg.set_content("Automatischer SZ EPUB Versand für Kindle")

    with file_path.open("rb") as f:
        data = f.read()
    msg.add_attachment(
        data,
        maintype=mime_main,
        subtype=mime_sub,
        filename=file_path.name
    )

    print(f"➡️  Sende an {to_addr} (From={envelope_from}, Subject={subject})")

    try:
        # Verwende den konfigurierten Port, fallback auf 465 für SSL
        port = 465 if SMTP_PORT == 587 else SMTP_PORT
        if port == 465:
            # SSL-Verbindung (wie bei manuellen Mails)
            with smtplib.SMTP_SSL(SMTP_SERVER, port) as s:
                s.login(SMTP_USER, SMTP_PASS)
                rcpts = [to_addr] + ([CC_EMAIL] if CC_EMAIL else [])
                s.sendmail(envelope_from, rcpts, msg.as_string())
        else:
            # STARTTLS-Verbindung
            with smtplib.SMTP(SMTP_SERVER, port) as s:
                s.starttls()
                s.login(SMTP_USER, SMTP_PASS)
                rcpts = [to_addr] + ([CC_EMAIL] if CC_EMAIL else [])
                s.sendmail(envelope_from, rcpts, msg.as_string())
    except Exception as e:
        print(f"❌ SMTP-Fehler: {e}")
        return

    (BASE_DIR / "sent.log").open("a").write(
        f"{datetime.now():%Y-%m-%d %H:%M:%S} | Sent {file_path.name} | from={envelope_from} to={to_addr}\n"
    )
    file_type = "Info-Datei" if is_txt else "EPUB"
    print(f"📤 {file_type} an Kindle gesendet.")

# -------------------- Main --------------------
async def main():
    # 1) Versuch: vorhandenen SZ_COOKIE im PW-Kontext nutzen (schnell)
    if SZ_COOKIE:
        print("ℹ️ Versuche Download mit vorhandenem SZ_COOKIE im Browser-Kontext …")
        p, browser, context, page = await context_from_cookie(SZ_COOKIE, headless=HEADLESS)
        try:
            epub = await download_with_context(context)
            if epub:
                send_to_kindle(epub)
                await stop_context(p, browser, context)
                return
            print("⚠️ SZ_COOKIE reicht nicht (mehr) – starte Autologin …")
        finally:
            await stop_context(p, browser, context)

    # 2) Autologin + Download
    cookie, context = await playwright_login(headless=HEADLESS)
    if not cookie or not context:
        raise SystemExit("❌ Kein Cookie/Context – Login fehlgeschlagen (siehe debug_login.*).")

    # Cookie persistieren
    try:
        save_cookie_to_dotenv(cookie)
    except PermissionError:
        print("⚠️ Konnte .env nicht schreiben – Berechtigungen prüfen.")

    epub = await download_with_context(context)
    browser = context.browser
    p = await async_playwright().start()  # no-op fallback für stop_context
    await stop_context(p, browser, context)

    if not epub:
        raise SystemExit("❌ Login ok, aber keine EPUB erhalten (evtl. noch nicht online).")
    send_to_kindle(epub)

if __name__ == "__main__":
    asyncio.run(main())
