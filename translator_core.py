"""
Ядро переводчика.

Здесь собрана вся "тяжёлая" логика, не связанная с окном программы:
  * перевод текста (онлайн, через сервис Google);
  * распознавание текста с картинки/экрана (OCR через Tesseract).

Окно (main.py) вызывает эти функции в фоновом потоке, поэтому интерфейс
не зависает, даже если перевод занимает секунду-две.
"""

from __future__ import annotations

import os
import shutil

from deep_translator import GoogleTranslator

# --------------------------------------------------------------------------
# Список языков.
# Слева — название, которое видит пользователь, справа — код для переводчика.
# Порядок сохраняется (популярные сверху). "auto" добавляется отдельно как
# "Определить автоматически" только для языка-источника.
# --------------------------------------------------------------------------
LANGUAGES: dict[str, str] = {
    "Английский": "en",
    "Русский": "ru",
    "Испанский": "es",
    "Немецкий": "de",
    "Французский": "fr",
    "Китайский (упрощ.)": "zh-CN",
    "Японский": "ja",
    "Корейский": "ko",
    "Итальянский": "it",
    "Португальский": "pt",
    "Арабский": "ar",
    "Турецкий": "tr",
    "Польский": "pl",
    "Украинский": "uk",
    "Хинди": "hi",
    "Нидерландский": "nl",
    "Греческий": "el",
    "Иврит": "iw",
    "Вьетнамский": "vi",
    "Тайский": "th",
    "Индонезийский": "id",
    "Чешский": "cs",
    "Шведский": "sv",
    "Финский": "fi",
    "Норвежский": "no",
    "Датский": "da",
    "Румынский": "ro",
    "Венгерский": "hu",
    "Казахский": "kk",
    "Грузинский": "ka",
    "Армянский": "hy",
    "Азербайджанский": "az",
}

AUTO_LABEL = "Определить автоматически"
AUTO_CODE = "auto"

# Соответствие наших кодов языков кодам Tesseract (для OCR).
# Tesseract использует трёхбуквенные коды и требует отдельно установленных
# языковых пакетов (по умолчанию ставится только английский — eng).
_TESS_LANGS: dict[str, str] = {
    "en": "eng", "ru": "rus", "es": "spa", "de": "deu", "fr": "fra",
    "zh-CN": "chi_sim", "ja": "jpn", "ko": "kor", "it": "ita", "pt": "por",
    "ar": "ara", "tr": "tur", "pl": "pol", "uk": "ukr", "hi": "hin",
    "nl": "nld", "el": "ell", "iw": "heb", "vi": "vie", "th": "tha",
    "id": "ind", "cs": "ces", "sv": "swe", "fi": "fin", "no": "nor",
    "da": "dan", "ro": "ron", "hu": "hun", "kk": "kaz", "ka": "kat",
    "hy": "hye", "az": "aze",
}

# Лимит символов на один запрос к сервису перевода. Длинный текст режем на
# части, чтобы не получить ошибку.
_CHUNK_LIMIT = 4500


# ==========================================================================
#  ПЕРЕВОД ТЕКСТА
# ==========================================================================
def _split_into_chunks(text: str, limit: int = _CHUNK_LIMIT) -> list[str]:
    """Разбить длинный текст на куски не длиннее limit символов.

    Стараемся резать по переносам строк, чтобы не рвать предложения посередине.
    """
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        # одна строка сама по себе длиннее лимита — режем жёстко
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]

        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate

    if current:
        chunks.append(current)
    return chunks


def translate(text: str, source_code: str, target_code: str) -> str:
    """Перевести текст с языка source_code на язык target_code.

    source_code может быть "auto" — тогда язык определяется автоматически.
    Требуется интернет.
    """
    if not text or not text.strip():
        return ""

    from lingo.core.logging import get_logger
    logger = get_logger("core.translate")
    logger.debug("Перевод: %s -> %s (%d символов)", source_code, target_code, len(text))

    translator = GoogleTranslator(source=source_code, target=target_code)
    out: list[str] = []
    for chunk in _split_into_chunks(text):
        if chunk.strip():
            out.append(translator.translate(chunk) or "")
        else:
            out.append(chunk)  # сохраняем пустые строки/абзацы
    return "\n".join(out)


