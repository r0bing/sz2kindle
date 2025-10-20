# SZ2Kindle

Automatisches Herunterladen und Versenden der SZ-Digitalausgabe an dein Kindle.

## Features

- 🔐 Automatischer Login bei der SZ
- 📖 Download der aktuellen EPUB-Ausgabe
- 📧 Automatischer Versand an Kindle via Mail
- 🕕 Tägliche Automatisierung (außer sonntags, da keine Ausgabe) via systemd-Timer

## Installation

1. **Repository klonen:**
   ```bash
   git clone https://github.com/r0bing/sz2kindle.git
   cd sz2kindle
   ```

2. **Virtual Environment erstellen und Dependencies installieren:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   playwright install chromium
   ```

3. **Konfiguration erstellen:**
   ```bash
   cp .env.example .env
   nano .env
   ```

## Konfiguration (.env)

```bash
# SZ-Zugangsdaten
SZ_USER=deine-sz-email@example.com
SZ_PASS=dein-sz-passwort

# Kindle-Konfiguration
KINDLE_ADDR=deine-kindle@kindle.com
# CC_EMAIL=deine-email@example.com --> nur für Testzwecke, ob Mailversand klappt

# SMTP-Einstellungen für Mail-Versand
SMTP_SERVER=
SMTP_PORT=
SMTP_USER=deine-email@example.com
SMTP_PASS=dein(-app)-passwort

# Optional
HEADLESS=1
SZ_FORMAT=EPUB
KINDLE_SUBJECT=

# Wird automatisch gesetzt nach erfolgreichem Login:
SZ_COOKIE=
```

## Verwendung

### Manuell ausführen:
```bash
source .venv/bin/activate
python sz2kindle.py
```

### Automatisierung mit systemd

1. **Service-Datei erstellen:**
   ```bash
   sudo nano /etc/systemd/system/sz2kindle.service
   ```
   ```ini
   [Unit]
   Description=SZ2Kindle
   After=network.target

   [Service]
   Type=oneshot
   WorkingDirectory=/pfad/zu/sz2kindle # anpassen
   ExecStart=/bin/bash -c 'source .venv/bin/activate && python sz2kindle.py'
   StandardOutput=journal
   StandardError=journal
   ```

2. **Timer-Datei erstellen:**
   ```bash
   sudo nano /etc/systemd/system/sz2kindle.timer
   ```
   ```ini
   [Unit]
   Description=Run SZ2Kindle daily at 6 AM
   Requires=sz2kindle.service

   [Timer]
   OnCalendar=Mon..Sat *-*-* 06:00:00
   Persistent=true

   [Install]
   WantedBy=timers.target
   ```

3. **Timer aktivieren:**
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable sz2kindle.timer
   sudo systemctl start sz2kindle.timer
   ```

### Status überprüfen:
```bash
sudo systemctl status sz2kindle.timer
sudo systemctl list-timers sz2kindle.timer
```

## Troubleshooting

- bei **SZ-Login-Problemen:** Debug-Dateien werden als `debug_login.html` und `debug_login.png` gespeichert
- bei **Timer-Problemen:** `journalctl -u sz2kindle.service` für Logs