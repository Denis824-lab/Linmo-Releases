# ТЗ для агента сайта lingo-app.ru

Скопируйте текст ниже в задачу агенту, который поддерживает сайт.

---

Нужно реализовать production-ready регистрацию и вход на сайте **lingo-app.ru** для Windows-приложения Lingo Beta. Не меняй дизайн лендинга без необходимости: добавь аккуратные пункты «Войти» / «Создать аккаунт» в header и адаптивную auth-страницу/модальное окно в текущем тёмном premium-стиле.

## Обязательная архитектура

1. Используй **Firebase Web SDK modular v10+** с существующим Firebase-проектом `lingo-production-da31c`. Не создавай новый Firebase-проект, не используй Firebase Cloud Functions, Blaze plan, SMTP/Brevo/Gmail и не добавляй service-account JSON в frontend или репозиторий сайта.
2. Конфигурацию Firebase (`apiKey`, `authDomain`, `projectId`, `appId` и т. п.) владелец возьмёт в Firebase Console → Project settings → Your apps → Web app. Это публичная клиентская конфигурация, её допустимо хранить в frontend env-переменных. Не путай её с секретом сервисного аккаунта.
3. Реализуй Email/Password через Firebase Auth:
   - регистрация: `createUserWithEmailAndPassword` → `sendEmailVerification`;
   - вход: `signInWithEmailAndPassword`;
   - восстановление: `sendPasswordResetEmail`;
   - после входа обновляй `user.reload()` и не давай доступ к приватному профилю, пока `emailVerified === false`;
   - блок неподтверждённого аккаунта должен иметь кнопку повторной отправки verification link и нейтральные понятные ошибки (не раскрывай лишних данных о чужих аккаунтах).
4. Реализуй Google OAuth через `GoogleAuthProvider` + `signInWithPopup` (с fallback на `signInWithRedirect` для браузеров, где popup заблокирован). Для Google отдельный email-код не нужен: Google уже подтверждает владение адресом.
5. Создай страницу `https://lingo-app.ru/auth/action` (или эквивалент маршрута) для будущего Firebase custom email handler: она должна читать `mode`, `oobCode`, `continueUrl`, `lang`; вызывать `applyActionCode` для `mode=verifyEmail` и `verifyPasswordResetCode` + `confirmPasswordReset` для `mode=resetPassword`. Но beta не должна зависеть от этой страницы: Firebase может временно отклонять изменение **Customize action URL** в консоли. Пока URL не удаётся сохранить, используй штатный Firebase action handler (`...firebaseapp.com/__/auth/action`) и при отправке с сайта передавай безопасный `actionCodeSettings.url = 'https://lingo-app.ru/login?verified=1'` как continue URL. После успешного действия Firebase вернёт пользователя на страницу входа, которая должна показать сообщение о подтверждении. Не используй `handleCodeInApp` для обычного web-flow.
6. В Firebase Console будут включены Email/Password и Google, а в Authorized domains добавлены `lingo-app.ru` и `www.lingo-app.ru`. Используй только этот домен в redirect/action URL.

## UX и тексты

- RU в приоритете, при наличии EN — все новые строки должны быть синхронны.
- Формы: email, пароль, показать/скрыть пароль, валидация, loading states, защита от двойной отправки, ссылки «Забыли пароль?» и «Уже есть аккаунт? Войти».
- После регистрации показать экран «Проверьте почту» с email пользователя и кнопкой «Отправить ссылку ещё раз» с cooldown 60 секунд.
- Не обещать «код на email»: в beta используется штатная Firebase ссылка подтверждения/восстановления. Бренд письма настраивается владельцем в Firebase Console → Authentication → Templates.
- Состояния сети/ошибок: «Не удалось подключиться. Проверьте интернет и попробуйте ещё раз», без технических stack trace.
- После verified sign-in сохрани сессию Firebase (`browserLocalPersistence`) и покажи в header аватар/имя Google или email, меню «Профиль» и «Выйти» (`signOut`).

## Кнопка скачивания

Сейчас кнопка «Скачать Beta для Windows» помечена «Скоро». Сделай её обычной ссылкой на asset GitHub Release только после передачи владельцем URL вида:

`https://github.com/<owner>/<repo>/releases/download/v0.1.0-beta.1/Lingo-Setup-0.1.0-beta.1.exe`

У ссылки должны быть `download` и понятный текст «Скачать для Windows». Не загружай `.exe` в репозиторий сайта. До появления URL оставь честное состояние «Скоро» без битой ссылки. Рядом можно показывать текущую версию и SHA-256, когда владелец их передаст.

## Результат

Передай владельцу список изменённых файлов, production env variables, точный URL callback/action page и короткую инструкцию, где в Firebase Console включить providers / Authorized domains / templates. Не делай Firebase deploy: на Spark beta публикуются только Firestore rules из desktop-репозитория.

---

## Что владелец должен передать агенту после первого installer-релиза

1. Прямую ссылку на asset GitHub Release.
2. Номер версии из `VERSION`.
3. SHA-256, который показывает `Собрать установщик beta.bat`.
4. Firebase Web config из зарегистрированного Web app (если он ещё не внесён в env сайта).

Подробнее о релизе: [BETA_RELEASE_PUBLISH_RU.md](BETA_RELEASE_PUBLISH_RU.md).
