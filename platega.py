# -*- coding: utf-8 -*-
"""
Platega (platega.io) — автооплата для Z CHAT.

Как устроено:
- Бот создаёт для покупателя ПЕРСОНАЛЬНУЮ МНОГОРАЗОВУЮ ссылку (usageMode=0)
  под конкретный товар+срок+сумму через POST /v2/payment-links.
  Ссылка живёт постоянно: тот же покупатель может платить по ней повторно
  (например, продлевая подписку), а бот один раз созданную ссылку переиспользует.
- В payload ссылки зашиты user_id/код товара/срок/цена/промокод — Platega
  возвращает payload в каждом webhook, поэтому бот точно знает, кто и за что
  оплатил (у одной публичной ссылки на всех это было бы невозможно).
- Подтверждение оплаты: webhook POST /platega/callback (заголовки
  X-MerchantId/X-Secret) + кнопка «Проверить оплату» (GET /v2/payment-links/{id}/transactions).
- Статус CONFIRMED = оплата прошла. Дедупликация — по id самого платежа.

Ключи: env PLATEGA_MERCHANT_ID / PLATEGA_SECRET / PLATEGA_ENABLED имеют приоритет,
иначе значения из настроек магазина (/admin -> Настройки -> Platega).
Callback URL указывается в кабинете Platega: Настройки -> Callback URLs.
Многоразовые ссылки должны быть отдельно включены менеджером в Platega.
"""
import hashlib, hmac, json, os, urllib.error, urllib.request
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, unquote

import store

DEFAULT_API_BASE = "https://api.payplatform.cc"


class PlategaError(Exception):
    def __init__(self, message, code="", trace_id="", status=0):
        super().__init__(message)
        self.code = code or ""
        self.trace_id = trace_id or ""
        self.status = status or 0
        self.message = message


def _setting(key, default=""):
    try:
        v = store.get_setting(key, default)
        return v if v is not None else default
    except Exception:
        return default


def merchant_id():
    return (os.getenv("PLATEGA_MERCHANT_ID", "") or _setting("platega_merchant_id", "") or "").strip()


def secret():
    return (os.getenv("PLATEGA_SECRET", "") or _setting("platega_secret", "") or "").strip()


def configured():
    return bool(merchant_id() and secret())


def _env_bool(name):
    v = os.getenv(name)
    if v is None or v == "":
        return None
    return v.strip().lower() in ("1", "true", "yes", "on")


def enabled_setting():
    """Включена ли автооплата (env важнее настройки в админке)."""
    e = _env_bool("PLATEGA_ENABLED")
    if e is not None:
        return e
    return str(_setting("platega_enabled", "")).strip() == "1"


def is_enabled():
    return enabled_setting() and configured()


def auto_deliver():
    """Автоматически выдавать файл после подтверждения оплаты (по умолчанию вкл)."""
    e = _env_bool("PLATEGA_AUTO_DELIVER")
    if e is not None:
        return e
    return str(_setting("platega_auto_deliver", "1")).strip() != "0"


def api_base():
    return (os.getenv("PLATEGA_API_BASE", "") or _setting("platega_api_base", "") or DEFAULT_API_BASE).rstrip("/")


def _headers(extra=None):
    h = {"X-MerchantId": merchant_id(), "X-Secret": secret(), "Content-Type": "application/json"}
    if extra:
        h.update(extra)
    return h


def _request(method, path, body=None, idempotency_key=None):
    url = api_base() + path
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    extra = {}
    if idempotency_key:
        extra["Idempotency-Key"] = idempotency_key
    req = urllib.request.Request(url, data=data, method=method, headers=_headers(extra))
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8", "ignore")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", "ignore")
        except Exception:
            pass
        code = message = trace = ""
        try:
            err = json.loads(raw) if raw.strip() else {}
            code = str(err.get("code") or "")
            message = str(err.get("message") or "")
            trace = str(err.get("traceId") or "")
        except Exception:
            pass
        raise PlategaError(message or f"Platega API HTTP {e.code}", code=code, trace_id=trace, status=e.code)
    except Exception as e:
        raise PlategaError(str(e) or "Platega API недоступен")