# ==========================================================================
#  РАСПОЗНАВАНИЕ ТЕКСТА С КАРТИНКИ (OCR)
# ==========================================================================
import pytesseract  # noqa: E402  (импорт после, чтобы перевод работал и без OCR)

_tess_configured = False


def _configure_tesseract() -> None:
    """Найти tesseract.exe и сообщить о нём библиотеке pytesseract.

    На Windows Tesseract обычно ставится в Program Files и не попадает в PATH,
    поэтому проверяем типичные пути вручную.
    """
    global _tess_configured
    if _tess_configured:
        return

    cmd = shutil.which("tesseract")
    if not cmd:
        candidates = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
            os.path.expandvars(r"%USERPROFILE%\AppData\Local\Programs\Tesseract-OCR\tesseract.exe"),
        ]
        for path in candidates:
            if os.path.exists(path):
                cmd = path
                break

    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd
    _tess_configured = True


def tesseract_available() -> bool:
    """Проверить, установлен ли Tesseract в системе."""
    _configure_tesseract()
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# Наша собственная папка с языками распознавания.
# Кладём языковые файлы сюда (в профиль пользователя), чтобы не нужны были
# права администратора для записи в Program Files.
# --------------------------------------------------------------------------
import urllib.request  # noqa: E402

# Латинское имя папки важно: Tesseract некорректно работает с путями,
# содержащими кириллицу, поэтому служебные файлы храним в ASCII-папке.
APP_DATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "TranslatorApp"
)
USER_TESSDATA_DIR = os.path.join(APP_DATA_DIR, "tessdata")

# Откуда качаем языковые файлы (быстрый и компактный вариант от разработчиков).
_TESSDATA_URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/main/{code}.traineddata"

# Обратная карта: код Tesseract -> наш код языка (для подписей в окне).
_TESS_TO_OURS = {tess: ours for ours, tess in _TESS_LANGS.items()}


def _system_tessdata_dir() -> str | None:
    """Где лежит tessdata установленного Tesseract (рядом с tesseract.exe)."""
    _configure_tesseract()
    cmd = pytesseract.pytesseract.tesseract_cmd
    if cmd and os.path.exists(cmd):
        candidate = os.path.join(os.path.dirname(cmd), "tessdata")
        if os.path.isdir(candidate):
            return candidate
    return None


def ensure_user_tessdata() -> str:
    """Создать нашу папку языков и при первом запуске скопировать туда
    базовые файлы (английский и определение ориентации) из системного
    Tesseract. Возвращает путь к нашей папке.
    """
    os.makedirs(USER_TESSDATA_DIR, exist_ok=True)
    system = _system_tessdata_dir()
    if system:
        for base in ("eng.traineddata", "osd.traineddata"):
            src = os.path.join(system, base)
            dst = os.path.join(USER_TESSDATA_DIR, base)
            if os.path.exists(src) and not os.path.exists(dst):
                try:
                    shutil.copyfile(src, dst)
                except Exception:
                    pass
    # Указываем Tesseract на нашу папку через переменную окружения —
    # это надёжнее флага --tessdata-dir (нет проблем с кавычками и пробелами).
    os.environ["TESSDATA_PREFIX"] = USER_TESSDATA_DIR
    return USER_TESSDATA_DIR


def installed_ocr_languages() -> set[str]:
    """Языки, доступные для распознавания (по файлам в нашей папке)."""
    ensure_user_tessdata()
    result = set()
    for name in os.listdir(USER_TESSDATA_DIR):
        if name.endswith(".traineddata"):
            result.add(name[: -len(".traineddata")])
    return result


def downloadable_languages() -> list[tuple[str, str, str]]:
    """Языки, которые можно скачать для распознавания.

    Возвращает список (название, наш_код, код_tesseract), отсортированный
    как в списке LANGUAGES.
    """
    items = []
    for name, code in LANGUAGES.items():
        tess = _TESS_LANGS.get(code)
        if tess:
            items.append((name, code, tess))
    return items


