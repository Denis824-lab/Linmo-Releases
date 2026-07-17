# Lingo — запуск бесплатной beta на Firebase Spark

Эта инструкция описывает единственный поддерживаемый режим до официального
коммерческого релиза: **Firebase Spark без Firebase Functions, Blaze, Brevo и
Gmail SMTP**. Он не требует карты и не создаёт платных облачных ресурсов.

## Что работает в beta

| Сценарий | Как работает |
| --- | --- |
| Регистрация email/password | Firebase Auth создаёт единый аккаунт для сайта и Windows-клиента и присылает ссылку подтверждения email. |
| Вход email/password | Пользователь вводит пароль. Повторный email-код не нужен. |
| Google | Вход через Google OAuth без дополнительного письма. |
| Восстановление пароля | Firebase Auth присылает стандартную ссылку reset-password. |
| Доступ к функциям | После подтверждения email все функции Lingo бесплатны и без trial/подписки. |
| Cloud sync | Работает через защищённую личную область Firestore, если эта функция включена в приложении. |

> Gmail не используется для отправки писем в beta. Не храните Gmail password,
> app password, SMTP-ключ или service-account JSON в приложении, на сайте или в Git.

## 1. Настройте Firebase Console

1. Откройте Firebase Console и выберите проект **lingo-production**. Его
   фактический Project ID сейчас: `lingo-production-da31c`.
2. В **Authentication → Sign-in method** включите:
   - Email/Password;
   - Google. Для Google укажите support email и заполните consent screen.
3. В **Authentication → Settings → Authorized domains** добавьте домен сайта,
   `www`-вариант, если он используется, и `localhost` для разработки.
4. В **Firestore Database** создайте базу в режиме **Production mode**.
5. В **Project settings → General → Your apps** создайте Web App и сохраните
   `apiKey`, `authDomain` и `projectId`. Эти значения одинаковы для сайта и
   desktop-клиента. Firebase Web API key не является секретом; его защищают
   правила Firebase и разрешённые домены.
6. В **Authentication → Templates** отредактируйте шаблоны *Email address
   verification* и *Password reset*: укажите название Lingo, support email,
   русский текст и ссылку на политику конфиденциальности.

## 2. Разверните только правила Firestore

Firebase CLI принимает **Project ID**, а не отображаемое имя проекта:

```powershell
cd C:\Users\dkugu\translator-app\server
firebase login:list
firebase deploy --only firestore:rules --project lingo-production-da31c
```

Успешный beta-deploy **не должен** содержать `functions`, Cloud Build или
Artifact Registry. Если команда просит перейти на Blaze, остановитесь: значит
выполняется не команда из этой инструкции.

## 3. Настройте desktop-клиент

Скопируйте `lingo/config/secrets_example.py` в gitignored файл
`lingo/config/secrets.py` и заполните его:

```python
FIREBASE_API_KEY = "ваш Firebase Web API key"
FIREBASE_AUTH_DOMAIN = "lingo-production-da31c.firebaseapp.com"
FIREBASE_PROJECT_ID = "lingo-production-da31c"

GOOGLE_CLIENT_ID = "OAuth Client ID типа Desktop app"
APP_WEBSITE_URL = "https://ваш-домен.ru/"
APP_ENV = "beta"
RELEASE_CHANNEL = "beta"
```

Для desktop Google OAuth создайте в Google Cloud Console OAuth client типа
**Desktop app** использует PKCE. Если Google для созданного Desktop OAuth
client требует `client_secret` при обмене кода, задайте его только в
gitignored `lingo/config/secrets.py`: клиент передаст значение исключительно
в HTTPS-запросе к Google. Не коммитьте и не публикуйте этот файл.

Проверьте запуск:

```powershell
venv\Scripts\python.exe main.py
```

## 4. Подключите сайт

Сайт использует тот же Firebase Web config и стандартные методы Firebase Auth:

```javascript
import { initializeApp } from "firebase/app";
import {
  getAuth, createUserWithEmailAndPassword, signInWithEmailAndPassword,
  sendEmailVerification, sendPasswordResetEmail,
  GoogleAuthProvider, signInWithPopup
} from "firebase/auth";

const app = initializeApp({ apiKey, authDomain, projectId, appId });
const auth = getAuth(app);

await createUserWithEmailAndPassword(auth, email, password);
await sendEmailVerification(auth.currentUser);

await signInWithEmailAndPassword(auth, email, password);
await signInWithPopup(auth, new GoogleAuthProvider());
await sendPasswordResetEmail(auth, email);
```

Не добавляйте `firebase/functions`, собственный endpoint для кодов или SMTP
credentials в frontend. На странице после регистрации покажите состояние
«Откройте письмо и подтвердите email», затем обновите `currentUser`.

## 5. Обязательный smoke test

1. Зарегистрируйте новый email в Windows-клиенте: Firebase присылает ссылку,
   а приложение открывается только после подтверждения.
2. Войдите тем же email на сайте и в desktop-клиенте: повторный код не нужен.
3. Проверьте Google-вход и reset password.
4. Запустите OCR через Alt+Z, субтитры и перевод документов: beta не должна
   запрашивать trial или подписку.
5. Удалите локальные токены Lingo и снова войдите подтверждённым аккаунтом.
6. Повторите тест на чистом Windows-профиле и на сайте с разрешённого домена.

## После beta: коммерческий backend

Не включайте Firebase Functions/Blaze. Перед коммерческим релизом разверните
независимый Docker backend на российском VPS (рекомендуемая стартовая
конфигурация: 1 vCPU, 2 GB RAM, 25 GB SSD). Он будет содержать FastAPI,
PostgreSQL, серверные trial/подписки/device trust и сменяемый SMTP-провайдер.

Временный Gmail SMTP подключается **только на этом сервере**, через server
secret и с лимитом Lingo 120 email в сутки. Не подключайте его к desktop EXE.
Переход к коммерческому backend начинается отдельным решением владельца; до
него beta остаётся на Firebase Spark.

Подробный утверждённый сценарий роста и релиза находится в
[COMMERCIAL_RELEASE_RU.md](COMMERCIAL_RELEASE_RU.md).
