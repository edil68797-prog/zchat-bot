# -*- coding: utf-8 -*-
"""Веб-админка Z CHAT: пароль -> /admin, API для товаров/заказов/настроек."""
import json, os, re, secrets, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import store, platega

BASE = os.path.dirname(os.path.abspath(__file__))
SESSIONS = {}          # token -> expires_at
ATTEMPTS = {}          # ip -> (count, locked_until)
NOTIFIER = None         # async fn(order_dict, new_status) — ставит bot.py
PLATEGA_HANDLER = None  # sync fn(data)->order|None (только БД) — ставит bot.py
PLATEGA_NOTIFIER = None # fn(order) — уведомление после обработки Platega-платежа

def set_notifier(fn):
    global NOTIFIER; NOTIFIER = fn

def set_platega_handler(fn):
    global PLATEGA_HANDLER; PLATEGA_HANDLER = fn

def set_platega_notifier(fn):
    global PLATEGA_NOTIFIER; PLATEGA_NOTIFIER = fn

def _session_ok(headers):
    raw = headers.get("Cookie", "") or ""
    for part in raw.split(";"):
        part = part.strip()
        if part.startswith("admin_session="):
            tok = part.split("=", 1)[1]
            exp = SESSIONS.get(tok, 0)
            if exp and exp > time.time(): return True
            SESSIONS.pop(tok, None)
    # также: заголовок для fetch простоты
    tok = headers.get("X-Admin-Token", "")
    return bool(tok and SESSIONS.get(tok, 0) > time.time())

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # --- утилиты ---
    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)): body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str): body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def _locked(self):
        ip = self.client_address[0]
        cnt, until = ATTEMPTS.get(ip, (0, 0))
        return until > time.time()

    def _fail(self):
        ip = self.client_address[0]
        cnt, until = ATTEMPTS.get(ip, (0, 0))
        cnt = cnt + 1 if until > time.time() else 1
        ATTEMPTS[ip] = (cnt, time.time() + 60 if cnt >= 5 else 0)

    # --- маршруты ---
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health" or path == "/":
            if path == "/admin":
                return self._admin_page()
            return self._send(200, "OK Z CHAT bot is alive", "text/plain")
        if path == "/admin":
            return self._admin_page()
        if path in ("/privacy", "/terms"):
            return self._doc_page(path)
        if path.startswith("/images/"):
            return self._static_image(path)
        if path.startswith("/api/"):
            return self._api_get(path)
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/platega/callback":
            return self._platega_callback()
        if path.startswith("/api/"):
            return self._api_post(path)
        return self._send(404, {"error": "not found"})

    def _platega_callback(self):
        # Webhook Platega: проверяем заголовки X-MerchantId/X-Secret, обрабатываем один раз, отвечаем 200.
        if not platega.configured():
            return self._send(503, {"error": "platega not configured"})
        if not platega.verify_headers(self.headers):
            return self._send(401, {"error": "bad platega headers"})
        data = self._body()
        if not isinstance(data, dict) or not data:
            return self._send(400, {"error": "bad body"})
        order = None
        if PLATEGA_HANDLER:
            try:
                order = PLATEGA_HANDLER(data)
            except Exception:
                # 500 -> Platega повторит webhook сама
                return self._send(500, {"error": "processing failed"})
        if order and PLATEGA_NOTIFIER:
            try:
                PLATEGA_NOTIFIER(order)
            except Exception:
                pass
        return self._send(200, {"ok": True})

    def do_DELETE(self):
        path = urlparse(self.path).path
        if path == "/api/products":
            if not _session_ok(self.headers): return self._send(401, {"error": "unauthorized"})
            code = (parse_qs(urlparse(self.path).query).get("code") or [""])[0]
            store.delete_product(code)
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})

    def _doc_page(self, path):
        # Публичные документы: Политика конфиденциальности (/privacy) и Соглашение (/terms)
        name = "privacy.html" if path == "/privacy" else "terms.html"
        try:
            with open(os.path.join(BASE, name), encoding="utf-8") as f:
                html = f.read()
        except FileNotFoundError:
            return self._send(404, {"error": "document not found"})
        return self._send(200, html, "text/html; charset=utf-8")

    def _admin_page(self):
        try:
            with open(os.path.join(BASE, "admin_panel.html"), encoding="utf-8") as f:
                html = f.read()
        except FileNotFoundError:
            html = "<h1>admin_panel.html не найден</h1>"
        self._send(200, html, "text/html; charset=utf-8")

    def _static_image(self, path):
        name = os.path.basename(path)
        fp = os.path.join(BASE, "images", name)
        if not os.path.isfile(fp): fp = os.path.join(BASE, name)  # fallback: картинки в корне репо
        if not os.path.isfile(fp): return self._send(404, {"error": "not found"})
        with open(fp, "rb") as f: data = f.read()
        ctype = "image/png" if name.endswith(".png") else "image/jpeg"
        self._send(200, data, ctype)

    def _api_get(self, path):
        if path == "/api/me":
            return self._send(200, {"auth": _session_ok(self.headers)})
        if not _session_ok(self.headers):
            return self._send(401, {"error": "unauthorized"})
        if path == "/api/products":
            return self._send(200, [dict(p, platform_label=store.PLATFORMS.get(p["platform"], p["platform"])) for p in store.list_products()])
        if path == "/api/orders":
            status = (parse_qs(urlparse(self.path).query).get("status") or [None])[0]
            return self._send(200, store.list_orders(status=status))
        if path == "/api/settings":
            return self._send(200, store.get_settings())
        if path == "/api/stats":
            return self._send(200, store.stats())
        return self._send(404, {"error": "not found"})

    def _api_post(self, path):
        body = self._body()
        if path == "/api/login":
            if self._locked(): return self._send(429, {"error": "Слишком много попыток. Подожди минуту."})
            if store.check_password(body.get("password", "")):
                ATTEMPTS.pop(self.client_address[0], None)
                tok = secrets.token_urlsafe(32)
                SESSIONS[tok] = time.time() + 12 * 3600
                return self._send(200, {"ok": True, "token": tok}, extra={
                    "Set-Cookie": f"admin_session={tok}; HttpOnly; Path=/; SameSite=Lax; Max-Age={12*3600}"})
            self._fail()
            return self._send(401, {"error": "Неверный пароль"})
        if path == "/api/logout":
            return self._send(200, {"ok": True}, extra={
                "Set-Cookie": "admin_session=; HttpOnly; Path=/; Max-Age=0"})
        if not _session_ok(self.headers):
            return self._send(401, {"error": "unauthorized"})

        if path == "/api/products":
            code = re.sub(r"[^a-z0-9_-]", "", str(body.get("code", "")).strip().lower())[:32]
            if not code: return self._send(400, {"error": "Код товара: только латиница/цифры/_/-"})
            name = str(body.get("name", "")).strip()[:80]
            if not name: return self._send(400, {"error": "Укажи название товара"})
            try:
                p = store.save_product(code, name, str(body.get("platform", "android")),
                                       str(body.get("description", ""))[:2000],
                                       body.get("prices") or {}, bool(body.get("active", True)))
            except Exception as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"ok": True, "product": p})

        if path == "/api/products/toggle":
            store.set_product_active(str(body.get("code", "")), bool(body.get("active", True)))
            return self._send(200, {"ok": True})

        if path == "/api/orders/status":
            try: oid = int(body.get("id"))
            except Exception: return self._send(400, {"error": "bad id"})
            order = store.set_order_status(oid, str(body.get("status", "")))
            if not order: return self._send(400, {"error": "bad status"})
            if NOTIFIER:
                try:
                    import asyncio
                    NOTIFIER(order)
                except Exception:
                    pass
            return self._send(200, {"ok": True, "order": order})

        if path == "/api/settings":
            store.save_settings(body)
            return self._send(200, {"ok": True, "settings": store.get_settings()})

        if path == "/api/change-password":
            if not store.check_password(body.get("old", "")):
                return self._send(401, {"error": "Старый пароль неверный"})
            try:
                store.set_password(str(body.get("new", "")))
            except Exception as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})

    def log_message(self, *a): pass

def run_web_server():
    store.init_db()
    port = int(os.getenv("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
