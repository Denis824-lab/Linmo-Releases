# AGENTS.md — контекст для ИИ-агентов

Краткий контекст проекта. Открывай это в начале сессии. Подробности — в самом коде.

## Что это
**Lingo** — десктоп-переводчик для Windows на Python + PySide6 (Qt). Лёгкий клиент без тяжёлых локальных моделей: перевод онлайн (Google), OCR экрана/картинок (Tesseract + Windows OCR), голосовой ввод (Google STT), офлайн-расознавание речи для субтитров (Vosk), системный TTS (gTTS). Тёмная/светлая тема, i18n (RU/EN), аккаунты Firebase, подписка/лицензия, master-key.

## Текущий статус
- **Обязательная архитектура открытой beta (решение владельца):** beta работает только на бесплатном Firebase Spark: Firebase Auth (email/password, verification link, password reset, Google OAuth) и Firestore Rules. **Не развёртывать Firebase Functions, не включать Blaze, Brevo или Gmail SMTP** во время beta. В desktop-клиенте нет SMTP-ключей, одноразовых email-кодов и вызовов callable Functions. Подтверждённый Firebase email открывает все функции beta бесплатно; beta не создаёт и не расходует будущий trial. Этот режим нельзя заменить локальной лицензией или mock-аккаунтом.
- **После beta / коммерческий релиз:** не возвращать Firebase Functions/Blaze как обязательную инфраструктуру. Серверная авторизация, trial, подписки, device trust, rate limiting и SMTP переезжают в независимый Docker backend (FastAPI + PostgreSQL) на VPS, который владелец сможет оплатить в РФ (предпочтительно Selectel/Timeweb). Gmail SMTP допускается только как временный серверный отправитель с лимитом Lingo 120 email/сутки; пароль приложения Gmail хранится только в server secret. Почтовый провайдер должен быть заменяемым через конфигурацию. Начинать этот переход только с явного решения владельца перед коммерческим релизом.
- **Утверждённый сценарий роста:** при 2 500 DAU начать/завершить подготовку коммерческого VPS backend; стартовый выбор — VDS 2 vCPU / 4 GB RAM / 50 GB SSD. Не сбрасывать beta-аккаунты: в первом коммерческом релизе Firebase Auth временно остаётся identity provider, а VPS связывает записи по Firebase UID. В день релиза каждый beta-пользователь получает один 90-дневный trial при первом production-входе. Полный чеклист — `docs/COMMERCIAL_RELEASE_RU.md`.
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
- Публичная beta-сборка: сначала `Собрать приложение.bat`, затем `Собрать установщик beta.bat`. В сайт ведёт только ссылка на installer asset GitHub Release (`Lingo-Setup-<version>.exe`), никогда не на одиночный `dist\Lingo\Lingo.exe`; `dist/`, `build/`, `release/` не коммитятся. Версия задаётся единственным файлом `VERSION`.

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

## Бюджет и платные сервисы
- Базовые функции Lingo — обычный перевод, OCR/перевод изображений, документы, субтитры, STT/TTS — не должны создавать разработчику расходы на API или облачные вычисления.
- Запрещено добавлять, включать или развёртывать тарифицируемые API, Cloud Functions, gateway/proxy и другие ресурсы с оплатой владельцем проекта без предварительного явного разрешения пользователя.
- Бесплатный путь обязан работать без пользовательских и серверных API-ключей. Наличие аккаунта Firebase не должно делать платный перевод обязательным.
- Платный AI-провайдер допустим только как явно выбранное пользователем дополнительное улучшение качества/контекста; базовая функциональность от него не зависит.
- Если бесплатный внешний endpoint не даёт коммерческих гарантий доступности или может применять rate-limit, сообщать об этом прямо и не обещать неограниченную масштабируемость.

## Постоянное правило: бесплатная переводческая инфраструктура
- Базовый маршрут перевода не может создавать расходы владельца даже при высокой нагрузке. Не делать обязательными Google Cloud Translation, Yandex Cloud, Azure Translator, Firebase translation gateway или другой тарифицируемый сервис; не считать бесплатный monthly tier коммерчески бесплатной архитектурой.
- Не добавлять translation gateway, proxy, Cloud Function или общие API-ключи разработчика без отдельного явного разрешения владельца. Платный provider запускается только после явного выбора пользователем и только с его собственным ключом; автоматический платный fallback запрещён.
- Локальный fallback не скачивает модели скрытно. Разрешены только проверенные, коммерчески допустимые модели с зафиксированными revision, SHA256, лицензией и attribution. Запрещены NLLB-200, TowerInstruct, Aya и любые другие NonCommercial/research-only checkpoint'ы, а также непроверенные community quantization.
- Не строить основной маршрут на undocumented Yandex/Bing endpoint'ах или списках публичных proxy. Google direct web route является best-effort без коммерческой гарантии, поэтому при его timeout, 429, блокировке или отсутствии сети при установленном пакете должен работать локальный маршрут.
# Публикация и внешние действия — только владелец

ИИ-агентам запрещено самостоятельно выполнять `git commit`, `git push`,
создавать/публиковать GitHub Release, загружать установщики, ставить теги,
делать deploy сайта, Firebase, Netlify и любых других сервисов. Агент может
подготовить изменения и локально их проверить, но перед публикацией обязан
передать владельцу список готовых действий. Решение о любой публикации,
коммите и деплое принимает исключительно владелец проекта.
Но если владелец прямо просит сделать коммиты, деплои, релизы и т. д., то агенты могут это делать.
