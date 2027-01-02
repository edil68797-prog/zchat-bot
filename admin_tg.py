# -*- coding: utf-8 -*-
"""
Админ панель ВНУТРИ Telegram-бота:
  /admin  ->  бот просит пароль  ->  ввёл верно  ->  панель (товары, цены, заказы, настройки)
Сессия после входа живёт 1 час. Неверный пароль 3 раза подряд = блокировка на 5 минут.
Пароль тот же, что и у веб-админки (store.set_password / ADMIN_PASSWORD / стартовый admin123).
Выход: кнопка «🔒 Выйти», /adminlogout или /cancel. Отмена ввода: /cancel.
"""
import asyncio, html, io, json, os, re, time
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
    ConversationHandler, MessageHandler, filters,
)
import store, platega

store.init_db()

# состояния диалога
(PW, MENU, PROD_LIST, PROD_FIELD, ADD_CODE, ADD_NAME, ADD_PLATFORM, ADD_DESC,
 ADD_PRICES, EDIT_FIELD, EDIT_PRICES, ORDERS, ORDER_VIEW, SETTINGS,
 SETTING_INPUT, CHANGE_PASS, FILE_INPUT, BANNER_INPUT, QR_INPUT, RESTORE_INPUT) = range(20)

SESSION_TTL = 3600          # час после ввода пароля
LOCK_TTL = 300              # блокировка после 3 неверных попыток
_sessions = {}              # user_id -> expires_at
_fails = {}                 # user_id -> {"n": int, "until": float}

def has_session(uid):
    exp = _sessions.get(uid, 0)
    if exp and exp > time.time(): return True
    _sessions.pop(uid, None)
    return False

def _blocked(uid):
    return _fails.get(uid, {}).get("until", 0) > time.time()

def _fail(uid):
    f = _fails.setdefault(uid, {"n": 0, "until": 0})
    f["n"] += 1
    left = 3 - f["n"]
    if f["n"] >= 3:
        f["until"] = time.time() + LOCK_TTL; f["n"] = 0; left = 0
    return left

def _set(ctx, state):
    ctx.user_data["_state"] = state
    return state

def _esc(x): return html.escape(str(x or ""))

def parse_prices(text):
    prices = {}
    for line in str(text).splitlines():
        parts = re.split(r"[=:=]", line)
        if len(parts) < 2: continue
        name = parts[0].strip()[:30]
        price = int(re.sub(r"[^\d]", "", "=".join(parts[1:]))) if re.sub(r"[^\d]", "", "=".join(parts[1:])) else 0
        if name and price > 0: prices[name] = price
    if not prices:
        raise ValueError("Не нашёл цены. Формат построчно:\n7 дней = 170\n30 дней = 450")
    return prices

# ---------- клавиатуры и тексты ----------
def menu_kb():
    _open = store.open_tickets_count()
    _sup_label = f"🎧 Поддержка ({_open})" if _open else "🎧 Поддержка"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Товары", callback_data="adm_products"),
         InlineKeyboardButton("🧾 Заказы", callback_data="adm_orders")],
        [InlineKeyboardButton(_sup_label, callback_data="adm_support"),
         InlineKeyboardButton("📣 Рассылка", callback_data="adm_broadcast")],
        [InlineKeyboardButton("🏷 Промокоды", callback_data="adm_promos"),
         InlineKeyboardButton("🖼 Баннеры", callback_data="adm_banners")],
        [InlineKeyboardButton("🎮 Категории игр", callback_data="adm_cats")],
        [InlineKeyboardButton("⚙️ Настройки магазина", callback_data="adm_settings"),
         InlineKeyboardButton("📊 Статистика", callback_data="adm_stats")],
        [InlineKeyboardButton("🔐 Пароль", callback_data="adm_changepass"),
         InlineKeyboardButton("🔒 Выйти", callback_data="adm_logout")],
    ])

def menu_text():
    s = store.stats()
    _open = store.open_tickets_count()
    _sup_line = f"\n🎧 Открытых обращений поддержки: <b>{_open}</b>" if _open else ""
    return (f"🛠 <b>Админ панель Z CHAT</b>\n\n"
            f"🧾 Заказов: <b>{s['orders_total']}</b> (новых: {s['orders_new']})\n"
            f"💰 Выручка: <b>{s['revenue']} ₽</b>\n📦 Товаров: <b>{s['products']}</b>\n👤 Пользователей: <b>{s['users']}</b>{_sup_line}\n\n"
            f"Выбери, что делать 👇")

