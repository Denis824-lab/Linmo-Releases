"use strict";

// Trusted entitlement service. Desktop clients never choose a license type or
// expiration; they may only claim their own verified-email trial.
const functions = require("firebase-functions");
const admin = require("firebase-admin");
const crypto = require("crypto");
const nodemailer = require("nodemailer");
admin.initializeApp();
const db = admin.firestore();
const TRIAL_DAYS = 90;
const MAX_DEVICES = 2;
const EMAIL_CODE_TTL_SECONDS = 10 * 60;
const EMAIL_CODE_MAX_ATTEMPTS = 5;

function configValue(environmentName, path) {
  if (process.env[environmentName]) return process.env[environmentName];
  // Firebase Runtime Config remains supported by the v1 callable functions
  // used in this project; environment variables take precedence for CI/Cloud.
  let value = typeof functions.config === "function" ? functions.config() : {};
  for (const part of path.split(".")) value = value && value[part];
  return value || "";
}
function betaMode() { return String(configValue("LINGO_BETA_MODE", "beta.mode")).toLowerCase() === "true"; }
function secret() {
  const value = configValue("MASTER_SECRET", "master.secret");
  if (!value) throw new functions.https.HttpsError("failed-precondition", "Signing secret is not configured");
  return value;
}
function signLicense(lic) {
  return crypto.createHmac("sha256", secret()).update(`${lic.uid}:${lic.type}:${lic.expires_at}:${lic.hwid || ""}`).digest("hex");
}
function publicLicense(lic) {
  return { uid: lic.uid, type: lic.type, hwid: lic.hwid || "", expires_at: lic.expires_at || 0, sig: lic.sig || "", device_slots: lic.device_slots || 0 };
}
function requireVerifiedUser(context) {
  if (!context.auth) throw new functions.https.HttpsError("unauthenticated", "Sign in is required");
  if (!context.auth.token.email_verified) throw new functions.https.HttpsError("failed-precondition", "Verify email before claiming a trial");
  return context.auth.uid;
}
function hwidFrom(data) {
  const hwid = String((data || {}).hwid || "").toLowerCase();
  if (!/^[a-f0-9]{64}$/.test(hwid)) throw new functions.https.HttpsError("invalid-argument", "Invalid device fingerprint");
  return hwid;
}

function emailCodeSecret() {
  return configValue("EMAIL_CODE_SECRET", "email.code_secret") || secret();
}
function configInt(environmentName, path, fallback) {
  const value = Number(configValue(environmentName, path));
  return Number.isInteger(value) && value > 0 ? value : fallback;
}
function emailPolicy() {
  return {
    dailyCap: configInt("EMAIL_DAILY_CAP", "email.daily_cap", 120),
    recipientCap: configInt("EMAIL_RECIPIENT_CAP", "email.recipient_cap", 2),
    deviceCap: configInt("EMAIL_DEVICE_CAP", "email.device_cap", 3),
    userCap: configInt("EMAIL_USER_CAP", "email.user_cap", 3),
    cooldownSeconds: configInt("EMAIL_COOLDOWN_SECONDS", "email.cooldown_seconds", 10 * 60),
  };
}
function codeDigest(uid, code) {
  return crypto.createHmac("sha256", emailCodeSecret()).update(`${uid}:${code}`).digest("hex");
}
function tokenDigest(uid, token) {
  return crypto.createHmac("sha256", emailCodeSecret()).update(`device:${uid}:${token}`).digest("hex");
}
function safeDevice(data) {
  const deviceId = String((data || {}).device_id || "");
  const deviceToken = String((data || {}).device_token || "");
  const fingerprint = String((data || {}).fingerprint || "").toLowerCase();
  if (!/^[a-f0-9]{24,64}$/i.test(deviceId) || deviceToken.length < 32 || deviceToken.length > 256 || !/^[a-f0-9]{64}$/.test(fingerprint)) {
    throw new functions.https.HttpsError("invalid-argument", "Invalid device identity");
  }
  return { deviceId, deviceToken, fingerprint };
}
function hashId(value) { return crypto.createHash("sha256").update(value).digest("hex"); }
function utcDay(now) { return new Date(now * 1000).toISOString().slice(0, 10); }
function countForDay(data, day) { return data && data.day === day ? Number(data.count || 0) : 0; }
function lastSent(data) { return Number((data && data.last_sent) || 0); }
function rateError() { return new functions.https.HttpsError("resource-exhausted", "Try again later"); }

