const functions = require("firebase-functions");
const admin = require("firebase-admin");
const crypto = require("crypto");

admin.initializeApp();

const db = admin.firestore();

const MASTER_SECRET = process.env.MASTER_SECRET || "change-me-in-production";

// ---- License Management ----

exports.issueLicense = functions.https.onCall(async (data, context) => {
  if (!context.auth) {
    throw new functions.https.HttpsError("unauthenticated", "Must be logged in");
  }

  const uid = context.auth.uid;
  const { type, expires_at } = data;

  if (!["trial", "paid", "lifetime"].includes(type)) {
    throw new functions.https.HttpsError("invalid-argument", "Invalid license type");
  }

  const hwid = data.hwid || "";
  if (hwid) {
    const hwidDoc = await db.collection("hwids").doc(hwid).get();
    if (hwidDoc.exists && hwidDoc.data().uid !== uid) {
      throw new functions.https.HttpsError(
        "already-exists",
        "This device is already registered to another account"
      );
    }
    await db.collection("hwids").doc(hwid).set({ uid, createdAt: admin.firestore.FieldValue.serverTimestamp() });
  }

  const license = {
    uid,
    type,
    hwid,
    expires_at: expires_at || 0,
    issued_at: admin.firestore.FieldValue.serverTimestamp(),
    sig: "",
  };

  license.sig = signLicense(license);

  await db.collection("licenses").doc(uid).set(license);

  return { success: true, license };
});

exports.validateLicense = functions.https.onCall(async (data, context) => {
  if (!context.auth) {
    throw new functions.https.HttpsError("unauthenticated", "Must be logged in");
  }

  const uid = context.auth.uid;
  const licDoc = await db.collection("licenses").doc(uid).get();

  if (!licDoc.exists) {
    return { valid: false, reason: "no_license" };
  }

  const lic = licDoc.data();

  if (lic.type === "lifetime") {
    return { valid: true, license: lic };
  }

  if (lic.expires_at > 0 && Date.now() > lic.expires_at * 1000) {
    return { valid: false, reason: "expired", license: lic };
  }

  if (!verifyLicense(lic)) {
    return { valid: false, reason: "invalid_signature" };
  }

  return { valid: true, license: lic };
});

// ---- Master Key ----

exports.redeemMasterKey = functions.https.onCall(async (data, context) => {
  if (!context.auth) {
    throw new functions.https.HttpsError("unauthenticated", "Must be logged in");
  }

  const uid = context.auth.uid;
  const { code } = data;

  if (!code || !code.startsWith("LINGO-")) {
    throw new functions.https.HttpsError("invalid-argument", "Invalid master key format");
  }

  const parts = code.split("-");
  if (parts.length !== 5) {
    throw new functions.https.HttpsError("invalid-argument", "Invalid master key format");
  }

  const payload = parts.slice(1).join("-");
  const expected = generateHMAC(payload);

  if (code !== expected) {
    throw new functions.https.HttpsError("invalid-argument", "Invalid master key");
  }

  const hwid = data.hwid || "";
  const expires_at = Math.floor(Date.now() / 1000) + 365 * 24 * 60 * 60;

  const license = {
    uid,
    type: "paid",
    hwid,
    expires_at,
    issued_at: admin.firestore.FieldValue.serverTimestamp(),
    sig: "",
    master_key: true,
  };

  license.sig = signLicense(license);

  await db.collection("licenses").doc(uid).set(license);

  if (hwid) {
    await db.collection("hwids").doc(hwid).set({ uid, createdAt: admin.firestore.FieldValue.serverTimestamp() });
  }

  return { success: true, license };
});

// ---- Payment Webhooks ----

exports.yukassaWebhook = functions.https.onRequest(async (req, res) => {
  if (req.method !== "POST") {
    res.status(405).send("Method not allowed");
    return;
  }

  const { event, object } = req.body;

  if (event === "payment.succeeded") {
    const metadata = object.metadata || {};
    const uid = metadata.uid;
    const plan = metadata.plan || "monthly";

    if (uid) {
      const expires_at = Math.floor(Date.now() / 1000) + 30 * 24 * 60 * 60;

      const license = {
        uid,
        type: "paid",
        hwid: metadata.hwid || "",
        expires_at,
        issued_at: admin.firestore.FieldValue.serverTimestamp(),
        sig: "",
      };

      license.sig = signLicense(license);
      await db.collection("licenses").doc(uid).set(license);
    }
  }

  res.status(200).send("OK");
});

exports.stripeWebhook = functions.https.onRequest(async (req, res) => {
  if (req.method !== "POST") {
    res.status(405).send("Method not allowed");
    return;
  }

  const stripe = require("stripe")(process.env.STRIPE_SECRET_KEY);
  const sig = req.headers["stripe-signature"];
  const endpointSecret = process.env.STRIPE_WEBHOOK_SECRET;

  let event;
  try {
    event = stripe.webhooks.constructEvent(req.rawBody, sig, endpointSecret);
  } catch (err) {
    res.status(400).send(`Webhook Error: ${err.message}`);
    return;
  }

  if (event.type === "checkout.session.completed") {
    const session = event.data.object;
    const uid = session.metadata.uid;

    if (uid) {
      const expires_at = Math.floor(Date.now() / 1000) + 30 * 24 * 60 * 60;

      const license = {
        uid,
        type: "paid",
        hwid: session.metadata.hwid || "",
        expires_at,
        issued_at: admin.firestore.FieldValue.serverTimestamp(),
        sig: "",
      };

      license.sig = signLicense(license);
      await db.collection("licenses").doc(uid).set(license);
    }
  }

  res.status(200).send("OK");
});

// ---- Helpers ----

function signLicense(license) {
  const data = `${license.uid}:${license.type}:${license.expires_at}`;
  return crypto.createHmac("sha256", MASTER_SECRET).update(data).digest("hex");
}

function verifyLicense(license) {
  const expected = signLicense(license);
  return license.sig === expected;
}

function generateHMAC(payload) {
  const hmac = crypto.createHmac("sha256", MASTER_SECRET).update(payload).digest("hex");
  const short = hmac.substring(0, 16).toUpperCase();
  const parts = [];
  for (let i = 0; i < 16; i += 4) {
    parts.push(short.substring(i, i + 4));
  }
  return `LINGO-${parts.join("-")}`;
}