def is_language_downloaded(tess_code: str) -> bool:
    return os.path.exists(os.path.join(USER_TESSDATA_DIR, f"{tess_code}.traineddata"))


def download_language(tess_code: str, progress=None) -> None:
    """Скачать языковой файл для распознавания в нашу папку.

    progress — необязательная функция progress(downloaded_bytes, total_bytes).
    """
    ensure_user_tessdata()
    url = _TESSDATA_URL.format(code=tess_code)
    dst = os.path.join(USER_TESSDATA_DIR, f"{tess_code}.traineddata")
    tmp = dst + ".part"

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as response:
        total = int(response.headers.get("Content-Length", 0))
        downloaded = 0
        with open(tmp, "wb") as out:
            while True:
                block = response.read(65536)
                if not block:
                    break
                out.write(block)
                downloaded += len(block)
                if progress:
                    progress(downloaded, total)
    os.replace(tmp, dst)


def ocr_image(image, source_code: str = AUTO_CODE) -> str:
    """Распознать текст на картинке (PIL.Image).

    source_code — выбранный язык-источник. Если "auto", используем все
    скачанные языки сразу.
    """
    ensure_user_tessdata()  # создаёт папку и выставляет TESSDATA_PREFIX
    available = installed_ocr_languages()

    if source_code == AUTO_CODE:
        wanted = sorted(available) or ["eng"]
        lang = "+".join(wanted)
    else:
        tess_code = _TESS_LANGS.get(source_code, "eng")
        if tess_code in available:
            lang = tess_code
        elif "eng" in available:
            lang = "eng"
        else:
            lang = sorted(available)[0] if available else "eng"

    text = pytesseract.image_to_string(image, lang=lang)
    return text.strip()


# ==========================================================================
#  РАСПОЗНАВАНИЕ РЕЧИ (микрофон -> текст) и ОЗВУЧКА (текст -> голос)
# ==========================================================================
import speech_recognition as sr  # noqa: E402

_recognizer = sr.Recognizer()

# Коды языков для распознавания речи (формат BCP-47, нужен сервису).
_STT_LANGS: dict[str, str] = {
    "en": "en-US", "ru": "ru-RU", "es": "es-ES", "de": "de-DE", "fr": "fr-FR",
    "zh-CN": "zh-CN", "ja": "ja-JP", "ko": "ko-KR", "it": "it-IT", "pt": "pt-PT",
    "ar": "ar-SA", "tr": "tr-TR", "pl": "pl-PL", "uk": "uk-UA", "hi": "hi-IN",
    "nl": "nl-NL", "el": "el-GR", "iw": "he-IL", "vi": "vi-VN", "th": "th-TH",
    "id": "id-ID", "cs": "cs-CZ", "sv": "sv-SE", "fi": "fi-FI", "no": "no-NO",
    "da": "da-DK", "ro": "ro-RO", "hu": "hu-HU", "kk": "kk-KZ", "ka": "ka-GE",
    "hy": "hy-AM", "az": "az-AZ",
}

# Коды языков для озвучки (gTTS). В основном совпадают с нашими.
_TTS_LANGS: dict[str, str] = {
    "zh-CN": "zh-CN", "iw": "iw",
}


class SpeechNotRecognized(Exception):
    """Речь не распознана (тишина или непонятно)."""


def recognize_speech(raw_pcm: bytes, samplerate: int, source_code: str) -> str:
    """Распознать речь из сырых аудио-данных (PCM int16, моно).

    source_code — выбранный язык-источник. Для речи нужен конкретный язык;
    если выбрано «авто», по умолчанию используется русский.
    Требуется интернет.
    """
    lang = "ru-RU" if source_code == AUTO_CODE else _STT_LANGS.get(source_code, "en-US")
    audio = sr.AudioData(raw_pcm, samplerate, 2)  # 2 байта на отсчёт = int16
    try:
        return _recognizer.recognize_google(audio, language=lang)
    except sr.UnknownValueError:
        raise SpeechNotRecognized()