async function reserveEmail(uid, email, deviceId, purpose, device) {
  const now = Math.floor(Date.now() / 1000);
  const day = utcDay(now);
  const policy = emailPolicy();
  const budgetRef = db.collection("email_budget").doc(day);
  const recipientRef = db.collection("email_rate_recipients").doc(hashId(email.trim().toLowerCase()));
  const deviceRef = db.collection("email_rate_devices").doc(hashId(`${uid}:${deviceId}`));
  const userRef = db.collection("email_rate_users").doc(uid);
  const codeRef = db.collection("email_codes").doc(uid);
  const code = String(crypto.randomInt(100000, 1000000));
  await db.runTransaction(async (tx) => {
    const [budget, recipient, deviceRate, userRate] = await Promise.all([tx.get(budgetRef), tx.get(recipientRef), tx.get(deviceRef), tx.get(userRef)]);
    if (Number((budget.data() || {}).count || 0) >= policy.dailyCap ||
      countForDay(recipient.data(), day) >= policy.recipientCap ||
      countForDay(deviceRate.data(), day) >= policy.deviceCap ||
      countForDay(userRate.data(), day) >= policy.userCap ||
      now - Math.max(lastSent(recipient.data()), lastSent(deviceRate.data()), lastSent(userRate.data())) < policy.cooldownSeconds) {
      throw rateError();
    }
    const increment = (ref, snapshot) => tx.set(ref, { day, count: countForDay(snapshot.data(), day) + 1, last_sent: now }, { merge: true });
    tx.set(budgetRef, { count: Number((budget.data() || {}).count || 0) + 1, updated_at: admin.firestore.FieldValue.serverTimestamp() }, { merge: true });
    increment(recipientRef, recipient); increment(deviceRef, deviceRate); increment(userRef, userRate);
    tx.set(codeRef, {
      digest: codeDigest(uid, code), purpose, attempts: 0, sent_at: now, expires_at: now + EMAIL_CODE_TTL_SECONDS,
      device_id: device.deviceId, device_token_digest: tokenDigest(uid, device.deviceToken), fingerprint: device.fingerprint,
      rate_refs: { day, recipient: recipientRef.id, device: deviceRef.id },
    });
  });
  return { code, now };
}

async function releaseEmailReservation(uid, codeData) {
  if (!codeData || !codeData.rate_refs) return;
  const { day, recipient, device } = codeData.rate_refs;
  const budgetRef = db.collection("email_budget").doc(day);
  const recipientRef = db.collection("email_rate_recipients").doc(recipient);
  const deviceRef = db.collection("email_rate_devices").doc(device);
  const userRef = db.collection("email_rate_users").doc(uid);
  await db.runTransaction(async (tx) => {
    const snapshots = await Promise.all([tx.get(budgetRef), tx.get(recipientRef), tx.get(deviceRef), tx.get(userRef)]);
    [budgetRef, recipientRef, deviceRef, userRef].forEach((ref, index) => {
      const current = snapshots[index].data() || {};
      if (index === 0 || current.day === day) tx.set(ref, { count: Math.max(0, Number(current.count || 0) - 1) }, { merge: true });
    });
  });
}

