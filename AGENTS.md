# AGENTS.md — контекст для ИИ-агентов

Краткий контекст проекта. Открывай это в начале сессии. Подробности — в самом коде.

## Что это
**Lingo** — десктоп-переводчик для Windows на Python + PySide6 (Qt). Лёгкий клиент без тяжёлых локальных моделей: перевод онлайн (Google), OCR экрана/картинок (Tesseract + Windows OCR), голосовой ввод (Google STT), офлайн-расознавание речи для субтитров (Vosk), системный TTS (gTTS). Тёмная/светлая тема, i18n (RU/EN), аккаунты Firebase, подписка/лицензия, master-key.

## Текущий статус
- **Фазы 1–4 готовы:** UI rework (sidebar + страницы), субтитры (SmartSegmenter + TranslationPump), история/глоссарий/избранное, технические режимы, quick-translate, i18n, onboarding, аккаунты (Firebase Auth REST), подписка/лицензия/trial, master-key, премиум-провайдеры (DeepL/OpenAI), перевод документов (Word/PDF), cloud-sync, team-аккаунт, браузерное расширение.
- **4.3 (визуальный перевод скриншота с наложением) — в разработке.** `lingo/ui/pages/image_translate_page.py` — stub («появится в обновлениях»). Спецификация качества — бинарные эталоны `test_images/input/Input.png` → `test_images/goal/Goal.png`. Путь **Alt+Z (текстовый OCR с экрана) работает** через `lingo/core/image_translator.py` — не ломать.
- Git: репозиторий без коммитов, всё untracked.

## Архитектура
```
main.py                       точка входа: QApplication, i18n, auth-gate (обязательный вход), trial, license, onboarding
translator_core.py            legacy-ядро (импортируется translator_window + mini_window)
lingo/
  translator_window.py        рантайм-монолит: TranslatorWindow, SubtitleWorker, SmartSegmenter,
                              _TranslationPump, OcrTask(Alt+Z), TranslateTask, hotkeys, tray-мост
  core/
    translate_providers.py    GoogleProvider(бесплатно)/DeepL/OpenAI(премиум, по ключу)
    image_translator.py       OCR + pipeline перевода изображений (Alt+Z + будущая 4.3)
    ocr_multilang.py          Tesseract, скачивание языков в %LOCALAPPDATA%\TranslatorApp\tessdata
    doc_translator.py         Word (python-docx) / PDF (PyPDF2+reportlab)
    history.py                SQLite: история, избранное, глоссарий
    domains.py                словари терминов (IT/Медицина/Юриспруденция/Инженерия/Бизнес)
    cloud_sync.py             синхронизация через Firestore
    network.py                NetworkMonitor + OfflineDialog
    logging.py                ротация логов в %LOCALAPPDATA%\Lingo\logs\
  ui/
    main_window.py            MainWindow: sidebar + QStackedWidget, темы, tray, mini
    sidebar.py                секции навигации (использует assets/sidebar/*.svg)
    theme.py / tray.py / mini_window.py / quick_translate.py
    pages/                    translator, subtitles, settings, history, documents,
                              image_translate(stub), account, onboarding, team, stub_page
    dialogs/                  login_dialog, master_key_dialog, subscription_overlay
  account/                    auth (Firebase REST), license, trial, fingerprint, master_key,
                              token_store (keyring DPAPI), anti_debug
  i18n/                       t("key"), locales/{ru,en}.json, detect.py
  config/                     feature_flags, secrets_example(шаблон), pricing.json, io (импорт/экспорт)
server/                       Firebase Cloud Functions: issueLicense, validateLicense,
                              redeemMasterKey, payment webhooks (ЮKassa/Stripe)
browser_extension/            Manifest V3 popup-переводчик (Chrome/Firefox)
tools/                        generate_master_key.py, obfuscate.py
assets/                       все ресурсы: logo, auth_bg, icon.ico/png, SSO-иконки, sidebar-иконки
  sidebar/                    SVG-иконки сайдбара (русские имена)
```

## Как запускать и собирать
- Запуск: `venv\Scripts\python.exe main.py` или `Запустить переводчик.bat`.
- Сборка EXE: `Собрать приложение.bat` (PyInstaller, `--collect-all keyboard`).
- Сборка с обфускацией: `Собрать с обфускацией.bat` (PyArmor → PyInstaller).
- Иконка: `make_icon.py` (`assets/icon.png` → `assets/icon.ico`).
- Зависимости: `requirements.txt`.

## Соглашения
- **i18n:** все UI-строки через `t("ключ")`; локали в `lingo/i18n/locales/{ru,en}.json` (держи оба синхронно).
- **UI-страницы:** в `lingo/ui/pages/`, регистрируй в `MainWindow._build_pages()`.
- **Перевод-провайдеры:** в `lingo/core/translate_providers.py`, через абстракцию `TranslationProvider`.
- **Настройки:** `QSettings("Lingo", "Lingo")`. Данные пользователя: `%LOCALAPPDATA%\Lingo\` (history.db, logs/, image_debug/).
- **Секреты:** шаблон `lingo/config/secrets_example.py`. Реальный `secrets.py` — gitignored, не коммитить.
- **Лицензии:** free = 60 мин субтитров/день, 10 OCR/голос, 5000 символов/перевод; paid = безлимит.

## Чего не делать
- Не ломать Alt+Z (текстовый OCR с экрана → поле переводчика).
- Не делать платный API обязательным — бесплатный путь (Google + Vosk) должен работать без ключей.
- Не хранить API-ключи/Firebase-секреты в репозитории.
- Для фичи 4.3: не переводить по каждому OCR-слову отдельно — переводить целыми регионами/абзацами.
