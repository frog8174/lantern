"""回答和翻譯用哪種語言（docs/languages.md）。

順序：使用者自己選的 → 管理者設的（後台、.env 的 TARGET_LANG）→ 瀏覽器的語言 → 繁體中文。
介面是另一回事：只有中文和英文，由前端決定（frontend/i18n.js）。
"""
from __future__ import annotations

from contextvars import ContextVar

ZH_TW = "繁體中文（台灣用語）"

# 語言代碼 → 名稱。名稱寫進提示詞、存進設定，也是選單上看到的，所以用那個語言自己的寫法
LANGS = {
    "zh-TW": ZH_TW, "zh-CN": "简体中文", "en": "English", "ja": "日本語", "ko": "한국어",
    "es": "Español", "pt": "Português (Brasil)", "fr": "Français", "de": "Deutsch", "it": "Italiano",
    "nl": "Nederlands", "pl": "Polski", "ru": "Русский", "uk": "Українська", "tr": "Türkçe",
    "ar": "العربية", "fa": "فارسی", "he": "עברית", "hi": "हिन्दी", "bn": "বাংলা",
    "id": "Bahasa Indonesia", "vi": "Tiếng Việt", "th": "ไทย",
}

# 找了幾次還是沒有時，程式自己補的那一句（features.chat_stream）
NOT_FOUND = {
    "zh-TW": "讀過的小節沒有提到這部分。", "zh-CN": "读过的小节没有提到这部分。", "en": "The sections I read do not mention this.",
    "ja": "読んだ範囲には、この点についての記載はありませんでした。", "ko": "읽은 부분에는 이에 대한 내용이 없습니다.",
    "es": "Las secciones leídas no mencionan esto.", "pt": "As seções lidas não mencionam isso.",
    "fr": "Les sections lues ne mentionnent pas ce point.", "de": "In den gelesenen Abschnitten wird das nicht erwähnt.",
    "it": "Le sezioni lette non menzionano questo punto.", "nl": "De gelezen secties vermelden dit niet.",
    "pl": "Przeczytane sekcje o tym nie wspominają.", "ru": "В прочитанных разделах об этом не говорится.",
    "uk": "У прочитаних розділах про це не згадується.", "tr": "Okunan bölümlerde bundan söz edilmiyor.",
    "ar": "لا تذكر الأقسام المقروءة هذا الأمر.", "fa": "بخش‌های خوانده‌شده به این موضوع اشاره نمی‌کنند.",
    "he": "הסעיפים שנקראו אינם מזכירים זאת.", "hi": "पढ़े गए खंडों में इसका उल्लेख नहीं है।", "bn": "পড়া অংশগুলিতে এর উল্লেখ নেই।",
    "id": "Bagian yang dibaca tidak menyebutkan hal ini.", "vi": "Các phần đã đọc không đề cập đến điều này.",
    "th": "ส่วนที่อ่านไม่ได้กล่าวถึงเรื่องนี้",
}

# Wiki 裡由程式寫的兩個標題：首頁的名稱、使用者改過的頁後面接新論文的那一段（features.update_wiki）
WIKI = {
    "zh-TW": ("首頁", "新加入的論文"), "zh-CN": ("首页", "新加入的论文"), "en": ("Home", "Newly added papers"),
    "ja": ("ホーム", "新しく追加された論文"), "ko": ("홈", "새로 추가된 논문"),
    "es": ("Inicio", "Artículos añadidos recientemente"), "pt": ("Início", "Artigos adicionados recentemente"),
    "fr": ("Accueil", "Articles ajoutés récemment"), "de": ("Startseite", "Neu hinzugefügte Artikel"),
    "it": ("Home", "Articoli aggiunti di recente"), "nl": ("Startpagina", "Nieuw toegevoegde artikelen"),
    "pl": ("Strona główna", "Nowo dodane artykuły"), "ru": ("Главная", "Недавно добавленные статьи"),
    "uk": ("Головна", "Нещодавно додані статті"), "tr": ("Ana sayfa", "Yeni eklenen makaleler"),
    "ar": ("الرئيسية", "أوراق أُضيفت حديثًا"), "fa": ("صفحهٔ اصلی", "مقاله‌های تازه افزوده‌شده"), "he": ("דף הבית", "מאמרים שנוספו לאחרונה"),
    "hi": ("मुखपृष्ठ", "हाल ही में जोड़े गए शोधपत्र"), "bn": ("মূল পাতা", "সম্প্রতি যোগ করা গবেষণাপত্র"),
    "id": ("Beranda", "Artikel yang baru ditambahkan"), "vi": ("Trang chủ", "Bài báo mới thêm"), "th": ("หน้าแรก", "บทความที่เพิ่มใหม่"),
}