async function trustedDevice(uid, device) {
  const snapshot = await db.collection("trusted_login_devices").doc(uid).collection("devices").doc(device.deviceId).get();
  if (!snapshot.exists) return false;
  const stored = snapshot.data();
  const expected = tokenDigest(uid, device.deviceToken);
  return stored.fingerprint === device.fingerprint && typeof stored.token_digest === "string" &&
    crypto.timingSafeEqual(Buffer.from(stored.token_digest, "hex"), Buffer.from(expected, "hex"));
}
function smtpTransport() {
  const SMTP_HOST = configValue("SMTP_HOST", "smtp.host");
  const SMTP_PORT = configValue("SMTP_PORT", "smtp.port");
  const SMTP_USER = configValue("SMTP_USER", "smtp.user");
  const SMTP_PASS = configValue("SMTP_PASS", "smtp.pass");
  const SMTP_FROM = configValue("SMTP_FROM", "smtp.from");
  if (!SMTP_HOST || !SMTP_PORT || !SMTP_USER || !SMTP_PASS || !SMTP_FROM) {
    throw new functions.https.HttpsError("failed-precondition", "Transactional email is not configured");
  }
  return nodemailer.createTransport({ host: SMTP_HOST, port: Number(SMTP_PORT), secure: Number(SMTP_PORT) === 465, auth: { user: SMTP_USER, pass: SMTP_PASS } });
}
async function sendAccessCode(email, code, purpose) {
  const login = purpose === "login";
  const subject = login ? "Lingo — код для входа" : "Lingo — подтвердите email";
  const title = login ? "Подтвердите вход" : "Подтвердите ваш email";
  const description = login ? "Мы получили попытку входа в ваш аккаунт Lingo." : "Спасибо за регистрацию в Lingo. Подтвердите адрес, чтобы активировать аккаунт.";
  const html = `<!doctype html><html><body style="margin:0;background:#07101f;font-family:Segoe UI,Arial,sans-serif;color:#eef4ff"><table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:40px 16px"><table width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#101d34;border:1px solid #263a5f;border-radius:20px"><tr><td style="padding:38px"><div style="font-size:25px;font-weight:800;color:#ffffff">Lingo</div><div style="height:1px;background:#263a5f;margin:24px 0"></div><h1 style="margin:0 0 12px;font-size:24px;color:#fff">${title}</h1><p style="margin:0;color:#b8c6dd;font-size:15px;line-height:1.55">${description}</p><div style="margin:28px 0;padding:18px;background:#081426;border-radius:14px;text-align:center;letter-spacing:9px;font-size:32px;font-weight:800;color:#82b1ff">${code}</div><p style="margin:0;color:#8da0bd;font-size:13px;line-height:1.55">Код действует 10 минут и может быть использован только один раз. Не сообщайте его никому, включая сотрудников Lingo.</p></td></tr></table><p style="color:#6f829f;font-size:12px;margin-top:18px">Если это были не вы, просто проигнорируйте письмо.</p></td></tr></table></body></html>`;
  await smtpTransport().sendMail({ from: configValue("SMTP_FROM", "smtp.from"), to: email, subject, text: `${title}\n\nВаш код: ${code}\n\nКод действует 10 минут. Никому его не сообщайте.`, html });
}

exports.requestEmailCode = functions.https.onCall(async (data, context) => {
  if (!context.auth || !context.auth.token.email) throw new functions.https.HttpsError("unauthenticated", "Sign in is required");
  const purpose = String((data || {}).purpose || "");
  if (!new Set(["registration", "login"]).has(purpose)) throw new functions.https.HttpsError("invalid-argument", "Invalid verification purpose");
  const uid = context.auth.uid;
  const device = safeDevice(data);
  if (purpose === "login" && await trustedDevice(uid, device)) {
    return { success: true, trusted: true, retry_after: 0 };
  }
  const ref = db.collection("email_codes").doc(uid);
  const reservation = await reserveEmail(uid, context.auth.token.email, device.deviceId, purpose, device);
  try {
    await sendAccessCode(context.auth.token.email, reservation.code, purpose);
  } catch (error) {
    const failed = await ref.get();
    await releaseEmailReservation(uid, failed.exists ? failed.data() : null);
    await ref.delete();
    if (error instanceof functions.https.HttpsError) throw error;
    console.error("Transactional email delivery failed", error);
    throw new functions.https.HttpsError("internal", "Could not deliver email code");
  }
  return { success: true, trusted: false, expires_in: EMAIL_CODE_TTL_SECONDS, retry_after: emailPolicy().cooldownSeconds };
});