def synthesize_speech(text: str, target_code: str, out_path: str) -> str:
    """Озвучить текст на языке target_code и сохранить mp3 в out_path.

    Возвращает путь к файлу. Требуется интернет.
    """
    from gtts import gTTS

    lang = _TTS_LANGS.get(target_code, target_code)
    gTTS(text=text, lang=lang).save(out_path)
    return out_path


# ==========================================================================
#  ПОТОКОВОЕ РАСПОЗНАВАНИЕ (Vosk) — для мгновенных субтитров, работает офлайн
# ==========================================================================
import zipfile  # noqa: E402

VOSK_DIR = os.path.join(APP_DATA_DIR, "vosk")

# Наш код языка -> имя zip-файла модели (маленькие модели, ~30-50 МБ).
_VOSK_MODELS: dict[str, str] = {
    "en": "vosk-model-small-en-us-0.15.zip",
    "ru": "vosk-model-small-ru-0.22.zip",
    "de": "vosk-model-small-de-0.15.zip",
    "fr": "vosk-model-small-fr-0.22.zip",
    "es": "vosk-model-small-es-0.42.zip",
    "it": "vosk-model-small-it-0.22.zip",
    "pt": "vosk-model-small-pt-0.3.zip",
    "nl": "vosk-model-small-nl-0.22.zip",
    "tr": "vosk-model-small-tr-0.3.zip",
    "zh-CN": "vosk-model-small-cn-0.22.zip",
    "ja": "vosk-model-small-ja-0.22.zip",
    "uk": "vosk-model-small-uk-v3-small.zip",
    "pl": "vosk-model-small-pl-0.22.zip",
    "hi": "vosk-model-small-hi-0.22.zip",
    "cs": "vosk-model-small-cs-0.4-rhasspy.zip",
    "ko": "vosk-model-small-ko-0.22.zip",
    "vi": "vosk-model-small-vn-0.4.zip",
}
# Премиум-модели (точнее, но крупнее ~1-2 ГБ). Используются по желанию.
_VOSK_PREMIUM_MODELS: dict[str, str] = {
    "en": "vosk-model-en-us-0.22.zip",
    "ru": "vosk-model-ru-0.42.zip",
    "de": "vosk-model-de-0.21.zip",
    "fr": "vosk-model-fr-0.22.zip",
    "es": "vosk-model-es-0.42.zip",
    "it": "vosk-model-it-0.22.zip",
    "pt": "vosk-model-pt-0.3.zip",
    "nl": "vosk-model-nl-0.22.zip",
    "tr": "vosk-model-tr-0.3.zip",
    "zh-CN": "vosk-model-cn-0.22.zip",
    "ja": "vosk-model-ja-0.22.zip",
    "uk": "vosk-model-uk-v3-large.zip",
    "pl": "vosk-model-pl-0.22.zip",
    "hi": "vosk-model-hi-0.22.zip",
    "cs": "vosk-model-cs-0.4-rhasspy.zip",
    "ko": "vosk-model-ko-0.22.zip",
    "vi": "vosk-model-vn-0.4.zip",
}
_VOSK_BASE = "https://alphacephei.com/vosk/models/"

_loaded_vosk_models: dict[str, object] = {}


def vosk_supported_languages() -> list[tuple[str, str]]:
    """(название, наш_код) для языков, у которых есть модель субтитров."""
    out = []
    for name, code in LANGUAGES.items():
        if code in _VOSK_MODELS:
            out.append((name, code))
    return out


def vosk_language_supported(code: str) -> bool:
    return code in _VOSK_MODELS


def vosk_premium_available(code: str) -> bool:
    """Есть ли для языка премиум-модель."""
    return code in _VOSK_PREMIUM_MODELS


def vosk_premium_model_name(code: str) -> str | None:
    """Имя zip-файла премиум-модели для языка (или None)."""
    return _VOSK_PREMIUM_MODELS.get(code)