# 接在每個要求的最後面（prompts.finish），用那個語言再說一次
WRITE = {
    "zh-CN": "全部用简体中文写，包括标题。",
    "en": "Write everything in English, including headings. Do not use any Chinese characters.",
    "ja": "見出しも含めて、すべて自然な日本語で書いてください。中国語や簡体字は使わないでください。",
    "ko": "제목을 포함해 모든 내용을 한국어로 쓰세요. 한자나 중국어는 쓰지 마세요.",
    "es": "Escribe todo en español, incluidos los títulos. No uses caracteres chinos.",
    "pt": "Escreva tudo em português do Brasil, inclusive os títulos. Não use caracteres chineses.",
    "fr": "Écris tout en français, y compris les titres. N'utilise aucun caractère chinois.",
    "de": "Schreibe alles auf Deutsch, auch die Überschriften. Verwende keine chinesischen Schriftzeichen.",
    "it": "Scrivi tutto in italiano, titoli compresi. Non usare caratteri cinesi.",
    "nl": "Schrijf alles in het Nederlands, ook de koppen. Gebruik geen Chinese tekens.",
    "pl": "Napisz wszystko po polsku, łącznie z nagłówkami. Nie używaj chińskich znaków.",
    "ru": "Пиши всё на русском языке, включая заголовки. Не используй китайские иероглифы.",
    "uk": "Пиши все українською мовою, включно із заголовками. Не використовуй китайські ієрогліфи.",
    "tr": "Başlıklar dahil her şeyi Türkçe yaz. Çince karakter kullanma.",
    "ar": "اكتب كل شيء باللغة العربية، بما في ذلك العناوين. لا تستخدم أي حروف صينية.",
    "fa": "همه‌چیز را به فارسی بنویس، از جمله عنوان‌ها. از نویسه‌های چینی استفاده نکن.",
    "he": "כתוב הכול בעברית, כולל הכותרות. אל תשתמש בתווים סיניים.",
    "hi": "शीर्षकों सहित सब कुछ हिंदी में लिखें। चीनी अक्षरों का प्रयोग न करें।",
    "bn": "শিরোনামসহ সবকিছু বাংলায় লিখুন। কোনো চীনা অক্ষর ব্যবহার করবেন না।",
    "id": "Tulis semuanya dalam bahasa Indonesia, termasuk judul. Jangan gunakan aksara Tionghoa.",
    "vi": "Viết toàn bộ bằng tiếng Việt, kể cả tiêu đề. Không dùng chữ Hán.",
    "th": "เขียนทั้งหมดเป็นภาษาไทย รวมถึงหัวข้อ ห้ามใช้ตัวอักษรจีน",
}

browser: ContextVar[str] = ContextVar("browser_lang", default="")  # 這個請求的瀏覽器語言，auth.current_user 設定


def code(name: str) -> str:
    """名稱 → 代碼。以前可以自己打字，所以「繁體中文」「台灣中文」也算；不在清單裡的回空字串。"""
    if is_zh_tw(name):
        return "zh-TW"
    return next((c for c, n in LANGS.items() if n == name), "")


def write(name: str) -> str:
    return WRITE.get(code(name)) or f"Write everything in {name}, including headings."


def wiki(name: str) -> tuple[str, str]:
    """（首頁的名稱, 「新加入的論文」）。清單外的語言用英文，有漢字的用繁體中文。"""
    return WIKI[code(name) or ("zh-TW" if chinese(name) else "en")]


def chinese(name: str) -> bool:
    """用中文寫提示詞的：繁體、簡體，和清單外、名稱裡有漢字的（粵語、文言文）。其他語言用英文寫（english.py）。"""
    return code(name) in ("zh-TW", "zh-CN") or not code(name) and any("\u3400" <= c <= "\u9fff" for c in name)


def is_zh_tw(name: str) -> bool:
    return "繁體" in name or "台灣" in name


def from_header(accept: str) -> str:
    """Accept-Language → 清單裡的語言，沒有就回空字串。
    論文幾乎都是英文：清單裡有別的語言就用那個（英文版 Windows 的台灣使用者），只有英文才用英文。"""
    tags = []
    for part in accept.split(","):
        tag, _, q = part.strip().lower().partition(";q=")
        try:
            tags.append((-float(q or 1), tag.split("-")))
        except ValueError:
            continue
    found = []
    for _, (main, *rest) in sorted(tags, key=lambda t: t[0]):
        key = main if main != "zh" else "zh-TW" if {"tw", "hk", "mo", "hant"} & set(rest) else "zh-CN"
        if key in LANGS:
            found.append(LANGS[key])
    return next((n for n in found if n != "English"), found[0] if found else "")