exports.verifyEmailCode = functions.https.onCall(async (data, context) => {
  if (!context.auth) throw new functions.https.HttpsError("unauthenticated", "Sign in is required");
  const code = String((data || {}).code || "");
  const purpose = String((data || {}).purpose || "");
  if (!/^\d{6}$/.test(code) || !new Set(["registration", "login"]).has(purpose)) throw new functions.https.HttpsError("invalid-argument", "Invalid verification code");
  const uid = context.auth.uid;
  const device = safeDevice(data);
  const ref = db.collection("email_codes").doc(uid);
  const now = Math.floor(Date.now() / 1000);
  const verification = await db.runTransaction(async (tx) => {
    const snapshot = await tx.get(ref);
    if (!snapshot.exists) return "missing";
    const stored = snapshot.data();
    if (stored.purpose !== purpose || stored.device_id !== device.deviceId || stored.device_token_digest !== tokenDigest(uid, device.deviceToken) || stored.fingerprint !== device.fingerprint || now > Number(stored.expires_at) || Number(stored.attempts) >= EMAIL_CODE_MAX_ATTEMPTS) {
      tx.delete(ref);
      return "expired";
    }
    if (!crypto.timingSafeEqual(Buffer.from(stored.digest, "hex"), Buffer.from(codeDigest(uid, code), "hex"))) {
      tx.update(ref, { attempts: Number(stored.attempts || 0) + 1 });
      return "incorrect";
    }
    tx.delete(ref);
    return "verified";
  });
  if (verification === "missing") throw new functions.https.HttpsError("not-found", "Verification code not found");
  if (verification === "expired") throw new functions.https.HttpsError("failed-precondition", "Verification code expired");
  if (verification !== "verified") throw new functions.https.HttpsError("permission-denied", "Incorrect verification code");
  await db.collection("trusted_login_devices").doc(uid).collection("devices").doc(device.deviceId).set({
    token_digest: tokenDigest(uid, device.deviceToken), fingerprint: device.fingerprint,
    verified_at: admin.firestore.FieldValue.serverTimestamp(), last_seen: admin.firestore.FieldValue.serverTimestamp(),
  }, { merge: true });
  // The successful code proves control of this Firebase account's email.
  await admin.auth().updateUser(uid, { emailVerified: true });
  return { success: true };
});

exports.betaAccess = functions.https.onCall(async (data, context) => {
  const uid = requireVerifiedUser(context);
  const hwid = hwidFrom(data);
  if (!betaMode()) throw new functions.https.HttpsError("failed-precondition", "Beta access is closed");
  // Enrollment is retained for support/communications only. Crucially it does
  // not write licenses, trial_devices or device slots, so the official 90-day
  // trial remains untouched when beta mode is switched off.
  await db.collection("beta_enrollments").doc(uid).set({
    uid, last_hwid: hwid, first_seen: admin.firestore.FieldValue.serverTimestamp(),
    last_seen: admin.firestore.FieldValue.serverTimestamp(),
  }, { merge: true });
  return { success: true, license: { uid, type: "beta", hwid, expires_at: 0, device_slots: 0 } };
});

exports.claimTrial = functions.https.onCall(async (data, context) => {
  const uid = requireVerifiedUser(context);
  const hwid = hwidFrom(data);
  const licenseRef = db.collection("licenses").doc(uid);
  const deviceRef = db.collection("devices").doc(hwid);
  const trialRef = db.collection("trial_devices").doc(hwid);
  const license = await db.runTransaction(async (tx) => {
    const [current, device, usedTrial] = await Promise.all([tx.get(licenseRef), tx.get(deviceRef), tx.get(trialRef)]);
    if (usedTrial.exists && usedTrial.data().uid !== uid) throw new functions.https.HttpsError("already-exists", "This device already used a trial");
    if (device.exists && device.data().uid !== uid) throw new functions.https.HttpsError("already-exists", "This device belongs to another account");
    if (current.exists) {
      const existing = current.data();
      const devices = Array.isArray(existing.devices) ? existing.devices : [];
      if (!devices.includes(hwid) && devices.length >= MAX_DEVICES) throw new functions.https.HttpsError("resource-exhausted", "Device limit reached");
      if (!devices.includes(hwid)) devices.push(hwid);
      existing.devices = devices; existing.device_slots = devices.length; existing.hwid = hwid; existing.sig = signLicense(existing);
      tx.set(licenseRef, existing, { merge: true });
      tx.set(deviceRef, { uid, updatedAt: admin.firestore.FieldValue.serverTimestamp() }, { merge: true });
      return existing;
    }
    const issued = { uid, type: "trial", hwid, devices: [hwid], device_slots: 1, expires_at: Math.floor(Date.now() / 1000) + TRIAL_DAYS * 86400, issued_at: admin.firestore.FieldValue.serverTimestamp() };
    issued.sig = signLicense(issued);
    tx.set(licenseRef, issued);
    tx.set(deviceRef, { uid, createdAt: admin.firestore.FieldValue.serverTimestamp() });
    tx.set(trialRef, { uid, createdAt: admin.firestore.FieldValue.serverTimestamp() });
    return issued;
  });
  return { success: true, license: publicLicense(license) };
});

