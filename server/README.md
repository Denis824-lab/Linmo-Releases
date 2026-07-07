# Lingo Server (Firebase)

## Setup
1. Create Firebase project `lingo-app` (console.firebase.google.com).
2. Auth → Sign-in method: включить Email/Password, Google, Facebook, Apple.
3. Firestore Database → Create (test mode, ближайшая локация).
4. Deploy Cloud Functions:
   ```bash
   cd server/functions && npm install
   firebase deploy --only functions
   ```
5. Env vars:
   ```bash
   firebase functions:config:set master.secret="..." stripe.secret_key="sk_..." stripe.webhook_secret="whsec_..."
   ```

## Payments
- **ЮKassa (РФ):** регистрация на yookassa.ru, webhook `https://us-central1-lingo-app.cloudfunctions.net/yukassaWebhook`.
- **Stripe (междунар.):** ключи на stripe.com, webhook `…/stripeWebhook`. Тест: `stripe listen --forward-to …/stripeWebhook`.

## Firestore Rules
```javascript
rules_version = '2';
service cloud.firestore {
  match /databases/{database}/documents {
    match /users/{userId}/{document=**} {
      allow read, write: if request.auth != null && request.auth.uid == userId;
    }
    match /hwids/{hwid} {
      allow read: if request.auth != null;
      allow write: if request.auth != null && !resource.data.exists();
    }
  }
}
```

Functions shell: `firebase functions:shell`.
