# -*- coding: utf-8 -*-
"""
Предварительная проверка платёжного ДОКУМЕНТА от покупателя.
ВАЖНО: это НЕ банковская верификация. Бот проверяет только:
  формат файла, размер/читаемость, а для PDF/TXT/DOCX — наличие ключевых
  слов оплаты/суммы/даты в тексте. Подлинность и поступление денег
  проверяет админ вручную (в банке и глазами по документу).
"""
import io, os, re, zipfile

ALLOWED_EXTS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".txt", ".docx"}

def _ext(name):
    return os.path.splitext((name or "").lower())[1]

def _magic(data):
    if data[:4] == b"%PDF": return "pdf"
    if data[:3] == b"\xff\xd8\xff": return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n": return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP": return "webp"
    if data[:4] == b"PK\x03\x04": return "zip"
    if data[:2] == b"MZ": return "exe"
    return None

def _pdf_text(data):
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
        return ""

def _docx_text(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if "word/document.xml" not in z.namelist(): return ""
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
        return re.sub(r"<[^>]+>", " ", xml)
    except Exception:
        return ""

def _keyword_score(text, score, reasons):
    t = (text or "").lower()
    if not t.strip():
        reasons.append("текст из документа не извлёкся (скан/картинка) — нужна ручная проверка")
        return score
    groups = [
        (("оплат", "перевод", "чек", "квитанц", "receipt", "payment", "подтвержден"), 25, "есть слова оплаты/перевода"),
        (("₽", "руб", "rub", "сумм", "итого", "amount"), 20, "есть сумма/валюта"),
        (("дата", "время", "date", "time"), 10, "есть дата/время"),
        (("банк", "bank", "сбер", "т-банк", "tinkoff", "втб", "мир", "visa", "mastercard", "СБП"), 5, "есть банк/карта"),
    ]
    for words, pts, label in groups:
        if any(w in t for w in words):
            score += pts; reasons.append(label)
    if re.search(r"\d{1,3}(?:[.\s]\d{3})*(?:[.,]\d{2})?\s*(?:₽|руб|rub)", t):
        score += 10; reasons.append("найдено денежное число")
    if re.search(r"\d{2}[./]\d{2}[./]\d{2,4}", t):
        score += 5; reasons.append("найдена дата числом")
    return score

def analyze_document(data: bytes, filename: str = "", mime: str = ""):
    reasons, score = [], 0
    ext = _ext(filename)
    magic = _magic(data or b"")
    size = len(data or b"")
    result = {"score": 0, "label": "", "level": "", "valid_format": False,
              "ext": ext, "magic": magic or "", "size": size, "reasons": reasons, "text_found": False}
    if size == 0:
        reasons.append("файл пустой"); result.update(label="🔴 НЕ ПОХОЖ НА ОРИГИНАЛ", level="red"); return result
    # --- какой это на самом деле тип файла ---
    is_image = magic in ("jpg", "png", "webp")
    is_pdf = magic == "pdf"
    is_docx = magic == "zip" and ext == ".docx"
    is_txt = False
    if ext == ".txt" and magic is None:
        try:
            data.decode("utf-8"); is_txt = True
        except Exception: pass
    if ext in (".exe", ".apk", ".msi", ".bin", ".dat") or magic == "exe":
        reasons.append("это исполняемый/установочный файл, а не платёжный документ")
        result.update(label="🔴 НЕ ПОХОЖ НА ОРИГИНАЛ", level="red"); return result
    if not (is_pdf or is_image or is_docx or is_txt):
        # расширение не совпадает с содержимым, но тип узнаваем — примем с понижением
        if magic in ("jpg", "png", "webp", "pdf"):
            is_image = magic in ("jpg", "png", "webp"); is_pdf = magic == "pdf"
            reasons.append(f"расширение ({ext or 'нет'}) не совпадает с содержимым ({magic})")
        elif magic == "zip":
            reasons.append("ZIP-архив — не платёжный документ (нужен PDF/картинка-документ/TXT/DOCX)")
            result.update(label="🔴 НЕ ПОХОЖ НА ОРИГИНАЛ", level="red"); return result
        else:
            reasons.append("неизвестный формат: нужен PDF, картинка-документ (JPG/PNG), TXT или DOCX")
            result.update(label="🔴 НЕ ПОХОЖ НА ОРИГИНАЛ", level="red"); return result
    # --- формат ок ---
    result["valid_format"] = True
    score += 30; reasons.append("формат документа правильный")
    if size >= 2048: score += 10; reasons.append("размер правдоподобный")
    elif size < 512: reasons.append("файл подозрительно маленький")
    # --- имя файла ---
    low_name = (filename or "").lower()
    if any(w in low_name for w in ("чек", "cheque", "receipt", "квитанц", "оплат", "payment", "перевод", "bank")):
        score += 10; reasons.append("имя файла похоже на чек/квитанцию")
    # --- содержимое ---
    text = ""
    if is_pdf:
        text = _pdf_text(data)
        if text: result["text_found"] = True
        score = _keyword_score(text, score, reasons)
    elif is_docx:
        text = _docx_text(data)
        if text: result["text_found"] = True
        score = _keyword_score(text, score, reasons)
        if not text: reasons.append("в DOCX не найден текст")
    elif is_txt:
        text = data.decode("utf-8", "ignore"); result["text_found"] = True
        score = _keyword_score(text, score, reasons)
    elif is_image:
        result["text_found"] = False
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data)); w, h = im.size
            reasons.append(f"картинка {w}x{h}")
            if w >= 800 and h >= 400: score += 10; reasons.append("размер картинки читаемый")
            else: reasons.append("картинка маленькая, текст может не читаться")
        except Exception:
            reasons.append("картинка не открылась (битый файл?)"); score -= 15
        reasons.append("содержимое картинки автоматически не читается — проверь глазами")
    score = max(0, min(100, score))
    if score >= 70:
        label, level = "🟢 ПОХОЖ НА ОРИГИНАЛ", "green"
    elif score >= 40:
        label, level = "🟡 ПОХОЖ НА ДОКУМЕНТ — НУЖНА ПРОВЕРКА ГЛАЗАМИ", "yellow"
    else:
        label, level = "🔴 СОМНИТЕЛЬНЫЙ — НЕ ПОХОЖ НА ОРИГИНАЛ", "red"
    result.update(score=score, label=label, level=level)
    return result