exports.validateEntitlement = functions.https.onCall(async (data, context) => {
  const uid = requireVerifiedUser(context);
  const hwid = hwidFrom(data);
  const snapshot = await db.collection("licenses").doc(uid).get();
  if (!snapshot.exists) return { valid: false, reason: "no_license" };
  const license = snapshot.data();
  const devices = Array.isArray(license.devices) ? license.devices : [];
  if (!devices.includes(hwid)) return { valid: false, reason: "device_not_registered" };
  if (license.type !== "lifetime" && license.expires_at > 0 && Date.now() > license.expires_at * 1000) return { valid: false, reason: "expired" };
  return { valid: true, license: publicLicense(license) };
});

exports.redeemMasterKey = functions.https.onCall(async (data, context) => {
  const uid = requireVerifiedUser(context);
  const hwid = hwidFrom(data);
  const code = String((data || {}).code || "").trim().toUpperCase();
  if (!/^LINGO-(?:[A-Z0-9]{4}-){3}[A-Z0-9]{4}$/.test(code)) throw new functions.https.HttpsError("invalid-argument", "Invalid activation code");
  // Store only SHA-256(code) documents in master_keys, optionally with an
  // expires_at timestamp. A transaction makes every activation code one-use.
  const codeRef = db.collection("master_keys").doc(crypto.createHash("sha256").update(code).digest("hex"));
  const licenseRef = db.collection("licenses").doc(uid);
  const license = await db.runTransaction(async (tx) => {
    const key = await tx.get(codeRef);
    if (!key.exists || key.data().redeemed_by || (key.data().expires_at && key.data().expires_at < Math.floor(Date.now() / 1000))) {
      throw new functions.https.HttpsError("not-found", "Activation code is invalid or already used");
    }
    const current = await tx.get(licenseRef);
    const devices = current.exists && Array.isArray(current.data().devices) ? current.data().devices : [hwid];
    if (!devices.includes(hwid) && devices.length >= MAX_DEVICES) throw new functions.https.HttpsError("resource-exhausted", "Device limit reached");
    if (!devices.includes(hwid)) devices.push(hwid);
    const issued = { uid, type: "paid", hwid, devices, device_slots: devices.length, expires_at: Math.floor(Date.now() / 1000) + 365 * 86400, updated_at: admin.firestore.FieldValue.serverTimestamp() };
    issued.sig = signLicense(issued);
    tx.set(licenseRef, issued, { merge: true });
    tx.update(codeRef, { redeemed_by: uid, redeemed_at: admin.firestore.FieldValue.serverTimestamp() });
    return issued;
  });
  return { success: true, license: publicLicense(license) };
});

async function issuePaidLicense(uid, expiresAt, payment) {
  if (!uid) throw new Error("Missing payment account uid");
  const ref = db.collection("licenses").doc(uid);
  const current = await ref.get();
  const devices = current.exists && Array.isArray(current.data().devices) ? current.data().devices : [];
  const license = { uid, type: "paid", hwid: devices[0] || "", devices, device_slots: devices.length, expires_at: expiresAt, updated_at: admin.firestore.FieldValue.serverTimestamp() };
  license.sig = signLicense(license);
  await ref.set({ ...license, payment }, { merge: true });
}

exports.stripeWebhook = functions.https.onRequest(async (req, res) => {
  const stripeKey = configValue("STRIPE_SECRET_KEY", "stripe.secret_key");
  const stripeWebhookSecret = configValue("STRIPE_WEBHOOK_SECRET", "stripe.webhook_secret");
  if (req.method !== "POST" || !stripeKey || !stripeWebhookSecret) return res.status(400).send("Webhook unavailable");
  let event;
  try { event = require("stripe")(stripeKey).webhooks.constructEvent(req.rawBody, req.headers["stripe-signature"], stripeWebhookSecret); }
  catch (_) { return res.status(400).send("Invalid webhook signature"); }
  if (event.type === "checkout.session.completed") { const s = event.data.object; await issuePaidLicense(s.metadata && s.metadata.uid, Math.floor(Date.now() / 1000) + 30 * 86400, { provider: "stripe", id: s.id }); }
  return res.status(200).send("OK");
});