def is_vosk_premium_downloaded(code: str) -> bool:
    """Проверить, скачана ли премиум-модель для языка."""
    if code not in _VOSK_PREMIUM_MODELS:
        return False
    name = _VOSK_PREMIUM_MODELS[code].replace(".zip", "")
    model_dir = os.path.join(VOSK_DIR, name)
    return os.path.isdir(model_dir) and os.path.isdir(os.path.join(model_dir, "am"))


def _vosk_model_dir(code: str) -> str:
    return os.path.join(VOSK_DIR, code)


def _vosk_premium_model_dir(code: str) -> str:
    return os.path.join(VOSK_DIR, code + "_premium")


def is_vosk_model_available(code: str) -> bool:
    path = _vosk_model_dir(code)
    return os.path.isdir(path) and os.path.exists(os.path.join(path, "am"))


def download_vosk_model(code: str, progress=None, premium: bool = False) -> None:
    """Скачать и распаковать модель распознавания для языка code.

    progress — необязательная функция progress(downloaded_bytes, total_bytes).
    premium — если True, скачивает премиум-модель (крупнее, точнее).
    """
    from lingo.core.logging import get_logger
    logger = get_logger("core.vosk")

    models = _VOSK_PREMIUM_MODELS if premium else _VOSK_MODELS
    if code not in models:
        raise ValueError(f"Нет {'премиум-' if premium else ''}модели субтитров для языка {code}")

    logger.info("Скачивание модели Vosk: %s (premium=%s)", code, premium)
    os.makedirs(VOSK_DIR, exist_ok=True)
    url = _VOSK_BASE + models[code]
    target_dir = _vosk_premium_model_dir(code) if premium else _vosk_model_dir(code)
    zip_path = os.path.join(VOSK_DIR, models[code])

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as response:
        total = int(response.headers.get("Content-Length", 0))
        downloaded = 0
        with open(zip_path, "wb") as out:
            while True:
                block = response.read(131072)
                if not block:
                    break
                out.write(block)
                downloaded += len(block)
                if progress:
                    progress(downloaded, total)
    logger.info("Скачивание завершено: %d байт", downloaded)

    # распаковка: внутри zip — одна папка vosk-model-…, переносим её в <code>
    extract_tmp = os.path.join(VOSK_DIR, code + "_extract")
    if os.path.exists(extract_tmp):
        shutil.rmtree(extract_tmp, ignore_errors=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(extract_tmp)

    entries = [os.path.join(extract_tmp, e) for e in os.listdir(extract_tmp)]
    inner = entries[0] if len(entries) == 1 and os.path.isdir(entries[0]) else extract_tmp

    if os.path.exists(target_dir):
        shutil.rmtree(target_dir, ignore_errors=True)
    shutil.move(inner, target_dir)

    shutil.rmtree(extract_tmp, ignore_errors=True)
    try:
        os.remove(zip_path)
    except OSError:
        pass
    logger.info("Модель Vosk установлена: %s -> %s", code, target_dir)


def load_vosk_model(code: str, premium: bool = False):
    """Загрузить (и закэшировать) модель Vosk для языка code.

    premium — если True, загружает премиум-модель (если скачана).
    """
    from lingo.core.logging import get_logger
    logger = get_logger("core.vosk")

    cache_key = code + ("_premium" if premium else "")
    if cache_key in _loaded_vosk_models:
        logger.debug("Модель %s уже загружена (кэш)", cache_key)
        return _loaded_vosk_models[cache_key]

    from vosk import Model, SetLogLevel

    if premium:
        path = _vosk_premium_model_dir(code)
        if not (os.path.isdir(path) and os.path.exists(os.path.join(path, "am"))):
            path = _vosk_model_dir(code)
    else:
        path = _vosk_model_dir(code)

    logger.info("Загрузка модели Vosk: %s (premium=%s)", path, premium)
    SetLogLevel(-1)
    model = Model(path)
    _loaded_vosk_models[cache_key] = model
    logger.info("Модель Vosk загружена успешно: %s", cache_key)
    return model