def products_kb():
    rows = [[InlineKeyboardButton(f"{'✅' if p['active'] else '🚫'} {p['name']}"[:40],
                                  callback_data=f"aprod_view|{p['code']}")]
            for p in store.list_products()]
    rows.append([InlineKeyboardButton("➕ Добавить товар", callback_data="aprod_add")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def products_text():
    ps = store.list_products()
    if not ps: return "📦 <b>Товаров пока нет.</b>\nНажми «➕ Добавить товар» 👇"
    return "📦 <b>Товары</b> — нажми на товар, чтобы изменить 👇\n\n" + "\n".join(
        f"{'✅' if p['active'] else '🚫'} <b>{_esc(p['name'])}</b> — " +
        ", ".join(f"{_esc(k)}: {v}₽" for k, v in p["prices"].items()) for p in ps)

def product_kb(p):
    code = p["code"]
    rows = [
        [InlineKeyboardButton("✏️ Название", callback_data=f"aprod_edit|{code}|name"),
         InlineKeyboardButton("✏️ Описание", callback_data=f"aprod_edit|{code}|desc")],
        [InlineKeyboardButton("💰 Цены", callback_data=f"aprod_edit|{code}|prices"),
         InlineKeyboardButton("📖 Инструкция", callback_data=f"aprod_edit|{code}|install")],
        [InlineKeyboardButton(f"🎮 Категория: {((store.get_category(p.get('category_id')) or {}).get('name') or 'не задана')}"[:42],
                              callback_data=f"aprod_cat|{code}")],
        [InlineKeyboardButton("🚫 Скрыть" if p["active"] else "✅ Показать", callback_data=f"aprod_toggle|{p['code']}"),
         InlineKeyboardButton("🗑 Удалить", callback_data=f"aprod_delete|{code}")],
        [InlineKeyboardButton("↩ К списку товаров", callback_data="aprod_list")],
    ]
    _nfiles = len(store.get_product_files(p))
    rows.append([InlineKeyboardButton(f"📎 Файлы товара: {_nfiles} шт.", callback_data=f"aprod_files|{code}")])
    return InlineKeyboardMarkup(rows)

def product_text(p):
    _nfiles = len(store.get_product_files(p))
    file_line = (f"\n📎 Файлов: <b>{_nfiles}</b> (отправятся покупателю при выдаче)"
                 if _nfiles else "\n📎 Файлов: <b>нет</b> — кнопка «📎 Файлы товара»")
    _avg, _cnt = store.product_rating(p["code"])
    rating_line = f"\n⭐ Рейтинг: <b>{_avg}</b> ({_cnt} отзывов)" if _cnt else ""
    inst_line = ("\n📖 Инструкция по установке: <b>задана</b> (уходит с файлом покупателю)"
                 if p.get("install_text") else "\n📖 Инструкция: <b>нет</b> — кнопка «📖 Инструкция»")
    return (f"{'✅' if p['active'] else '🚫'} <b>{_esc(p['name'])}</b> (<code>{_esc(p['code'])}</code>)\n"
            f"Раздел: {_esc(store.PLATFORMS.get(p['platform'], p['platform']))}{file_line}{rating_line}{inst_line}\n\n"
            f"{_esc(p.get('description') or '— без описания —')}\n\n"
            f"<b>Цены:</b>\n" + "\n".join(f"• {_esc(k)} — <b>{v} ₽</b>" for k, v in p["prices"].items()))

def orders_kb():
    rows = [[InlineKeyboardButton(
        f"#{o['id']} {o['product'][:18]} — {store.STATUS_LABELS.get(o.get('status') or 'new','')}"[:44],
        callback_data=f"aorder_view|{o['id']}"),
        InlineKeyboardButton("📤 Файл", callback_data=f"aorder_sendfile|{o['id']}")] for o in store.list_orders(limit=15)]
    rows.append([InlineKeyboardButton("🧹 Убрать чеки у выданных заказов", callback_data="adm_clearproofs")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def orders_text():
    os_ = store.list_orders(limit=15)
    if not os_: return "🧾 <b>Заказов пока нет.</b>"
    return "🧾 <b>Последние заказы</b> — нажми на заказ, чтобы сменить статус 👇\n\n" + "\n".join(
        f"#{o['id']} @{_esc(o['username'] or o['user_id'])} — {_esc(o['product'])} ({_esc(o['period'])}) {o['price']}₽ — "
        f"{store.STATUS_LABELS.get(o.get('status') or 'new','')}" for o in os_)

def order_kb(o):
    oid = o["id"]
    rows = [
        [InlineKeyboardButton("🆕 Новый", callback_data=f"aorder_status|{oid}|new"),
         InlineKeyboardButton("💰 Оплачен", callback_data=f"aorder_status|{oid}|paid")],
        [InlineKeyboardButton("✅ Выдан", callback_data=f"aorder_status|{oid}|done"),
         InlineKeyboardButton("❌ Отменён", callback_data=f"aorder_status|{oid}|cancelled")],
    ]
    if order_proofs(o):
        rows.append([InlineKeyboardButton("👁 Посмотреть чек", callback_data=f"aorder_proof|{oid}"),
                     InlineKeyboardButton("🗑 Удалить чек", callback_data=f"aorder_delproof|{oid}")])
        if (o.get("status") or "new") in ("new", "cancelled"):
            rows.append([InlineKeyboardButton("📩 Запросить правильный чек", callback_data=f"aorder_reqproof|{oid}")])
    rows.append([InlineKeyboardButton(f"📤 Отправить файл @{o.get('username') or o.get('user_id')}"[:42], callback_data=f"aorder_sendfile|{oid}")])
    rows.append([InlineKeyboardButton("↩ К заказам", callback_data="adm_orders")])
    return InlineKeyboardMarkup(rows)

def order_text(o):
    p = store.get_product_by_name(o.get("product", ""))
    file_line = (f"📎 Файл товара: <b>{_esc(p.get('file_name') or 'прикреплён')}</b> ✅"
                 if p and p.get("file_id") else "📎 Файл товара: <b>нет</b> (прикрепи в 📦 Товары → товар → 📎)")
    _proofs = order_proofs(o)
    _verdict = f" • {_esc(o.get('proof_verdict') or '')} ({o.get('proof_score') or 0}/100)" if o.get("proof_verdict") else ""
    proof_line = (f"🧾 Документ чека: <b>✅ есть ({len(_proofs)} файл.)</b>{_verdict} — сверь документ и деньги, затем «👁 Посмотреть чек»"
                  if _proofs else "🧾 Документ чека: <b>нет</b>")
    _amt_line = ""
    try:
        _d = json.loads(o.get("proof_details") or "{}")
        if _d.get("amount") is not None:
            _m = "✅ совпадает с ценой" if _d.get("amount_match") else ("⚠️ НЕ совпадает с ценой!" if _d.get("amount_match") is False else "")
            _amt_line = f"\n💵 Сумма в чеке: <b>{_d['amount']:.0f} ₽</b> {_m}"
        if _d.get("duplicate_of"):
            _amt_line += f"\n🔴 Этот чек уже был в заказе #{_d['duplicate_of']}!"
    except Exception: pass
    return (f"🧾 <b>Заказ #{o['id']}</b>\n\n"
            f"Покупатель: @{_esc(o['username'] or o['user_id'])} (id {o['user_id']})\n"
            f"Товар: <b>{_esc(o['product'])}</b> ({_esc(o['period'])})\n"
            f"Цена: <b>{o['price']} ₽</b>\nДата: {_esc(o.get('created'))}\n"
            f"Статус: {store.STATUS_LABELS.get(o.get('status') or 'new','')}\n{proof_line}{_amt_line}"
            + (f"\n🏷 Промокод: <b>{_esc(o.get('promo_code'))}</b>" if o.get("promo_code") else "")
            + (f"\n⏳ Подписка до: <b>{_esc(str(o.get('expires_at'))[:10])}</b>" if o.get("expires_at") else "")
            + f"\n{file_line}\n\n"
            f"Порядок: 👁 чек → 💰 Оплачен → 📤 файл покупателю")

TICKET_STATUS = {"open": "🆕 Ждёт ответа", "answered": "💬 Отвечено (ждём покупателя)", "closed": "✅ Закрыто"}

def support_kb():
    rows = []
    for t in store.list_tickets(limit=15):
        who = t.get("username") or t.get("user_id")
        rows.append([InlineKeyboardButton(
            f"#{t['id']} @{who} — {TICKET_STATUS.get(t.get('status') or 'open', '')}"[:44],
            callback_data=f"adm_ticket|{t['id']}")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def support_text():
    ts = store.list_tickets(limit=15)
    if not ts:
        return "🎧 <b>Поддержка</b>\n\nОткрытых обращений нет 🎉\nПокупатели пишут кнопкой «💬 Тех-поддержка» в боте."
    return "🎧 <b>Обращения поддержки</b> — нажми на обращение, чтобы прочитать и ответить 👇\n\n" + "\n".join(
        f"#{t['id']} @{_esc(t.get('username') or t.get('user_id'))} — {TICKET_STATUS.get(t.get('status') or 'open', '')}"
        for t in ts)

def ticket_text(t):
    msgs = store.ticket_messages(t["id"], limit=8)
    hist = "\n".join(
        ("🛠 <b>Ты:</b> " if m.get("is_admin") else "👤 <b>Покупатель:</b> ") + _esc((m.get("text") or "")[:300])
        for m in msgs) or "—"
    return (f"🎧 <b>Обращение #{t['id']}</b>\n"
            f"Покупатель: @{_esc(t.get('username') or t.get('user_id'))} (id {_esc(t.get('user_id'))})\n"
            f"Статус: {TICKET_STATUS.get(t.get('status') or 'open', '')}\n\n{hist}")

def ticket_kb(t):
    rows = []
    if (t.get("status") or "open") != "closed":
        rows.append([InlineKeyboardButton("✉️ Ответить покупателю", callback_data=f"sup_reply|{t['id']}"),
                     InlineKeyboardButton("✅ Закрыть обращение", callback_data=f"sup_close|{t['id']}")])
    rows.append([InlineKeyboardButton("↩ К обращениям", callback_data="adm_support")])
    return InlineKeyboardMarkup(rows)

# ---------- категории каталога (игры / разделы) ----------
CAT_KIND_LABELS = {"games": "🎮 Игра (Android / iOS)", "direct": "📂 Обычный раздел"}

def cats_kb():
    rows = []
    for cat in store.list_categories():
        rows.append([InlineKeyboardButton(
            f"{'✅' if cat.get('active') else '🚫'} {_esc(cat['name'])} · {CAT_KIND_LABELS.get(cat.get('kind'), '')}",
            callback_data=f"acat_view|{cat['id']}")])
    rows.append([InlineKeyboardButton("➕ Добавить категорию", callback_data="acat_add")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def cats_text():
    cs = store.list_categories()
    if not cs:
        return "🎮 <b>Категорий нет.</b>\nСоздай первую: например «Standoff 2» как игру — потом добавляй товары внутрь."
    return ("🎮 <b>Категории каталога</b> — это игры и разделы на главном экране бота "
            "(Pubg, Standoff и что добавишь сам). Нажми на категорию, чтобы изменить 👇\n\n" + "\n".join(
        f"{'✅' if c.get('active') else '🚫'} <b>{_esc(c['name'])}</b> — {CAT_KIND_LABELS.get(c.get('kind'), '')}, товаров: {store.category_product_count(c['id'])}"
        for c in cs))

def category_text(cat):
    return (f"🎮 <b>{_esc(cat['name'])}</b>\n\n"
            f"Тип: {_esc(CAT_KIND_LABELS.get(cat.get('kind'), cat.get('kind')))}\n"
            f"Статус: {'✅ активна (видна в боте)' if cat.get('active') else '🚫 скрыта'}\n"
            f"Товаров внутри: <b>{store.category_product_count(cat['id'])}</b>\n\n"
            + ("Покупатель: категория → Android/iOS → товар." if cat.get("kind") == "games"
               else "Покупатель: категория → спиѿисок товаров сразу."))

def category_kb(cat):
    cid = cat["id"]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Переименовать", callback_data=f"acat_rename|{cid}"),
         InlineKeyboardButton("🚫 Скрыть" if cat.get("active") else "✅ Показать", callback_data=f"acat_toggle|{cid}")],
        [InlineKeyboardButton("🗑 Удалить категорию", callback_data=f"acat_del|{cid}")],
        [InlineKeyboardButton("↩ К категориям", callback_data="adm_cats")],
    ])

def category_pick_kb():
    rows = [[InlineKeyboardButton(f"{_esc(c['name'])[:34]}", callback_data=f"acat_pick|{c['id']}")]
            for c in store.list_categories()]
    if not rows:
        rows.append([InlineKeyboardButton("➕ Сначала создай категорию в 🎮 Категории игр", callback_data="adm_cats")])
    return InlineKeyboardMarkup(rows)

# ---------- файлы товара (несколько) ----------
def product_files_text(p):
    files = store.get_product_files(p)
    if not files:
        return (f"📎 <b>Файлов у товара «{_esc(p['name'])}» нет.</b>\n\n"
                f"Нажми «➕ Добавить файл» и пришли файл сообщением. Можно несколько подряд — "
                f"все уйдут покупателю при выдаче.")
    lines = "\n".join(f"{i+1}. {_esc(f.get('name') or 'файл')} ({_esc(f.get('type') or 'document')})"
                      for i, f in enumerate(files))
    return (f"📎 <b>Файлы товара «{_esc(p['name'])}» ({len(files)} шт.):</b>\n{lines}\n\n"
            f"➕ Можно добавить ещё — все отправятся покупателю при выдаче заказа.")

def product_files_kb(p):
    rows = [[InlineKeyboardButton(f"🗑 Убрать файл {i+1}: {(f.get('name') or 'файл')[:18]}",
                                   callback_data=f"pfile_del|{p['code']}|{i}")]
            for i, f in enumerate(store.get_product_files(p))]
    rows.append([InlineKeyboardButton("➕ Добавить файл", callback_data=f"aprod_file|{p['code']}")])
    rows.append([InlineKeyboardButton("↩ К товару", callback_data=f"aprod_view|{p['code']}")])
    return InlineKeyboardMarkup(rows)

# ---------- промокоды ----------
def promos_kb():
    rows = [[InlineKeyboardButton(
        f"{'✅' if p.get('active') else '🚫'} {_esc(p['code'])} −{p['percent']}% · исп. {p.get('uses') or 0}",
        callback_data=f"promo_view|{p['code']}")]
        for p in store.list_promos()]
    rows.append([InlineKeyboardButton("➕ Создать промокод", callback_data="promo_add")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def promos_text():
    ps = store.list_promos()
    if not ps:
        return "🏷 <b>Промокодов пока нет.</b>\nСоздай первый: код + скидка в процентах. Покупатель вводит его на экране оплаты."
    return "🏷 <b>Промокоды</b> — нажми на код, чтобы включить/выключить или удалить 👇\n\n" + "\n".join(
        f"{'✅' if p.get('active') else '🚫'} <b>{_esc(p['code'])}</b> — скидка {p['percent']}%, использовано: {p.get('uses') or 0}"
        for p in ps)

def promo_text(p):
    return (f"🏷 <b>Промокод {_esc(p['code'])}</b>\n\n"
            f"Скидка: <b>{p['percent']}%</b>\n"
            f"Статус: {'✅ активен' if p.get('active') else '🚫 выключен'}\n"
            f"Использован раз: <b>{p.get('uses') or 0}</b>\n"
            f"Создан: {_esc(p.get('created'))}")

def promo_kb(p):
    code = p["code"]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚫 Выключить" if p.get("active") else "✅ Включить", callback_data=f"promo_toggle|{code}")],
        [InlineKeyboardButton("🗑 Удалить промокод", callback_data=f"promo_del|{code}")],
        [InlineKeyboardButton("↩ К промокодам", callback_data="adm_promos")],
    ])

# ---------- рассылка ----------
def broadcast_kb():
    rows = [
        [InlineKeyboardButton("👥 Всем пользователям бота", callback_data="bcast_all")],
        [InlineKeyboardButton("🛒 Всем покупателям (оплатившим)", callback_data="bcast_buyers")],
    ]
    for p in store.list_products():
        rows.append([InlineKeyboardButton(f"📦 Покупателям: {_esc(p['name'])[:26]}", callback_data=f"bcast_prod|{p['code']}")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def broadcast_text():
    return ("📣 <b>Рассылка акции</b>\n\nВыбери, кому отправить:\n"
            "• всем пользователям — все, кто запускал бота;\n"
            "• всем покупателям — кто оплачивал (без отменённых);\n"
            "• покупателям товара — кто покупал конкретный товар.\n\n"
            "Дальше пришлёшь текст акции следующим сообщением, подтвердишь отправку — и бот разошлёт всем.")

SETTING_LABELS = {
    "payment_text": "💳 Реквизиты оплаты", "channel_url": "📣 Ссылка на канал",
    "reviews_url": "⭐ Ссылка на отзывы", "support_url": "💬 Ссылка на поддержку",
    "cert_url": "🍎 Ссылка сертификата iOS", "text_android": "🤖 Текст экрана Android",
    "text_ios": "🍎 Текст экрана iOS",
    "public_url": "🌐 Адрес сайта бота (для ссылок на документы)",
    "privacy_url": "🔒 Политика конфиденциальности (своя ссылка, необязательно)",
    "terms_url": "📄 Пользовательское соглашение (своя ссылка, необязательно)",
}

def settings_kb():
    rows = [[InlineKeyboardButton(label, callback_data=f"aset_edit|{key}")]
            for key, label in SETTING_LABELS.items()]
    rows.append([InlineKeyboardButton("📷 QR-код СБП на экране оплаты", callback_data="aset_qr")])
    rows.append([InlineKeyboardButton(f"💳 Platega автооплата: {'✅ вкл' if platega.is_enabled() else '🚫 выкл'}", callback_data="aset_platega")])
    rows.append([InlineKeyboardButton("💾 Скачать базу данных (бэкап)", callback_data="adm_backup")])
    rows.append([InlineKeyboardButton("♻️ Восстановить базу из файла .db", callback_data="adm_restore_db")])
    rows.append([InlineKeyboardButton("📦 Скачать каталог товаров (JSON)", callback_data="adm_catalog")])
    rows.append([InlineKeyboardButton("📥 Восстановить каталог из JSON", callback_data="adm_catalog_import")])
    rows.append([InlineKeyboardButton("🔐 Сменить пароль админки", callback_data="adm_changepass")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def settings_text():
    s = store.get_settings()
    def short(v, n=90): return _esc((v or "— не заполнено —")[:n])
    return ("⚙️ <b>Настройки магазина</b>\n\n"
            f"📣 Канал: {short(s['channel_url'])}\n⭐ Отзывы: {short(s['reviews_url'])}\n"
            f"💬 Поддержка: {short(s['support_url'])}\n🍎 Сертификат: {short(s['cert_url'])}\n"
            f"💳 Реквизиты: {short(s['payment_text'], 120)}…\n\n"
            f"Нажми на пункт, чтобы изменить 👇")

def platega_text():
    _mid = platega.merchant_id(); _sec = platega.secret()
    _en = platega.is_enabled()
    _env_mid = bool(os.getenv("PLATEGA_MERCHANT_ID"))
    _env_on = os.getenv("PLATEGA_ENABLED") not in (None, "")
    _mid_view = ((_mid[:4] + "•••" + _mid[-4:]) if len(_mid) > 8 else ("задан" if _mid else "— не задан —"))
    _src = "переменные Render (Environment)" if _env_mid else ("эта админка" if _mid else "—")
    return ("💳 <b>Platega — автоматическая оплата</b>\n\n"
            f"Статус: {'✅ <b>включена</b>' if _en else '🚫 <b>выключена</b> (нет ключей или отключена ниже)'}\n"
            f"Merchant ID: <code>{_esc(_mid_view)}</code> (источник: {_src})\n"
            f"Секретный ключ: <b>{'✅ задан' if _sec else '❌ не задан'}</b>\n"
            f"Автовыдача файла после оплаты: <b>{'✅ вкл' if platega.auto_deliver() else '🚫 выкл (сначала «Оплачен», файл — кнопкой)'}</b>\n\n"
            "⚙️ <b>Что сделать в кабинете Platega:</b>\n"
            "1) Настройки → Callback URLs: укажи <code>https://адрес-твоего-бота-на-Render/platega/callback</code>\n"
            "2) Попроси менеджера включить магазину <b>многоразовые платёжные ссылки</b> (reusable payment links) — это делается отдельно.\n\n"
            "Бот сам создаёт персональную многоразовую ссылку под покупателя и товар: после оплаты по webhook файл уходит автоматически, чек присылать не нужно.\n"
            + ("\n<i>Включением сейчас управляет переменная PLATEGA_ENABLED на Render.</i>" if _env_on else ""))

def platega_kb():
    _en = platega.enabled_setting()
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(("🚫 Выключить автооплату" if _en else "✅ Включить автооплату"), callback_data="apl_toggle")],
        [InlineKeyboardButton(f"📤 Автовыдача после оплаты: {'✅ вкл' if platega.auto_deliver() else '🚫 выкл'}", callback_data="apl_auto")],
        [InlineKeyboardButton("🆔 Merchant ID", callback_data="apl_mid")],
        [InlineKeyboardButton("🔑 Секретный ключ", callback_data="apl_secret")],
        [InlineKeyboardButton("↩ В настройки", callback_data="adm_settings")],
    ])

def platform_add_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🤖 Android", callback_data="aplatform|android"),
         InlineKeyboardButton("🍎 iOS", callback_data="aplatform|ios")],
        [InlineKeyboardButton("✉️ Gmail", callback_data="aplatform|gmail"),
         InlineKeyboardButton("🎫 Сертификат iOS", callback_data="aplatform|cert")],
    ])

BANNERS = [("catalog", "🏪 Каталог (главный экран)"), ("device", "📱 Выбор устройства"),
           ("android", "🤖 Android"), ("ios", "🍎 iOS")]

def _banner_custom_status(key):
    if store.get_setting(f"banner_{key}"): return "✅ свой"
    _base = os.path.dirname(os.path.abspath(__file__))
    for _p in (os.path.join(IMG_DIR, f"custom_{key}.jpg"), os.path.join(_base, f"custom_{key}.jpg")):
        if os.path.isfile(_p): return "✅ свой"
    return "🏞 встроенный"

def banners_kb():
    rows = []
    for key, label in BANNERS:
        rows.append([InlineKeyboardButton(f"{label}: {_banner_custom_status(key)}", callback_data=f"abanner_edit|{key}")])
        if _banner_custom_status(key).startswith("✅"):
            rows.append([InlineKeyboardButton(f"↩ Вернуть встроенный: {label}", callback_data=f"abanner_del|{key}")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def banners_text():
    return ("🖼 <b>Баннеры магазина</b>\n\n"
            "Нажми на экран — бот попросит прислать картинку.\n"
            "Отправь фото следующим сообщением (лучше широкую картинку).\n"
            "Новый баннер сразу появится в боте у покупателей и в админке.\n\n"
            + "\n".join(f"• {label}: <b>{_banner_custom_status(k)}</b>" for k, label in BANNERS))

# ---------- утилиты ответов (баннер сверху на экранах админки) ----------
IMG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "images")

_PHOTO_BYTES = {}
_PHOTO_IDS = {}

def _photo_media(name):
    """Свой баннер из админки (file_id/файл) → кэш Telegram → встроенный файл."""
    _key = name[:-4] if name.endswith(".jpg") else name
    try:
        _custom = store.get_setting(f"banner_{_key}")
        if _custom: return _custom
    except Exception: pass
    _base = os.path.dirname(os.path.abspath(__file__))
    for _p in (os.path.join(IMG_DIR, f"custom_{_key}.jpg"), os.path.join(_base, f"custom_{_key}.jpg")):
        try:
            with open(_p, "rb") as f: return f.read()
        except Exception: continue
    if name in _PHOTO_IDS: return _PHOTO_IDS[name]
    if name not in _PHOTO_BYTES:
        _PHOTO_BYTES[name] = None
        _base = os.path.dirname(os.path.abspath(__file__))
        for _p in (os.path.join(IMG_DIR, name), os.path.join(_base, name)):
            try:
                with open(_p, "rb") as f: _PHOTO_BYTES[name] = f.read(); break
            except Exception:
                continue
    return _PHOTO_BYTES.get(name)

def _remember_photo(name, msg):
    try:
        if msg is not None and getattr(msg, "photo", None):
            _PHOTO_IDS[name] = msg.photo[-1].file_id
    except Exception:
        pass

def _banner_for_product(p):
    return {"android": "android.jpg", "ios": "ios.jpg"}.get((p or {}).get("platform"), "catalog.jpg")

async def _edit(q, text, kb=None, photo="catalog.jpg"):
    """Экран админки: сверху баннер (если подпись влезает), иначе текст. При неудаче — переслать заново."""
    if photo and len(text) <= 1000:
        data = _photo_media(photo)
        if data:
            try:
                res = await q.edit_message_media(
                    media=InputMediaPhoto(media=data, caption=text, parse_mode=ParseMode.HTML),
                    reply_markup=kb)
                _remember_photo(photo, res)
                return
            except Exception:
                pass
    try:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    except Exception:
        pass
    try: await q.message.delete()
    except Exception: pass
    try: await q.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception: pass

async def _say(update, text, kb=None, photo=None):
    if photo and len(text) <= 1000:
        data = _photo_media(photo)
        if data:
            res = await update.effective_message.reply_photo(
                photo=data, caption=text, parse_mode=ParseMode.HTML, reply_markup=kb)
            _remember_photo(photo, res)
            return
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

async def _expired(q):
    await q.answer("🔒 Сессия истекла. Введи /admin и пароль заново", show_alert=True)
    await _edit(q, "🔒 <b>Сессия админки истекла.</b>\nНапиши /admin и введи пароль.")
    return ConversationHandler.END

async def send_order_file(bot_obj, order):
    """Отправляет покупателю прикреплённый файл товара. True — отправилось."""
    if not order: return False
    p = store.get_product(order.get("product_code") or "") if order.get("product_code") else None
    if not p or not p.get("file_id"):
        p = store.get_product_by_name(order.get("product", ""))
    if not p: return False
    _files = store.get_product_files(p)
    if not _files: return False
    desc = re.sub(r"</?[a-zA-Z][^>]*>", "", p.get("description") or "").strip()
    _inst = re.sub(r"</?[a-zA-Z][^>]*>", "", p.get("install_text") or "").strip()
    caption = (f"📦 Твой товар по заказу #{order['id']}\n{p['name']} ({order.get('period','')})"
               + (f"\n\n{desc}" if desc else "")
               + (f"\n\n📖 Установка:\n{_inst}" if _inst else "")
               + "\n\nПриятной игры! 🎮")[:1000]
    _sent = False
    for _i, _f in enumerate(_files):
        _cap = caption if _i == 0 else f"📦 Файл {_i+1}/{len(_files)} к заказу #{order['id']}\n{p['name']}"
        try:
            ft = _f.get("type") or "document"
            if ft == "photo":
                await bot_obj.send_photo(order["user_id"], photo=_f["file_id"], caption=_cap)
            elif ft == "video":
                await bot_obj.send_video(order["user_id"], video=_f["file_id"], caption=_cap)
            elif ft == "animation":
                await bot_obj.send_animation(order["user_id"], animation=_f["file_id"], caption=_cap)
            elif ft == "audio":
                await bot_obj.send_audio(order["user_id"], audio=_f["file_id"], caption=_cap)
            else:
                await bot_obj.send_document(order["user_id"], document=_f["file_id"], caption=_cap)
            _sent = True
        except Exception:
            continue
    if not _sent: return False
    # первая выдача: срок подписки (для напоминания о продлении) + просьба оценить товар
    if not order.get("expires_at"):
        _days = store.parse_period_days(order.get("period"))
        if _days: store.set_order_expiry(order["id"], _days)
        try:
            await bot_obj.send_message(order["user_id"],
                "⭐ Как тебе товар? Оцени, пожалуйста — это поможет другим покупателям:",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(f"{n}★", callback_data=f"rate|{order['id']}|{n}") for n in range(1, 6)]]))
        except Exception:
            pass
    return True

def order_proofs(order):
    """Список чеков заказа: [{'file_id','type','name'}, ...]"""
    import json as _json
    try:
        files = _json.loads(order.get("proof_files_json") or "[]")
        if files: return files
    except Exception: pass
    if order.get("proof_file_id"):
        return [{"file_id": order["proof_file_id"], "type": order.get("proof_type") or "photo", "name": order.get("proof_name") or "чек"}]
    return []

async def send_proof_files(bot_obj, chat_id, order):
    """Отправляет копии чеков в указанный чат (админу для проверки)."""
    files = order_proofs(order)
    sent = 0
    for i, pf in enumerate(files[:5]):
        _v = f" • {order.get('proof_verdict') or ''} ({order.get('proof_score') or 0}/100)" if order.get("proof_verdict") else ""
        cap = f"🧾 ДОКУМЕНТ к заказу #{order.get('id')} — {pf.get('name','файл')} ({i+1}/{len(files)}){_v}"
        try:
            if pf.get("type") == "photo":
                await bot_obj.send_photo(chat_id, photo=pf["file_id"], caption=cap)
            else:
                await bot_obj.send_document(chat_id, document=pf["file_id"], caption=cap)
            sent += 1
        except Exception: pass
    return sent

async def _notify(ctx, order):
    if not order or (order.get("status") or "") not in ("paid", "done", "cancelled"): return
    try:
        if order["status"] == "cancelled":
            await ctx.bot.send_message(order["user_id"],
                "❌ Платёж по заказу <b>#%s</b> не подтверждён. Если ты оплатил — напиши в поддержку и пришли чек ещё раз." % order["id"],
                parse_mode=ParseMode.HTML)
        elif order["status"] == "paid":
            await ctx.bot.send_message(order["user_id"],
                "💰 Оплата по заказу <b>#%s</b> подтверждена! Товар скоро будет выдан." % order["id"],
                parse_mode=ParseMode.HTML)
        else:  # done — выдаём файл (если прикреплён), иначе просто текст
            if not await send_order_file(ctx.bot, order):
                await ctx.bot.send_message(order["user_id"],
                    "✅ Товар по заказу <b>#%s</b> выдан! Админ отправит файл вручную, если ещё не отправил." % order["id"],
                    parse_mode=ParseMode.HTML)
    except Exception: pass

# ---------- вход по паролю ----------
async def admin_entry(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    store.save_user(update.effective_user)
    if _blocked(uid):
        left = int(_fails[uid]["until"] - time.time()) // 60 + 1
        await _say(update, f"⛔ Слишком много неверных паролей. Подожди ~{left} мин и пробуй снова.")
        return ConversationHandler.END
    if has_session(uid):
        await _say(update, menu_text(), menu_kb())
        return _set(ctx, MENU)
    ctx.user_data["pending"] = {}
    await _say(update, "🔐 <b>Админ панель Z CHAT</b>\n\nВведи пароль админки 👇\n<i>(/cancel — отмена)</i>")
    return _set(ctx, PW)

async def password_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (update.effective_message.text or "").strip()
    if store.check_password(text):
        _sessions[uid] = time.time() + SESSION_TTL
        _fails.pop(uid, None)
        ctx.user_data["pending"] = {}
        await _say(update, "✅ <b>Пароль верный, вход выполнен!</b> Сессия — 1 час.\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
        return _set(ctx, MENU)
    left = _fail(uid)
    if left <= 0:
        await _say(update, "⛔ Неверный пароль 3 раза подряд. Вход заблокирован на 5 минут.")
        return ConversationHandler.END
    await _say(update, f"❌ Неверный пароль. Осталось попыток: {left}")
    return _set(ctx, PW)

async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["pending"] = {}
    if has_session(update.effective_user.id):
        await _say(update, "Отменено. Ты в админке 👇\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
        return _set(ctx, MENU)
    await _say(update, "Отменено. Напиши /admin, когда будешь готов.")
    return ConversationHandler.END

async def logout_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    _sessions.pop(update.effective_user.id, None)
    ctx.user_data["pending"] = {}
    await _say(update, "🔒 Ты вышел из админки. Напиши /admin и пароль, чтобы войти снова.")
    return ConversationHandler.END

# ---------- кнопки панели ----------
async def route(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = update.effective_user.id
    if not has_session(uid):
        return await _expired(q)
    data = q.data or ""
    parts = data.split("|")

    if data == "adm_logout":
        _sessions.pop(uid, None); ctx.user_data["pending"] = {}
        await _edit(q, "🔒 <b>Ты вышел из админки.</b>\nНапиши /admin и введи пароль.")
        return ConversationHandler.END
    if data == "adm_menu":
        await _edit(q, menu_text(), menu_kb()); return _set(ctx, MENU)
    if data == "adm_products" or data == "aprod_list":
        await _edit(q, products_text(), products_kb()); return _set(ctx, PROD_LIST)
    if data == "adm_orders":
        await _edit(q, orders_text(), orders_kb()); return _set(ctx, ORDERS)
    if data == "adm_support":
        await _edit(q, support_text(), support_kb()); return _set(ctx, MENU)
    if data == "adm_clearproofs":
        _n = store.clear_proofs_for_done()
        await q.answer(f"🧹 Убрано чеков у выданных заказов: {_n}", show_alert=True)
        await _edit(q, orders_text(), orders_kb()); return _set(ctx, ORDERS)
    if parts[0] == "adm_ticket" and len(parts) == 2:
        try: _tid = int(parts[1])
        except Exception: return _set(ctx, MENU)
        _t = store.get_ticket(_tid)
        if not _t: await q.answer("Обращение не найдено", show_alert=True); return _set(ctx, MENU)
        await _edit(q, ticket_text(_t), ticket_kb(_t)); return _set(ctx, MENU)
    if parts[0] == "sup_reply" and len(parts) == 2:
        try: _tid = int(parts[1])
        except Exception: return _set(ctx, MENU)
        ctx.user_data["support_reply_to"] = _tid
        await q.answer(f"✉️ Обращение #{_tid}: теперь отправь текст ответа следующим сообщением", show_alert=True)
        return _set(ctx, MENU)
    if parts[0] == "sup_close" and len(parts) == 2:
        try: _tid = int(parts[1])
        except Exception: return _set(ctx, MENU)
        _t = store.close_ticket(_tid)
        await q.answer("✅ Обращение закрыто", show_alert=True)
        if _t:
            try:
                await ctx.bot.send_message(_t["user_id"],
                    f"✅ Обращение #{_tid} закрыто. Если вопрос ещё актуален — нажми «💬 Тех-поддержка» внизу 👇")
            except Exception: pass
        await _edit(q, support_text(), support_kb()); return _set(ctx, MENU)
    if data == "adm_promos":
        await _edit(q, promos_text(), promos_kb()); return _set(ctx, MENU)
    if data == "promo_add":
        ctx.user_data["pending"] = {"action": "promo_code"}
        await _edit(q, "🏷 <b>Новый промокод</b>\n\nШаг 1/2. Введи КОД (латиница/цифры, без пробелов):\nПример: <code>SALE10</code>\n<i>/cancel — отмена</i>")
        return _set(ctx, EDIT_FIELD)
    if parts[0] == "promo_view" and len(parts) == 2:
        _p = store.get_promo(parts[1])
        if not _p: await q.answer("Промокод не найден", show_alert=True); return _set(ctx, MENU)
        await _edit(q, promo_text(_p), promo_kb(_p)); return _set(ctx, MENU)
    if parts[0] == "promo_toggle" and len(parts) == 2:
        _p = store.get_promo(parts[1])
        if _p:
            store.set_promo_active(_p["code"], not _p.get("active"))
            _p = store.get_promo(_p["code"])
            await q.answer("✅ Включён" if _p.get("active") else "🚫 Выключен")
            await _edit(q, promo_text(_p), promo_kb(_p))
        return _set(ctx, MENU)
    if parts[0] == "promo_del" and len(parts) == 2:
        store.delete_promo(parts[1])
        await q.answer("🗑 Промокод удалён", show_alert=True)
        await _edit(q, promos_text(), promos_kb()); return _set(ctx, MENU)
    if data == "adm_broadcast":
        await _edit(q, broadcast_text(), broadcast_kb()); return _set(ctx, MENU)
    if data in ("bcast_all", "bcast_buyers") or (parts[0] == "bcast_prod" and len(parts) == 2):
        _mode = "all" if data == "bcast_all" else ("buyers" if data == "bcast_buyers" else "product")
        _pcode = parts[1] if _mode == "product" else ""
        _n = len(store.broadcast_recipients(_mode, _pcode))
        ctx.user_data["pending"] = {"action": "broadcast", "mode": _mode, "product_code": _pcode}
        await _edit(q, f"📣 <b>Рассылка</b> — получателей: <b>{_n}</b>\n\nТеперь отправь <b>текст акции</b> следующим сообщением (можно с HTML-разметкой: <b>жирный</b>, <i>курсив</i>).\n<i>/cancel — отмена</i>")
        return _set(ctx, SETTING_INPUT)
    if data == "bcast_go":
        _bc = (ctx.user_data.get("pending") or {}).get("bc") or {}
        ctx.user_data["pending"] = {}
        _recipients = store.broadcast_recipients(_bc.get("mode", "all"), _bc.get("product_code") or None)
        try:
            import config as _cfg
            if _cfg.ADMIN_ID: _recipients = [x for x in _recipients if x != _cfg.ADMIN_ID]
        except Exception: pass
        _sent = _failed = 0
        for _uid in _recipients:
            try:
                await ctx.bot.send_message(_uid, _bc.get("text", ""), parse_mode=ParseMode.HTML)
                _sent += 1
            except Exception:
                try:
                    await ctx.bot.send_message(_uid, _bc.get("text", ""))
                    _sent += 1
                except Exception:
                    _failed += 1
            await asyncio.sleep(0.05)
        await _edit(q, f"📣 <b>Рассылка завершена!</b>\n\nОтправлено: <b>{_sent}</b>\nНе дошло (заблокировали бота): <b>{_failed}</b>",
                    InlineKeyboardMarkup([[InlineKeyboardButton("↩ В админку", callback_data="adm_menu")]]))
        return _set(ctx, MENU)
    if data == "aset_qr":
        ctx.user_data["pending"] = {"action": "qr"}
        await _edit(q, "📷 <b>QR-код СБП</b>\n\nОтправь картинку QR-кода <b>следующим сообщением</b> (фото или картинку-документ) — она покажется покупателю на экране оплаты вместо обычной картинки.\nЧтобы убрать QR — отправь «-».\n<i>/cancel — отмена</i>")
        return _set(ctx, QR_INPUT)
    if data == "aset_platega":
        await _edit(q, platega_text(), platega_kb()); return _set(ctx, SETTINGS)
    if data == "apl_toggle":
        store.set_setting("platega_enabled", "0" if platega.enabled_setting() else "1")
        await q.answer("💳 Platega: " + ("включена" if platega.enabled_setting() else "выключена"))
        await _edit(q, platega_text(), platega_kb()); return _set(ctx, SETTINGS)
    if data == "apl_auto":
        store.set_setting("platega_auto_deliver", "0" if platega.auto_deliver() else "1")
        await q.answer("📤 Автовыдача: " + ("вкл" if platega.auto_deliver() else "выкл"))
        await _edit(q, platega_text(), platega_kb()); return _set(ctx, SETTINGS)
    if data == "apl_mid":
        ctx.user_data["pending"] = {"action": "platega_mid"}
        await _edit(q, "🆔 <b>Merchant ID Platega</b>\n\nВведи Merchant ID из кабинета Platega (Настройки) следующим сообщением.\n<i>/cancel — отмена. «-» — очистить.</i>")
        return _set(ctx, SETTING_INPUT)
    if data == "apl_secret":
        ctx.user_data["pending"] = {"action": "platega_secret"}
        await _edit(q, "🔑 <b>Секретный ключ Platega</b>\n\nВведи секретный ключ (X-Secret) следующим сообщением — я сразу удалю это сообщение.\nНикому не показывай ключ на скриншотах.\n<i>/cancel — отмена. «-» — очистить.</i>")
        return _set(ctx, SETTING_INPUT)
    if data == "adm_backup":
        store.checkpoint_db()
        await q.answer("💾 Отправляю копию базы…")
        try:
            with open(store.DB_PATH, "rb") as _f:
                await ctx.bot.send_document(uid, document=_f, filename="zchat_orders_backup.db",
                    caption="💾 Бэкап базы Z CHAT (заказы, товары, настройки, переписка). Храни в надёжном месте — после перезапуска сервера база пересоздаётся.")
            await q.answer("💾 База отправлена выше 👆", show_alert=True)
        except Exception:
            await q.answer("⚠️ Не смог отправить файл базы", show_alert=True)
        return _set(ctx, SETTINGS)
    if data == "adm_catalog":
        await q.answer("📦 Готовлю каталог…")
        try:
            _blob = json.dumps(store.export_catalog(), ensure_ascii=False, indent=2).encode("utf-8")
            await ctx.bot.send_document(uid, document=io.BytesIO(_blob), filename="catalog_backup.json",
                caption="📦 Каталог Z CHAT: товары, цены, файлы товаров, категории и настройки магазина. "
                        "Пароль админки и ключи Platega сюда НЕ входят. Сохрани этот файл: после обновления бота "
                        "его можно прислать кнопкой «📥 Восстановить каталог из JSON» — и товары появятся сами.")
            await q.answer("📦 Каталог отправлен выше 👆", show_alert=True)
        except Exception:
            await q.answer("⚠️ Не смог отправить каталог", show_alert=True)
        return _set(ctx, SETTINGS)
    if data == "adm_catalog_import":
        ctx.user_data["pending"] = {"action": "catalog_import"}
        await _edit(q, "📥 <b>Восстановить каталог из JSON</b>\n\n"
                       "Пришли следующим сообщением файл <code>catalog_backup.json</code>, который ты скачивал "
                       "кнопкой «📦 Скачать каталог товаров».\n\n"
                       "Товары с теми же кодами обновятся, остальные добавятся. Заказы и пароль этим не трогаются.\n"
                       "<i>/cancel — отмена</i>")
        return _set(ctx, RESTORE_INPUT)
    if data == "adm_restore_db":
        ctx.user_data["pending"] = {"action": "restore_db"}
        await _edit(q, "♻️ <b>Восстановить базу из файла</b>\n\n"
                       "Пришли следующим сообщением файл <code>zchat_orders_backup.db</code>, который ты скачивал "
                       "кнопкой «💾 Скачать базу данных».\n\n"
                       "⚠️ Текущие данные заменятся данными из файла (товары, заказы, настройки и пароль — всё вернётся). "
                       "Если файл битый — база останется как сейчас.\n"
                       "<i>/cancel — отмена</i>")
        return _set(ctx, RESTORE_INPUT)
    # ----- категории каталога -----
    if data == "adm_cats":
        await _edit(q, cats_text(), cats_kb()); return _set(ctx, MENU)
    if parts[0] == "acat_view" and len(parts) == 2:
        _c = store.get_category(parts[1])
        if not _c: await q.answer("Категория не найдена", show_alert=True); return _set(ctx, MENU)
        await _edit(q, category_text(_c), category_kb(_c)); return _set(ctx, MENU)
    if parts[0] == "acat_toggle" and len(parts) == 2:
        _c = store.get_category(parts[1])
        if _c:
            store.set_category_active(_c["id"], not _c.get("active"))
            _c = store.get_category(_c["id"])
            await q.answer("✅ Категория видна в боте" if _c.get("active") else "🚫 Категория скрыта")
            await _edit(q, category_text(_c), category_kb(_c))
        return _set(ctx, MENU)
    if parts[0] == "acat_del" and len(parts) == 2:
        store.delete_category(parts[1])
        await q.answer("🗑 Категория удалена (товары остались, без категории)", show_alert=True)
        await _edit(q, cats_text(), cats_kb()); return _set(ctx, MENU)
    if parts[0] == "acat_rename" and len(parts) == 2:
        ctx.user_data["pending"] = {"action": "cat_rename", "cat_id": parts[1]}
        _c = store.get_category(parts[1])
        await _edit(q, f"✏️ <b>Переименовать категорию</b>\nСейчас: <b>{_esc(_c['name']) if _c else ''}</b>\nВведи новое название одним сообщением:\n<i>/cancel — отмена</i>")
        return _set(ctx, EDIT_FIELD)
    if data == "acat_add":
        ctx.user_data["pending"] = {"action": "cat_name"}
        await _edit(q, "🎮 <b>Новая категория</b>\n\nВведи название одним сообщением:\nПример: <code>Standoff 2</code> или <code>Читы Roblox</code>\n<i>/cancel — отмена</i>")
        return _set(ctx, EDIT_FIELD)
    if parts[0] == "acat_kind" and len(parts) == 2:
        _nm = (ctx.user_data.get("pending") or {}).get("cat_name", "Новая категория")
        _c = store.create_category(_nm, parts[1])
        ctx.user_data["pending"] = {}
        await q.answer("✅ Категория создана")
        await _edit(q, cats_text(), cats_kb()); return _set(ctx, MENU)
    if parts[0] == "acat_pick" and len(parts) == 2:
        try: _cid = int(parts[1])
        except Exception: return _set(ctx, ADD_PLATFORM)
        _c = store.get_category(_cid)
        if not _c: return _set(ctx, ADD_PLATFORM)
        _new = (ctx.user_data.get("pending") or {}).setdefault("new", {})
        _new["category_id"] = _cid
        if _c.get("kind") == "games":
            await _edit(q, f"🎮 <b>{_esc(_c['name'])}</b> — для какого устройства товар?",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("🤖 Android", callback_data="acat_dev|android")],
                    [InlineKeyboardButton("🍎 iOS", callback_data="acat_dev|ios")]]))
            return _set(ctx, ADD_PLATFORM)
        _new["platform"] = f"cat_{_cid}"
        await _edit(q, "Шаг 4/5. Введи ОПИСАНИЕ товара (или - чтобы пропустить):\n<i>/cancel — отмена</i>")
        return _set(ctx, ADD_DESC)
    if parts[0] == "acat_dev" and len(parts) == 2:
        _new = (ctx.user_data.get("pending") or {}).setdefault("new", {})
        _new["platform"] = parts[1]
        await _edit(q, "Шаг 4/5. Введи ОПИСАНИЕ товара (или - чтобы пропустить):\n<i>/cancel — отмена</i>")
        return _set(ctx, ADD_DESC)
    if parts[0] == "aprod_cat" and len(parts) == 2:
        _p = store.get_product(parts[1])
        if not _p: return _set(ctx, PROD_FIELD)
        _kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(f"{_esc(c['name'])[:36]}", callback_data=f"aprod_catset|{parts[1]}|{c['id']}")]
             for c in store.list_categories()]
            + [[InlineKeyboardButton("↩ К товару", callback_data=f"aprod_view|{parts[1]}")]])
        await _edit(q, f"🎮 <b>Категория товара «{_esc(_p['name'])}»</b> — выбери новую категорию 👇", _kb)
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_catset" and len(parts) == 3:
        _code, _cid = parts[1], parts[2]
        _c = store.get_category(_cid); _p = store.get_product(_code)
        if not _c or not _p: return _set(ctx, PROD_FIELD)
        if _c.get("kind") == "games":
            await _edit(q, f"🎮 <b>{_esc(_c['name'])}</b> — устройство товара?",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("🤖 Android", callback_data=f"aprod_catdev|{_code}|{_cid}|android")],
                    [InlineKeyboardButton("🍎 iOS", callback_data=f"aprod_catdev|{_code}|{_cid}|ios")],
                    [InlineKeyboardButton("↩ К товару", callback_data=f"aprod_view|{_code}")]]))
            return _set(ctx, PROD_FIELD)
        store.save_product(_p["code"], _p["name"], f"cat_{_cid}", _p.get("description") or "", _p["prices"], _p["active"], category_id=_c["id"])
        await q.answer("✅ Категория обновлена")
        _p = store.get_product(_code)
        await _edit(q, product_text(_p), product_kb(_p), photo=_banner_for_product(_p))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_catdev" and len(parts) == 4:
        _code, _cid, _plat = parts[1], parts[2], parts[3]
        _p = store.get_product(_code)
        if _p:
            store.save_product(_p["code"], _p["name"], _plat, _p.get("description") or "", _p["prices"], _p["active"], category_id=int(_cid))
            await q.answer("✅ Категория обновлена")
            _p = store.get_product(_code)
            await _edit(q, product_text(_p), product_kb(_p), photo=_banner_for_product(_p))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_files" and len(parts) == 2:
        _p = store.get_product(parts[1])
        if not _p: return _set(ctx, PROD_FIELD)
        await _edit(q, product_files_text(_p), product_files_kb(_p)); return _set(ctx, PROD_FIELD)
    if parts[0] == "pfile_del" and len(parts) == 3:
        store.remove_product_file(parts[1], parts[2])
        await q.answer("🗑 Файл убран", show_alert=True)
        _p = store.get_product(parts[1])
        if _p: await _edit(q, product_files_text(_p), product_files_kb(_p))
        return _set(ctx, PROD_FIELD)
    if data == "adm_stats":
        s = store.stats(); e = store.stats_ext()
        _top = "\n".join(f"• {_esc(n)} — {c} зак." for n, c in e["top"]) or "—"
        await _edit(q, f"📊 <b>Статистика</b>\n\n🧾 Заказов: {s['orders_total']} (новых {s['orders_new']})\n"
                       f"💰 Выручка всего: {s['revenue']} ₽ · за 7 дней: <b>{e['revenue_7d']} ₽</b>\n"
                       f"👥 Покупателей: {e['buyers']} · Пользователей бота: {s['users']}\n📦 Товаров: {s['products']}\n"
                       f"🏆 Топ товаров:\n{_top}",
                    InlineKeyboardMarkup([[InlineKeyboardButton("↩ В админку", callback_data="adm_menu")]]))
        return _set(ctx, MENU)
    if data == "adm_settings":
        await _edit(q, settings_text(), settings_kb()); return _set(ctx, SETTINGS)
    if data == "adm_banners":
        await _edit(q, banners_text(), banners_kb()); return _set(ctx, SETTINGS)
    if parts[0] == "abanner_edit" and len(parts) == 2:
        key = parts[1]
        label = dict(BANNERS).get(key, key)
        ctx.user_data["pending"] = {"action": "banner", "key": key}
        await _edit(q, f"🖼 <b>Баннер: {label}</b>\n\nОтправь картинку <b>следующим сообщением</b> (фото — лучше всего).\n<i>/cancel — отмена</i>")
        return _set(ctx, BANNER_INPUT)
    if parts[0] == "abanner_del" and len(parts) == 2:
        key = parts[1]
        store.set_setting(f"banner_{key}", "")
        _base = os.path.dirname(os.path.abspath(__file__))
        for _p in (os.path.join(IMG_DIR, f"custom_{key}.jpg"), os.path.join(_base, f"custom_{key}.jpg")):
            try: os.remove(_p)
            except Exception: pass
        _PHOTO_IDS.pop(f"{key}.jpg", None); _PHOTO_BYTES.pop(f"{key}.jpg", None)
        await q.answer("Вернул встроенный баннер 🏞")
        await _edit(q, banners_text(), banners_kb()); return _set(ctx, SETTINGS)
    if data == "adm_changepass":
        ctx.user_data["pending"] = {"action": "change_pass_old"}
        await _edit(q, "🔐 <b>Смена пароля админки</b>\n\nШаг 1/2. Введи ТЕКУЩИЙ пароль:\n<i>/cancel — отмена</i>")
        return _set(ctx, CHANGE_PASS)

    if data == "aprod_add":
        ctx.user_data["pending"] = {"action": "add", "new": {}}
        await _edit(q, "➕ <b>Новый товар</b>\n\nШаг 1/5. Введи КОД товара — только латиница, цифры, _ или -.\nПример: <code>zolo2</code>\n<i>/cancel — отмена</i>")
        return _set(ctx, ADD_CODE)
    if parts[0] == "aprod_view" and len(parts) == 2:
        p = store.get_product(parts[1])
        if not p: await q.answer("Товар не найден", show_alert=True); return _set(ctx, PROD_LIST)
        await _edit(q, product_text(p), product_kb(p), photo=_banner_for_product(p)); return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_toggle" and len(parts) == 2:
        p = store.get_product(parts[1])
        if p: store.set_product_active(p["code"], not p["active"])
        p = store.get_product(parts[1])
        if p: await _edit(q, product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_platform" and len(parts) == 3:
        p = store.get_product(parts[1])
        if p:
            store.save_product(p["code"], p["name"], parts[2], p.get("description") or "", p["prices"], p["active"])
            p = store.get_product(p["code"])
            await _edit(q, product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_edit" and len(parts) == 3:
        code, field = parts[1], parts[2]
        p = store.get_product(code)
        if not p: return _set(ctx, PROD_LIST)
        ctx.user_data["pending"] = {"action": "edit", "code": code, "field": field}
        prompts = {
            "name": f"✏️ Новое НАЗВАНИЕ товара:\nСейчас: <b>{_esc(p['name'])}</b>",
            "desc": f"✏️ Новое ОПИСАНИЕ товара (или - для пустого):\nСейчас: {_esc(p.get('description') or '—')}",
            "prices": "💰 <b>Цены товара</b> — построчно: срок = цена\nПример:\n<code>7 дней = 170\n30 дней = 450</code>",
            "install": f"📖 <b>Инструкция по установке</b> — придёт покупателю вместе с файлом товара:\\nСейчас: {_esc((p.get('install_text') or '— пусто —')[:300])}",
        }
        await _edit(q, prompts.get(field, "Введи новое значение:") + "\n<i>/cancel — отмена</i>")
        return _set(ctx, EDIT_PRICES if field == "prices" else EDIT_FIELD)
    if parts[0] == "aprod_file" and len(parts) == 2:
        p = store.get_product(parts[1])
        if not p: return _set(ctx, PROD_LIST)
        ctx.user_data["pending"] = {"action": "file", "code": p["code"]}
        cur = f"\nСейчас прикреплён: <b>{_esc(p.get('file_name') or 'файл')}</b> — отправь новый, чтобы заменить." if p.get("file_id") else ""
        await _edit(q, f"📎 <b>Файл товара «{_esc(p['name'])}»</b>{cur}\n\n"
                       f"Отправь файл <b>следующим сообщением</b>:\n"
                       f"• софт (APK/ZIP/IPA и др.) — кнопкой 📎 «Файл» (документом), так качество не потеряется;\n"
                       f"• можно также фото/видео.\n\n"
                       f"Файл отправится покупателю, когда заказ будет выдан.\n<i>/cancel — отмена</i>")
        return _set(ctx, FILE_INPUT)
    if parts[0] == "aprod_file_del" and len(parts) == 2:
        store.clear_product_file(parts[1])
        p = store.get_product(parts[1])
        await q.answer("Файл убран 🗑")
        if p: await _edit(q, "Файл товара убран 🗑\n\n" + product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_delete" and len(parts) == 2:
        p = store.get_product(parts[1])
        if not p: return _set(ctx, PROD_LIST)
        await _edit(q, f"🗑 <b>Удалить «{_esc(p['name'])}»?</b>\nТовар исчезнет из бота. Действие нельзя отменить.",
                    InlineKeyboardMarkup([
                        [InlineKeyboardButton("🗑 Да, удалить", callback_data=f"aprod_delconfirm|{p['code']}")],
                        [InlineKeyboardButton("↩ Не удалять", callback_data=f"aprod_view|{p['code']}")]]))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_delconfirm" and len(parts) == 2:
        store.delete_product(parts[1])
        ctx.user_data["pending"] = {}
        await q.answer("Удалено 🗑")
        await _edit(q, "Товар удалён 🗑\n\n" + products_text(), products_kb())
        return _set(ctx, PROD_LIST)

    if parts[0] == "aplatform" and len(parts) == 2:
        pend = ctx.user_data.setdefault("pending", {"action": "add", "new": {}})
        pend.setdefault("new", {})["platform"] = parts[1]
        await _edit(q, "Шаг 4/5. Введи ОПИСАНИЕ товара (или - чтобы пропустить):\n<i>/cancel — отмена</i>")
        return _set(ctx, ADD_DESC)

    if parts[0] == "aorder_view" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDERS)
        o = next((x for x in store.list_orders(limit=500) if x["id"] == oid), None)
        if not o: await q.answer("Заказ не найден", show_alert=True); return _set(ctx, ORDERS)
        await _edit(q, order_text(o), order_kb(o)); return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_proof" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = next((x for x in store.list_orders(limit=500) if x["id"] == oid), None)
        if not order: return _set(ctx, ORDERS)
        sent = await send_proof_files(ctx.bot, q.message.chat.id, order)
        if sent: await q.answer(f"🧾 Чеков отправлено: {sent}")
        else: await q.answer("⚠️ У этого заказа чека нет", show_alert=True)
        return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_delproof" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        store.clear_order_proof(oid)
        order = next((x for x in store.list_orders(limit=500) if x["id"] == oid), None)
        await q.answer("🗑 Чек удалён из заказа", show_alert=True)
        if order: await _edit(q, order_text(order), order_kb(order))
        return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_reqproof" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = store.get_order(oid)
        if not order: return _set(ctx, ORDER_VIEW)
        try:
            await ctx.bot.send_message(order["user_id"],
                f"⚠️ <b>По заказу #{oid}</b> ({_esc(order.get('product'))}, {order.get('price')} ₽) чек не подошёл — "
                f"сумма или документ не совпали.\n\nНажми кнопку ниже и пришли <b>правильный чек-документ</b> (📎 → «Файл»).",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📎 Отправить правильный чек", callback_data=f"reproof|{oid}")]]))
            await q.answer("📩 Запрос отправлен покупателю", show_alert=True)
        except Exception:
            await q.answer("⚠️ Не смог написать покупателю (заблокировал бота?)", show_alert=True)
        return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_status" and len(parts) == 3:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = store.set_order_status(oid, parts[2])
        if order:
            await _notify(ctx, order)
            await _edit(q, order_text(order), order_kb(order))
        return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_sendfile" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = next((x for x in store.list_orders(limit=500) if x["id"] == oid), None)
        if not order: return _set(ctx, ORDER_VIEW)
        if (order.get("status") or "new") not in ("paid", "done"):
            await q.answer("⚠️ Сначала отметь заказ «💰 Оплачен» — файл уходит только оплатившему покупателю", show_alert=True)
            await _edit(q, order_text(order), order_kb(order))
            return _set(ctx, ORDER_VIEW)
        if await send_order_file(ctx.bot, order):
            if (order.get("status") or "new") != "done":
                order = store.set_order_status(oid, "done") or order
            await q.answer("📤 Файл отправлен покупателю", show_alert=True)
        else:
            await q.answer("⚠️ У товара нет файла. Прикрепи его: 📦 Товары → товар → 📎 Файл", show_alert=True)
        await _edit(q, order_text(order), order_kb(order))
        return _set(ctx, ORDER_VIEW)

    if parts[0] == "aset_edit" and len(parts) == 2:
        key = parts[1]
        if key not in SETTING_LABELS: return _set(ctx, SETTINGS)
        ctx.user_data["pending"] = {"action": "setting", "key": key}
        cur = store.get_setting(key)
        await _edit(q, f"✏️ <b>{SETTING_LABELS[key]}</b>\n\nСейчас:\n<code>{_esc(cur[:400] or '— пусто —')}</code>\n\n"
                       f"Введи новое значение одним сообщением (или - чтобы очистить):\n<i>/cancel — отмена</i>")
        return _set(ctx, SETTING_INPUT)

    return _set(ctx, ctx.user_data.get("_state", MENU))

# ---------- приём баннера ----------
async def banner_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not has_session(update.effective_user.id):
        await _say(update, "🔒 Сессия истекла. Напиши /admin и введи пароль.")
        return ConversationHandler.END
    pend = ctx.user_data.get("pending") or {}
    key = pend.get("key") or "catalog"
    label = dict(BANNERS).get(key, key)
    msg = update.effective_message
    try:
        if getattr(msg, "photo", None):
            fid = msg.photo[-1].file_id
            store.set_setting(f"banner_{key}", fid)
            _base = os.path.dirname(os.path.abspath(__file__))
            for _p in (os.path.join(IMG_DIR, f"custom_{key}.jpg"), os.path.join(_base, f"custom_{key}.jpg")):
                try: os.remove(_p)
                except Exception: pass
        elif getattr(msg, "document", None):
            # картинка документом: скачиваем байты на сервер как custom_<key>.jpg
            tg_file = await ctx.bot.get_file(msg.document.file_id)
            data = await tg_file.download_as_bytearray()
            os.makedirs(IMG_DIR, exist_ok=True)
            with open(os.path.join(IMG_DIR, f"custom_{key}.jpg"), "wb") as f: f.write(bytes(data))
            store.set_setting(f"banner_{key}", "")
        else:
            await _say(update, "⚠️ Это не картинка. Отправь БАННЕР фото или картинку-документ следующим сообщением (или /cancel).")
            return _set(ctx, BANNER_INPUT)
    except Exception as e:
        await _say(update, f"⚠️ Не удалось поставить баннер: {e}\nПопробуй прислать картинку ещё раз (или /cancel).")
        return _set(ctx, BANNER_INPUT)
    _PHOTO_IDS.pop(f"{key}.jpg", None); _PHOTO_BYTES.pop(f"{key}.jpg", None)
    ctx.user_data["pending"] = {}
    await _say(update, f"✅ <b>Баннер «{label}» поставлен!</b>\nОн уже сверху в боте у покупателей.\n\n" + banners_text(), banners_kb(), photo=f"{key}.jpg")
    return _set(ctx, SETTINGS)

# ---------- приём файла восстановления (база .db / каталог JSON) ----------
async def restore_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not has_session(uid):
        await _say(update, "🔒 Сессия истекла. Напиши /admin и введи пароль.")
        return ConversationHandler.END
    pend = ctx.user_data.get("pending") or {}
    action = pend.get("action") or "restore_db"
    msg = update.effective_message
    if not getattr(msg, "document", None):
        await _say(update, "⚠️ Нужен именно ФАЙЛ: отправь .db или catalog_backup.json документом (📎 → «Файл»), или /cancel.")
        return _set(ctx, RESTORE_INPUT)
    try:
        tg_file = await ctx.bot.get_file(msg.document.file_id)
        data = bytes(await tg_file.download_as_bytearray())
    except Exception:
        await _say(update, "⚠️ Не смог скачать файл из Telegram. Попробуй прислать ещё раз (или /cancel).")
        return _set(ctx, RESTORE_INPUT)
    try:
        if action == "catalog_import":
            parsed = json.loads(data.decode("utf-8-sig"))
            res = store.import_catalog(parsed)
            ctx.user_data["pending"] = {}
            await _say(update, f"✅ <b>Каталог восстановлен!</b>\n\n"
                               f"Категорий: {res['categories']}\nТоваров: {res['products']}\nНастроек магазина: {res['settings']}\n\n"
                               "Товары, цены и файлы уже на месте — можно ничего не добавлять заново 🎉",
                       settings_kb(), photo="catalog.jpg")
        else:
            res = store.restore_db_bytes(data)
            ctx.user_data["pending"] = {}
            await _say(update, f"✅ <b>База восстановлена!</b>\n\n"
                               f"Товаров: {res['products']}\nЗаказов: {res['orders']}\nПользователей: {res['users']}\n\n"
                               "Всё как было до обновления. Пароль админки — тот, что был в файле бэкапа.",
                       settings_kb(), photo="catalog.jpg")
    except Exception as e:
        await _say(update, f"⚠️ Не смог восстановить: {e}\nБаза не изменена. Проверь файл и пришли ещё раз (или /cancel).")
        return _set(ctx, RESTORE_INPUT)
    return _set(ctx, SETTINGS)

# ---------- приём файла товара ----------
async def file_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not has_session(uid):
        await _say(update, "🔒 Сессия истекла. Напиши /admin и введи пароль.")
        return ConversationHandler.END
    pend = ctx.user_data.get("pending") or {}
    code = pend.get("code")
    # загрузка QR-кода СБП (действие qr вместо прикрепления файла товара)
    if pend.get("action") == "qr":
        msg = update.effective_message
        _base = os.path.dirname(os.path.abspath(__file__))
        if getattr(msg, "photo", None):
            store.set_setting("qr_file_id", msg.photo[-1].file_id)
            for _p in (os.path.join(_base, "custom_qr.jpg"), os.path.join(IMG_DIR, "custom_qr.jpg")):
                try: os.remove(_p)
                except Exception: pass
            ctx.user_data["pending"] = {}
            await _say(update, "✅ <b>QR-код сохранён!</b>\nТеперь он показывается покупателю на экране оплаты.\n\n" + settings_text(), settings_kb(), photo="catalog.jpg")
            return _set(ctx, SETTINGS)
        if getattr(msg, "document", None) and (msg.document.mime_type or "").startswith("image/"):
            try:
                _tgf = await ctx.bot.get_file(msg.document.file_id)
                _data = bytes(await _tgf.download_as_bytearray())
                with open(os.path.join(_base, "custom_qr.jpg"), "wb") as _f: _f.write(_data)
                store.set_setting("qr_file_id", "")
                ctx.user_data["pending"] = {}
                await _say(update, "✅ <b>QR-код сохранён!</b>\nТеперь он показывается покупателю на экране оплаты.\n\n" + settings_text(), settings_kb(), photo="catalog.jpg")
                return _set(ctx, SETTINGS)
            except Exception:
                pass
        await _say(update, "📷 Нужна картинка QR (фото или картинку-документ). Отправь ещё раз, или /cancel.")
        return _set(ctx, QR_INPUT)
    msg = update.effective_message
    file_id = file_type = file_name = None
    if getattr(msg, "document", None):
        file_id, file_type, file_name = msg.document.file_id, "document", (msg.document.file_name or "файл")
    elif getattr(msg, "photo", None):
        file_id, file_type, file_name = msg.photo[-1].file_id, "photo", "фото"
    elif getattr(msg, "video", None):
        file_id, file_type, file_name = msg.video.file_id, "video", (msg.video.file_name or "видео")
    elif getattr(msg, "animation", None):
        file_id, file_type, file_name = msg.animation.file_id, "animation", (msg.animation.file_name or "анимация")
    elif getattr(msg, "audio", None):
        file_id, file_type, file_name = msg.audio.file_id, "audio", (msg.audio.file_name or "аудио")
    if not file_id or not code:
        await _say(update, "⚠️ Это не файл. Отправь файл кнопкой 📎 («Файл»/документ) следующим сообщением, или /cancel.")
        return _set(ctx, FILE_INPUT)
    store.add_product_file(code, file_id, file_type, file_name)
    ctx.user_data["pending"] = {}
    p = store.get_product(code)
    await _say(update, f"✅ <b>Файл добавлен!</b> ({_esc(file_name)})\n"
                       f"Всего файлов у товара: {len(store.get_product_files(p))}. Можно добавить ещё — все уйдут покупателю при выдаче.\n\n"
                       + product_files_text(p), product_files_kb(p))
    return _set(ctx, PROD_FIELD)

# ---------- текстовый ввод (добавление / правки / настройки / пароль) ----------
async def handle_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not has_session(uid):
        await _say(update, "🔒 Сессия истекла. Напиши /admin и введи пароль.")
        return ConversationHandler.END
    text = (update.effective_message.text or "").strip()
    if text == "/cancel":
        return await cancel(update, ctx)
    pend = ctx.user_data.get("pending") or {}
    action = pend.get("action")

    # ответ на обращение поддержки (нажали «✉️ Ответить» и пишут следующим сообщением)
    if ctx.user_data.get("support_reply_to"):
        _tid = int(ctx.user_data.pop("support_reply_to"))
        _t = store.get_ticket(_tid)
        if _t and _t.get("status") != "closed":
            store.add_ticket_message(_tid, True, text)
            try:
                await ctx.bot.send_message(_t["user_id"],
                    f"💬 <b>Ответ поддержки</b> (обращение #{_tid}):\n\n{_esc(text)}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✉️ Написать ещё", callback_data="sup_write")]]))
                await _say(update, f"✅ Ответ по обращению #{_tid} отправлен покупателю.")
            except Exception:
                await _say(update, "⚠️ Не смог отправить покупателю (он заблокировал бота?).")
        else:
            await _say(update, "⚠️ Это обращение уже закрыто.")
        return _set(ctx, MENU)

    if action == "promo_code":
        _code = text.strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]{3,20}", _code):
            await _say(update, "⚠️ Код — только латиница/цифры/_/- , минимум 3 символа, без пробелов. Попробуй ещё раз:")
            return _set(ctx, EDIT_FIELD)
        if store.get_promo(_code):
            await _say(update, "⚠️ Такой промокод уже есть. Придумай другой:")
            return _set(ctx, EDIT_FIELD)
        pend["action"] = "promo_percent"; pend["promo_code"] = _code
        await _say(update, f"Шаг 2/2. Код <code>{_esc(_code)}</code>. Введи СКИДКУ в процентах (число от 1 до 90):\nПример: <code>15</code>")
        return _set(ctx, EDIT_PRICES)

    if action == "promo_percent":
        try: _pct = int(re.sub(r"[^\d]", "", text))
        except Exception: _pct = 0
        if not (1 <= _pct <= 90):
            await _say(update, "⚠️ Введи число от 1 до 90 (процент скидки):")
            return _set(ctx, EDIT_PRICES)
        _code = pend.get("promo_code", "")
        store.create_promo(_code, _pct)
        ctx.user_data["pending"] = {}
        _p = store.get_promo(_code)
        await _say(update, "✅ <b>Промокод создан!</b>\nПокупатель вводит его на экране оплаты кнопкой «🏷 Ввести промокод».\n\n" + promo_text(_p), promo_kb(_p))
        return _set(ctx, MENU)

    if action == "qr":
        if text == "-":
            store.set_setting("qr_file_id", "")
            _base = os.path.dirname(os.path.abspath(__file__))
            for _p in (os.path.join(_base, "custom_qr.jpg"), os.path.join(IMG_DIR, "custom_qr.jpg")):
                try: os.remove(_p)
                except Exception: pass
            ctx.user_data["pending"] = {}
            await _say(update, "🗑 QR-код убран с экрана оплаты.", settings_kb(), photo="catalog.jpg")
            return _set(ctx, SETTINGS)
        await _say(update, "📷 Нужна именно КАРТИНКА QR. Отправь её фото или документом следующим сообщением (или «-» чтобы убрать).")
        return _set(ctx, QR_INPUT)

    if action == "broadcast":
        _mode = pend.get("mode", "all"); _pcode = pend.get("product_code", "")
        _recipients = store.broadcast_recipients(_mode, _pcode or None)
        try:
            import config as _cfg
            if _cfg.ADMIN_ID: _recipients = [x for x in _recipients if x != _cfg.ADMIN_ID]
        except Exception: pass
        ctx.user_data["pending"] = {"action": "broadcast_done", "bc": {"mode": _mode, "product_code": _pcode, "text": text}}
        _kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"🚀 Отправить ({len(_recipients)} чел.)", callback_data="bcast_go")],
            [InlineKeyboardButton("❌ Отмена", callback_data="adm_menu")],
        ])
        await _say(update, f"📣 <b>Предпросмотр рассылки</b> — получат: <b>{len(_recipients)}</b> чел.\n\n{text}\n\nОтправляем?", _kb)
        return _set(ctx, MENU)

    if action == "cat_name":
        _nm = text[:40].strip()
        if not _nm:
            await _say(update, "⚠️ Введи название категории одним сообщением:")
            return _set(ctx, EDIT_FIELD)
        pend["action"] = "cat_kind"; pend["cat_name"] = _nm
        ctx.user_data["pending"] = pend
        await _say(update, f"🎮 Категория: <b>{_esc(_nm)}</b>\nКакая это категория?",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🎮 Игра (Android / iOS)", callback_data="acat_kind|games")],
                [InlineKeyboardButton("📂 Обычный раздел (список товаров)", callback_data="acat_kind|direct")]]))
        return _set(ctx, MENU)

    if action == "cat_rename":
        _cid = pend.get("cat_id")
        _nm = text[:40].strip()
        if _nm: store.rename_category(_cid, _nm)
        ctx.user_data["pending"] = {}
        _c = store.get_category(_cid)
        if _c:
            await _say(update, "✅ <b>Категория переименована!</b>\n\n" + category_text(_c), category_kb(_c))
        else:
            await _say(update, cats_text(), cats_kb())
        return _set(ctx, MENU)

    if action == "banner":
        await _say(update, "⚠️ Нужна именно КАРТИНКА. Отправь баннер фото следующим сообщением, или /cancel.")
        return _set(ctx, BANNER_INPUT)

    if action == "file":
        await _say(update, "⚠️ Нужен именно ФАЙЛ, а не текст. Нажми 📎 и отправь софт как «Файл» (документ), или /cancel.")
        return _set(ctx, FILE_INPUT)

    if action == "add":
        new = pend.setdefault("new", {})
        if "code" not in new:
            code = text.lower()
            if not re.fullmatch(r"[a-z0-9_-]{1,32}", code):
                await _say(update, "⚠️ Код — только латиница/цифры/_/- и без пробелов. Попробуй ещё раз:")
                return _set(ctx, ADD_CODE)
            if store.get_product(code):
                await _say(update, "⚠️ Такой код уже есть. Придумай другой:")
                return _set(ctx, ADD_CODE)
            new["code"] = code
            await _say(update, "Шаг 2/5. Введи НАЗВАНИЕ товара (как увидит покупатель):")
            return _set(ctx, ADD_NAME)
        if "name" not in new:
            new["name"] = text[:80]
            await _say(update, "Шаг 3/5. В какую игру/раздел положить товар? 👇\n(новые игры добавляются в 🎮 Категории игр)", category_pick_kb())
            return _set(ctx, ADD_PLATFORM)
        if "platform" in new and "description" not in new:
            new["description"] = "" if text == "-" else text[:2000]
            await _say(update, "Шаг 5/5. Цены — построчно: срок = цена\nПример:\n7 дней = 170\n30 дней = 450")
            return _set(ctx, ADD_PRICES)
        if "description" in new:
            try: prices = parse_prices(text)
            except Exception as e:
                await _say(update, f"⚠️ {e}"); return _set(ctx, ADD_PRICES)
            p = store.save_product(new["code"], new["name"], new.get("platform", "android"),
                                   new.get("description", ""), prices, True, category_id=new.get("category_id"))
            ctx.user_data["pending"] = {}
            await _say(update, "✅ <b>Товар добавлен и уже в боте!</b>\n\n" + product_text(p), product_kb(p), photo=_banner_for_product(p))
            return _set(ctx, PROD_FIELD)
        return _set(ctx, MENU)

    if action == "edit":
        p = store.get_product(pend.get("code", ""))
        if not p:
            await _say(update, "Товар не найден. Открой список товаров: /admin")
            return _set(ctx, MENU)
        field = pend.get("field")
        name, desc, prices = p["name"], p.get("description") or "", p["prices"]
        install_text = None
        if field == "name":
            if not text: await _say(update, "Название не может быть пустым:"); return _set(ctx, EDIT_FIELD)
            name = text[:80]
        elif field == "desc":
            desc = "" if text == "-" else text[:2000]
        elif field == "prices":
            try: prices = parse_prices(text)
            except Exception as e:
                await _say(update, f"⚠️ {e}"); return _set(ctx, EDIT_PRICES)
        elif field == "install":
            install_text = "" if text == "-" else text[:2000]
        store.save_product(p["code"], name, p["platform"], desc, prices, p["active"], install_text=install_text)
        ctx.user_data["pending"] = {}
        p = store.get_product(p["code"])
        await _say(update, "✅ <b>Сохранено!</b>\n\n" + product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)

    if action in ("platega_mid", "platega_secret"):
        _key = "platega_merchant_id" if action == "platega_mid" else "platega_secret"
        _val = "" if text == "-" else str(text).strip()
        store.set_setting(_key, _val)
        ctx.user_data["pending"] = {}
        if action == "platega_secret":
            try: await update.effective_message.delete()
            except Exception: pass
        await _say(update, "✅ <b>Сохранено!</b>\n\n" + platega_text(), platega_kb(), photo="catalog.jpg")
        return _set(ctx, SETTINGS)

    if action == "setting":
        key = pend.get("key")
        value = "" if text == "-" else text
        store.save_settings({key: value})
        ctx.user_data["pending"] = {}
        await _say(update, "✅ <b>Сохранено!</b>\n\n" + settings_text(), settings_kb(), photo="catalog.jpg")
        return _set(ctx, SETTINGS)

    if action == "change_pass_old":
        # пароль меняет ТОЛЬКО после ввода текущего правильного пароля
        if not store.check_password(text):
            await _say(update, "❌ Текущий пароль неверный. Смена отменена.\nВведи ТЕКУЩИЙ пароль ещё раз (или /cancel):")
            return _set(ctx, CHANGE_PASS)
        pend["action"] = "change_pass_new"
        await _say(update, "✅ Текущий пароль верный.\nШаг 2/2. Введи НОВЫЙ пароль (минимум 6 символов):\n<i>/cancel — отмена</i>")
        return _set(ctx, CHANGE_PASS)

    if action == "change_pass_new":
        try:
            store.set_password(text)
        except Exception as e:
            await _say(update, f"⚠️ {e}\nПопробуй ещё раз (или /cancel):")
            return _set(ctx, CHANGE_PASS)
        ctx.user_data["pending"] = {}
        await _say(update, "🔐 <b>Пароль админки изменён!</b>\nЗапомни его и удали это сообщение.\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
        return _set(ctx, MENU)

    await _say(update, "Выбери пункт в меню 👇\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
    return _set(ctx, MENU)

TEXT = filters.TEXT & ~filters.COMMAND

def conversation():
    cb = CallbackQueryHandler(route)
    tx = MessageHandler(TEXT, handle_input)
    return ConversationHandler(
        entry_points=[CommandHandler("admin", admin_entry)],
        states={
            PW: [MessageHandler(TEXT, password_text)],
            MENU: [cb],
            PROD_LIST: [cb],
            PROD_FIELD: [cb],
            ADD_CODE: [tx], ADD_NAME: [tx], ADD_PLATFORM: [cb], ADD_DESC: [tx], ADD_PRICES: [tx],
            EDIT_FIELD: [tx], EDIT_PRICES: [tx],
            ORDERS: [cb], ORDER_VIEW: [cb],
            SETTINGS: [cb], SETTING_INPUT: [tx],
            CHANGE_PASS: [tx],
            FILE_INPUT: [MessageHandler(filters.Document.ALL | filters.PHOTO | filters.VIDEO | filters.ANIMATION | filters.AUDIO, file_input), tx],
            BANNER_INPUT: [MessageHandler(filters.PHOTO | filters.Document.ALL, banner_input), tx],
            QR_INPUT: [MessageHandler(filters.Document.ALL | filters.PHOTO | filters.VIDEO | filters.ANIMATION | filters.AUDIO, file_input), tx],
            RESTORE_INPUT: [MessageHandler(filters.Document.ALL, restore_input), tx],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("adminlogout", logout_cmd)],
        allow_reentry=True,
    )