def _money_str(amount):
    try:
        d = Decimal(str(amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise PlategaError("Некорректная сумма")
    return format(d, "f")


def make_payload(uid, code, period, price, promo=""):
    # Формат: zchat:{uid}:{code}:{price}:{periodURL}:{promo или -}:{emailURL}
    # email — производный идентификатор покупателя вида {telegram_id}@gmail.com:
    # Platega/банк требуют передавать почту при создании платежа (для чека).
    email = "{}@gmail.com".format(int(uid))
    return "zchat:{}:{}:{}:{}:{}:{}".format(int(uid), code, int(price),
                                            quote(str(period), safe=""), promo or "-",
                                            quote(email, safe=""))


def parse_payload(payload):
    if not payload or not isinstance(payload, str):
        return None
    parts = payload.split(":")
    if len(parts) < 5 or parts[0] != "zchat":
        return None
    try:
        promo = parts[5] if len(parts) > 5 and parts[5] != "-" else ""
        email = unquote(parts[6]) if len(parts) > 6 else ""
        return {"user_id": int(parts[1]), "code": parts[2], "price": int(parts[3]),
                "period": unquote(parts[4]), "promo": promo, "email": email}
    except Exception:
        return None


def create_reusable_link(name, description, amount, payload):
    """Создать многоразовую платёжную ссылку (usageMode=0), сумма фиксирована (min==max)."""
    amt = _money_str(amount)
    body = {
        "name": str(name)[:120],
        "description": str(description or "")[:300],
        "usageMode": 0,          # 0 = многоразовая, 1 = одноразовая
        "paymentMode": 0,        # 0 = покупатель выбирает способ на форме Platega
        "currency": "RUB",
        "minAmount": amt,
        "maxAmount": amt,
        "payload": payload,
    }
    idem = hashlib.sha256(payload.encode()).hexdigest()[:40]
    resp = _request("POST", "/v2/payment-links", body, idempotency_key=idem)
    if not isinstance(resp, dict) or not resp.get("url"):
        raise PlategaError(str(resp.get("message") or "Platega не вернула ссылку оплаты"))
    return {"id": str(resp.get("id") or ""), "url": resp["url"], "raw": resp}


def get_link(link_id):
    return _request("GET", "/v2/payment-links/{}".format(link_id))


def list_link_transactions(link_id):
    """Платежи по ссылке: GET /v2/payment-links/{id}/transactions -> list[dict]."""
    resp = _request("GET", "/v2/payment-links/{}/transactions?page=1&pageSize=20".format(link_id))
    if isinstance(resp, list):
        return resp
    if isinstance(resp, dict):
        items = resp.get("items") or resp.get("data") or resp.get("transactions") or []
        return items if isinstance(items, list) else []
    return []


def verify_headers(headers):
    """Webhook Platega приходит с заголовками X-MerchantId и X-Secret — сверяем с нашими ключами."""
    if not configured():
        return False
    try:
        mid = headers.get("X-MerchantId") or headers.get("x-merchantid") or ""
        sec = headers.get("X-Secret") or headers.get("x-secret") or ""
    except Exception:
        return False
    return hmac.compare_digest(str(mid), merchant_id()) and hmac.compare_digest(str(sec), secret())


def payment_id_of(data):
    if not isinstance(data, dict):
        return ""
    for k in ("id", "paymentId", "payment_id", "transactionId", "transaction_id"):
        if data.get(k):
            return str(data[k])
    return ""


def amount_of(data):
    """Сумма платежа в рублях (число) из webhook/транзакции, или None."""
    if not isinstance(data, dict):
        return None
    v = data.get("amount")
    if v is None and isinstance(data.get("paymentDetails"), dict):
        v = data["paymentDetails"].get("amount")
    if v is None:
        return None
    try:
        return float(str(v).replace(",", "."))
    except Exception:
        return None


def status_of(data):
    if not isinstance(data, dict):
        return ""
    return str(data.get("status") or "").upper()
