# Публикация Lingo Beta для сайта

Этот документ описывает безопасный канал для кнопки «Скачать Beta для Windows» на `lingo-app.ru`.

## Что пользователь должен скачивать

Публикуется **только** установщик `Lingo-Setup-<версия>.exe`, а не один файл `Lingo.exe` из `dist`. Сборка PyInstaller является папкой: рядом с exe лежат Python-зависимости, ресурсы и OCR runtime. Инсталлятор упаковывает их вместе, создаёт ярлык и корректно удаляется.

Артефакты `dist/`, `build/` и `release/` локальные и в Git не добавляются.

## Первый выпуск

1. Установите [Inno Setup 6](https://jrsoftware.org/isinfo.php). Это бесплатный компилятор Windows-инсталляторов.
2. Откройте файл `VERSION` в корне проекта. Для первого выпуска установлено `0.1.0-beta.1`. Перед каждым следующим выпуском увеличивайте версию, например `0.1.0-beta.2`.
3. Запустите `Собрать приложение.bat`. После успеха появится `dist\Lingo\Lingo.exe`.
4. Локально откройте `dist\Lingo\Lingo.exe`, войдите/зарегистрируйтесь и проверьте: перевод, Alt+Z, субтитры, документы, выход и повторный вход.
5. Запустите `Собрать установщик beta.bat`. Результат: `release\Lingo-Setup-<версия>.exe`. В окне будет выведен SHA-256.
6. Проверьте установщик в чистом профиле Windows или на отдельной тестовой машине: установка, запуск, создание ярлыка, удаление и повторная установка. Не публикуйте сборку до этой проверки.
7. Создайте GitHub Release с тегом, совпадающим с версией, например `v0.1.0-beta.1`, и загрузите туда `Lingo-Setup-0.1.0-beta.1.exe`. Добавьте в описание версию, дату, список изменений и SHA-256.
8. Возьмите прямую ссылку на прикреплённый asset релиза. Она имеет вид:

```text
https://github.com/<ваш-аккаунт>/<репозиторий>/releases/download/v0.1.0-beta.1/Lingo-Setup-0.1.0-beta.1.exe
```

9. Передайте эту ссылку агенту сайта. Он должен поставить её в `href` кнопки скачивания и убрать `disabled` / надпись «Скоро» только после того, как релиз опубликован.

Не храните `.exe` в Git-репозитории сайта и не подменяйте ссылку на `Lingo.exe`.

## Связь сайта и приложения

Сайт и Windows-клиент используют один Firebase-проект: **`lingo-production-da31c`**. Один и тот же пользователь может создать аккаунт на сайте и войти в приложение, или наоборот. В beta нет оплат, trial-ограничений, Cloud Functions и SMTP: подтверждённый Firebase email получает полный бесплатный доступ.

В Firebase Console настройте:

- Authentication → Sign-in method: включите **Email/Password** и **Google**;
- Authentication → Settings → Authorized domains: добавьте `lingo-app.ru` и `www.lingo-app.ru`;
- Google provider: укажите public support email и адрес сайта;
- Email templates: оставьте штатный Firebase action URL, если Console временно отклоняет Custom action URL. Сайт передаёт `https://lingo-app.ru/login?verified=1` как continue URL, поэтому после стандартного подтверждения пользователь возвращается в Lingo. Страница `https://lingo-app.ru/auth/action` уже подготовлена для будущей настройки custom handler;
- Firestore: создайте базу в Production mode и один раз примените только rules: `firebase deploy --only firestore:rules --project lingo-production-da31c` из папки `server`.

В сайт нельзя добавлять service-account JSON, Firebase Admin secret или любые SMTP-пароли. Firebase Web config с `apiKey` является публичной конфигурацией клиента; безопасность обеспечивается Firebase Auth, Authorized Domains и Firestore Rules.

Полная инструкция по Firebase: [BETA_LAUNCH_RU.md](BETA_LAUNCH_RU.md).
