# Lingo Firebase Spark beta

`server/firebase.json` intentionally deploys **only Firestore Rules**.
Firebase Functions are not part of the beta architecture: they require Blaze
and must not be deployed, configured or called by the desktop client.

Deploy the rules with the Firebase **Project ID** (not the display name):

```powershell
firebase deploy --only firestore:rules --project lingo-production-da31c
```

The `functions/` folder is retained solely as historical reference for the
future entitlement design. Do not run `npm install` there and do not deploy it
for beta. The commercial backend will instead be an independent Docker service
on the owner's VPS; see `docs/BETA_LAUNCH_RU.md`.
