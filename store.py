# -*- coding: utf-8 -*-
"""База данных Z CHAT: пользователи, заказы, товары, настройки, пароль админки."""
import hashlib, json, os, secrets, sqlite3
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "orders.db")

STATUS_LABELS = {"new": "🆕 Новый", "paid": "💰 Оплачен", "done": "✅ Выдан", "cancelled": "❌ Отменён"}
PLATFORMS = {"android": "🤖 Android", "ios": "🍎 iOS", "gmail": "✉️ Gmail", "cert": "🍎 Сертификат iOS"}

def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        pass
    return conn

def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()

# ---------- инициализация / миграции ----------
def init_db():
    import config
    c = _conn()
    c.execute("CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, username TEXT, first_seen TEXT)")
    c.execute("""CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER, username TEXT, product TEXT, period TEXT, price INTEGER, created TEXT,
        status TEXT DEFAULT 'new', product_code TEXT,
        proof_file_id TEXT, proof_type TEXT, proof_name TEXT, proof_files_json TEXT,
        proof_verdict TEXT, proof_score INTEGER, proof_details TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS products(code TEXT PRIMARY KEY, name TEXT, platform TEXT,
        description TEXT, prices_json TEXT, active INTEGER DEFAULT 1, sort_order INTEGER DEFAULT 0,
        file_id TEXT, file_type TEXT, file_name TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    # миграция: статус в старых заказах
    cols = [r[1] for r in c.execute("PRAGMA table_info(orders)").fetchall()]
    if "status" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN status TEXT DEFAULT 'new'")
    if "product_code" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN product_code TEXT")
    for col in ("proof_file_id", "proof_type", "proof_name", "proof_files_json", "proof_verdict", "proof_details"):
        if col not in cols:
            c.execute(f"ALTER TABLE orders ADD COLUMN {col} TEXT")
    if "proof_score" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN proof_score INTEGER")
    # миграция: файл товара (file_id из Telegram, куда бот шлёт софт покупателю)
    pcols = [r[1] for r in c.execute("PRAGMA table_info(products)").fetchall()]
    for col in ("file_id", "file_type", "file_name"):
        if col not in pcols:
            c.execute(f"ALTER TABLE products ADD COLUMN {col} TEXT")
    # товары из config.py — только если таблица пустая (дальше правишь в админке)
    if c.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        for i, (code, p) in enumerate(config.PRODUCTS.items()):
            c.execute("INSERT INTO products(code,name,platform,description,prices_json,active,sort_order) VALUES(?,?,?,?,?,?,?)",
                      (code, p["name"], p["platform"], p.get("desc", ""),
                       json.dumps(p["prices"], ensure_ascii=False), 1, i))
    # настройки из config.py — только если ещё не заданы
    defaults = {
        "payment_text": config.PAYMENT_TEXT, "channel_url": config.CHANNEL_URL,
        "reviews_url": config.REVIEWS_URL, "support_url": config.SUPPORT_URL,
        "cert_url": config.CERT_URL,
    }
    for k, v in defaults.items():
        if c.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone() is None:
            c.execute("INSERT INTO settings VALUES(?,?)", (k, v or ""))
    # пароль админки: env ADMIN_PASSWORD -> иначе стартовый admin123 (СМЕНИТЬ в панели!)
    if c.execute("SELECT value FROM settings WHERE key='admin_password_hash'").fetchone() is None:
        pwd = os.getenv("ADMIN_PASSWORD", "").strip() or "admin123"
        salt = secrets.token_hex(16)
        c.execute("INSERT INTO settings VALUES('admin_salt',?)", (salt,))
        c.execute("INSERT INTO settings VALUES('admin_password_hash',?)", (_hash(pwd, salt),))
    c.commit(); c.close()

# ---------- пользователи / заказы ----------
def save_user(u):
    c = _conn()
    c.execute("INSERT OR IGNORE INTO users VALUES(?,?,?)",
              (u.id, u.username or "", datetime.now().isoformat(timespec="seconds")))
    c.commit(); c.close()

def save_order(u, product, period, price, code=None, proof_files=None, proof_analysis=None):
    proof_files = proof_files or []
    first = proof_files[0] if proof_files else {}
    pa = proof_analysis or {}
    c = _conn()
    cur = c.execute("""INSERT INTO orders(user_id,username,product,period,price,created,status,product_code,
        proof_file_id,proof_type,proof_name,proof_files_json,proof_verdict,proof_score,proof_details)
        VALUES(?,?,?,?,?,?, 'new', ?,?,?,?,?,?,?,?)""",
                    (u.id, u.username or "", product, period, price,
                     datetime.now().isoformat(timespec="seconds"), code or "",
                     first.get("file_id", ""), first.get("type", ""), first.get("name", ""),
                     json.dumps(proof_files, ensure_ascii=False) if proof_files else "",
                     pa.get("label", ""), int(pa.get("score", 0) or 0),
                     json.dumps(pa, ensure_ascii=False) if pa else ""))
    oid = cur.lastrowid; c.commit(); c.close()
    return oid

def user_orders(uid):
    c = _conn()
    rows = [dict(r) for r in c.execute(
        "SELECT product,period,price,created,status,COALESCE(status,'new') s FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10", (uid,))]
    total = c.execute("SELECT COUNT(*) FROM orders WHERE user_id=?", (uid,)).fetchone()[0]
    c.close(); return total, rows

def list_orders(limit=200, status=None):
    c = _conn()
    q = "SELECT * FROM orders"; args = []
    if status:
        q += " WHERE COALESCE(status,'new')=?"; args.append(status)
    q += " ORDER BY id DESC LIMIT ?"; args.append(limit)
    rows = [dict(r) for r in c.execute(q, args).fetchall()]
    c.close()
    for r in rows: r.setdefault("status", "new")
    return rows

def set_order_status(oid, status):
    if status not in STATUS_LABELS: return None
    c = _conn()
    c.execute("UPDATE orders SET status=? WHERE id=?", (status, oid))
    row = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    c.commit(); c.close()
    return dict(row) if row else None

def stats():
    c = _conn()
    total = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    new = c.execute("SELECT COUNT(*) FROM orders WHERE COALESCE(status,'new')='new'").fetchone()[0]
    revenue = c.execute("SELECT COALESCE(SUM(price),0) FROM orders WHERE COALESCE(status,'new')!='cancelled'").fetchone()[0]
    products = c.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    c.close()
    return {"orders_total": total, "orders_new": new, "revenue": revenue, "products": products, "users": users}

# ---------- товары ----------
def _product_row(r):
    if not r: return None
    d = dict(r)
    try: d["prices"] = json.loads(d.pop("prices_json") or "{}")
    except Exception: d["prices"] = {}
    d["active"] = bool(d.get("active", 1))
    return d

def list_products(active_only=False):
    c = _conn()
    q = "SELECT * FROM products" + (" WHERE active=1" if active_only else "") + " ORDER BY sort_order, name"
    rows = [_product_row(r) for r in c.execute(q).fetchall()]
    c.close(); return rows

def get_product(code):
    c = _conn()
    r = c.execute("SELECT * FROM products WHERE code=?", (code,)).fetchone()
    c.close(); return _product_row(r)

def products_by_platform(platform):
    return [p for p in list_products(active_only=True) if p["platform"] == platform]

def save_product(code, name, platform, description, prices, active=True):
    if platform not in PLATFORMS: raise ValueError("Неверная платформа")
    prices = {str(k).strip()[:30]: int(v) for k, v in prices.items() if str(k).strip() and int(v) > 0}
    if not prices: raise ValueError("Укажи хотя бы одну цену")
    c = _conn()
    exists = c.execute("SELECT code FROM products WHERE code=?", (code,)).fetchone()
    if exists:
        c.execute("UPDATE products SET name=?,platform=?,description=?,prices_json=?,active=? WHERE code=?",
                  (name, platform, description, json.dumps(prices, ensure_ascii=False), 1 if active else 0, code))
    else:
        nxt = c.execute("SELECT COALESCE(MAX(sort_order),-1)+1 FROM products").fetchone()[0]
        c.execute("INSERT INTO products(code,name,platform,description,prices_json,active,sort_order) VALUES(?,?,?,?,?,?,?)",
                  (code, name, platform, description, json.dumps(prices, ensure_ascii=False), 1 if active else 0, nxt))
    c.commit(); c.close()
    return get_product(code)

def delete_product(code):
    c = _conn(); c.execute("DELETE FROM products WHERE code=?", (code,)); c.commit(); c.close()

def set_product_active(code, active):
    c = _conn(); c.execute("UPDATE products SET active=? WHERE code=?", (1 if active else 0, code))
    c.commit(); c.close()

def get_product_by_name(name):
    c = _conn()
    rows = [_product_row(r) for r in c.execute(
        "SELECT * FROM products WHERE name=? ORDER BY (file_id IS NOT NULL) DESC, active DESC", (name,)).fetchall()]
    c.close(); return rows[0] if rows else None

def set_product_file(code, file_id, file_type, file_name=""):
    c = _conn()
    c.execute("UPDATE products SET file_id=?, file_type=?, file_name=? WHERE code=?",
              (file_id, file_type, file_name or "", code))
    c.commit(); c.close()

def clear_product_file(code):
    c = _conn()
    c.execute("UPDATE products SET file_id=NULL, file_type=NULL, file_name='' WHERE code=?", (code,))
    c.commit(); c.close()

# ---------- настройки ----------
SETTING_KEYS = ["payment_text", "channel_url", "reviews_url", "support_url", "cert_url", "text_android", "text_ios"]

def get_setting(key, default=""):
    c = _conn()
    r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    c.close()
    if r is None: return default
    return r[0] if r[0] else default

def get_settings():
    return {k: get_setting(k, "") for k in SETTING_KEYS}

def save_settings(data):
    c = _conn()
    for k in SETTING_KEYS:
        if k in data:
            c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (k, str(data[k] or "")))
    c.commit(); c.close()

def set_setting(key, value):
    c = _conn()
    c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key, str(value or "")))
    c.commit(); c.close()

# ---------- пароль админки ----------
def check_password(password):
    c = _conn()
    salt = c.execute("SELECT value FROM settings WHERE key='admin_salt'").fetchone()
    h = c.execute("SELECT value FROM settings WHERE key='admin_password_hash'").fetchone()
    c.close()
    if not salt or not h: return False
    return secrets.compare_digest(_hash(str(password or ""), salt[0]), h[0])

def set_password(new_password):
    if len(str(new_password or "")) < 6: raise ValueError("Пароль минимум 6 символов")
    salt = secrets.token_hex(16)
    c = _conn()
    for k, v in (("admin_salt", salt), ("admin_password_hash", _hash(new_password, salt))):
        c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
    c.commit(); c.close()
