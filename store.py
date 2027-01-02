# -*- coding: utf-8 -*-
"""База данных Z CHAT: пользователи, заказы, товары, настройки, пароль админки."""
import hashlib, json, os, re, secrets, sqlite3
from datetime import datetime, timedelta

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
    c.execute("""CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER, username TEXT, status TEXT DEFAULT 'open', created TEXT, updated TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS ticket_messages(id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER, is_admin INTEGER DEFAULT 0, text TEXT, created TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT, kind TEXT DEFAULT 'direct', active INTEGER DEFAULT 1, sort_order INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS promos(code TEXT PRIMARY KEY, percent INTEGER,
        active INTEGER DEFAULT 1, uses INTEGER DEFAULT 0, created TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER UNIQUE, user_id INTEGER, product_code TEXT, stars INTEGER, created TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS platega_links(id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER, username TEXT, product_code TEXT, period TEXT, amount INTEGER,
        payload TEXT, link_id TEXT, url TEXT, active INTEGER DEFAULT 1, created TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS platega_payments(id INTEGER PRIMARY KEY AUTOINCREMENT,
        payment_id TEXT UNIQUE, link_db_id INTEGER, user_id INTEGER, product_code TEXT,
        period TEXT, amount INTEGER, order_id INTEGER, raw_json TEXT, created TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS products(code TEXT PRIMARY KEY, name TEXT, platform TEXT,
        description TEXT, prices_json TEXT, active INTEGER DEFAULT 1, sort_order INTEGER DEFAULT 0,
        file_id TEXT, file_type TEXT, file_name TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    # миграция: согласие пользователя с документами (users.agreed_at)
    _ucols = [r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()]
    if "agreed_at" not in _ucols:
        c.execute("ALTER TABLE users ADD COLUMN agreed_at TEXT")
    # миграция: статус в старых заказах
    cols = [r[1] for r in c.execute("PRAGMA table_info(orders)").fetchall()]
    if "status" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN status TEXT DEFAULT 'new'")
    if "product_code" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN product_code TEXT")
    for col in ("proof_file_id", "proof_type", "proof_name", "proof_files_json", "proof_verdict", "proof_details", "proof_unique", "promo_code", "pay_method", "platega_payment_id", "platega_link_id"):
        if col not in cols:
            c.execute(f"ALTER TABLE orders ADD COLUMN {col} TEXT")
    if "proof_score" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN proof_score INTEGER")
    if "expires_at" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN expires_at TEXT")
    if "sub_reminded" not in cols:
        c.execute("ALTER TABLE orders ADD COLUMN sub_reminded INTEGER DEFAULT 0")
    # миграция: файл товара (file_id из Telegram, куда бот шлёт софт покупателю)
    pcols = [r[1] for r in c.execute("PRAGMA table_info(products)").fetchall()]
    for col in ("file_id", "file_type", "file_name", "install_text", "files_json"):
        if col not in pcols:
            c.execute(f"ALTER TABLE products ADD COLUMN {col} TEXT")
    if "category_id" not in pcols:
        c.execute("ALTER TABLE products ADD COLUMN category_id INTEGER")
    # товары из config.py — только если таблица пустая (дальше правишь в админке)
    if c.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        for i, (code, p) in enumerate(config.PRODUCTS.items()):
            c.execute("INSERT INTO products(code,name,platform,description,prices_json,active,sort_order) VALUES(?,?,?,?,?,?,?)",
                      (code, p["name"], p["platform"], p.get("desc", ""),
                       json.dumps(p["prices"], ensure_ascii=False), 1, i))
    # категории каталога: только если таблица пустая (дальше правишь в админке 🎮 Категории)
    if c.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 0:
        _defaults = [("🖼 Читы Pubg Mobile", "games"), ("✉️ Gmail Аккаунт", "direct"), ("🍎 Сертификат для iOS", "direct")]
        _ids = []
        for _i, (_nm, _kind) in enumerate(_defaults):
            _cur = c.execute("INSERT INTO categories(name,kind,active,sort_order) VALUES(?,?,1,?)", (_nm, _kind, _i))
            _ids.append(_cur.lastrowid)
        c.execute("UPDATE products SET category_id=? WHERE platform IN ('android','ios') AND category_id IS NULL", (_ids[0],))
        c.execute("UPDATE products SET category_id=? WHERE platform='gmail' AND category_id IS NULL", (_ids[1],))
        c.execute("UPDATE products SET category_id=? WHERE platform='cert' AND category_id IS NULL", (_ids[2],))
    # настройки из config.py — только если ещё не заданы
    defaults = {
        "payment_text": config.PAYMENT_TEXT, "channel_url": config.CHANNEL_URL,
        "reviews_url": config.REVIEWS_URL, "support_url": config.SUPPORT_URL,
        "cert_url": config.CERT_URL,
    }
    for k, v in defaults.items():
        if c.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone() is None:
            c.execute("INSERT INTO settings VALUES(?,?)", (k, v or ""))
    # миграция: убрать старую техническую заглушку из текста оплаты в живой базе
    _pt = c.execute("SELECT value FROM settings WHERE key='payment_text'").fetchone()
    if _pt and ("config.py" in (_pt[0] or "") or "ЗАМЕНИ В" in (_pt[0] or "")):
        c.execute("UPDATE settings SET value=? WHERE key='payment_text'", (config.PAYMENT_TEXT,))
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
    c.execute("INSERT OR IGNORE INTO users(user_id,username,first_seen) VALUES(?,?,?)",
              (u.id, u.username or "", datetime.now().isoformat(timespec="seconds")))
    c.commit(); c.close()

def has_agreed(uid):
    """Нажал ли пользователь «Прочитал, согласен!» по документам при входе."""
    c = _conn()
    r = c.execute("SELECT agreed_at FROM users WHERE user_id=?", (uid,)).fetchone()
    c.close()
    return bool(r and r[0])

def set_agreed(uid):
    c = _conn()
    cur = c.execute("UPDATE users SET agreed_at=? WHERE user_id=?",
                    (datetime.now().isoformat(timespec="seconds"), uid))
    if cur.rowcount == 0:
        c.execute("INSERT INTO users(user_id,username,first_seen,agreed_at) VALUES(?,?,?,?)",
                  (uid, "", datetime.now().isoformat(timespec="seconds"),
                   datetime.now().isoformat(timespec="seconds")))
    c.commit(); c.close()

def save_order(u, product, period, price, code=None, proof_files=None, proof_analysis=None, promo=None,
               pay_method="receipt", platega_payment_id="", platega_link_id=""):
    proof_files = proof_files or []
    first = proof_files[0] if proof_files else {}
    pa = proof_analysis or {}
    c = _conn()
    cur = c.execute("""INSERT INTO orders(user_id,username,product,period,price,created,status,product_code,
        proof_file_id,proof_type,proof_name,proof_files_json,proof_verdict,proof_score,proof_details,proof_unique,promo_code,
        pay_method,platega_payment_id,platega_link_id)
        VALUES(?,?,?,?,?,?, 'new', ?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (u.id, u.username or "", product, period, price,
                     datetime.now().isoformat(timespec="seconds"), code or "",
                     first.get("file_id", ""), first.get("type", ""), first.get("name", ""),
                     json.dumps(proof_files, ensure_ascii=False) if proof_files else "",
                     pa.get("label", ""), int(pa.get("score", 0) or 0),
                     json.dumps(pa, ensure_ascii=False) if pa else "",
                     first.get("unique", ""), promo or "",
                     pay_method or "receipt", platega_payment_id or "", platega_link_id or ""))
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

def find_proof_order(unique):
    """Заказ, к которому уже прикрепляли такой же документ-чека (file_unique_id), или None."""
    if not unique: return None
    c = _conn()
    r = c.execute("SELECT id FROM orders WHERE proof_unique=? AND COALESCE(proof_file_id,'')!='' ORDER BY id LIMIT 1",
                  (unique,)).fetchone()
    c.close()
    return r[0] if r else None

_PROOF_CLEAR = ("proof_file_id='', proof_type='', proof_name='', proof_files_json='', "
                "proof_verdict='', proof_score=0, proof_details='', proof_unique=''")

def clear_order_proof(oid):
    c = _conn()
    c.execute(f"UPDATE orders SET {_PROOF_CLEAR} WHERE id=?", (oid,))
    c.commit(); c.close()

def clear_proofs_for_done():
    """Убрать чеки у всех выданных заказов (чтобы не копились). Возвращает число очищенных."""
    c = _conn()
    cur = c.execute(f"UPDATE orders SET {_PROOF_CLEAR} WHERE COALESCE(status,'new')='done' AND COALESCE(proof_file_id,'')!=''")
    n = cur.rowcount; c.commit(); c.close()
    return n

def get_order(oid):
    c = _conn()
    r = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    c.close(); return dict(r) if r else None

def update_order_proof(oid, proof_files, proof_analysis=None):
    """Покупатель прислал правильный чек по запрашиваемому заказу — заменить документ и вернуть статус в «новый»."""
    proof_files = proof_files or []
    first = proof_files[0] if proof_files else {}
    pa = proof_analysis or {}
    c = _conn()
    c.execute("""UPDATE orders SET status='new', proof_file_id=?, proof_type=?, proof_name=?,
        proof_files_json=?, proof_verdict=?, proof_score=?, proof_details=?, proof_unique=? WHERE id=?""",
              (first.get("file_id", ""), first.get("type", ""), first.get("name", ""),
               json.dumps(proof_files, ensure_ascii=False) if proof_files else "",
               pa.get("label", ""), int(pa.get("score", 0) or 0),
               json.dumps(pa, ensure_ascii=False) if pa else "", first.get("unique", ""), oid))
    c.commit(); c.close()

# ---------- Platega: многоразовые ссылки и платежи ----------
def get_platega_link(uid, code, period, amount):
    """Активная персональная многоразовая ссылка покупателя под товар/срок/сумму."""
    c = _conn()
    r = c.execute("""SELECT * FROM platega_links WHERE user_id=? AND product_code=? AND period=?
        AND amount=? AND COALESCE(active,1)=1 ORDER BY id DESC LIMIT 1""",
                  (uid, code, period, int(amount))).fetchone()
    c.close(); return dict(r) if r else None

def save_platega_link(uid, username, code, period, amount, payload, link_id, url):
    c = _conn()
    cur = c.execute("""INSERT INTO platega_links(user_id,username,product_code,period,amount,payload,link_id,url,active,created)
        VALUES(?,?,?,?,?,?,?,?,1,?)""",
                    (uid, username or "", code, period, int(amount), payload, link_id, url,
                     datetime.now().isoformat(timespec="seconds")))
    lid = cur.lastrowid; c.commit(); c.close()
    return lid

def get_platega_link_by_provider(link_id):
    if not link_id: return None
    c = _conn()
    r = c.execute("SELECT * FROM platega_links WHERE link_id=? ORDER BY id DESC LIMIT 1", (str(link_id),)).fetchone()
    c.close(); return dict(r) if r else None

def get_platega_link_by_db(lid):
    try: lid = int(lid)
    except Exception: return None
    c = _conn()
    r = c.execute("SELECT * FROM platega_links WHERE id=?", (lid,)).fetchone()
    c.close(); return dict(r) if r else None

def claim_platega_payment(payment_id, link_db_id, uid, code, period, amount, raw_json=""):
    """Захватить платёж Platega (дедупликация webhook'ов). Возвращает (можно_обрабатывать, строка|None).
    Первый вызов — True; повтор с уже созданным заказом — False; повтор без заказа (сбой после claim) — True."""
    if not payment_id: return False, None
    c = _conn()
    cur = c.execute("""INSERT OR IGNORE INTO platega_payments(payment_id,link_db_id,user_id,product_code,period,amount,order_id,raw_json,created)
        VALUES(?,?,?,?,?,?,?,?,?)""",
                    (str(payment_id), link_db_id or 0, uid, code, period, int(amount or 0), 0, raw_json,
                     datetime.now().isoformat(timespec="seconds")))
    inserted = cur.rowcount == 1
    row = c.execute("SELECT * FROM platega_payments WHERE payment_id=?", (str(payment_id),)).fetchone()
    c.commit(); c.close()
    if row is None: return False, None
    row = dict(row)
    if inserted: return True, row
    if row.get("order_id"): return False, row
    return True, row

def set_platega_payment_order(payment_id, oid):
    c = _conn()
    c.execute("UPDATE platega_payments SET order_id=? WHERE payment_id=?", (oid, str(payment_id)))
    c.commit(); c.close()

def order_by_platega_payment(payment_id):
    if not payment_id: return None
    c = _conn()
    r = c.execute("SELECT * FROM orders WHERE platega_payment_id=? ORDER BY id LIMIT 1", (str(payment_id),)).fetchone()
    c.close(); return dict(r) if r else None

# ---------- промокоды ----------
def create_promo(code, percent):
    c = _conn()
    c.execute("INSERT INTO promos(code,percent,active,uses,created) VALUES(?,?,1,0,?)",
              (code.upper(), int(percent), datetime.now().isoformat(timespec="seconds")))
    c.commit(); c.close()

def get_promo(code):
    if not code: return None
    c = _conn()
    r = c.execute("SELECT * FROM promos WHERE code=?", (str(code).upper(),)).fetchone()
    c.close(); return dict(r) if r else None

def list_promos():
    c = _conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM promos ORDER BY created DESC").fetchall()]
    c.close(); return rows

def set_promo_active(code, active):
    c = _conn()
    c.execute("UPDATE promos SET active=? WHERE code=?", (1 if active else 0, code.upper()))
    c.commit(); c.close()

def delete_promo(code):
    c = _conn(); c.execute("DELETE FROM promos WHERE code=?", (code.upper(),)); c.commit(); c.close()

def use_promo(code):
    if not code: return
    c = _conn()
    c.execute("UPDATE promos SET uses=uses+1 WHERE code=?", (code.upper(),))
    c.commit(); c.close()

# ---------- рассылка ----------
def broadcast_recipients(mode, product_code=None):
    """mode: 'all' — все пользователи, 'buyers' — все покупатели, 'product' — покупатели товара."""
    c = _conn()
    if mode == "product" and product_code:
        rows = c.execute("""SELECT DISTINCT user_id FROM orders
            WHERE product_code=? AND COALESCE(status,'new')!='cancelled'""", (product_code,)).fetchall()
    elif mode == "buyers":
        rows = c.execute("""SELECT DISTINCT user_id FROM orders
            WHERE COALESCE(status,'new')!='cancelled'""").fetchall()
    else:
        rows = c.execute("SELECT user_id FROM users").fetchall()
    c.close()
    return [r[0] for r in rows if r[0]]

def orders_waiting(min_age_seconds=300):
    """Новые заказы старше N секунд (для напоминаний админу)."""
    now = datetime.now(); out = []
    for o in list_orders(limit=500, status="new"):
        try: created = datetime.fromisoformat(o.get("created") or "")
        except Exception: continue
        age = (now - created).total_seconds()
        if age >= min_age_seconds:
            o = dict(o); o["age_minutes"] = int(age // 60); out.append(o)
    return out

# ---------- обращения в поддержку (тикеты) ----------
def get_or_open_ticket(u):
    c = _conn()
    r = c.execute("SELECT * FROM tickets WHERE user_id=? AND status!='closed' ORDER BY id DESC LIMIT 1",
                  (u.id,)).fetchone()
    if r:
        c.close(); return dict(r)
    now = datetime.now().isoformat(timespec="seconds")
    cur = c.execute("INSERT INTO tickets(user_id,username,status,created,updated) VALUES(?,?, 'open',?,?)",
                    (u.id, u.username or "", now, now))
    tid = cur.lastrowid; c.commit()
    r = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    c.close(); return dict(r)

def add_ticket_message(tid, is_admin, text):
    c = _conn()
    now = datetime.now().isoformat(timespec="seconds")
    c.execute("INSERT INTO ticket_messages(ticket_id,is_admin,text,created) VALUES(?,?,?,?)",
              (tid, 1 if is_admin else 0, (text or "")[:4000], now))
    c.execute("UPDATE tickets SET status=?, updated=? WHERE id=?",
              ("answered" if is_admin else "open", now, tid))
    c.commit(); c.close()

def get_ticket(tid):
    c = _conn()
    r = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    c.close(); return dict(r) if r else None

def list_tickets(limit=20):
    c = _conn()
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM tickets WHERE status!='closed' ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()]
    c.close(); return rows

def open_tickets_count():
    c = _conn()
    n = c.execute("SELECT COUNT(*) FROM tickets WHERE status!='closed'").fetchone()[0]
    c.close(); return n

def ticket_messages(tid, limit=10):
    c = _conn()
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM ticket_messages WHERE ticket_id=? ORDER BY id DESC LIMIT ?", (tid, limit)).fetchall()]
    c.close(); return list(reversed(rows))

def close_ticket(tid):
    c = _conn()
    c.execute("UPDATE tickets SET status='closed', updated=? WHERE id=?",
              (datetime.now().isoformat(timespec="seconds"), tid))
    r = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    c.commit(); c.close()
    return dict(r) if r else None

def stats():
    c = _conn()
    total = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    new = c.execute("SELECT COUNT(*) FROM orders WHERE COALESCE(status,'new')='new'").fetchone()[0]
    revenue = c.execute("SELECT COALESCE(SUM(price),0) FROM orders WHERE COALESCE(status,'new')!='cancelled'").fetchone()[0]
    products = c.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    c.close()
    return {"orders_total": total, "orders_new": new, "revenue": revenue, "products": products, "users": users}

def checkpoint_db():
    """Сброс WAL в основной файл базы (чтобы бэкап одним файлом был полным)."""
    c = _conn()
    try: c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception: pass
    c.commit(); c.close()

def stats_ext():
    rows = list_orders(limit=2000)
    now = datetime.now()
    rev7 = 0; buyers = set(); top = {}
    for o in rows:
        if (o.get("status") or "new") == "cancelled": continue
        buyers.add(o.get("user_id"))
        top[o.get("product", "")] = top.get(o.get("product", ""), 0) + 1
        try: d = datetime.fromisoformat(o.get("created") or "")
        except Exception: d = None
        if d and (now - d).days < 7: rev7 += int(o.get("price") or 0)
    return {"revenue_7d": rev7, "buyers": len(buyers),
            "top": sorted(top.items(), key=lambda kv: -kv[1])[:5]}

def parse_period_days(period):
    """'7 дней' -> 7, '30 дней' -> 30, '1 месяц' -> 30, 'навсегда' -> None."""
    t = (period or "").lower()
    if "навсегда" in t or "∞" in t or "безлимит" in t: return None
    m = re.search(r"(\d+)\s*мес", t)
    if m: return int(m.group(1)) * 30
    m = re.search(r"(\d+)\s*(дн|сут)", t)
    if m: return int(m.group(1))
    m = re.search(r"(\d+)", t)
    return int(m.group(1)) if m else None

def set_order_expiry(oid, days):
    if not days: return
    exp = (datetime.now() + timedelta(days=int(days))).isoformat(timespec="seconds")
    c = _conn()
    c.execute("UPDATE orders SET expires_at=?, sub_reminded=0 WHERE id=?", (exp, oid))
    c.commit(); c.close()

def subscriptions_due(within_hours=24):
    """Выданные заказы, чья подписка истекает в ближайшие N часов (и ещё не напоминали)."""
    now = datetime.now(); out = []
    for o in list_orders(limit=1000, status="done"):
        if o.get("sub_reminded") or not o.get("expires_at"): continue
        try: exp_dt = datetime.fromisoformat(o["expires_at"])
        except Exception: continue
        if exp_dt <= now + timedelta(hours=within_hours):
            o = dict(o); o["expires_at_dt"] = exp_dt.isoformat(timespec="seconds"); out.append(o)
    return out

def mark_sub_reminded(oid):
    c = _conn()
    c.execute("UPDATE orders SET sub_reminded=1 WHERE id=?", (oid,))
    c.commit(); c.close()

def add_review(order_id, user_id, product_code, stars):
    c = _conn()
    cur = c.execute("INSERT OR IGNORE INTO reviews(order_id,user_id,product_code,stars,created) VALUES(?,?,?,?,?)",
                    (order_id, user_id, product_code, int(stars),
                     datetime.now().isoformat(timespec="seconds")))
    c.commit(); c.close()
    return bool(cur.rowcount)

def product_rating(code):
    c = _conn()
    r = c.execute("SELECT AVG(stars), COUNT(*) FROM reviews WHERE product_code=?", (code,)).fetchone()
    c.close()
    if not r or not r[1]: return 0.0, 0
    return round(float(r[0] or 0), 1), int(r[1])

# ---------- товары ----------
def _product_row(r):
    if not r: return None
    d = dict(r)
    try: d["prices"] = json.loads(d.pop("prices_json") or "{}")
    except Exception: d["prices"] = {}
    d["active"] = bool(d.get("active", 1))
    try: _files = json.loads(d.get("files_json") or "[]")
    except Exception: _files = []
    if not _files and d.get("file_id"):
        _files = [{"file_id": d["file_id"], "type": d.get("file_type") or "document", "name": d.get("file_name") or "файл"}]
    d["files"] = _files
    try: d["category_id"] = int(d["category_id"]) if d.get("category_id") is not None else None
    except Exception: d["category_id"] = None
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

def save_product(code, name, platform, description, prices, active=True, install_text=None, category_id=None):
    if platform not in PLATFORMS and not str(platform).startswith("cat_"): raise ValueError("Неверная платформа")
    prices = {str(k).strip()[:30]: int(v) for k, v in prices.items() if str(k).strip() and int(v) > 0}
    if not prices: raise ValueError("Укажи хотя бы одну цену")
    c = _conn()
    exists = c.execute("SELECT code FROM products WHERE code=?", (code,)).fetchone()
    if exists:
        c.execute("UPDATE products SET name=?,platform=?,description=?,prices_json=?,active=?,install_text=COALESCE(?,install_text),category_id=COALESCE(?,category_id) WHERE code=?",
                  (name, platform, description, json.dumps(prices, ensure_ascii=False), 1 if active else 0, install_text, category_id, code))
    else:
        nxt = c.execute("SELECT COALESCE(MAX(sort_order),-1)+1 FROM products").fetchone()[0]
        c.execute("INSERT INTO products(code,name,platform,description,prices_json,active,sort_order,install_text,category_id) VALUES(?,?,?,?,?,?,?,?,?)",
                  (code, name, platform, description, json.dumps(prices, ensure_ascii=False), 1 if active else 0, nxt, install_text or "", category_id))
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

# ---------- категории каталога (игры / разделы) ----------
def list_categories(active_only=False):
    c = _conn()
    q = "SELECT * FROM categories" + (" WHERE active=1" if active_only else "") + " ORDER BY sort_order, id"
    rows = [dict(r) for r in c.execute(q).fetchall()]
    c.close()
    for r in rows: r["active"] = bool(r.get("active", 1))
    return rows

def get_category(cid):
    try: cid = int(cid)
    except Exception: return None
    c = _conn()
    r = c.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
    c.close()
    if not r: return None
    d = dict(r); d["active"] = bool(d.get("active", 1)); return d

def create_category(name, kind="direct"):
    if kind not in ("games", "direct"): kind = "direct"
    c = _conn()
    nxt = c.execute("SELECT COALESCE(MAX(sort_order),-1)+1 FROM categories").fetchone()[0]
    cur = c.execute("INSERT INTO categories(name,kind,active,sort_order) VALUES(?,?,1,?)", (name, kind, nxt))
    cid = cur.lastrowid; c.commit(); c.close()
    return get_category(cid)

def rename_category(cid, name):
    c = _conn()
    c.execute("UPDATE categories SET name=? WHERE id=?", (name, cid))
    c.commit(); c.close()

def set_category_active(cid, active):
    c = _conn()
    c.execute("UPDATE categories SET active=? WHERE id=?", (1 if active else 0, cid))
    c.commit(); c.close()

def delete_category(cid):
    c = _conn()
    c.execute("UPDATE products SET category_id=NULL WHERE category_id=?", (cid,))
    c.execute("DELETE FROM categories WHERE id=?", (cid,))
    c.commit(); c.close()

def products_by_category(cid, active_only=True):
    c = _conn()
    q = "SELECT * FROM products WHERE category_id=?" + (" AND active=1" if active_only else "")
    rows = [_product_row(r) for r in c.execute(q + " ORDER BY sort_order, name", (cid,)).fetchall()]
    c.close(); return rows

def products_by_category_platform(cid, platform):
    return [p for p in products_by_category(cid, active_only=True) if p.get("platform") == platform]

def category_product_count(cid):
    c = _conn()
    n = c.execute("SELECT COUNT(*) FROM products WHERE category_id=?", (cid,)).fetchone()[0]
    c.close(); return n

# ---------- несколько файлов товара ----------
def get_product_files(p):
    """Список файлов товара: сначала files_json, иначе старый одиночный file_id."""
    if not p: return []
    if isinstance(p, str): p = get_product(p)
    if not p: return []
    if p.get("files"): return list(p["files"])
    if p.get("file_id"):
        return [{"file_id": p["file_id"], "type": p.get("file_type") or "document", "name": p.get("file_name") or "файл"}]
    return []

def _sync_product_files(c, code, files):
    first = files[0] if files else {}
    c.execute("UPDATE products SET files_json=?, file_id=?, file_type=?, file_name=? WHERE code=?",
              (json.dumps(files, ensure_ascii=False), first.get("file_id") or None,
               first.get("type") or None, first.get("name", "") if files else "", code))

def add_product_file(code, file_id, file_type, file_name=""):
    p = get_product(code)
    if not p: return []
    files = get_product_files(p)
    if not any(f.get("file_id") == file_id for f in files):
        files.append({"file_id": file_id, "type": file_type or "document", "name": file_name or "файл"})
    c = _conn(); _sync_product_files(c, code, files); c.commit(); c.close()
    return files

def remove_product_file(code, index):
    p = get_product(code)
    if not p: return []
    files = get_product_files(p)
    try: files.pop(int(index))
    except Exception: pass
    c = _conn(); _sync_product_files(c, code, files); c.commit(); c.close()
    return files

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
