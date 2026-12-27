

function resolveStreamContext(stream, body = {}) {
  const key = String(stream || "").toUpperCase();

  if (STREAMS[key]) {
    return {
      streamKey: key,
      label: STREAMS[key].label,
      address: STREAMS[key].address,
      redeemScript: STREAMS[key].redeemScript || ""
    };
  }

  if (key === "CUSTOM") {
    const address = String(body?.customAddress || body?.address || "").trim();
    const redeemScript = String(body?.customRedeemScript || body?.redeemScript || "").trim();

    if (!address) throw new Error("custom address missing");

    return {
      streamKey: "CUSTOM",
      label: "Custom Multisig",
      address,
      redeemScript
    };
  }

  throw new Error("unknown stream");
}
const express = require("express");
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const os = require("os");
const { spawnSync, execFile } = require("child_process");
const HOST_CLEANUP_INFLIGHT = new Set();

const app = express();
const PORT = Number(process.env.PORT || 3000);
const DATA_DIR = path.join(__dirname, "data");

app.use(express.json({ limit: "10mb" }));
// v210: expose blockchain bootstrap tar from data/bootstrap through the same HTTPS WebUI/nginx path.
app.use("/bootstrap", express.static(path.join(DATA_DIR, "bootstrap"), { fallthrough: false, immutable: false, maxAge: 0 }));
app.use(express.static(path.join(__dirname, "public")));

const PUBLIC_BASE_URL = (process.env.BTCZ_PUBLIC_BASE_URL || "https://multisig.example.invalid").replace(/\/+$/, "");
const PUBLIC_HOST = new URL(PUBLIC_BASE_URL).hostname;
const STREAMS = {
  BP: {
    label: "BP Stream",
    address: process.env.STREAM_BP_T3 || process.env.STREAM_BP_ADDRESS || "",
    redeemScript: process.env.STREAM_BP_REDEEMSCRIPT || ""
  },
  ZF: {
    label: "ZF Stream",
    address: process.env.STREAM_ZF_T3 || process.env.STREAM_ZF_ADDRESS || "",
    redeemScript: process.env.STREAM_ZF_REDEEMSCRIPT || ""
  },
  MG: {
    label: "MG Stream",
    address: process.env.STREAM_MG_T3 || process.env.STREAM_MG_ADDRESS || "",
    redeemScript: process.env.STREAM_MG_REDEEMSCRIPT || ""
  },
  CUSTOM: {
    label: "Custom Multisig",
    address: "",
    redeemScript: ""
  }
};

function streamInfo(stream) {
  const key = String(stream || "").toUpperCase();
  const s = STREAMS[key];
  if (!s) throw new Error("unknown stream");
  return {
    label: s.label,
    address: s.address,
    redeemScript: s.redeemScript || ""
  };
}


const PENDING_MS = 10 * 60 * 1000;
const OPENORDER_MS = 7 * 24 * 60 * 60 * 1000;
const DEFAULT_FEE = 0.0001;
const DEFAULT_MAX_INPUTS = 180;
const DEFAULT_MAX_ESTIMATED_BYTES = 2621440;

function ensureDataDir() {
  if (!fs.existsSync(DATA_DIR)) fs.mkdirSync(DATA_DIR, { recursive: true });
}

function fileOf(name) {
  return path.join(DATA_DIR, name);
}

function readJson(file, fallback) {
  try {
    if (!fs.existsSync(file)) return fallback;
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return fallback;
  }
}

function writeJson(file, value) {
  fs.writeFileSync(file, JSON.stringify(value, null, 2));
}

function nowIso() {
  return new Date().toISOString();
}

function nowTs() {
  return Date.now();
}

function streamExists(stream) {
  return !!STREAMS[stream];
}

function getStreamRuntimeConfig(stream, payload = {}) {
  const base = STREAMS[stream];
  if (!base) return null;

  if (stream !== "CUSTOM") {
    return {
      stream,
      label: base.label,
      address: base.address,
      redeemScript: base.redeemScript
    };
  }

  return {
    stream,
    label: base.label,
    address: String(payload?.address || payload?.customAddress || "").trim(),
    redeemScript: String(payload?.redeemScript || payload?.customRedeemScript || "").trim()
  };
}

function zatoshiToBtcz(value) {
  return Number(value || 0) / 1e8;
}

function estimateBytes(inputCount, outputCount) {
  const base = 32;
  const perInput = 180;
  const perOutput = 60;
  return base + inputCount * perInput + outputCount * perOutput;
}

function estimateBytesMultisig(inputCount, outputCount, mode = "send") {
  const txOverhead = 32;
  const inputBytes = 320;
  const outputBytes = 34;
  const bytes = txOverhead + (Number(inputCount || 0) * inputBytes) + (Number(outputCount || 0) * outputBytes);
  return Math.max(bytes, 0);
}



function btczToZatoshi(btcz) {
  return Math.round(Number(btcz || 0) * 1e8);
}

function satsToBtcz(sats) {
  return Number((Number(sats || 0) / 1e8).toFixed(8));
}


function txRefId() {
  return crypto.randomBytes(12).toString("hex");
}

function orderFile(stream) {
  return fileOf(`${stream}-orders.json`);
}

function historyFile(stream) {
  return fileOf(`${stream}-history.json`);
}

function locksFile() {
  return fileOf("utxo-locks.json");
}

function getOrders(stream) {
  return readJson(orderFile(stream), []);
}

function setOrders(stream, orders) {
  writeJson(orderFile(stream), orders);
}

function getHistory(stream) {
  return readJson(historyFile(stream), []);
}

function pushHistory(stream, entry) {
  const items = getHistory(stream);
  items.unshift(enrichOrderWithSigningMeta(entry));
  writeJson(historyFile(stream), items);
}

function getLocks() {
  return readJson(locksFile(), {});
}

function setLocks(locks) {
  writeJson(locksFile(), locks);
}

function lockKey(txid, vout) {
  return `${txid}:${vout}`;
}

function hashHex(hex) {
  return crypto.createHash("sha256").update(String(hex || "")).digest("hex");
}

const ORDER_PIN_COOLDOWN_MS = 5 * 60 * 1000;
const ORDER_PIN_MAX_FAILS = 3;

function generateOrderPin() {
  return String(crypto.randomInt(100,1000));
}

function normalizePin(pin) {
  return String(pin || '').replace(/\D/g, '').slice(0, 3);
}

function generateOwnerToken() {
  return crypto.randomBytes(24).toString('hex');
}

const LOCKED_HEX_PLACEHOLDER = "[LOCKED - PIN REQUIRED]";

function maskSignedHexFields(clone) {
  if (!clone) return clone;
  clone.keyholder1Hex = clone.keyholder1Hex ? LOCKED_HEX_PLACEHOLDER : "";
  clone.keyholder2Hex = clone.keyholder2Hex ? LOCKED_HEX_PLACEHOLDER : "";
  clone.keyholder3Hex = clone.keyholder3Hex ? LOCKED_HEX_PLACEHOLDER : "";
  clone.finalHex = clone.finalHex ? LOCKED_HEX_PLACEHOLDER : "";
  return clone;
}

function publicOrder(order) {
  if (!order) return order;
  const clone = { ...order };
  delete clone.pin;
  delete clone.pinFails;
  delete clone.pinCooldownUntil;
  delete clone.ownerToken;
  delete clone.ownerAuthorized;
  return maskSignedHexFields(clone);
}

function ownerViewOrder(order, ownerToken, revealHex = false) {
  const safe = { ...order };

  const isOwner =
    ownerToken &&
    order.ownerToken &&
    ownerToken === order.ownerToken;

  if (isOwner) {
    safe.pin = order.pin || "";
    safe.ownerAuthorized = true;
    return safe;
  }

  delete safe.ownerToken;
  delete safe.pinFails;
  delete safe.pinCooldownUntil;
  safe.pin = "";
  safe.ownerAuthorized = false;
  return revealHex ? safe : maskSignedHexFields(safe);
}

function findOrderIndex(stream, orderId) {
  const orders = getOrders(stream);
  const index = orders.findIndex((o) => o.id === orderId);
  return { orders, index, order: index >= 0 ? orders[index] : null };
}

function verifyOrderPin(order, pin) {
  const now = nowTs();
  if (!order) return { ok: false, status: 404, error: 'order not found' };
  if (order.pinCooldownUntil && now < Number(order.pinCooldownUntil || 0)) {
    const waitMs = Number(order.pinCooldownUntil || 0) - now;
    return { ok: false, status: 429, error: `PIN locked. Try again in ${Math.ceil(waitMs / 1000)}s` };
  }

  const normalized = normalizePin(pin);
  if (!normalized) return { ok: false, status: 403, error: 'PIN required' };
  if (normalized !== String(order.pin || '')) {
    order.pinFails = Number(order.pinFails || 0) + 1;
    if (order.pinFails >= ORDER_PIN_MAX_FAILS) {
      order.pinFails = 0;
      order.pinCooldownUntil = now + ORDER_PIN_COOLDOWN_MS;
      return { ok: false, status: 429, error: 'Invalid PIN. Temporary cooldown activated.' };
    }
    return { ok: false, status: 403, error: `Invalid PIN (${order.pinFails}/${ORDER_PIN_MAX_FAILS})` };
  }

  order.pinFails = 0;
  order.pinCooldownUntil = 0;
  return { ok: true };
}

const HEALTH_GREEN_MAX = 2000000;
const HEALTH_WARN_MAX = 2500000;

function redeemRequiredSigs(redeem = "") {
  const op = (redeem || "").slice(0, 2).toLowerCase();
  const map = {
    "51": 1, "52": 2, "53": 3, "54": 4,
    "55": 5, "56": 6, "57": 7, "58": 8
  };
  return map[op] || 2;
}

function redeemTotalKeys(redeem = "") {
  const op = (redeem || "").slice(-4, -2).toLowerCase();
  const map = {
    "51": 1, "52": 2, "53": 3, "54": 4,
    "55": 5, "56": 6, "57": 7, "58": 8
  };
  return map[op] || 3;
}

function parseScriptPushes(hex) {
  const clean = String(hex || "").trim();
  const pushes = [];
  let i = 0;

  const read = (bytes) => {
    const out = clean.slice(i, i + bytes * 2);
    i += bytes * 2;
    return out;
  };

  while (i < clean.length) {
    const opcodeHex = read(1);
    if (!opcodeHex) break;
    const opcode = parseInt(opcodeHex, 16);
    if (opcode == 0) {
      pushes.push("");
      continue;
    }
    let size = 0;
    if (opcode >= 1 && opcode <= 75) {
      size = opcode;
    } else if (opcode === 0x4c) {
      size = parseInt(read(1) || '0', 16);
    } else if (opcode === 0x4d) {
      const lo = read(1) || '00';
      const hi = read(1) || '00';
      size = parseInt(hi + lo, 16);
    } else if (opcode === 0x4e) {
      const b1 = read(1) || '00';
      const b2 = read(1) || '00';
      const b3 = read(1) || '00';
      const b4 = read(1) || '00';
      size = parseInt(b4 + b3 + b2 + b1, 16);
    } else {
      continue;
    }
    pushes.push(read(size));
  }
  return pushes;
}


function getRequiredSigsFromRedeem(redeem = "") {
  const hex = String(redeem || "").toLowerCase().trim();
  if (hex.length < 2) return 0;

  const op = parseInt(hex.slice(0, 2), 16);

  if (isNaN(op) || op < 0x51 || op > 0x60) return 0;

  return op - 0x50;
}

function getTotalKeysFromRedeem(redeem = "") {
  const hex = String(redeem || "").toLowerCase().trim();
  if (hex.length < 4) return 0;

  // avant OP_CHECKMULTISIG (ae)
  if (!hex.endsWith("ae")) return 0;

  const op = parseInt(hex.slice(-4, -2), 16);

  if (isNaN(op) || op < 0x51 || op > 0x60) return 0;

  return op - 0x50;
}

function isDerSignaturePush(push) {
  const clean = String(push || '').toLowerCase();

  if (!clean || clean.length < 10) return false;

  // DER signature starts with 30
  if (!clean.startsWith('30')) return false;

  // detect common sighash types
  const sighash = clean.slice(-2);

  return [
    '01', // SIGHASH_ALL
    '81', // SIGHASH_ALL | ANYONECANPAY
    '02',
    '82',
    '03',
    '83'
  ].includes(sighash);
}


function deriveSigningMetaFromDecoded(decoded, redeemScript = '') {
  const vin = Array.isArray(decoded?.vin) ? decoded.vin : [];
  let minSigs = Infinity;
  let hasUnsignedInput = false;

  for (const input of vin) {
    const scriptHex = input?.scriptSig?.hex || '';
    if (!scriptHex) {
      hasUnsignedInput = true;
      minSigs = 0;
      continue;
    }

    const pushes = parseScriptPushes(scriptHex);
    const sigCount = pushes.filter(isDerSignaturePush).length;

    minSigs = Math.min(minSigs,sigCount);
    if (sigCount === 0) hasUnsignedInput = true;
  }

  const signedCount = Number.isFinite(minSigs) ? Math.max(0,minSigs) : 0;
  const requiredSigs = getRequiredSigsFromRedeem(redeemScript);
  const totalKeys = getTotalKeysFromRedeem(redeemScript);

  return {
    signedCount,
    requiredSigs,
    totalKeys,
    stageLabel: `${signedCount}of${totalKeys}`,
    signedLabel: `${signedCount}of${totalKeys} signed`,
    complete: signedCount >= requiredSigs,
    hasUnsignedInput
  };
}


async function analyzeHexSignatures(hex, redeemScript = '') {
  const decoded = await decodeHex(hex);
  return { decoded, ...deriveSigningMetaFromDecoded(decoded, redeemScript) };
}

function enrichOrderWithSigningMeta(order) {
  if (!order) return order;

  const signedCount = Number(order.signedCount || 0);
  const redeem = order.redeemScript || order.selectedUtxos?.[0]?.redeemScript || "";
  const requiredSigs = Number(order.requiredSigs || getRequiredSigsFromRedeem(redeem));
  const totalKeys = Number(order.totalKeys || getTotalKeysFromRedeem(redeem));
  const complete = signedCount >= requiredSigs;

  return {
    ...order,
    redeemScript: redeem,
    signedCount,
    requiredSigs,
    totalKeys,
    signedLabel: `${signedCount}of${totalKeys} signed`,
    stageLabel: `${signedCount}of${totalKeys}`,
    complete,
    completeLabel: complete ? 'complete' : 'incomplete',
    deleteLocked: signedCount >= 1,
    k1Complete: signedCount >= 1,
    k2Complete: signedCount >= Math.min(2, totalKeys),
    k3Complete: signedCount >= Math.min(3, totalKeys)
  };
}

function estimateConsolidationHealth(utxoCount) {
  const estimatedBytes = Number(utxoCount || 0) * 500;
  let state = 'green';
  if (estimatedBytes > HEALTH_WARN_MAX) state = 'red';
  else if (estimatedBytes > HEALTH_GREEN_MAX) state = 'yellow';
  const overflowBytes = Math.max(0, estimatedBytes - HEALTH_WARN_MAX);
  const consolidationRoundsNeeded = estimatedBytes <= HEALTH_GREEN_MAX ? 0 : Math.max(1, Math.ceil(estimatedBytes / HEALTH_GREEN_MAX) - 1);
  return {
    estimatedBytes,
    maxBytes: HEALTH_WARN_MAX,
    greenMaxBytes: HEALTH_GREEN_MAX,
    overflowBytes,
    state,
    percent: Math.min(100, Math.round((estimatedBytes / HEALTH_WARN_MAX) * 100)),
    consolidationRoundsNeeded
  };
}

function collectKeyholderActivity(stream) {
  const orders = getOrders(stream);
  const history = getHistory(stream);
  const all = [...orders, ...history];
  const out = {1: null, 2: null, 3: null};
  for (const item of all) {
    for (const slot of [1,2,3]) {
      const ts = item?.[`keyholder${slot}AtTs`] || item?.[`keyholder${slot}Ts`] || null;
      if (ts && (!out[slot] || ts > out[slot])) out[slot] = ts;
    }
  }
  return [1,2,3].map((slot) => ({
    slot,
    lastSignedAtTs: out[slot] || 0,
    lastSignedAt: out[slot] ? new Date(out[slot]).toISOString() : '',
    idleMs: out[slot] ? Math.max(0, Date.now() - out[slot]) : null
  }));
}

function blocksForPreset(preset) {
  const p = String(preset || "24h").toLowerCase();
  if (p === "24h") return 576;
  if (p === "3d") return 1728;
  if (p === "1w") return 4032;
  return 576;
}

function rpcEnvConfig() {
  return {
    protocol: process.env.BTCZ_RPC_PROTOCOL || process.env.RPC_PROTOCOL || 'http',
    host: process.env.BTCZ_NODE_RPC_HOST || process.env.BTCZ_RPC_HOST || process.env.RPC_HOST || 'host.docker.internal',
    port: String(process.env.BTCZ_RPC_PORT || process.env.RPC_PORT || '1979'),
    user: process.env.BTCZ_RPC_USER || process.env.RPC_USER || '',
    password: process.env.BTCZ_RPC_PASSWORD || process.env.RPC_PASSWORD || '',
  };
}

function templateRpcEnvConfig() {
  return {
    protocol: process.env.BTCZ_TEMPLATE_RPC_PROTOCOL || 'http',
    host: process.env.BTCZ_TEMPLATE_RPC_HOST || '127.0.0.1',
    port: String(process.env.BTCZ_TEMPLATE_RPC_PORT || '1979'),
    user: process.env.BTCZ_TEMPLATE_RPC_USER || '',
    password: process.env.BTCZ_TEMPLATE_RPC_PASSWORD || '',
    datadir: process.env.BTCZ_TEMPLATE_DATADIR || '/root/.bitcoinz-template',
    source: 'template-daemon'
  };
}

function normalizeTemplateDaemonStatus(daemon = {}, network = {}) {
  const d = daemon?.daemon || daemon || {};
  const running = !!(d.running || d.rpcOk);
  const blocks = Number(d.blocks || d.height || 0);
  const headers = Number(d.headers || network.currentHeight || 0);
  const percent = running && headers && blocks
    ? Number(((blocks / headers) * 100).toFixed(4))
    : null;
  return {
    ...d,
    kind: 'template-daemon',
    source: d.source || 'template-daemon',
    running,
    rpcOk: !!d.rpcOk,
    status: running ? (d.status || 'running') : (d.status || 'stopped'),
    blocks: blocks || null,
    headers: headers || null,
    percent,
    behindBlocks: running && headers && blocks ? Math.max(0, headers - blocks) : null
  };
}

function rpcHostCandidates() {
  const primary = rpcEnvConfig().host;
  // v200: separate local VPS Docker RPC from remote keyholder/WireGuard RPC.
  // Local app/controller/solo containers must first try the Docker host gateway.
  // 10.99.0.1 is only a remote/VM rescue fallback, never the forced default.
  const raw = [
    primary,
    process.env.BTCZ_RPC_HOST_FALLBACK,
    process.env.BTCZ_NODE_RPC_HOST,
    'host.docker.internal',
    '172.17.0.1',
    process.env.BTCZ_RESCUE_REMOTE_RPC_HOST,
    '10.99.0.1',
  ].filter(Boolean).map(String).filter(h => !['btcz-template-sync','localhost','127.0.0.1','172.20.0.13'].includes(h));
  return [...new Set(raw)];
}

async function rpcCall(method, params = [], signal) {
  const rpc = rpcEnvConfig();
  const auth = Buffer.from(`${rpc.user}:${rpc.password}`).toString("base64");
  const attempts = [];

  for (const host of rpcHostCandidates()) {
    if(signal?.aborted) break;
    const url = `${rpc.protocol}://${host}:${rpc.port}`;
    try {
      const res = await fetch(url, {
        signal,
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Authorization": `Basic ${auth}`
        },
        body: JSON.stringify({
          jsonrpc: "1.0",
          id: "btcz-multisig",
          method,
          params
        })
      });

      const text = await res.text();
      let data = {};
      try {
        data = text ? JSON.parse(text) : {};
      } catch {
        throw new Error(`RPC invalid JSON from ${host}: ${text}`);
      }

      if (!res.ok) throw new Error(data?.error?.message || `RPC HTTP ${res.status}`);
      if (data.error) throw new Error(data.error.message || JSON.stringify(data.error));
      return data.result;
    } catch (err) {
      attempts.push(`${host}:${rpc.port} ${err.message || String(err)}`);
    }
  }

  throw new Error(`RPC failed for ${method}: ${attempts.join(' | ')}`);
}

async function getBlockchainInfo() {
  return await rpcCall("getblockchaininfo", []);
}

async function getCurrentBlockHeight() {
  try {
    const info = await getBlockchainInfo();
    return Number(info?.blocks || 0);
  } catch {
    const result = await rpcCall("getblockcount", []);
    return Number(result || 0);
  }
}

function normalizeAddressUtxos(raw, address, redeemScript = "") {
  const arr = Array.isArray(raw) ? raw : [];
  return arr.map((u) => ({
    address,
    txid: u.txid,
    outputIndex: Number(u.outputIndex ?? u.vout ?? 0),
    vout: Number(u.outputIndex ?? u.vout ?? 0),
    satoshis: Number(u.satoshis ?? 0),
    amount: zatoshiToBtcz(u.satoshis ?? 0),
    height: Number(u.height ?? 0),
    script: u.script || u.scriptPubKey || "",
    scriptPubKey: u.script || u.scriptPubKey || "",
    redeemScript,
    coinbase: !!(u.coinbase || u.generated || u.isCoinbase),
    spendRestricted: !!(u.coinbase || u.generated || u.isCoinbase),
    restrictionReason: (u.coinbase || u.generated || u.isCoinbase) ? 'coinbase - must be shielded to z-address first' : '',
    coinbaseClassifierMethod: (u.coinbase || u.generated || u.isCoinbase) ? 'getaddressutxos-flag' : ''
  })).filter((u) => u.txid && Number.isFinite(u.vout));
}

async function getAddressBalance(address) {
  const bal = await rpcCall("getaddressbalance", [{ addresses: [address] }]);
  return {
    balance: zatoshiToBtcz(bal?.balance),
    received: zatoshiToBtcz(bal?.received)
  };
}

const txMetaCache = new Map();
const txMetaInflight = new Map();
const TX_META_CACHE_MAX = Math.max(1000, Number(process.env.TX_META_CACHE_MAX || 25000));
const UTXO_ENRICH_BATCH_SIZE = Math.max(1, Number(process.env.UTXO_ENRICH_BATCH_SIZE || 3));
const UTXO_ENRICH_DELAY_MS = Math.max(0, Number(process.env.UTXO_ENRICH_DELAY_MS || 120));
const UTXO_PAGE_LIMIT_MAX = Math.max(25, Number(process.env.UTXO_PAGE_LIMIT_MAX || 250));
const UTXO_SHOWALL_PAGE_LIMIT = Math.max(25, Number(process.env.UTXO_SHOWALL_PAGE_LIMIT || 100));
// v87: consolidation must fit the real BitcoinZ network hard payload target.
// Keep transactions as close as possible to 2 MB, then back off by UTXO if needed.
const RESCUE_HARD_TX_BYTES = Math.max(250000, Number(process.env.RESCUE_HARD_TX_BYTES || 2000000));
const RESCUE_GROUP_TARGET_BYTES = Math.max(250000, Math.min(RESCUE_HARD_TX_BYTES, Number(process.env.RESCUE_GROUP_TARGET_BYTES || 2000000)));

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function rememberTxMeta(txid, meta) {
  if (!txid) return;
  if (txMetaCache.size >= TX_META_CACHE_MAX) {
    const firstKey = txMetaCache.keys().next().value;
    if (firstKey) txMetaCache.delete(firstKey);
  }
  txMetaCache.set(txid, meta);
}

function txObjectIsCoinbase(tx) {
  return !!(tx && Array.isArray(tx.vin) && tx.vin[0] && Object.prototype.hasOwnProperty.call(tx.vin[0], 'coinbase'));
}

async function getTxMeta(txid, height = 0) {
  if (!txid) return { coinbase: false };
  const wanted = String(txid);
  const h = Number(height || 0);
  const cacheKey = h > 0 ? `${wanted}@${h}` : wanted;
  if (txMetaCache.has(cacheKey)) return txMetaCache.get(cacheKey);
  if (txMetaInflight.has(cacheKey)) return txMetaInflight.get(cacheKey);

  const task = (async () => {
    let meta = { coinbase: false, method: 'unknown' };
    let rawError = '';
    try {
      const tx = await rpcCall("getrawtransaction", [wanted, 1]);
      if (!Array.isArray(tx?.vin) || !tx.vin.length || String(tx.txid || '') !== wanted) throw new Error("RPC returned incomplete transaction metadata");
      meta = { coinbase: txObjectIsCoinbase(tx), tx, method: 'getrawtransaction-vin-coinbase' };
      rememberTxMeta(cacheKey, meta);
      return meta;
    } catch (rawErr) {
      rawError = rawErr.message || String(rawErr);
    }

    // v226: use the same reliable classification basis as the WebUI UTXO page:
    // if txindex/raw lookup is unavailable, inspect the full block at the UTXO
    // height and find this tx object.  This is slower but accurate for
    // coinbase_production planning and avoids incorrectly reporting 0 coinbase
    // UTXOs while the WebUI can see them.
    try {
      if (h > 0) {
        const bh = await rpcCall("getblockhash", [h]);
        try {
          const block2 = await rpcCall("getblock", [bh, 2]);
          const txs = Array.isArray(block2?.tx) ? block2.tx : [];
          const found = txs.find((t) => String(t?.txid || '') === wanted);
          if (found && Array.isArray(found.vin) && found.vin.length) {
            meta = { coinbase: txObjectIsCoinbase(found), method: 'getblock-verbosity2-vin-coinbase', height: h, rawError };
            rememberTxMeta(cacheKey, meta);
            return meta;
          }
        } catch (verboseErr) {
          // fall through to the lightweight first-txid check below
        }
        const block1 = await rpcCall("getblock", [bh, 1]);
        const blockTxs = Array.isArray(block1?.tx) ? block1.tx : [];
        if (!blockTxs.some(t => (typeof t === 'string' ? t : String(t?.txid || '')) === wanted)) throw new Error("UTXO transaction not found in indexed block");
        const first = blockTxs[0];
        const firstTxid = typeof first === 'string' ? first : String(first?.txid || '');
        meta = { coinbase: firstTxid === wanted, method: 'getblock-first-txid', height: h, rawError };
      } else {
        meta = { coinbase: false, method: 'raw-failed-no-height', rawError };
      }
    } catch (blockErr) {
      meta = { coinbase: false, method: 'classification-failed', height: h, rawError, blockError: blockErr.message || String(blockErr) };
    }
    if (meta.method === 'getblock-first-txid') rememberTxMeta(cacheKey, meta);
    return meta;
  })().finally(() => txMetaInflight.delete(cacheKey));

  txMetaInflight.set(cacheKey, task);
  return task;
}

async function enrichUtxosWithSourceMeta(utxos = [], options = {}) {
  const batchSize = Math.max(1, Number(options.batchSize || UTXO_ENRICH_BATCH_SIZE));
  const delayMs = Math.max(0, Number(options.delayMs ?? UTXO_ENRICH_DELAY_MS));
  const enriched = [];

  for (let i = 0; i < utxos.length; i += batchSize) {
    const batch = utxos.slice(i, i + batchSize);
    const metas = await Promise.all(batch.map((u) => getTxMeta(u.txid, u.height)));
    for (let j = 0; j < batch.length; j++) {
      const u = batch[j];
      const meta = metas[j] || { coinbase: false };
      const isCoinbase = !!(u.coinbase || meta.coinbase);
      enriched.push({
        ...u,
        coinbase: isCoinbase,
        spendRestricted: isCoinbase,
        restrictionReason: isCoinbase ? 'coinbase - must be shielded to z-address first' : '',
        coinbaseClassifierMethod: u.coinbaseClassifierMethod || meta.method || '',
        coinbaseClassifierError: meta.rawError || meta.blockError || ''
      });
    }
    if (delayMs > 0 && i + batchSize < utxos.length) await sleep(delayMs);
  }

  return enriched;
}

async function getAddressUtxos(address, redeemScript = "", options = {}) {
  const utxos = await rpcCall("getaddressutxos", [{ addresses: [address] }]);
  const normalized = normalizeAddressUtxos(utxos, address, redeemScript);
  if (options.enrich === false) return normalized;
  return enrichUtxosWithSourceMeta(normalized, options);
}

function cleanupExpiredOrdersAndLocks() {
  const locks = getLocks();
  let changedLocks = false;

  for (const stream of Object.keys(STREAMS)) {
    const orders = getOrders(stream);
    const active = [];

    for (const order of orders) {
      const expired = order.expiresAtTs && nowTs() > order.expiresAtTs && order.status !== "broadcasted";
      if (expired) {
        for (const inp of order.inputs || []) {
          const key = lockKey(inp.txid, inp.vout);
          if (locks[key] && locks[key].orderId === order.id) {
            delete locks[key];
            changedLocks = true;
          }
        }
        continue;
      }
      active.push(order);
    }

    if (active.length !== orders.length) setOrders(stream, active);
  }

  if (changedLocks) setLocks(locks);
}

function lockInputsForOrder(order) {
  const locks = getLocks();
  for (const inp of order.inputs || []) {
    locks[lockKey(inp.txid, inp.vout)] = {
      orderId: order.id,
      stream: order.stream,
      expiresAtTs: order.expiresAtTs,
      status: order.status
    };
  }
  setLocks(locks);
}

function unlockInputsForOrder(order) {
  const locks = getLocks();
  let changed = false;
  for (const inp of order.inputs || []) {
    const key = lockKey(inp.txid, inp.vout);
    if (locks[key] && locks[key].orderId === order.id) {
      delete locks[key];
      changed = true;
    }
  }
  if (changed) setLocks(locks);
}

function refreshLocksForOrder(order) {
  const locks = getLocks();
  let changed = false;
  for (const inp of order.inputs || []) {
    const key = lockKey(inp.txid, inp.vout);
    if (locks[key] && locks[key].orderId === order.id) {
      locks[key].expiresAtTs = order.expiresAtTs;
      locks[key].status = order.status;
      changed = true;
    }
  }
  if (changed) setLocks(locks);
}

function isInputLockedByOtherOrder(txid, vout, currentOrderId = null) {
  const locks = getLocks();
  const lock = locks[lockKey(txid, vout)];
  if (!lock) return false;
  if (currentOrderId && lock.orderId === currentOrderId) return false;
  if (lock.expiresAtTs && nowTs() > lock.expiresAtTs) return false;
  return true;
}

function autoSelectForSend(utxos, amount, fee, maxInputs, maxEstimatedBytes) {
  const target = Number(amount) + Number(fee);

  const available = [...utxos]
    .filter((u) => !u.spendRestricted && !isInputLockedByOtherOrder(u.txid, u.vout))
    .sort((a, b) => {
      const ah = Number(a.height || 0);
      const bh = Number(b.height || 0);
      if (ah !== bh) return ah - bh;
      return Number(a.vout || 0) - Number(b.vout || 0);
    });

  const picked = [];
  let total = 0;

  for (const u of available) {
    const nextInputCount = picked.length + 1;
    const est = estimateBytes(nextInputCount, 2);
    if (nextInputCount > maxInputs) break;
    if (est > maxEstimatedBytes) break;

    picked.push(u);
    total += Number(u.amount || 0);

    if (total >= target) break;
  }

  return {
    selected: picked,
    totalInputs: total,
    complete: total >= target
  };
}

function autoSelectForConsolidate(utxos, fee, maxInputs, maxEstimatedBytes) {
  const available = [...utxos]
    .filter((u) => !u.spendRestricted && !isInputLockedByOtherOrder(u.txid, u.vout))
    .sort((a, b) => {
      const ah = Number(a.height || 0);
      const bh = Number(b.height || 0);
      if (ah !== bh) return ah - bh;
      const at = String(a.txid || '');
      const bt = String(b.txid || '');
      if (at !== bt) return at.localeCompare(bt);
      return Number(a.vout || 0) - Number(b.vout || 0);
    });

  const picked = [];
  let total = 0;

  for (const u of available) {
    const nextInputCount = picked.length + 1;
    const est = estimateBytes(nextInputCount, 1);
    if (nextInputCount > maxInputs) break;
    if (est > maxEstimatedBytes) break;

    picked.push(u);
    total += Number(u.amount || 0);
  }

  return {
    selected: picked,
    totalInputs: total,
    complete: total > fee
  };
}

function buildOutputs(mode, streamAddress, destination, amount, fee, totalInputs) {
  if (mode === "consolidate") {
    const consolidated = Number((totalInputs - fee).toFixed(8));
    if (consolidated <= 0) throw new Error("Fee trop grand pour consolidation");
    return { [streamAddress]: consolidated };
  }

  const change = Number((totalInputs - amount - fee).toFixed(8));
  if (!destination) throw new Error("Destination manquante");
  if (amount <= 0) throw new Error("Amount invalide");
  if (change < 0) throw new Error("Inputs insuffisants");

  if (destination === streamAddress) {
    return {
      [streamAddress]: Number((amount + change).toFixed(8))
    };
  }

  if (destination === streamAddress) {
    return {
      [streamAddress]: Number((amount + change).toFixed(8))
    };
  }

  if (destination === streamAddress) {
    return {
      [streamAddress]: Number((amount + change).toFixed(8))
    };
  }

  return {
    [destination]: Number(amount.toFixed(8)),
    [streamAddress]: change
  };
}

function canonicalDecoded(decoded) {
  const vin = Array.isArray(decoded?.vin)
    ? decoded.vin.map((i) => ({
        txid: i.txid,
        vout: Number(i.vout)
      }))
    : [];

  const vout = Array.isArray(decoded?.vout)
    ? decoded.vout.map((o) => {
        const value = Number(o.value ?? 0);
        let addresses = [];

        if (Array.isArray(o?.scriptPubKey?.addresses)) {
          addresses = [...o.scriptPubKey.addresses].sort();
        } else if (o?.scriptPubKey?.address) {
          addresses = [o.scriptPubKey.address];
        }

        return {
          value: Number(value.toFixed(8)),
          addresses
        };
      })
    : [];

  vin.sort((a, b) => `${a.txid}:${a.vout}`.localeCompare(`${b.txid}:${b.vout}`));
  vout.sort((a, b) => {
    const aa = `${a.addresses.join(",")}:${a.value}`;
    const bb = `${b.addresses.join(",")}:${b.value}`;
    return aa.localeCompare(bb);
  });

  return {
    vin,
    vout,
    locktime: Number(decoded?.locktime ?? 0),
    expiryheight: Number(decoded?.expiryheight ?? decoded?.expiryHeight ?? 0)
  };
}

async function decodeHex(hex) {
  return rpcCall("decoderawtransaction", [hex]);
}

function getEffectiveRedeemScript(order) {
  return String(
    order?.redeemScript ||
    order?.selectedUtxos?.[0]?.redeemScript ||
    ""
  ).trim();
}

function getEffectiveAddress(order) {
  return String(
    order?.address ||
    order?.selectedUtxos?.[0]?.address ||
    STREAMS[order?.stream]?.address ||
    ""
  ).trim();
}

function resolveOrderRedeem(order) {
  return order?.redeemScript || order?.selectedUtxos?.[0]?.redeemScript || "";
}

async function validateSubmittedHex(order, submittedHex) {
  const originalDecoded = await decodeHex(order.unsignedHex);
  const submittedDecoded = await decodeHex(submittedHex);

  const a = canonicalDecoded(originalDecoded);
  const b = canonicalDecoded(submittedDecoded);

  if (JSON.stringify(a.vin) !== JSON.stringify(b.vin)) {
    return { ok: false, reason: "inputs mismatch" };
  }

  if (JSON.stringify(a.vout) !== JSON.stringify(b.vout)) {
    return { ok: false, reason: "outputs mismatch" };
  }

  if (a.locktime !== b.locktime) {
    return { ok: false, reason: "locktime mismatch" };
  }

  if (a.expiryheight !== b.expiryheight) {
    return { ok: false, reason: "expiryheight mismatch" };
  }

  const effectiveRedeem = getEffectiveRedeemScript(order);
  if (effectiveRedeem) {
    const scriptHexes = (submittedDecoded?.vin || []).map((vin) => String(vin?.scriptSig?.hex || "").toLowerCase());
    const redeemLower = effectiveRedeem.toLowerCase();
    const redeemSeen = scriptHexes.every((hex) => !hex || hex.includes(redeemLower));
    if (!redeemSeen) {
      return { ok: false, reason: "redeemScript mismatch" };
    }
  }

  return { ok: true, decoded: submittedDecoded };
}

function buildCliCommands(order) {
  const rawInputs = (order.inputs || []).map((i) => ({
    txid: i.txid,
    vout: i.vout
  }));

  const rawOutputs = { ...(order.outputs || {}) };

  const signMeta = (order.selectedUtxos || []).map((u) => ({
    txid: u.txid,
    vout: u.vout,
    scriptPubKey: u.scriptPubKey,
    redeemScript: order.redeemScript || u.redeemScript || "",
    amount: Number(u.amount || 0)
  }));

  const expiry = Number(order.expiryheight || 0) || "BLOCEXPIRATION";
  const streamTag = String(order.stream || 'STREAM').toUpperCase();
  const orderTag = String(order.id || 'ORDER').slice(0, 8);
  const linuxFile = `sign-${streamTag}-${orderTag}-SIGN-$(date +%F-%H%M%S).txt`;
  const psFile = `sign-${streamTag}-${orderTag}-SIGN-$(Get-Date -Format yyyy-MM-dd-HHmmss).txt`;

  const linuxCreate =
`./bitcoinz-cli createrawtransaction "${JSON.stringify(rawInputs).replace(/"/g, '\"')}" "${JSON.stringify(rawOutputs).replace(/"/g, '\"')}" \ 0 \ ${expiry}`;

  const linuxSign =
`./bitcoinz-cli signrawtransaction "HEX" \ '${JSON.stringify(signMeta)}' '["PRIVKEY"]'`;

  const linuxSignWithFileOutput =
`${linuxSign} | tee ${linuxFile}`;

  const powershellCreate =
`/createrawtransaction '${JSON.stringify(rawInputs)}' '${JSON.stringify(rawOutputs)}' 0 ${expiry}`;

  const powershellSign =
`/signrawtransaction "HEX" '${JSON.stringify(signMeta)}' '["PRIVKEY"]' 'ALL'`;

  const powershellSignWithFileOutput =
`${powershellSign} | Tee-Object -FilePath "${psFile}"`;

  return {
    linuxCreate,
    linuxSign,
    linuxSignWithFileOutput,
    powershellCreate,
    powershellSign,
    powershellSignWithFileOutput
  };
}



// ===================== BTCZ COINBASE RESCUE MODULE =====================
// Security model:
// - The web app handles only the rescue plan, status, and SSH public keys.
// - BTCZ private keys are never accepted by this HTTP server.
// - A separate rescue controller/container handles the SSH jail and temporary wallet.

const RESCUE_DIR = path.join(DATA_DIR, "rescue");
const RESCUE_CURRENT_FILE = path.join(RESCUE_DIR, "current-session.json");
const RESCUE_STATUS_FILE = path.join(RESCUE_DIR, "status.json");
const RESCUE_TEMPLATE_STATUS_FILE = path.join(RESCUE_DIR, "template_status.json");
const RESCUE_CONTROLLER_URL = process.env.RESCUE_CONTROLLER_URL || "";
const CANOPY_MULTISIG_T3S = new Set(String(process.env.CANOPY_MULTISIG_T3S || [
  process.env.STREAM_BP_ADDRESS || "",
  process.env.STREAM_ZF_ADDRESS || "",
  process.env.STREAM_MG_ADDRESS || ""
].join(",")).split(",").map(s => s.trim()).filter(Boolean));
function isCanopyMultisigT3(addr) { return CANOPY_MULTISIG_T3S.has(String(addr || "").trim()); }
function validateOptionalReturnAddress(addr, fallback) {
  const v = String(addr || "").trim();
  if (!v) return fallback;
  if (/^t3[0-9A-Za-z]{20,}$/.test(v)) return v;
  if (/^t1[0-9A-Za-z]{20,}$/.test(v)) return v;
  // BitcoinZ/Zcash shielded addresses are long and usually start with zc/zs.
  if (/^z[0-9A-Za-z]{40,}$/.test(v)) return v;
  throw new Error("Return/destination address must be t3, t1, or z-address");
}
function normalizeOptionalAmount(v) {
  const s = String(v ?? "").trim();
  if (!s) return null;
  const n = Number(s);
  if (!Number.isFinite(n) || n <= 0) throw new Error("Return amount must be empty or a positive number");
  return Number(n.toFixed(8));
}

function ensureRescueDir() {
  ensureDataDir();
  fs.mkdirSync(RESCUE_DIR, { recursive: true, mode: 0o700 });
}

function rescueFile(name) {
  ensureRescueDir();
  return path.join(RESCUE_DIR, name);
}

function rescueSessionDir(id) {
  ensureRescueDir();
  return path.join(RESCUE_DIR, "sessions", id);
}

function safeSessionId(id) {
  const sid = String(id || '').trim();
  if (!/^rescue-[0-9]+-[0-9a-f]{8}$/.test(sid)) throw new Error('invalid sessionId');
  return sid;
}

const KEYHOLDER_START_REQUIRED = String(process.env.KEYHOLDER_START_REQUIRED || '1') !== '0';
const KEYHOLDER_START_AUTH_TTL_SEC = Number(process.env.KEYHOLDER_START_AUTH_TTL_SEC || 300);

function startAuthFile(sessionId) {
  return path.join(rescueSessionDir(sessionId), 'start-authorized.json');
}

function readStartAuthorization(sessionId, plan) {
  const auth = readJson(startAuthFile(sessionId), null);
  if (!auth || auth.ok !== true) return { ok:false, required: KEYHOLDER_START_REQUIRED, reason:'missing_keyholder_ssh_authorization' };
  const expiresAt = Date.parse(auth.expiresAt || '');
  if (!Number.isFinite(expiresAt) || expiresAt < Date.now()) return { ok:false, required: KEYHOLDER_START_REQUIRED, reason:'expired_keyholder_ssh_authorization', auth };
  const planStream = String(plan?.stream || plan?.streamId || plan?.transactionPolicy?.stream || '').trim().toUpperCase();
  if (auth.stream && planStream && String(auth.stream).toUpperCase() !== planStream) {
    return { ok:false, required: KEYHOLDER_START_REQUIRED, reason:'keyholder_authorized_different_stream', auth, planStream };
  }
  return { ok:true, required: KEYHOLDER_START_REQUIRED, auth };
}

function requireStartAuthorization(sessionId, plan) {
  if (!KEYHOLDER_START_REQUIRED) return { ok:true, required:false, reason:'disabled' };
  const st = readStartAuthorization(sessionId, plan);
  if (!st.ok) {
    const err = new Error(`rescue start requires SSH keyholder authorization: ${st.reason}`);
    err.statusCode = 403;
    err.authStatus = st;
    throw err;
  }
  return st;
}

function writeStartAuthorization(sessionId, auth) {
  const dir = rescueSessionDir(sessionId);
  if (!fs.existsSync(path.join(dir, 'plan.json'))) throw new Error('session plan missing');
  const ttl = Number(auth.ttlSec || KEYHOLDER_START_AUTH_TTL_SEC || 300);
  const payload = {
    ok: true,
    sessionId,
    keyholderId: String(auth.keyholderId || auth.keyholder || '').trim(),
    keyholderName: String(auth.keyholderName || auth.keyholderId || auth.keyholder || '').trim(),
    stream: String(auth.stream || '').trim().toUpperCase(),
    sshFingerprint: String(auth.sshFingerprint || '').trim(),
    dedicatedHost: String(auth.dedicatedHost || auth.hostId || '').trim().toUpperCase().replace(/[^A-Z0-9_]/g, ''),
    authorizedAt: nowIso(),
    expiresAt: new Date(Date.now() + Math.max(30, ttl) * 1000).toISOString(),
    source: 'ssh-keyholder-gate'
  };
  writeJson(startAuthFile(sessionId), payload);
  try { fs.chmodSync(startAuthFile(sessionId), 0o600); } catch {}
  return payload;
}


function writeRescueStatus(patch = {}) {
  ensureRescueDir();
  const current = readJson(RESCUE_STATUS_FILE, {});
  const next = {
    ...(patch.sessionId !== undefined && patch.sessionId !== current.sessionId ? {} : current),
    ...patch,
    updatedAt: nowIso()
  };
  writeJson(RESCUE_STATUS_FILE, next);
  return next;
}

function clearRescueSensitiveFiles(sessionId = "") {
  ensureRescueDir();
  const sid = String(sessionId || readJson(RESCUE_CURRENT_FILE, {})?.sessionId || "").trim();
  if (sid) {
    const dir = rescueSessionDir(sid);
    for (const slot of ["k1", "k2", "k3"]) {
      try { fs.writeFileSync(path.join(dir, "ssh", slot, "authorized_keys"), "", { mode: 0o600 }); } catch {}
      try { fs.rmSync(path.join(dir, "inbox", slot, "privkey"), { force: true }); } catch {}
    }
    try { fs.rmSync(path.join(dir, "reset.pin"), { force: true }); } catch {}
    const planFile = path.join(dir, "plan.json");
    const plan = readJson(planFile, null);
    if (plan) {
      writeJson(planFile, {
        ...plan,
        t3Source: "",
        t3Return: "",
        redeemScript: "",
        pubkeys: [],
        ssh: {},
        scrubbedAt: nowIso(),
        scrubbedReason: "reset/safe-kill"
      });
    }
  }
  try { fs.rmSync(RESCUE_CURRENT_FILE, { force: true }); } catch {}
  writeRescueStatus({
    phase: "idle",
    docker: "removed",
    sessionId: "",
    planHash: "",
    sshPort: "",
    sshBind: "",
    sshPublicEndpoint: "",
    pinSet: false,
    keyholders: { k1: "-", k2: "-", k3: "-" },
    shutdown: { state: "reset", safe: true, message: "Rescue reset complete. T3, redeemScript and SSH keyholders cleared." },
    scrubbed: true,
    scrubbedAt: nowIso()
  });
}


function rescueSessionStatusFile(id) {
  return path.join(rescueSessionDir(id), "status.json");
}

function listRescueSessionIdsNewestFirst() {
  ensureRescueDir();
  const dir = path.join(RESCUE_DIR, "sessions");
  try {
    return fs.readdirSync(dir)
      .filter((n) => /^rescue-[0-9]+-[0-9a-f]{8}$/.test(n))
      .map((n) => {
        const full = path.join(dir, n);
        let mtime = 0;
        try { mtime = fs.statSync(path.join(full, "status.json")).mtimeMs; } catch {
          try { mtime = fs.statSync(full).mtimeMs; } catch {}
        }
        return { id: n, mtime };
      })
      .sort((a, b) => b.mtime - a.mtime)
      .map((x) => x.id);
  } catch {
    return [];
  }
}

function dockerContainerRunning(name = "") {
  const n = String(name || "").trim();
  if (!n) return false;
  try {
    const r = spawnSync("docker", ["inspect", "-f", "{{.State.Running}}", n], { encoding: "utf8", timeout: 2500 });
    return r.status === 0 && String(r.stdout || "").trim() === "true";
  } catch {
    return false;
  }
}

const DEDICATED_HOST_STATUS_CACHE = new Map();
const DEDICATED_HOST_PULL_INFLIGHT = new Set();

function dedicatedHostIdForSession(sessionId, status = {}) {
  const direct = String(status.dedicatedHost || status?.startAuthorization?.auth?.dedicatedHost || status?.startAuthorization?.dedicatedHost || "").trim();
  if (direct) return direct.toUpperCase().replace(/[^A-Z0-9_]/g, "");
  const auth = readJson(startAuthFile(sessionId), null);
  return String(auth?.dedicatedHost || auth?.hostId || "").trim().toUpperCase().replace(/[^A-Z0-9_]/g, "");
}

function getDedicatedHostDockerStatus(sessionId, status = {}) {
  const hostId = dedicatedHostIdForSession(sessionId, status);
  if (!hostId) return null;
  const cached = DEDICATED_HOST_STATUS_CACHE.get(hostId);
  if (cached && Date.now() - cached.ts < Number(process.env.DEDICATED_HOST_STATUS_CACHE_MS || 15000)) return cached.value;

  const script = path.join(__dirname, "bin", "remote-host-orchestrator.sh");
  const keyPath = deployKeyPaths(hostId).priv;
  const env = {
    ...process.env,
    BTCZ_MULTISIG_DIR: __dirname,
    BTCZ_DEDICATED_HOST_ID: hostId,
    BTCZ_DEDICATED_HOST_WG_IP: "10.99.0.2",
    BTCZ_DEDICATED_HOST_USER: process.env.BTCZ_DEDICATED_HOST_USER || "btcz-rescue",
    BTCZ_DEDICATED_HOST_SSH_KEY: keyPath
  };

  let value = { ok:false, hostId, docker:"remote_unknown", running:false, error:"host status unavailable" };
  try {
    // v172: query the dedicated host over WireGuard as btcz-rescue@10.99.0.2
    // with the generated per-host deploy key. Never use the keyholder signing jail
    // for Docker/status introspection. Also never let this status check crash WebUI.
    const r = spawnSync(script, ["host-status"], {
      encoding:"utf8",
      timeout:Number(process.env.DEDICATED_HOST_STATUS_TIMEOUT_MS || 4000),
      env
    });
    const out = String(r.stdout || "");
    const err = String(r.stderr || "");
    const text = `${out}
${err}`;
    const lines = text.split("\n").map(l => l.trim()).filter(Boolean);
    const line = lines.find(l => l.includes("btcz-dedicated-rescue-session")) || "";
    const running = line.includes(" Up ") || line.startsWith("btcz-dedicated-rescue-session Up") || line.includes("	Up ");
    const created = line.includes(" Created") || line.endsWith("Created");
    const exited = line.includes(" Exited") || line.includes("Exited (");
    const portsMatch = line.match(/(127\.0\.0\.1:\d+->22\/tcp|0\.0\.0\.0:\d+->22\/tcp|\[::\]:\d+->22\/tcp)/);
    const ports = portsMatch ? portsMatch[1] : "";
    const keyMissing = text.includes("Deploy key missing") || text.includes("Identity file") || text.includes("No such file");
    value = {
      ok: r.status === 0 || !!line,
      hostId,
      remoteUser: env.BTCZ_DEDICATED_HOST_USER,
      remoteIp: env.BTCZ_DEDICATED_HOST_WG_IP,
      keyPath,
      docker: running ? "remote_running" : (exited ? "remote_exited" : (created ? "remote_created" : (keyMissing ? "remote_key_missing" : "remote_stopped"))),
      running,
      container: line ? "btcz-dedicated-rescue-session" : "",
      ports,
      statusLine: line,
      rc: r.status,
      error: (r.status === 0 || line) ? "" : (err.trim() || out.trim() || `host-status rc=${r.status}`)
    };
  } catch (e) {
    value = { ok:false, hostId, docker:"remote_error", running:false, error:e.message || String(e) };
  }
  DEDICATED_HOST_STATUS_CACHE.set(hostId, { ts:Date.now(), value });
  return value;
}



function syncDedicatedHostSessionArtifacts(sessionId, status = {}) {
  const sid = String(sessionId || "").trim();
  if (!sid) return { ok:false, skipped:true, reason:"no session" };
  const cleaned=readJson(path.join(rescueSessionDir(sid),"host-cleaned.json"), null);
  if(cleaned?.sessionId===sid) return {ok:true,skipped:true,reason:"settled host cleaned",sessionId:sid};
  const hostId = dedicatedHostIdForSession(sid, status);
  if (!hostId) return { ok:false, skipped:true, reason:"no dedicated host id" };
  const cachedKey = `${hostId}:${sid}:pull`;
  const cached = DEDICATED_HOST_STATUS_CACHE.get(cachedKey);
  const cacheMs = Number(process.env.DEDICATED_HOST_ARTIFACT_PULL_CACHE_MS || 20000);
  const localFinalHex = path.join(rescueSessionDir(sid), "direct_final.hex");
  // v263: never hammer the dedicated host with SSH/tar pulls on every WebUI/background
  // poll. The previous v193 behavior bypassed the cache until final_hex existed,
  // which created many short-lived ssh children and zombie processes under node.
  // Manual UI refresh (?pull=1) and the background scanner still get fresh data,
  // but at most once per cache window per session.
  if (cached && Date.now() - cached.ts < cacheMs) return cached.value;
  if (DEDICATED_HOST_PULL_INFLIGHT.has(cachedKey)) {
    return cached?.value || { ok:false, skipped:true, hostId, sessionId:sid, reason:"pull already running" };
  }
  const script = path.join(__dirname, "bin", "remote-host-orchestrator.sh");
  const keyPath = deployKeyPaths(hostId).priv;
  const env = {
    ...process.env,
    BTCZ_MULTISIG_DIR: __dirname,
    BTCZ_DEDICATED_HOST_ID: hostId,
    BTCZ_DEDICATED_HOST_WG_IP: "10.99.0.2",
    BTCZ_DEDICATED_HOST_USER: process.env.BTCZ_DEDICATED_HOST_USER || "btcz-rescue",
    BTCZ_DEDICATED_HOST_SSH_KEY: keyPath,
    // v187: hard cap remote pull so ssh/tar/scp descendants cannot accumulate.
    BTCZ_PULL_ARTIFACTS_LOCK_TTL: process.env.BTCZ_PULL_ARTIFACTS_LOCK_TTL || "60"
  };
  let value = { ok:false, hostId, sessionId:sid };
  DEDICATED_HOST_PULL_INFLIGHT.add(cachedKey);
  try {
    const r = spawnSync(script, ["pull-artifacts", sid], {
      encoding:"utf8",
      timeout:Number(process.env.DEDICATED_HOST_ARTIFACT_PULL_TIMEOUT_MS || 8000),
      env,
      windowsHide:true,
      maxBuffer: Number(process.env.DEDICATED_HOST_ARTIFACT_PULL_MAXBUFFER || 1024 * 1024)
    });
    value = { ok:r.status === 0, hostId, sessionId:sid, rc:r.status, signal:r.signal || "", out:String(r.stdout||'').trim(), error:String(r.stderr||'').trim() };
    if (value.ok) {
      const record = require("./bin/zwallet-registry").register(RESCUE_DIR,sid);
      const dir = rescueSessionDir(sid);
      const plan = readJson(path.join(dir,"plan.json"), {});
      const remoteStatus = readJson(path.join(dir,"status.json"), {});
      // Persist public TXIDs on the coordinator before the remote container is removed.
      if (remoteStatus.sessionId === sid) {
        const {receipts} = require("./bin/rescue-summary");
        const old = readJson(path.join(dir,"receipt-txids.json"), {});
        const proof = receipts(old.sessionId===sid?old.txids:[], remoteStatus.txids,
          readJson(path.join(dir,"txids.json"),{})?.txids);
        if (proof.length) {
          const file=path.join(dir,"receipt-txids.json"), tmp=file+".tmp";
          fs.writeFileSync(tmp,JSON.stringify({sessionId:sid,txids:proof}),{mode:0o600});
          fs.renameSync(tmp,file);
        }
      }
      // Clean only an exact settled v306 session, after its public record is durable.
      const current = readJson(RESCUE_CURRENT_FILE, null);
      if (record && plan.zwalletMode && current?.sessionId === sid &&
          remoteStatus.sessionId === sid &&
          (plan.zwalletMode!=="return" || (remoteStatus.phase==="shamir_recovery_complete" && remoteStatus.returnVerification?.sessionId===sid && remoteStatus.returnVerification?.destination===plan.t3Source && remoteStatus.returnVerification?.zeroBalance===true && remoteStatus.returnVerification?.confirmations>=2 && /^[a-f0-9]{64}$/.test(remoteStatus.returnVerification?.txid||""))) &&
          ["completed_no_wipe","shamir_recovery_complete","shamir_backup_verified"].includes(remoteStatus.phase) &&
          !fs.existsSync(path.join(dir,"host-cleaned.json"))) {
        value.cleanupPending=true;
        if (!HOST_CLEANUP_INFLIGHT.has(sid)) {
          HOST_CLEANUP_INFLIGHT.add(sid);
          let linkGeneration=""; try { linkGeneration=rescueLinkRequest(hostId); } catch {}
          execFile(script, ["settle-cleanup",sid], {encoding:"utf8",timeout:120000,env,windowsHide:true}, (err, stdout) => {
            try {
              if (!err && String(stdout||"").includes("SETTLED_CLEANUP_OK") &&
                  readJson(RESCUE_CURRENT_FILE,null)?.sessionId===sid) {
                writeJson(path.join(dir,"host-cleaned.json"),{sessionId:sid,cleanedAt:nowIso(),linkHost:hostId,linkGeneration});
                writeJson(path.join(dir,"status.json"),{...remoteStatus,docker:"removed",hostCleaned:true});
              }
            } catch {} finally { HOST_CLEANUP_INFLIGHT.delete(sid); }
          });
        }
      }
    }
  } catch (e) {
    value = { ok:false, hostId, sessionId:sid, error:e.message || String(e) };
  } finally {
    DEDICATED_HOST_PULL_INFLIGHT.delete(cachedKey);
  }
  DEDICATED_HOST_STATUS_CACHE.set(cachedKey, { ts:Date.now(), value });
  return value;
}

function pushDedicatedHostBroadcastResult(sessionId, status = {}) {
  const sid = String(sessionId || "").trim();
  if (!sid) return { ok:false, skipped:true, reason:"no session" };
  const hostId = dedicatedHostIdForSession(sid, status);
  if (!hostId) return { ok:false, skipped:true, reason:"no dedicated host id" };
  const script = path.join(__dirname, "bin", "remote-host-orchestrator.sh");
  const keyPath = deployKeyPaths(hostId).priv;
  const env = {
    ...process.env,
    BTCZ_MULTISIG_DIR: __dirname,
    BTCZ_DEDICATED_HOST_ID: hostId,
    BTCZ_DEDICATED_HOST_WG_IP: "10.99.0.2",
    BTCZ_DEDICATED_HOST_USER: process.env.BTCZ_DEDICATED_HOST_USER || "btcz-rescue",
    BTCZ_DEDICATED_HOST_SSH_KEY: keyPath
  };
  try {
    const r = spawnSync(script, ["push-artifacts", sid], { encoding:"utf8", timeout:Number(process.env.DEDICATED_HOST_ARTIFACT_PUSH_TIMEOUT_MS || 8000), env });
    return { ok:r.status === 0, rc:r.status, out:String(r.stdout||'').trim(), error:String(r.stderr||'').trim() };
  } catch (e) {
    return { ok:false, error:e.message || String(e) };
  }
}

function getNewestMeaningfulRescueSession() {
  const current = readJson(RESCUE_CURRENT_FILE, null);
  const ids = [];
  if (current?.sessionId) ids.push(current.sessionId);
  // Historical sessions are never active or eligible for fallback operations.

  for (const id of ids) {
    const dir = rescueSessionDir(id);
    const st = readJson(path.join(dir, "status.json"), null);
    if (!st) continue;
    const phase = String(st.phase || "");
    const docker = String(st.docker || "");
    const container = String(st.container || "");
    const keyholders = st.keyholders || {};
    const receivedCount = ["k1","k2","k3"].filter((k) => keyholders[k] === "received").length;
    const running = docker === "running" || dockerContainerRunning(container);

    // Prefer a real active rescue pipeline, especially after key receipt.
    if (running && !["idle", "reset", "killed"].includes(phase)) {
      const plan = readJson(path.join(dir, "plan.json"), null);
      return { sessionId: id, dir, status: st, plan, source: "active-session" };
    }
    if (receivedCount > 0 && !["idle", "reset", "killed"].includes(phase)) {
      const plan = readJson(path.join(dir, "plan.json"), null);
      return { sessionId: id, dir, status: st, plan, source: "received-session" };
    }
  }

  // Do not revive a stale current-session after restart/reset.
  // A current-session is meaningful only if its container is still running or if
  // transaction artifacts exist that the UI must surface after refresh.
  if (current?.sessionId) {
    const dir = rescueSessionDir(current.sessionId);
    const st = readJson(path.join(dir, "status.json"), null);
    if (st) {
      const container = String(st.container || "");
      const running = String(st.docker || "") === "running" || dockerContainerRunning(container);
      const hasArtifacts = [
        "txids.json", "broadcast_request.json", "broadcast_error.json",
        "direct_final.hex", "direct_signed.json",
        path.join("debug", "hex-history.jsonl")
      ].some((f) => { try { return fs.existsSync(path.join(dir, f)); } catch { return false; } });
      const phase = String(st.phase || "");
      if (running || hasArtifacts || ["broadcasted", "broadcast_failed", "sign_incomplete", "completed"].includes(phase)) {
        return { sessionId: current.sessionId, dir, status: st, plan: current.plan || readJson(path.join(dir, "plan.json"), null), source: "current-session" };
      }
    }
  }
  return null;
}

// v192: when the rescue is running on the dedicated host, the VPS local
// current-session pointer can be stale while the host has already produced
// direct_final.hex.  Build an active object from the global current pointer
// even if getNewestMeaningfulRescueSession() did not select it.
function activeFromCurrentSessionPointer(current) {
  const sid = String(current?.sessionId || "").trim();
  if (!sid) return null;
  const dir = rescueSessionDir(sid);
  const candidate = readJson(path.join(dir, "status.json"), current?.status || null);
  const st = candidate?.sessionId === sid ? candidate : { phase: "unknown", sessionId: sid };
  const plan = readJson(path.join(dir, "plan.json"), current?.plan || null);
  return { sessionId: sid, dir, status: { ...(st || {}), sessionId: sid }, plan, source: "current-pointer-v192" };
}

function readDirectFinalHexForSession(sessionDir) {
  return readTextIfExists(path.join(sessionDir, "direct_final.hex"), 4 * 1024 * 1024).trim();
}

function artifactSummaryForSession(sessionDir) {
  const names = [
    "direct_raw.hex", "direct_signed_k1.json", "direct_signed_k2.json", "direct_signed_k3.json",
    "direct_signed.json", "direct_decoded.json", "direct_final.hex", "broadcast_request.json",
    "txids.json", "broadcast_error.json"
  ];
  const out = {};
  for (const n of names) out[n] = fileExistsNonEmpty(path.join(sessionDir, n));
  return out;
}

function readTextIfExists(file, maxBytes = 1024 * 1024) {
  try {
    if (!fs.existsSync(file)) return "";
    const st = fs.statSync(file);
    const start = Math.max(0, st.size - maxBytes);
    const fd = fs.openSync(file, "r");
    const buf = Buffer.alloc(st.size - start);
    fs.readSync(fd, buf, 0, buf.length, start);
    fs.closeSync(fd);
    return buf.toString("utf8");
  } catch { return ""; }
}
function readJsonIfExists(file, fallback = null) {
  return readJson(file, fallback);
}

function redactSensitiveText(txt = "") {
  return String(txt || "")
    .split(/\r?\n/)
    .map((line) => {
      if (/(importprivkey|privkey|private[_ -]?key|\bwif\b|mnemonic|seed|secret|rpcpassword|BEGIN (OPENSSH|RSA|EC) PRIVATE KEY)/i.test(line)) return "[REDACTED: sensitive line]";
      return line
        .replace(/[5KL][1-9A-HJ-NP-Za-km-z]{50,52}/g, "[REDACTED_WIF]")
        .replace(/(rpcpassword=)[^\s]+/ig, "$1[REDACTED]");
    })
    .join("\n");
}

function readRedactedTextIfExists(file, maxBytes = 512 * 1024) {
  return redactSensitiveText(readTextIfExists(file, maxBytes));
}

function collectSafeDebugBundle(sessionDir) {
  const dir = path.join(sessionDir, "safe-debug");
  const names = [
    "INDEX.txt", "entrypoint.log", "watchdog.log", "watchdog-supervisor.log", "bitcoinzd-ensure.log",
    "bitcoinzd-start.log", "entrypoint-bitcoinzd-start.log", "coinbase-production.log",
    "terminal.log", "error.log", "warnings.log", "rpc-conf.log", "status.json", "opids.json", "terminal.log.jsonl"
  ];
  const out = [];
  for (const name of names) {
    const full = path.join(dir, name);
    const txt = readRedactedTextIfExists(full, 64 * 1024).trim();
    if (txt) out.push(`===== ${name} =====\n${txt}`);
  }
  return out.join("\n\n");
}

function readJsonlTail(file, maxLines = 120) {
  const txt = readTextIfExists(file, 2 * 1024 * 1024);
  if (!txt) return [];
  return txt.split(/\r?\n/).filter(Boolean).slice(-maxLines).map((line) => {
    try { return JSON.parse(line); } catch { return { raw: line }; }
  });
}


function fileExistsNonEmpty(file) {
  try { return fs.existsSync(file) && fs.statSync(file).size > 0; } catch { return false; }
}
function deriveFastRescueRuntimeState(sessionDir, status = {}) {
  const out = { keyholders: { ...(status.keyholders || {}) }, phase: status.phase || "" };
  for (const k of ["k1", "k2", "k3"]) {
    const inbox = path.join(sessionDir, "inbox", k);
    if (
      fileExistsNonEmpty(path.join(inbox, "receipt.json")) ||
      fileExistsNonEmpty(path.join(inbox, "privkey")) ||
      fileExistsNonEmpty(path.join(sessionDir, `direct_signed_${k}.json`))
    ) {
      out.keyholders[k] = "received";
      continue;
    }
    const state = readJson(path.join(inbox, "state.json"), null);
    const st = String(state?.state || "");
    if (["connected", "disconnected", "authorized"].includes(st)) out.keyholders[k] = st;
    else if (fileExistsNonEmpty(path.join(inbox, "connected.json"))) out.keyholders[k] = "connected";
    else if (fileExistsNonEmpty(path.join(inbox, "disconnected.json"))) out.keyholders[k] = "disconnected";
  }
  if (
    fileExistsNonEmpty(path.join(sessionDir, "direct_signed.json")) ||
    fileExistsNonEmpty(path.join(sessionDir, "direct_final.hex")) ||
    fileExistsNonEmpty(path.join(sessionDir, "broadcast_request.json")) ||
    fileExistsNonEmpty(path.join(sessionDir, "txids.json"))
  ) {
    out.keyholders = { k1: "received", k2: "received", k3: "received" };
  }
  if (fileExistsNonEmpty(path.join(sessionDir, "txids.json"))) out.phase = "broadcasted";
  else if (fileExistsNonEmpty(path.join(sessionDir, "broadcast_error.json"))) out.phase = "broadcast_failed";
  else if (fileExistsNonEmpty(path.join(sessionDir, "broadcast_request.json"))) out.phase = "awaiting_broadcast";
  else if (fileExistsNonEmpty(path.join(sessionDir, "direct_final.hex"))) out.phase = "direct_fast_final_hex_ready";
  else if (fileExistsNonEmpty(path.join(sessionDir, "direct_signed.json"))) out.phase = "direct_fast_signed";
  return out;
}

function collectRescueArtifacts(sessionDir) {
  if (!sessionDir) return {};
  const debugDir = path.join(sessionDir, "debug");
  const safeDebugDir = path.join(sessionDir, "safe-debug");
  const logsDir = path.join(sessionDir, "logs");
  const txids = readJson(path.join(sessionDir, "txids.json"), null);
  const broadcastError = readJson(path.join(sessionDir, "broadcast_error.json"), null);
  const broadcastRequest = readJson(path.join(sessionDir, "broadcast_request.json"), null);
  const directFinalHexText = readTextIfExists(path.join(sessionDir, "direct_final.hex"), 2 * 1024 * 1024).trim();
  // v193: if a host created broadcast_request.json before the pull captured
  // direct_final.hex, still surface the signed hex from the request payload.
  const finalHexFromRequest = String(
    broadcastRequest?.finalHex || broadcastRequest?.signedHex || broadcastRequest?.hex || broadcastRequest?.raw || ""
  ).trim();
  const debugRetained = readJson(path.join(sessionDir, "debug-retained.json"), null);
  const safeStatus = readJson(path.join(safeDebugDir, "status.json"), null);
  const safeOpids = readJson(path.join(safeDebugDir, "opids.json"), null);
  const safeTerminalLog = readJsonlTail(path.join(safeDebugDir, "terminal.log.jsonl"), 150);
  return {
    debugRetained,
    safeStatus,
    opids: Array.isArray(safeOpids) ? safeOpids : [],
    txids: txids?.txids || [],
    broadcastError,
    debugFiles: {
      directPreview: readJson(path.join(sessionDir, "direct_preview.json"), {}),
      directRawHex: readTextIfExists(path.join(sessionDir, "direct_raw.hex"), 2 * 1024 * 1024).trim(),
      directSignedK1: readJson(path.join(sessionDir, "direct_signed_k1.json"), null),
      directSignedK2: readJson(path.join(sessionDir, "direct_signed_k2.json"), null),
      directSignedK3: readJson(path.join(sessionDir, "direct_signed_k3.json"), null),
      directSigned: readJson(path.join(sessionDir, "direct_signed.json"), null),
      directFinalHex: directFinalHexText || finalHexFromRequest,
      directDecoded: readJson(path.join(sessionDir, "direct_decoded.json"), null),
      broadcastRequest,
      broadcastError,
      errorLog: readRedactedTextIfExists(path.join(logsDir, "error.log"), 256 * 1024),
      sshJailRawDebug: collectSafeDebugBundle(sessionDir)
    },
    hexHistory: readJsonlTail(path.join(debugDir, "hex-history.jsonl"), 150),
    terminalLog: (() => {
      const live = readJsonlTail(path.join(debugDir, "terminal.log.jsonl"), 150);
      return live.length ? live : safeTerminalLog;
    })()
  };
}
function enrichStatusWithArtifacts(status, active) {
  if (!active?.dir) return status;
  const artifacts = collectRescueArtifacts(active.dir);
  const safeStatus = artifacts.safeStatus?.sessionId === active.sessionId ? artifacts.safeStatus : {};
  const baseStatus = { ...(status || {}), ...safeStatus, keyholders: { ...(status?.keyholders || {}), ...(safeStatus.keyholders || {}) } };
  const derived = deriveFastRescueRuntimeState(active.dir, baseStatus);
  // v266: debug retention is a retention flag, not a replacement for a successful
  // terminal phase. Keep completed_no_wipe/completed so the WebUI can accurately
  // mark the transaction complete while showing cleanup is still pending.
  const safePhase = String(safeStatus.phase || baseStatus.phase || "");
  const retainedOnlyPhase = artifacts.debugRetained?.debugRetained && !["completed_no_wipe", "completed", "broadcasted"].includes(safePhase)
    ? "debug_retained"
    : "";
  const merged = {
    ...baseStatus,
    phase: retainedOnlyPhase || derived.phase || safePhase || status.phase,
    keyholders: { ...(baseStatus.keyholders || {}), ...(derived.keyholders || {}) },
    txids: (artifacts.txids && artifacts.txids.length) ? artifacts.txids : (baseStatus.txids || []),
    opids: (artifacts.opids && artifacts.opids.length) ? artifacts.opids : (baseStatus.opids || []),
    terminalLog: (artifacts.terminalLog && artifacts.terminalLog.length) ? artifacts.terminalLog : (baseStatus.terminalLog || []),
    hexHistory: artifacts.hexHistory || status.hexHistory || [],
    debugFiles: { ...(status.debugFiles || {}), ...(artifacts.debugFiles || {}) },
    broadcastError: status.broadcastError || artifacts.broadcastError || null,
    debugRetained: artifacts.debugRetained?.debugRetained ?? status.debugRetained ?? false,
    debugReason: artifacts.debugRetained?.debugReason || status.debugReason || "",
    debugRetainedAt: artifacts.debugRetained?.retainedAt || status.debugRetainedAt || "",
    purgeAllowed: artifacts.debugRetained?.purgeAllowed ?? status.purgeAllowed ?? false
  };
  return merged;
}

function sanitizeRescueStatusForPublic(status = {}) {
  const out = { ...(status || {}) };
  delete out.resetPin;
  delete out.pin;
  delete out.rescuePin;
  if (out.controller) {
    delete out.controller.resetPin;
    delete out.controller.pin;
    delete out.controller.rescuePin;
  }
  if (out.shamirBackup) {
    const backup = out.shamirBackup;
    out.shamirBackup = {threshold:3,
      backupConfirmed:Object.fromEntries(["k1","k2","k3"].map(k=>[k,backup.backupConfirmed?.[k]===true])),
      recoveryReceived:Object.fromEntries(["k1","k2","k3"].map(k=>[k,backup.recoveryReceived?.[k]===true]))};
  }
  if (out.pinSet === undefined && out.sessionId) out.pinSet = true;
  return out;
}

function maskMiddle(value = "", left = 8, right = 6) {
  const s = String(value || "");
  if (s.length <= left + right + 3) return s;
  return `${s.slice(0,left)}...${s.slice(-right)}`;
}

function maskPubkey(pubkey = "") {
  const clean = String(pubkey || "").trim();
  if (!clean) return "";
  const parts = clean.split(/\s+/);
  const key = parts[1] || parts[0] || "";
  if (key.length <= 18) return clean;
  return `${parts[0]} ${key.slice(0, 10)}…${key.slice(-8)}`;
}

function validateSshPubkey(pubkey = "") {
  const clean = String(pubkey || "").trim();
  const allowed = ["ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521"];
  const parts = clean.split(/\s+/);
  if (parts.length < 2) return { ok: false, error: "invalid SSH pubkey format" };
  if (!allowed.includes(parts[0])) return { ok: false, error: "unsupported SSH pubkey type" };
  if (!/^[A-Za-z0-9+/=]+$/.test(parts[1])) return { ok: false, error: "invalid SSH pubkey body" };
  if (clean.includes("PRIVATE KEY")) return { ok: false, error: "private keys are forbidden" };
  return { ok: true, type: parts[0], fingerprint: crypto.createHash("sha256").update(clean).digest("hex") };
}

function normalizeHex(hex = "") {
  return String(hex || "").trim().toLowerCase().replace(/^0x/, "");
}

function parseMultisigRedeem(redeemScript = "", opts = {}) {
  const redeem = normalizeHex(redeemScript);
  const mode = normalizeRescueMode(String(opts.mode || "coinbase_production"));
  if (!redeem || redeem.length % 2 !== 0 || !/^[0-9a-f]+$/.test(redeem)) {
    return { ok: false, error: "redeemScript must be valid hex" };
  }
  if (!redeem.endsWith("ae")) return { ok: false, error: "redeemScript must end with OP_CHECKMULTISIG (ae)" };
  const required = getRequiredSigsFromRedeem(redeem);
  const total = getTotalKeysFromRedeem(redeem);
  const pushes = parseScriptPushes(redeem).filter((x) => x && (x.length === 66 || x.length === 130));

  // v221: coinbase_production must trust the original redeemScript, not a
  // hard-coded quorum.  Official streams are 2-of-3, but TEST and future
  // streams may be 3-of-3.  Detect reqSigs/total from the redeemScript itself.
  const allowed = mode === "t3_transparent_spendable"
    ? (required === 3 && total === 3 && pushes.length === 3)
    : (required >= 1 && required <= total && total === pushes.length && pushes.length === 3);

  if (!allowed) {
    const expected = mode === "t3_transparent_spendable" ? "3-of-3" : "valid N-of-3 redeemScript";
    return { ok: false, error: `expected ${expected}, got ${required}-of-${total} with ${pushes.length} pubkeys` };
  }
  return { ok: true, redeemScript: redeem, required, total, pubkeys: pushes };
}

function normalizeRescueMode(mode) {
  const m = String(mode || '').trim();
  if (m === 'coinbase_rescue') return 'coinbase_production';
  if (m === 'test_spendable_t3_to_z_to_t3') return 't3_transparent_spendable';
  return m || 'coinbase_production';
}

async function validateRedeemMatchesT3(t3Source, redeemScript, opts = {}) {
  const t3 = String(t3Source || "").trim();
  if (!/^t3[0-9A-Za-z]{20,}$/.test(t3)) return { ok: false, error: "T3 source address is invalid" };
  const parsed = parseMultisigRedeem(redeemScript, opts);
  if (!parsed.ok) return parsed;

  let decoded = null;
  let p2sh = "";
  try {
    decoded = await rpcCall("decodescript", [parsed.redeemScript]);
    p2sh = String(decoded?.p2sh || decoded?.address || decoded?.addresses?.[0] || "").trim();
  } catch (err) {
    return { ok: false, error: `RPC decodescript required but failed: ${err.message}` };
  }

  if (!p2sh) return { ok: false, error: "RPC decodescript did not return a P2SH/t3 address" };
  if (p2sh !== t3) return { ok: false, error: `T3/redeem mismatch: decodescript=${p2sh}, source=${t3}` };

  return { ok: true, ...parsed, decodedAddress: p2sh, decoded };
}

function stablePlanHash(plan) {
  const stable = {
    type: plan.type || "btcz-coinbase-production-v1",
    rescueMode: normalizeRescueMode(plan.rescueMode || "coinbase_production"),
    t3Source: plan.t3Source,
    t3Return: plan.t3Return,
    redeemScript: plan.redeemScript,
    required: plan.required,
    total: plan.total,
    pubkeys: plan.pubkeys,
    customSshQuorum: plan.customSshQuorum || null,
    feePolicy: plan.feePolicy,
    transactionPolicy: plan.transactionPolicy || null,
    coinbasePlan: plan.coinbasePlan || null,
    scanFromHeight: plan.scanFromHeight || 0,
    ...(plan.zwalletMode ? {zwalletMode:plan.zwalletMode,zwalletBackup:plan.zwalletBackup||null} : {})
  };
  return crypto.createHash("sha256").update(JSON.stringify(stable)).digest("hex");
}


function sanitizeCustomSshQuorumForPublic(custom) {
  if (!custom || typeof custom !== "object" || !custom.enabled) return null;
  const keys = Array.isArray(custom.keys) ? custom.keys : [];
  return {
    enabled: true,
    source: custom.source || "",
    token: custom.token ? maskMiddle(String(custom.token), 12, 8) : "",
    keyholderId: custom.keyholderId || "",
    streamId: custom.streamId || "",
    streamName: custom.streamName || "",
    required: Number(custom.required || 3),
    total: Number(custom.total || 3),
    keys: keys.map((k, i) => ({
      slot: String(k?.slot || `K${i+1}`).toUpperCase(),
      fingerprint: String(k?.fingerprint || ""),
      comment: String(k?.comment || ""),
      masked: maskPubkey(k?.pubkey || "")
    }))
  };
}

function buildCustomSshQuorum(input, ssh, rescueMode, validation) {
  const custom = input && typeof input === "object" ? input : null;
  if (!custom || !custom.enabled) return null;
  const required = Number(custom.required || validation.required || 3);
  const total = Number(custom.total || validation.total || 3);
  const keysIn = Array.isArray(custom.keys) ? custom.keys : [];
  const keys = ["k1","k2","k3"].map((slot, i) => {
    const src = keysIn[i] || {};
    const pubkey = String(src.pubkey || ssh[slot]?.pubkey || "").trim();
    const parts = pubkey.split(/\s+/, 3);
    return {
      slot: String(src.slot || slot.toUpperCase()).toUpperCase(),
      pubkey,
      fingerprint: String(src.fingerprint || ssh[slot]?.fingerprint || ""),
      comment: String(src.comment || parts[2] || "")
    };
  });
  return {
    enabled: true,
    source: String(custom.source || "http_quorum_upload"),
    token: "",
    keyholderId: String(custom.keyholderId || ""),
    streamId: String(custom.streamId || ""),
    streamName: String(custom.streamName || ""),
    rescueMode,
    required,
    total,
    keys
  };
}

function publicRescuePlan(plan) {
  if (!plan) return null;
  return {
    ...plan,
    zwalletBackup:plan.zwalletBackup ? {zAddress:plan.zwalletBackup.zAddress,stream:plan.zwalletBackup.stream,threshold:3} : null,
    customSshQuorum: sanitizeCustomSshQuorumForPublic(plan.customSshQuorum),
    ssh: Object.fromEntries(Object.entries(plan.ssh || {}).map(([k, v]) => [k, {
      authorized: !!v?.authorized,
      type: v?.type || "",
      fingerprint: v?.fingerprint || "",
      masked: maskPubkey(v?.pubkey || "")
    }]))
  };
}

async function controllerCall(pathname, body = {}) {
  if (!RESCUE_CONTROLLER_URL) {
    return { ok: false, skipped: true, error: "RESCUE_CONTROLLER_URL is not configured" };
  }
  const res = await fetch(`${RESCUE_CONTROLLER_URL}${pathname}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  });
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
  if (!res.ok) throw new Error(data?.error || `controller HTTP ${res.status}`);
  return data;
}


async function controllerGet(pathname, signal) {
  if (!RESCUE_CONTROLLER_URL) {
    return { ok: false, skipped: true, error: "RESCUE_CONTROLLER_URL is not configured" };
  }
  const res = await fetch(`${RESCUE_CONTROLLER_URL}${pathname}`,{signal});
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
  if (!res.ok) throw new Error(data?.error || `controller HTTP ${res.status}`);
  return data;
}


const RESCUE_MIN_TEMPLATE_SYNC_PERCENT = Number(process.env.RESCUE_MIN_TEMPLATE_SYNC_PERCENT || 95);

async function assertRescueTemplateSyncReady() {
  let daemon = null;
  try {
    const d = await controllerGet('/api/controller/template-daemon/status');
    daemon = d?.daemon || d;
  } catch (err) {
    throw new Error(`template sync status unavailable: ${err.message}`);
  }
  const percent = Number(daemon?.verificationProgress || 0) * 100;
  if (!daemon?.running || !daemon?.rpcOk || !Number.isFinite(percent) || percent < RESCUE_MIN_TEMPLATE_SYNC_PERCENT) {
    throw new Error(`Template blockchain sync required: ${Number.isFinite(percent) ? percent.toFixed(2) : '0.00'}% / ${RESCUE_MIN_TEMPLATE_SYNC_PERCENT}%`);
  }
  return { ok: true, percent, daemon };
}

async function buildRescueNetworkStatus(t3Source, redeemScript) {
  const out = { rpcOk: false };
  try {
    out.currentHeight = await getCurrentBlockHeight();
    out.rpcOk = true;
  } catch (err) {
    out.rpcError = err.message;
    return out;
  }
  try {
    const utxos = await getAddressUtxos(t3Source, redeemScript, {
      enrich: true,
      batchSize: Number(req.query.enrichBatchSize || UTXO_ENRICH_BATCH_SIZE),
      delayMs: Number(req.query.enrichDelayMs ?? UTXO_ENRICH_DELAY_MS)
    });
    const coinbase = utxos.filter((u) => !!u.coinbase);
    out.utxoCount = utxos.length;
    out.coinbaseCount = coinbase.length;
    out.coinbaseAmount = Number(coinbase.reduce((a, u) => a + Number(u.amount || 0), 0).toFixed(8));
    out.minCoinbaseHeight = coinbase.length ? Math.min(...coinbase.map((u) => Number(u.height || 0)).filter(Boolean)) : 0;
  } catch (err) {
    out.utxoError = err.message;
  }
  return out;
}

app.get("/api/health", (req, res) => {
  res.json({ ok: true, time: nowIso() });
});

// v246: ultra-light health endpoint. No RPC, no filesystem scan, no SSH, no Docker.
// If this blocks, the Node event loop itself is wedged.
app.get("/healthz", (req, res) => {
  res.set('Cache-Control', 'no-store');
  res.type('text/plain').send('ok');
});

app.get("/api/streams/summary", async (req, res) => {
res.set("Cache-Control", "no-store");
  try {
    cleanupExpiredOrdersAndLocks();
    const out = {};

    for (const [key, info] of Object.entries(STREAMS)) {
      if (key === "CUSTOM") {
        out[key] = {
          address: "",
          balance: 0,
          received: 0,
          utxoCount: 0,
          status: "dynamic",
          health: estimateConsolidationHealth(0),
          keyholders: collectKeyholderActivity(key)
        };
        continue;
      }

      let balance = 0;
      let received = 0;
      let utxoCount = 0;

      try {
        const bal = await getAddressBalance(info.address);
        balance = bal.balance;
        received = bal.received;

        const utxos = await getAddressUtxos(info.address, info.redeemScript, { enrich: false });
        utxoCount = utxos.length;
      } catch (err) {
        console.error(`summary ${key} rpc error:`, err.message);
      }

      const orders = getOrders(key);
      const currentStatus = orders.some((o) => o.status === "openorder")
        ? "openorder"
        : orders.some((o) => o.status === "pending")
        ? "pending"
        : "idle";

      out[key] = {
        address: info.address,
        balance,
        received,
        utxoCount,
        status: currentStatus,
        health: estimateConsolidationHealth(utxoCount),
        keyholders: collectKeyholderActivity(key)
      };
    }

    res.json({ streams: out });
  } catch (err) {
    res.status(500).json({ error: err.message || "summary error" });
  }
});

app.post("/api/stream/:stream/summary", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();
    const stream = String(req.params.stream || "").toUpperCase();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });

    const runtime = getStreamRuntimeConfig(stream, req.body);
    if (!runtime?.address) return res.status(400).json({ error: "address is required" });

    const bal = await getAddressBalance(runtime.address);
    const utxos = await getAddressUtxos(runtime.address, runtime.redeemScript, { enrich: false });

    const orders = getOrders(stream).filter((o) => o.address === runtime.address);
    const status = orders.some((o) => o.status === "openorder")
      ? "openorder"
      : orders.some((o) => o.status === "pending")
      ? "pending"
      : "idle";

    res.json({
      address: runtime.address,
      balance: bal.balance,
      received: bal.received,
      utxoCount: utxos.length,
      status,
      health: estimateConsolidationHealth(utxos.length),
      keyholders: collectKeyholderActivity(stream)
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "stream summary error" });
  }
});

app.post("/api/stream/:stream/utxos", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();
    const stream = String(req.params.stream || "").toUpperCase();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });

    const runtime = getStreamRuntimeConfig(stream, req.body);
    if (!runtime?.address) return res.status(400).json({ error: "address is required" });

    const offset = Math.max(0, Number(req.query.offset || req.body?.offset || 0));
    const requestedLimit = Number(req.query.limit || req.body?.limit || 100);
    const showAll = String(req.query.showAll || req.body?.showAll || '').toLowerCase() === 'true';
    const maxLimit = showAll ? UTXO_SHOWALL_PAGE_LIMIT : UTXO_PAGE_LIMIT_MAX;
    const limit = Math.min(maxLimit, Math.max(1, requestedLimit || 100));

    const rawUtxos = await getAddressUtxos(runtime.address, runtime.redeemScript, { enrich: false });
    const total = rawUtxos.length;
    const page = rawUtxos.slice(offset, offset + limit);
    const enriched = await enrichUtxosWithSourceMeta(page, {
      batchSize: Number(req.query.enrichBatchSize || UTXO_ENRICH_BATCH_SIZE),
      delayMs: Number(req.query.enrichDelayMs ?? UTXO_ENRICH_DELAY_MS)
    });

    const locks = getLocks();
    const items = enriched.map((u) => {
      const lk = locks[lockKey(u.txid, u.vout)];
      return {
        ...u,
        locked: !!lk && (!lk.expiresAtTs || nowTs() <= lk.expiresAtTs),
        lock: lk || null
      };
    });

    const nextOffset = offset + items.length;
    res.json({
      items,
      total,
      offset,
      limit,
      nextOffset,
      hasMore: nextOffset < total,
      shown: nextOffset,
      spendableShown: items.filter((u) => !u.coinbase).length,
      coinbaseShown: items.filter((u) => !!u.coinbase).length
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "stream utxos error" });
  }
});

app.get("/api/z-addresses", async (req, res) => {
  try {
    const addresses = await rpcCall("z_listaddresses", []);
    res.json({ addresses: Array.isArray(addresses) ? addresses : [] });
  } catch (err) {
    res.status(500).json({ error: err.message || "z-list error" });
  }
});

app.post("/api/stream/:stream/shield-coinbase", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();
    const stream = String(req.params.stream || "").toUpperCase();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });

    const runtime = getStreamRuntimeConfig(stream, req.body);
    if (!runtime?.address) return res.status(400).json({ error: "address is required" });
    const zAddress = String(req.body?.zAddress || '').trim();
    if (!zAddress || !zAddress.startsWith('z')) {
      return res.status(400).json({ error: 'valid z-address is required' });
    }

    const utxos = await getAddressUtxos(runtime.address, runtime.redeemScript);
    const coinbaseUtxos = utxos.filter((u) => !!u.coinbase);
    if (!coinbaseUtxos.length) {
      return res.status(400).json({ error: 'no coinbase UTXO available to shield' });
    }

    const result = await rpcCall('z_shieldcoinbase', [runtime.address, zAddress]);
    res.json({ ok: true, result, coinbaseCount: coinbaseUtxos.length, fromAddress: runtime.address, zAddress });
  } catch (err) {
    res.status(500).json({ error: err.message || 'shield-coinbase error' });
  }
});

app.get("/api/stream/:stream/orders", (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();
    const stream = String(req.params.stream || "").toUpperCase();
    if (!STREAMS[stream] && stream !== "CUSTOM") {
      return res.status(404).json({ error: "unknown stream" });
    }
    res.json({ orders: getOrders(stream).map((o) => enrichOrderWithSigningMeta(publicOrder(o))) });
  } catch (err) {
    res.status(500).json({ error: err.message || "orders error" });
  }
});

app.get("/api/stream/:stream/order/:orderId", (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();
    const stream = String(req.params.stream || "").toUpperCase();
    const orderId = String(req.params.orderId || "").trim();

    if (!STREAMS[stream] && stream !== "CUSTOM") {
      return res.status(404).json({ error: "unknown stream" });
    }
    if (!orderId) return res.status(400).json({ error: "orderId is required" });

    const orders = getOrders(stream);
    const order = orders.find((o) => o.id === orderId);
    if (!order) return res.status(404).json({ error: "order not found" });

    const cli = buildCliCommands(order);
    const ownerToken = String(req.query.ownerToken || "").trim();
    const pin = normalizePin(req.query.pin || "");
    const ownerOk = !!ownerToken && ownerToken === String(order.ownerToken || "");
    const pinCheck = !ownerOk && pin.length === 3 ? verifyOrderPin(order,pin) : null;
    if (pinCheck) setOrders(stream,orders);
    const pinOk = !!pinCheck?.ok;
    res.json({
      order: enrichOrderWithSigningMeta(ownerViewOrder(order, ownerOk ? ownerToken : "", pinOk)),
      cli,
      ownerAuthorized: ownerOk,
      pinAccepted: pinOk
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "get order error" });
  }
});



app.post("/api/debug/custom-build", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();

    const stream = String(req.body?.stream || "CUSTOM").toUpperCase();
    const ctx = resolveStreamContext(stream, req.body);

    const info = {
      label: ctx.label,
      address: ctx.address,
      redeemScript: ctx.redeemScript || ""
    };

    const fee = Number(req.body?.fee || DEFAULT_FEE);
    const maxInputs = Number(req.body?.maxInputs || DEFAULT_MAX_INPUTS);
    const maxEstimatedBytes = Number(req.body?.maxEstimatedBytes || DEFAULT_MAX_ESTIMATED_BYTES);

    const utxos = await getAddressUtxos(info.address, info.redeemScript);
    const unlocked = utxos.filter((u) => !u.spendRestricted && !isInputLockedByOtherOrder(u.txid, u.vout));

    const pick = autoSelectForConsolidate(utxos, fee, maxInputs, maxEstimatedBytes);

    res.json({
      ok: true,
      ctx,
      fee,
      maxInputs,
      maxEstimatedBytes,
      utxoCount: utxos.length,
      unlockedCount: unlocked.length,
      firstUtxos: utxos.slice(0, 10),
      firstUnlocked: unlocked.slice(0, 10),
      pick
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "debug custom build error" });
  }
});

app.get("/api/stream/:stream/history", (req, res) => {
  try {
    const stream = String(req.params.stream || "").toUpperCase();
    if (!STREAMS[stream] && stream !== "CUSTOM") {
      return res.status(404).json({ error: "unknown stream" });
    }

    const offset = Math.max(0, Number(req.query.offset || 0));
    const limit = Math.min(100, Math.max(1, Number(req.query.limit || 25)));
    const items = getHistory(stream);
    const sliced = items.slice(offset, offset + limit).map((item) => ({
      ...enrichOrderWithSigningMeta(publicOrder(item)),
      cli: buildCliCommands(item)
    }));

    res.json({ history: sliced, total: items.length, offset, limit, hasMore: offset + limit < items.length });
  } catch (err) {
    res.status(500).json({ error: err.message || "history error" });
  }
});

app.post("/api/stream/:stream/build", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();

    const stream = String(req.params.stream || "").toUpperCase();

    let ctx;
    if (stream === "CUSTOM") {
      const address = String(req.body?.address || req.body?.customAddress || "").trim();
      const redeemScript = String(req.body?.redeemScript || req.body?.customRedeemScript || "").trim();

      if (!address) {
        return res.status(400).json({ error: "custom address missing" });
      }

      ctx = {
        streamKey: "CUSTOM",
        label: "Custom Multisig",
        address,
        redeemScript
      };
    } else {
      if (!streamExists(stream)) {
        return res.status(404).json({ error: "unknown stream" });
      }

      const s = streamInfo(stream);
      ctx = {
        streamKey: stream,
        label: s.label,
        address: s.address,
        redeemScript: s.redeemScript || ""
      };
    }

    const info = {
      label: ctx.label,
      address: ctx.address,
      redeemScript: ctx.redeemScript || ""
    };

    const direct = req.body?.transparentHandoff === true;
    const mode = String(req.body?.mode || "send").toLowerCase() === "consolidate" ? "consolidate" : "send";
    const destination = String(req.body?.destination || "").trim();
    const requestedAmount = Number(req.body?.amount || 0);
    const amount = mode === "consolidate" ? 0 : requestedAmount;
    const requestedFee = Number(req.body?.fee || DEFAULT_FEE);
    const feeTouched = !!req.body?.feeTouched;
    const locktime = Number(req.body?.locktime || 0);
    const expiryPreset = String(req.body?.expiryPreset || "24h");
    const manualExpiryHeight = req.body?.expiryheight;
    const currentBlock = await getCurrentBlockHeight();
    const expiryBlocks = Number(req.body?.expiryBlocks || 500);
    const feeRateSatByte = Number(req.body?.feeRateSatByte || 1);
    if (direct) {
      if (!["BP","ZF","MG"].includes(stream) || req.body?.sourceT3 !== info.address ||
          normalizeHex(req.body?.redeemScript) !== normalizeHex(info.redeemScript))
        return res.status(400).json({error:"TRANSPARENT_STREAM_CONFIG_MISMATCH"});
      const validation = await validateRedeemMatchesT3(info.address, info.redeemScript, {mode:"coinbase_production"});
      if (!validation.ok || ![2,3].includes(validation.required) || validation.total !== 3)
        return res.status(400).json({error:"TRANSPARENT_REDEEM_INVALID"});
      if (mode !== "send" || !Number.isFinite(amount) || amount <= 0 || amount !== Number(amount.toFixed(8)) ||
          !/^t[13][A-Za-z0-9]{20,}$/.test(destination) || destination === info.address || locktime !== 0 ||
          !Number.isInteger(expiryBlocks) || expiryBlocks < 1 || expiryBlocks > 10000 ||
          !Number.isInteger(feeRateSatByte) || feeRateSatByte < 1 || feeRateSatByte > 1000 ||
          !Number.isInteger(currentBlock) || currentBlock <= 0)
        return res.status(400).json({error:"TRANSPARENT_PARAMETERS_INVALID"});
      const destCheck = await rpcCall("validateaddress", [destination]);
      if (destCheck?.isvalid !== true) return res.status(400).json({error:"TRANSPARENT_DESTINATION_INVALID"});
    }
    const expiryheight = direct ? currentBlock + expiryBlocks : Number(
      manualExpiryHeight && Number(manualExpiryHeight) > 0
        ? Number(manualExpiryHeight)
        : currentBlock + blocksForPreset(expiryPreset)
    );
    const maxInputs = Number(req.body?.maxInputs || DEFAULT_MAX_INPUTS);
    const maxEstimatedBytes = Number(req.body?.maxEstimatedBytes || DEFAULT_MAX_ESTIMATED_BYTES);

    const utxos = await getAddressUtxos(info.address, info.redeemScript);

    let pick;
    if (direct) {
      // Verified non-coinbase, unlocked inputs only. Conservative 3/3 sizing also covers 2/3.
      const eligible = utxos.filter(isVerifiedTransparentUtxo)
        .filter(u => !isInputLockedByOtherOrder(u.txid,u.vout)).sort(oldestUtxoSort).slice(0,DEFAULT_MAX_INPUTS);
      pick = selectOldestRescueUtxos(eligible, {requestedAmount:amount,outputCount:2,feeRateSatByte,maxFee:0.001,maxBytes:RESCUE_GROUP_TARGET_BYTES,includeCoinbase:false});
      if (!pick.complete) return res.status(422).json({error:eligible.length ? "INSUFFICIENT_TRANSPARENT_FUNDS" : "NO_TRANSPARENT_UTXOS"});
      if (Math.ceil(pick.estimatedBytes*feeRateSatByte) > 100000) return res.status(422).json({error:"TRANSPARENT_FEE_CAP_EXCEEDED"});
    } else if (mode === "consolidate") {
      // première passe sans fee réel, juste pour choisir les inputs
      pick = autoSelectForConsolidate(utxos, 0, maxInputs, maxEstimatedBytes);
    } else {
      pick = autoSelectForSend(utxos, amount, requestedFee, maxInputs, maxEstimatedBytes);
    }

    if (!pick.selected.length) {
      return res.status(400).json({
        error: "Aucun UTXO disponible pour cette transaction",

        debug: {
          stream: ctx.streamKey,
          address: info.address,
          utxoCount: utxos.length,
          unlockedCount: utxos.filter((u) => !u.spendRestricted && !isInputLockedByOtherOrder(u.txid, u.vout)).length,
          requestedFee,
          maxInputs,
          maxEstimatedBytes
        }
      });
    }

    const inputs = pick.selected.map((u) => ({ txid: u.txid, vout: u.vout }));
    const inputCount = inputs.length;
    const outputCount = mode === "consolidate" ? 1 : 2;
    const estimatedBytes = estimateBytesMultisig(inputCount, outputCount, mode);
    const minimumFeeSats = Math.ceil(estimatedBytes);
    const feeSats = feeTouched
      ? Math.max(btczToZatoshi(requestedFee), minimumFeeSats)
      : minimumFeeSats;
    const fee = satsToBtcz(feeSats);

    if (direct) {
      // Exact fee-aware selection was already completed above.
    } else if (mode === "consolidate") {
      pick = autoSelectForConsolidate(utxos, fee, maxInputs, maxEstimatedBytes);
    } else {
      pick = autoSelectForSend(utxos, amount, fee, maxInputs, maxEstimatedBytes);
    }

    if (!pick.complete) {
      return res.status(400).json({
        error: mode === "consolidate"
          ? "Consolidation impossible avec la limite actuelle"
          : "Fonds insuffisants avec la limite actuelle"
      });
    }

    const restricted = pick.selected.filter((u) => !!u.spendRestricted);
    if (restricted.length) {
      return res.status(400).json({
        error: 'Coinbase UTXO must be shielded to a z-address first',
        restrictedUtxos: restricted.map((u) => ({ txid: u.txid, vout: u.vout, amount: u.amount, reason: u.restrictionReason }))
      });
    }

    const finalInputs = pick.selected.map((u) => ({ txid: u.txid, vout: u.vout }));
    const finalInputCount = finalInputs.length;
    const finalOutputCount = mode === "consolidate" ? 1 : 2;
    const finalEstimatedBytes = direct ? pick.estimatedBytes : estimateBytesMultisig(finalInputCount, finalOutputCount, mode);
    const finalMinimumFeeSats = Math.ceil(finalEstimatedBytes);
    const finalFeeSats = direct ? pick.feeSats : feeTouched
      ? Math.max(btczToZatoshi(requestedFee), finalMinimumFeeSats)
      : finalMinimumFeeSats;
    const finalFee = satsToBtcz(finalFeeSats);

    const outputs = buildOutputs(mode, info.address, destination, amount, finalFee, pick.totalInputs);
    if (direct && outputs[info.address] === 0) delete outputs[info.address];
    if (direct && (outputs[destination] !== amount || btczToZatoshi(pick.totalInputs) - Object.values(outputs).reduce((n,v)=>n+btczToZatoshi(v),0) !== finalFeeSats))
      return res.status(422).json({error:"TRANSPARENT_OUTPUT_MISMATCH"});
    const hex = await rpcCall("createrawtransaction", [finalInputs, outputs, locktime, expiryheight]);
    // Recheck after asynchronous RPC; never overwrite another order's concurrent lock.
    if (finalInputs.some(u=>isInputLockedByOtherOrder(u.txid,u.vout)))
      return res.status(409).json({error:"TRANSPARENT_INPUT_LOCKED_RETRY"});

    const finalEstimatedBytesValue = finalEstimatedBytes;
    const hexBytes = Math.ceil(String(hex || "").length / 2);
    const selectionNote = mode === "consolidate"
      ? "consolidate balaie les UTXO jusqu'à la limite; amount est ignoré; fee auto = 1 sat/byte"
      : "send prend le minimum d'UTXO nécessaire";

    const order = {
      id: txRefId(),
      ...(direct ? {transparentHandoff:true,destination,feeRateSatByte} : {destination}),
      stream: ctx.streamKey,
      address: info.address,
      redeemScript: info.redeemScript || "",
      requiredSigs: getRequiredSigsFromRedeem(info.redeemScript || ""),
      totalKeys: getTotalKeysFromRedeem(info.redeemScript || ""),
      mode,
      status: "pending",
      createdAt: nowIso(),
      createdTs: nowTs(),
      expiresAtTs: nowTs() + PENDING_MS,
      timerStopped: false,
      unsignedHex: hex,
      unsignedHash: hashHex(hex),
      inputs: finalInputs,
      selectedUtxos: pick.selected,
      outputs,
      amount: Number(amount.toFixed(8)),
      fee: Number(finalFee.toFixed(8)),
      feeSats: Number(finalFeeSats),
      feeAuto: direct || !feeTouched,
      feeMode: direct ? "transparent-sat-per-byte" : feeTouched ? "manual_or_min_1sat_per_byte" : "auto_min_1sat_per_byte",
      totalInputs: Number(pick.totalInputs.toFixed(8)),
      change: mode === "consolidate"
        ? Number((pick.totalInputs - finalFee).toFixed(8))
        : Number((pick.totalInputs - amount - finalFee).toFixed(8)),
      keyholder1Hex: "",
      keyholder2Hex: "",
      keyholder3Hex: "",
      keyholder1AtTs: 0,
      keyholder2AtTs: 0,
      keyholder3AtTs: 0,
      signedCount: 0,
      finalHex: "",
      txid: "",
      inputCount: finalInputCount,
      outputCount: Object.keys(outputs).length,
      estimatedBytes: finalEstimatedBytes,
      hexBytes,
      selectionNote,
      requestedAmount: Number(requestedAmount.toFixed(8)),
      currentBlock,
      expiryPreset: direct ? "custom" : expiryPreset,
      expiryheight,
      address: info.address,
      redeemScript: info.redeemScript || "",
      requiredSigs: getRequiredSigsFromRedeem(info.redeemScript || ""),
      totalKeys: getTotalKeysFromRedeem(info.redeemScript || ""),
      pin: normalizePin(req.body?.customPin || "") || generateOrderPin(),
      pinFails: 0,
      pinCooldownUntil: 0,
      ownerToken: generateOwnerToken(),
      summaryText: [
        `Mode: ${mode}`,
        `Requested amount: ${Number(requestedAmount || 0).toFixed(8)} BTCZ`,
        `Effective amount: ${Number(amount || 0).toFixed(8)} BTCZ`,
        `Fee: ${Number(finalFee || 0).toFixed(8)} BTCZ`,
        `Total inputs: ${Number(pick.totalInputs || 0).toFixed(8)} BTCZ`,
        `Change: ${mode === "consolidate" ? Number((pick.totalInputs - finalFee).toFixed(8)) : Number((pick.totalInputs - amount - finalFee).toFixed(8))} BTCZ`,
        `Inputs used: ${finalInputCount}`,
        `Outputs used: ${Object.keys(outputs).length}`,
        `Estimated bytes: ${finalEstimatedBytes}`,
        `Fee sats: ${finalFeeSats}`,
        `Fee mode: ${direct ? feeRateSatByte+" sat/byte" : mode === "consolidate" ? "1 sat/byte" : "manual or minimum 1 sat/byte"}`,
        `HEX bytes: ${hexBytes}`,
        `Current block: ${currentBlock}`,
        `Expiry preset: ${direct ? "custom" : expiryPreset}`,
        `Expiry height: ${expiryheight}`,
        `Note: ${selectionNote}`
      ].join("\n")
    };

    const orders = getOrders(ctx.streamKey);
    orders.unshift(order);
    setOrders(ctx.streamKey, orders);
    lockInputsForOrder(order);

    const cli = buildCliCommands(order);

    res.json({
      ok: true,
      order: enrichOrderWithSigningMeta(ownerViewOrder(order, order.ownerToken)),
      hex,
      inputs: finalInputs,
      selectedUtxos: pick.selected,
      outputs,
      totalInputs: order.totalInputs,
      amount: order.amount,
      fee: order.fee,
      feeSats: order.feeSats,
      feeAuto: order.feeAuto,
      feeMode: order.feeMode,
      change: order.change,
      estimatedBytes: order.estimatedBytes,
      hexBytes: order.hexBytes,
      inputCount: order.inputCount,
      outputCount: order.outputCount,
      selectionNote: order.selectionNote,
      summaryText: order.summaryText,
      currentBlock: order.currentBlock,
      expiryPreset: order.expiryPreset,
      expiryheight: order.expiryheight,
      cli,
      pin: order.pin,
      ownerToken: order.ownerToken
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "build error" });
  }
});

app.post("/api/decoderawtransaction", async (req, res) => {
  try {
    const hex = String(req.body?.hex || "").trim();
    if (!hex) return res.status(400).json({ error: "hex is required" });
    const orderId = String(req.body?.orderId || "").trim();
    if (!orderId) return res.json({ result: await decodeHex(hex) });
    const stream = String(req.body?.stream || "").toUpperCase();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });
    const { order } = findOrderIndex(stream, orderId);
    if (!order) return res.status(404).json({ error: "order not found" });
    const validation = await validateSubmittedHex(order, hex);
    if (!validation.ok) return res.status(400).json({ error: validation.reason });
    const signing = deriveSigningMetaFromDecoded(validation.decoded, getEffectiveRedeemScript(order));
    res.json({ result: validation.decoded, signing });
  } catch (err) {
    res.status(500).json({ error: err.message || "decoderawtransaction error" });
  }
});

app.post("/api/stream/:stream/submit-keyholder", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();

    const stream = String(req.params.stream || "").toUpperCase();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });

    const orderId = String(req.body?.orderId || "").trim();
    const slot = Number(req.body?.slot || 0);
    const hex = String(req.body?.hex || "").trim();

    if (![1, 2, 3].includes(slot)) return res.status(400).json({ error: "slot must be 1, 2 or 3" });
    if (!orderId) return res.status(400).json({ error: "orderId is required" });
    if (!hex) return res.status(400).json({ error: "hex is required" });

    let { orders, index: idx, order } = findOrderIndex(stream, orderId);
    if (idx === -1) return res.status(404).json({ error: "order not found" });

    const pinCheck = verifyOrderPin(order, req.body?.pin);
    if (!pinCheck.ok) {
      setOrders(stream, orders);
      return res.status(pinCheck.status).json({ error: pinCheck.error });
    }

    if (order.status === "broadcasted") return res.status(400).json({ error: "order already broadcasted" });
    if (order[`keyholder${slot}Hex`]) return res.status(400).json({ error: `K${slot} already submitted` });

    const validation = await validateSubmittedHex(order, hex);
    if (!validation.ok) return res.status(400).json({ error: validation.reason || "invalid keyholder hex" });

    const effectiveRedeem = getEffectiveRedeemScript(order);
    const analysis = deriveSigningMetaFromDecoded(validation.decoded, effectiveRedeem);
    if (analysis.signedCount !== slot) {
      return res.status(400).json({ error: `K${slot} requires exactly ${slot}of${analysis.totalKeys} signed` });
    }

    // RPC validation yields; another signer may have submitted meanwhile.
    const originalHex = order.unsignedHex;
    ({ orders, index: idx, order } = findOrderIndex(stream, orderId));
    if (!order || order.unsignedHex !== originalHex) return res.status(409).json({ error: "order changed; reload" });
    if (order.status === "broadcasted" || order.finalHex || order[`keyholder${slot}Hex`] || Number(order.signedCount || 0) !== slot - 1) {
      return res.status(409).json({ error: "signature stage changed; reload" });
    }

    order.address = getEffectiveAddress(order);
    order.redeemScript = effectiveRedeem;
    order.requiredSigs = analysis.requiredSigs;
    order.totalKeys = analysis.totalKeys;
    order[`keyholder${slot}Hex`] = hex;
    order[`keyholder${slot}AtTs`] = nowTs();
    order.signedCount = analysis.signedCount;

    if (analysis.signedCount >= 1 && order.status === "pending") {
      order.status = "openorder";
      order.timerStopped = true;
      order.expiresAtTs = nowTs() + OPENORDER_MS;
      refreshLocksForOrder(order);
    }

    if (analysis.complete && !order.finalHex) {
      order.finalHex = hex;
      order.status = "complete";
    }

    orders[idx] = order;
    setOrders(stream, orders);

    res.json({ ok: true, order: enrichOrderWithSigningMeta(ownerViewOrder(order, String(req.body?.ownerToken || ""), true)) });
  } catch (err) {
    res.status(500).json({ error: err.message || "submit-keyholder error" });
  }
});

app.post("/api/stream/:stream/finalize", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();

    const stream = String(req.params.stream || "").toUpperCase();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });

    const orderId = String(req.body?.orderId || "").trim();
    const finalHex = String(req.body?.finalHex || "").trim();

    if (!orderId) return res.status(400).json({ error: "orderId is required" });
    if (!finalHex) return res.status(400).json({ error: "finalHex is required" });

    const { orders, index: idx, order } = findOrderIndex(stream, orderId);
    if (idx === -1) return res.status(404).json({ error: "order not found" });

    const pinCheck = verifyOrderPin(order, req.body?.pin);
    if (!pinCheck.ok) {
      setOrders(stream, orders);
      return res.status(pinCheck.status).json({ error: pinCheck.error });
    }

    const validation = await validateSubmittedHex(order, finalHex);
    if (!validation.ok) return res.status(400).json({ error: validation.reason || "invalid final hex" });

    const effectiveRedeem = getEffectiveRedeemScript(order);
    const analysis = deriveSigningMetaFromDecoded(validation.decoded, effectiveRedeem);
    if (analysis.signedCount < analysis.requiredSigs) {
      return res.status(400).json({ error: "Not enough signatures for this redeem script" });
    }

    order.address = getEffectiveAddress(order);
    order.redeemScript = effectiveRedeem;
    order.requiredSigs = analysis.requiredSigs;
    order.totalKeys = analysis.totalKeys;
    order.finalHex = finalHex;
    order.signedCount = analysis.signedCount;
    order.status = "final";
    order.timerStopped = true;
    order.expiresAtTs = nowTs() + OPENORDER_MS;
    orders[idx] = order;
    setOrders(stream, orders);
    refreshLocksForOrder(order);

    res.json({ ok: true, order: enrichOrderWithSigningMeta(ownerViewOrder(order, String(req.body?.ownerToken || ""))) });
  } catch (err) {
    res.status(500).json({ error: err.message || "finalize error" });
  }
});

app.post("/api/stream/:stream/broadcast", async (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();

    const stream = String(req.params.stream || "").toUpperCase();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });

    const orderId = String(req.body?.orderId || "").trim();
    if (!orderId) return res.status(400).json({ error: "orderId is required" });

    const { orders, index: idx, order } = findOrderIndex(stream, orderId);
    if (idx === -1) return res.status(404).json({ error: "order not found" });

    const pinCheck = verifyOrderPin(order, req.body?.pin);
    if (!pinCheck.ok) {
      setOrders(stream, orders);
      return res.status(pinCheck.status).json({ error: pinCheck.error });
    }

    const orderOwnerToken = String(req.body?.ownerToken || "");
    const finalHex = String(req.body?.finalHex || order.finalHex || "").trim();
    if (!finalHex) return res.status(400).json({ error: "finalHex is required" });

    const validation = await validateSubmittedHex(order, finalHex);
    if (!validation.ok) return res.status(400).json({ error: validation.reason || "invalid broadcast hex" });

    const effectiveRedeem = getEffectiveRedeemScript(order);
    const analysis = deriveSigningMetaFromDecoded(validation.decoded, effectiveRedeem);
    if (analysis.signedCount < analysis.requiredSigs) {
      return res.status(400).json({ error: 'final hex is not complete enough to broadcast' });
    }

    const txid = await rpcCall("sendrawtransaction", [finalHex]);

    order.address = getEffectiveAddress(order);
    order.redeemScript = effectiveRedeem;
    order.requiredSigs = analysis.requiredSigs;
    order.totalKeys = analysis.totalKeys;
    order.finalHex = finalHex;
    order.signedCount = analysis.signedCount;
    order.txid = txid;
    order.status = "broadcasted";
    order.timerStopped = true;
    order.broadcastAt = nowIso();

    pushHistory(stream, order);

    orders.splice(idx, 1);
    setOrders(stream, orders);
    unlockInputsForOrder(order);

    res.json({ ok: true, txid, order: enrichOrderWithSigningMeta(ownerViewOrder(order, orderOwnerToken)) });
  } catch (err) {
    res.status(500).json({ error: err.message || "broadcast error" });
  }
});

app.delete("/api/stream/:stream/order/:orderId", express.json({ limit: "1mb" }), (req, res) => {
  try {
    cleanupExpiredOrdersAndLocks();

    const stream = String(req.params.stream || "").toUpperCase();
    const orderId = String(req.params.orderId || "").trim();

    if (!STREAMS[stream] && stream !== "CUSTOM") {
      return res.status(404).json({ error: "unknown stream" });
    }
    if (!orderId) return res.status(400).json({ error: "orderId is required" });

    const { orders, index: idx, order } = findOrderIndex(stream, orderId);
    if (idx === -1) return res.status(404).json({ error: "order not found" });

    const pinCheck = verifyOrderPin(order, req.body?.pin || req.query.pin);
    if (!pinCheck.ok) {
      setOrders(stream, orders);
      return res.status(pinCheck.status).json({ error: pinCheck.error });
    }
    if (String(order.status || '').toLowerCase() === 'broadcasted' || order.txid) {
      return res.status(400).json({ error: 'broadcasted orders cannot be cancelled' });
    }
    unlockInputsForOrder(order);
    orders.splice(idx, 1);
    setOrders(stream, orders);

    res.json({ ok: true });
  } catch (err) {
    res.status(500).json({ error: err.message || "delete order error" });
  }
});

app.post("/api/stream/:stream/order/:orderId/access", (req, res) => {
  try {
    const stream = String(req.params.stream || "").toUpperCase();
    const orderId = String(req.params.orderId || "").trim();
    if (!streamExists(stream)) return res.status(404).json({ error: "unknown stream" });
    const { orders, order } = findOrderIndex(stream, orderId);
    if (!order) return res.status(404).json({ error: "order not found" });

    const ownerToken = String(req.body?.ownerToken || "").trim();
    const pin = normalizePin(req.body?.pin || "");
    const ownerOk = !!ownerToken && ownerToken === String(order.ownerToken || "");
    const pinCheck = !ownerOk && pin.length === 3 ? verifyOrderPin(order,pin) : null;
    if (pinCheck) setOrders(stream,orders);
    const pinOk = !!pinCheck?.ok;

    res.json({
      ok: ownerOk || pinOk,
      ownerAuthorized: ownerOk,
      pinAccepted: pinOk,
      cli: buildCliCommands(order),
      order: enrichOrderWithSigningMeta(ownerViewOrder(order, ownerOk ? ownerToken : "", pinOk))
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "order access error" });
  }
});



app.get("/coinbase-rescue", (req, res) => {
  res.sendFile(path.join(__dirname, "public", "coinbase-rescue.html"));
});




function bitcoinzCliBroadcast(finalHex) {
  const hex = String(finalHex || '').trim();
  const cli = process.env.BTCZ_CLI_PATH || process.env.BTCZ_CLI || path.join(process.env.BTCZ_BIN_HOST_DIR || '/root/btcz-bin', 'bitcoinz-cli');
  const rpc = rpcEnvConfig();
  const results = [];

  // v200: use the same local-first RPC candidates as JSON-RPC.
  // Docker containers should broadcast through host.docker.internal/host-gateway first.
  // WireGuard 10.99.0.1 is only a remote fallback.
  for (const host of rpcHostCandidates()) {
    const args = [
      `-rpcconnect=${host}`,
      `-rpcport=${rpc.port}`,
      `-rpcuser=${rpc.user}`,
      `-rpcpassword=${rpc.password}`,
      'sendrawtransaction',
      hex,
    ];
    const r = spawnSync(cli, args, { encoding: 'utf8', timeout: Number(process.env.BTCZ_BROADCAST_TIMEOUT_MS || 30000) });
    const stdout = String(r.stdout || '').trim();
    const stderr = String(r.stderr || '').trim();
    const publicArgs = args.map(a => a.startsWith('-rpcpassword=') ? '-rpcpassword=***' : a);
    if (r.status === 0 && /^[0-9a-fA-F]{64}$/.test(stdout)) {
      return { ok: true, txid: stdout, method: 'bitcoinz-cli-rpc-env', cli, rpcHost: host, rpcPort: rpc.port, rpcUser: rpc.user, args: publicArgs };
    }
    const msg = [stderr, stdout].filter(Boolean).join('\\n').trim() || `bitcoinz-cli exited ${r.status}`;
    results.push({ ok:false, error: msg, status: r.status, method:'bitcoinz-cli-rpc-env', cli, rpcHost: host, rpcPort: rpc.port, rpcUser: rpc.user, args: publicArgs });
  }
  return results[results.length - 1] || { ok:false, error:'no RPC host candidates for bitcoinz-cli broadcast', method:'bitcoinz-cli-rpc-env', cli };
}

async function broadcastViaOriginalSyncedRpc(finalHex) {
  const hex = String(finalHex || '').trim();
  const attempts = [];
  const rpc = rpcEnvConfig();
  try {
    const txid = await rpcCall('sendrawtransaction', [hex]);
    return { ok: true, txid, method: 'json-rpc-env', rpcHost: rpc.host, rpcPort: rpc.port, rpcUser: rpc.user, attempts: [{ method: 'json-rpc-env', ok: true, rpcHost: rpc.host, rpcPort: rpc.port, rpcUser: rpc.user }] };
  } catch (err) {
    attempts.push({ method: 'json-rpc-env', ok: false, error: err.message || String(err), rpcHost: rpc.host, rpcPort: rpc.port, rpcUser: rpc.user });
  }
  const cliResult = bitcoinzCliBroadcast(hex);
  attempts.push(cliResult);
  if (cliResult.ok) return { ok: true, txid: cliResult.txid, method: cliResult.method, attempts, rpcHost: rpc.host, rpcPort: rpc.port, rpcUser: rpc.user };

  // v81: if broadcast was already accepted by a previous/manual attempt, do not
  // keep the UI stuck in awaiting_broadcast.  Decode the txid from the signed hex
  // and mark it as broadcasted only for the known duplicate/already-seen errors.
  const joinedErrors = attempts.map(a => a.error || '').join(' | ');
  if (/already|duplicate|txn-already-known|transaction already in block/i.test(joinedErrors)) {
    try {
      const decoded = await rpcCall('decoderawtransaction', [hex]);
      if (decoded?.txid && /^[0-9a-fA-F]{64}$/.test(decoded.txid)) {
        return { ok: true, txid: decoded.txid, method: 'already-known-decoded', attempts, rpcHost: rpc.host, rpcPort: rpc.port, rpcUser: rpc.user };
      }
    } catch (decodeErr) {
      attempts.push({ method: 'decoderawtransaction-after-duplicate', ok:false, error: decodeErr.message || String(decodeErr), rpcHost: rpc.host, rpcPort: rpc.port, rpcUser: rpc.user });
    }
  }

  const e = new Error(`broadcast failed: ${attempts.map(a => `${a.method}@${a.rpcHost || '?'}:${a.rpcPort || '?'}: ${a.error || a.txid || 'unknown'}`).join(' | ')}`);
  e.attempts = attempts;
  throw e;
}

async function processDirectFastBroadcast(active) {
  if (!active?.sessionId) return null;
  const dir = rescueSessionDir(active.sessionId);
  const reqFile = path.join(dir, "broadcast_request.json");
  const txFile = path.join(dir, "txids.json");
  const errFile = path.join(dir, "broadcast_error.json");
  if (fs.existsSync(txFile)) return readJson(txFile, null);
  if (!fs.existsSync(reqFile)) return null;
  const req = readJson(reqFile, null);
  const signedHex = String(req?.signedHex || "").trim();
  if (!/^[0-9a-fA-F]+$/.test(signedHex) || signedHex.length < 20) {
    const err = { ok:false, error:"invalid or missing signedHex in broadcast_request.json", updatedAt: nowIso() };
    writeJson(errFile, err);
    return null;
  }
  try {
    const br = await broadcastViaOriginalSyncedRpc(signedHex);
    const txid = br.txid;
    const url = `${process.env.BTCZ_EXPLORER_URL || "https://explorer.example.invalid"}/tx/${txid}`;
    const payload = { txids:[{ type:"direct_fast_offline_signed_broadcast", txid, url, explorerUrl:url, phase:"broadcasted" }], broadcastBy:"original_synced_rpc", broadcastMethod: br.method, broadcastAttempts: br.attempts || [{ method: br.method, ok: true }], updatedAt: nowIso() };
    writeJson(txFile, payload);
    try {
      fs.mkdirSync(path.join(dir, "debug"), { recursive: true });
      fs.appendFileSync(path.join(dir, "debug", "hex-history.jsonl"), JSON.stringify({ ts: nowIso(), stage: "sendrawtransaction", message: "Broadcast accepted by original synced RPC.", payload: { txid, url }, extra: { broadcastBy: "original_synced_rpc" } }) + "\n");
    } catch {}
    const stFile = rescueSessionStatusFile(active.sessionId);
    const st = readJson(stFile, {});
    writeJson(stFile, { ...st, phase:"broadcasted", keyholders:{ k1:"received", k2:"received", k3:"received" }, txids:payload.txids, broadcastBy:payload.broadcastBy, updatedAt: nowIso() });
    writeRescueStatus({ phase:"broadcasted", sessionId:active.sessionId, keyholders:{ k1:"received", k2:"received", k3:"received" }, txids:payload.txids, broadcastBy:payload.broadcastBy });
    try { pushDedicatedHostBroadcastResult(active.sessionId, readJson(stFile, active.status || {})); } catch {}
    try { active.status = readJson(stFile, active.status || {}); } catch {}
    return payload;
  } catch (err) {
    const payload = { ok:false, error:err.message || String(err), attempts: err.attempts || [], updatedAt: nowIso(), broadcastBy:"original_synced_rpc" };
    writeJson(errFile, payload);
    const stFile = rescueSessionStatusFile(active.sessionId);
    const st = readJson(stFile, {});
    writeJson(stFile, { ...st, phase:"broadcast_failed", keyholders:{ k1:"received", k2:"received", k3:"received" }, broadcastError:payload, updatedAt: nowIso() });
    writeRescueStatus({ phase:"broadcast_failed", sessionId:active.sessionId, keyholders:{ k1:"received", k2:"received", k3:"received" }, broadcastError:payload });
    try { pushDedicatedHostBroadcastResult(active.sessionId, readJson(stFile, active.status || {})); } catch {}
    try { active.status = readJson(stFile, active.status || {}); } catch {}
    return null;
  }
}

let RESCUE_BROADCAST_SCAN_RUNNING = false;
async function processPendingRescueBroadcasts() {
  if (RESCUE_BROADCAST_SCAN_RUNNING) return;
  RESCUE_BROADCAST_SCAN_RUNNING = true;
  // v81: broadcast must not depend only on a browser refresh. Scan all live/recent
  // sessions and process broadcast_request.json as soon as K3 produced final hex.
  try {
    const current = readJson(RESCUE_CURRENT_FILE, null);
    const ids = current?.sessionId ? [current.sessionId] : [];
    for (const id of ids) {
      const dir = rescueSessionDir(id);
      // v179: pull remote host artifacts first; dedicated-host sessions write
      // broadcast_request.json on 10.99.0.2, not directly in the VPS data dir.
      try { syncDedicatedHostSessionArtifacts(id, readJson(path.join(dir, 'status.json'), {})); } catch {}
      if (["verify","return"].includes(readJson(path.join(dir,'plan.json'),{})?.zwalletMode)) continue;
      if (!fileExistsNonEmpty(path.join(dir, 'broadcast_request.json'))) continue;
      if (fileExistsNonEmpty(path.join(dir, 'txids.json'))) continue;
      await processDirectFastBroadcast({ sessionId: id, dir, status: readJson(path.join(dir, 'status.json'), {}), plan: readJson(path.join(dir, 'plan.json'), null), source: 'broadcast-scanner' });
    }
  } catch (err) {
    try { console.error('[rescue-broadcast-scanner]', err.message || err); } catch {}
  } finally {
    RESCUE_BROADCAST_SCAN_RUNNING = false;
  }
}

setInterval(processPendingRescueBroadcasts, Number(process.env.RESCUE_BROADCAST_SCAN_MS || 15000));
setTimeout(processPendingRescueBroadcasts, 5000);


app.post("/api/rescue/broadcast", async (req, res) => {
  try {
    ensureRescueDir();
    let active = activeFromCurrentSessionPointer(readJson(RESCUE_CURRENT_FILE, null));
    if (!active) return res.status(404).json({ error:"no active rescue session" });
    syncDedicatedHostSessionArtifacts(active.sessionId, active.status || {});
    active = activeFromCurrentSessionPointer({sessionId:active.sessionId,plan:active.plan}) || active;
    const result = await processDirectFastBroadcast(active);
    syncDedicatedHostSessionArtifacts(active.sessionId, active.status || {});
    if (!result) {
      const err = readJson(path.join(active.dir, "broadcast_error.json"), null);
      return res.status(500).json({ ok:false, error:err?.error || "broadcast not completed", broadcastError:err });
    }
    res.json({ ok:true, ...result });
  } catch (err) {
    res.status(500).json({ error:err.message || "rescue broadcast error" });
  }
});

// v297: private, read-only wizard telemetry. Never accept tokens in URLs.
app.get("/api/rescue/live-dashboard", (req,res) => {
  res.set("Cache-Control","no-store");
  const match = /^Bearer ([a-f0-9]{64})$/.exec(req.get("Authorization") || "");
  if (!match) return res.status(401).json({error:"Private dashboard link required"});
  const snapshot = require("./bin/rescue-live-web").readLiveDashboard(path.join(DATA_DIR,"ssh-portal","live-dashboard"),match[1]);
  if (!snapshot) return res.status(404).json({error:"Private dashboard unavailable or expired"});
  return res.json(snapshot);
});

// Compact multisig status: local durable state only, no SSH/RPC on a browser poll.
app.get("/api/rescue/summary", (req,res) => {
  res.set("Cache-Control","no-store");
  try {
    const current=readJson(RESCUE_CURRENT_FILE,null);
    const sid=current?.sessionId;
    const {summarize}=require("./bin/rescue-summary");
    if(!sid || !/^rescue-[0-9]+-[a-f0-9]{8}$/.test(sid)) return res.json(summarize({}));
    const dir=rescueSessionDir(sid);
    const archive=readJson(path.join(dir,"receipt-txids.json"),{});
    const liveRoot=path.join(DATA_DIR,"ssh-portal","live-dashboard");
    const bearer=/^Bearer ([a-f0-9]{64})$/.exec(req.get("Authorization")||"");
    const telemetry=require("./bin/rescue-live-web");
    if(bearer) {
      const privateSample=telemetry.readLiveDashboard(liveRoot,bearer[1]);
      if(!privateSample || privateSample.sessionId!==sid) return res.status(409).json({error:"Private session unavailable or no longer current"});
    }
    const live=telemetry.readPublicDashboard(liveRoot,sid);
    const relayPort=telemetry.readSigningRelayPort(liveRoot,sid);
    return res.json(summarize({sid,plan:readJson(path.join(dir,"plan.json"),current.plan||{}),
      status:readJson(path.join(dir,"status.json"),{}),safe:readJson(path.join(dir,"safe-debug","status.json"),{}),
      archive:archive?.sessionId===sid?archive.txids:[],
      broadcast:readJson(path.join(dir,"txids.json"),{})?.txids,
      cleaned:readJson(path.join(dir,"host-cleaned.json"),{}),live,relayPort}));
  } catch { return res.status(500).json({error:"Rescue status unavailable"}); }
});

// Independent, bounded infrastructure health checks. No Docker starts on a status poll.
const {projectInfrastructure,createInfrastructureCache}=require("./bin/rescue-infrastructure");
const readRescueInfrastructure=createInfrastructureCache(async()=>{
  const [template,reference]=await Promise.allSettled([
    controllerGet('/api/controller/template-daemon/status?readonly=1',AbortSignal.timeout(6500)),
    rpcCall('getblockchaininfo',[],AbortSignal.timeout(4500))
  ]);
  return projectInfrastructure({
    template:template.status==='fulfilled'?template.value?.daemon:null,
    reference:reference.status==='fulfilled'?reference.value:null,
    templatePort:templateRpcEnvConfig().port,referencePort:rpcEnvConfig().port,
    wireguardPort:process.env.BTCZ_WG_LISTEN_PORT||'51820'
  });
});
app.get("/api/rescue/infrastructure",async(req,res)=>{
  res.set("Cache-Control","no-store");
  try { res.json(await readRescueInfrastructure()); }
  catch { res.status(503).json({error:"Infrastructure status unavailable"}); }
});

app.get("/api/rescue/status", async (req, res) => {
  try {
    res.set('Cache-Control', 'no-store, no-cache, must-revalidate, proxy-revalidate');
    res.set('Pragma', 'no-cache');
    res.set('Expires', '0');
    ensureRescueDir();
    const globalCurrent = readJson(RESCUE_CURRENT_FILE, null);
    let active = globalCurrent?.sessionId ? activeFromCurrentSessionPointer(globalCurrent) : null;
    let artifactPull = null;
    // v179/v192: when the active rescue runs on the dedicated WireGuard host,
    // final hex/status files live on that host. Pull non-secret artifacts into
    // the VPS session dir before deciding phase/broadcast/UI state.
    if (active) {
      // v246: status polling must never block the WebUI on SSH/tar/RPC.
      // Remote artifact pulls and broadcast processing are handled by the background
      // scanner; callers may opt in with ?pull=1 for manual refresh.
      if (String(req.query.pull || '') === '1') {
        artifactPull = syncDedicatedHostSessionArtifacts(active.sessionId, active.status || {});
        active = activeFromCurrentSessionPointer({ sessionId: active.sessionId, plan: active.plan }) || active;
      } else {
        artifactPull = { ok:false, skipped:true, reason:'status_poll_nonblocking_v246' };
      }
    }
    let rawStatus0 = active?.status || { phase: "idle" };
    // v249: if the dedicated host safe-debug bundle was pulled, its redacted
    // status.json is a better keyholder source than the stale VPS placeholder.
    if (active?.dir) {
      const hostSafeStatus = readJson(path.join(active.dir, "safe-debug", "status.json"), null);
      const localReceived = ["k1","k2","k3"].filter(k => String(rawStatus0?.keyholders?.[k] || "") === "received").length;
      const hostReceived = ["k1","k2","k3"].filter(k => String(hostSafeStatus?.keyholders?.[k] || "") === "received").length;
      if (hostSafeStatus?.sessionId === active.sessionId && hostReceived > localReceived) rawStatus0 = { ...rawStatus0, ...hostSafeStatus, keyholders: { ...(rawStatus0.keyholders || {}), ...(hostSafeStatus.keyholders || {}) } };
    }
    const rawStatus = enrichStatusWithArtifacts(rawStatus0, active);
    const forcedFinalHex = active?.dir ? readDirectFinalHexForSession(active.dir) : "";
    if (forcedFinalHex) {
      rawStatus.debugFiles = { ...(rawStatus.debugFiles || {}), directFinalHex: forcedFinalHex };
      if (!rawStatus.txids?.length && !rawStatus.broadcastError) rawStatus.phase = rawStatus.phase || "awaiting_broadcast";
      if (["ssh_start_authorized", "prepared", "waiting_keys", "keys_ready"].includes(String(rawStatus.phase || ""))) {
        rawStatus.phase = "awaiting_broadcast";
      }
      rawStatus.keyholders = { ...(rawStatus.keyholders || {}), k1: "received", k2: "received", k3: "received" };
    }
    const status = sanitizeRescueStatusForPublic({
      ...rawStatus,
      sessionId: rawStatus.sessionId || active?.sessionId || globalCurrent?.sessionId || ""
    });

    // If the controller global status has an old stale lock error, do not let it mask
    // the real active session status. The session status.json is source of truth after START.
    if (active && status.error && /rescue already running/i.test(String(status.error))) {
      delete status.error;
    }
    status.statusSource = active?.source || "global";

    // v171: dedicated-host Docker lives on the WireGuard host, not on the VPS.
    // Surface the remote Docker state in the same WebUI status so it no longer
    // shows "stopped" while the host container is actually running.
    const remoteDocker = (active?.sessionId || status.sessionId) ? getDedicatedHostDockerStatus(active?.sessionId || status.sessionId, status) : null;
    if (remoteDocker?.running) {
      status.remoteDocker = remoteDocker;
      status.docker = remoteDocker.docker;
      status.container = status.container || remoteDocker.container;
    } else if (remoteDocker) {
      status.remoteDocker = remoteDocker;
    }

    const planForNetwork = active?.plan || globalCurrent?.plan || null;
    const template = readJson(RESCUE_TEMPLATE_STATUS_FILE, { exists: false });
    let network = {};
    let binaries = {};
    let daemon = {};
    try { binaries = await controllerGet('/api/controller/binaries/status'); } catch (err) { binaries = { ok:false, error: err.message }; }
    try { daemon = await controllerGet('/api/controller/template-daemon/status'); } catch (err) { daemon = { ok:false, error: err.message }; }

    // v188: keep node RPC and template daemon status strictly separated.
    // Node RPC (/home/node/.bitcoinz, normally host.docker.internal:1979 from VPS Docker) is used for
    // height/broadcast. Template daemon status must come only from the template
    // daemon/controller and must NOT be filled from the node RPC.

    if (planForNetwork?.t3Source) {
      network = await buildRescueNetworkStatus(planForNetwork.t3Source, planForNetwork.redeemScript);
    } else {
      try { network.currentHeight = await getCurrentBlockHeight(); network.rpcOk = true; } catch (err) { network.rpcOk = false; network.rpcError = err.message; }
    }
    const liveDaemonForTemplate = normalizeTemplateDaemonStatus(daemon?.daemon || daemon || {}, network);
    const templateHeight = Number(liveDaemonForTemplate.blocks || template.height || 0);
    const currentHeight = Number(network.currentHeight || liveDaemonForTemplate.headers || 0);
    const behindBlocks = liveDaemonForTemplate.running && currentHeight && templateHeight ? Math.max(0, currentHeight - templateHeight) : null;
    const percent = liveDaemonForTemplate.running ? liveDaemonForTemplate.percent : null;
    res.json({
      ok: true,
      current: active
        ? { sessionId: active.sessionId, plan: publicRescuePlan(active.plan || {}), createdAt: active.plan?.createdAt || globalCurrent?.createdAt || null }
        : (globalCurrent ? { sessionId: globalCurrent.sessionId, plan: publicRescuePlan(globalCurrent.plan), createdAt: globalCurrent.createdAt } : null),
      status,
      liveDashboard: require("./bin/rescue-live-web").readPublicDashboard(path.join(DATA_DIR,"ssh-portal","live-dashboard"),active?.sessionId || globalCurrent?.sessionId || ""),
      template: { ...template, height: templateHeight || template.height || null, behindBlocks, percent, status: liveDaemonForTemplate.status },
      network: { ...network, kind: 'node-rpc', source: 'node-rpc', rpcHost: rpcEnvConfig().host, rpcPort: rpcEnvConfig().port },
      daemon: liveDaemonForTemplate,
      hostDocker: remoteDocker,
      artifactPull,
      artifactSummary: active?.dir ? artifactSummaryForSession(active.dir) : {},
      finalHex: status.debugFiles?.directFinalHex || "",
      binaries: binaries?.binaries || binaries
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "rescue status error" });
  }
});



function estimateRescueInputBytes(utxo, mode = "3of3") {
  // Conservative P2SH multisig estimate. Keep safety margin below the network block limit.
  // Real signed input size varies by sig DER length and redeemScript, so we intentionally overestimate.
  const base = mode === "3of3" ? 760 : 620;
  const scriptLen = Number(String(utxo?.redeemScript || "").length || 0) / 2;
  return Math.ceil(base + Math.min(scriptLen, 260));
}

function buildUtxoSizeGroups(utxos, options = {}) {
  const maxBytes = Math.max(100000, Math.min(RESCUE_HARD_TX_BYTES, Number(options.maxBytes || RESCUE_GROUP_TARGET_BYTES)));
  const outputBytes = Number(options.outputBytes || 220);
  const overheadBytes = Number(options.overheadBytes || 128);
  const mode = String(options.mode || "3of3");
  const available = [...(utxos || [])]
    .filter((u) => !u.spendRestricted && !isInputLockedByOtherOrder(u.txid, u.vout))
    .sort((a, b) => {
      const ah = Number(a.height || 0);
      const bh = Number(b.height || 0);
      if (ah !== bh) return ah - bh;
      const as = Number(a.satoshis || 0);
      const bs = Number(b.satoshis || 0);
      if (as !== bs) return as - bs;
      return Number(a.vout || 0) - Number(b.vout || 0);
    });

  const groups = [];
  let cur = null;
  const newGroup = () => ({
    groupIndex: groups.length + 1,
    inputCount: 0,
    amount: 0,
    satoshis: 0,
    estimatedBytes: overheadBytes + outputBytes,
    estimatedMB: 0,
    firstHeight: null,
    lastHeight: null,
    firstTxid: null,
    lastTxid: null,
    coinbaseCount: 0,
    utxos: []
  });

  for (const u of available) {
    const inputBytes = estimateRescueInputBytes(u, mode);
    if (!cur) cur = newGroup();
    if (cur.inputCount > 0 && cur.estimatedBytes + inputBytes > maxBytes) {
      cur.estimatedMB = Number((cur.estimatedBytes / 1000000).toFixed(3));
      groups.push(cur);
      cur = newGroup();
    }
    cur.inputCount += 1;
    cur.amount = Number((cur.amount + Number(u.amount || 0)).toFixed(8));
    cur.satoshis += Number(u.satoshis || 0);
    cur.estimatedBytes += inputBytes;
    cur.firstHeight = cur.firstHeight ?? (u.height ?? null);
    cur.lastHeight = u.height ?? cur.lastHeight;
    cur.firstTxid = cur.firstTxid || u.txid;
    cur.lastTxid = u.txid;
    if (u.coinbase) cur.coinbaseCount += 1;
    cur.utxos.push({
      txid: u.txid,
      vout: u.vout,
      amount: u.amount,
      satoshis: u.satoshis,
      height: u.height,
      confirmations: u.confirmations,
      coinbase: !!u.coinbase,
      estimatedInputBytes: inputBytes,
      coinbaseClassifierMethod: u.coinbaseClassifierMethod || ''
    });
  }
  if (cur && cur.inputCount > 0) {
    cur.estimatedMB = Number((cur.estimatedBytes / 1000000).toFixed(3));
    groups.push(cur);
  }
  return { groups, maxBytes, totalAvailableUtxos: available.length };
}


function buildCoinbaseProductionPlan(utxos = [], options = {}) {
  const mode = String(options.mode || "3of3");
  const maxBytes = Math.max(100000, Math.min(RESCUE_HARD_TX_BYTES, Number(options.maxBytes || RESCUE_GROUP_TARGET_BYTES)));
  const selectionMode = String(options.selectionMode || "all").toLowerCase();
  // v227: coinbase UTXOs are intentionally marked spendRestricted by the generic
  // transparent UI because they cannot be spent with createrawtransaction.
  // In coinbase_production they are the ONLY valid inputs, so do not filter them
  // out because of spendRestricted.  Accept every classifier form used by the UTXO
  // WebUI/enrichment path.
  const isCoinbaseUtxo = (u) => (
    u?.coinbase === true ||
    u?.isCoinbase === true ||
    u?.generated === true ||
    String(u?.coinbaseClassifierMethod || '').includes('coinbase')
  );
  const available = [...(utxos || [])]
    .filter((u) => isCoinbaseUtxo(u) && !isInputLockedByOtherOrder(u.txid, u.vout))
    .map((u) => ({ ...u, coinbase: true, spendRestricted: false }))
    .sort(oldestUtxoSort);
  const selected = selectionMode === "first" || selectionMode === "first_only" ? available.slice(0, 1) : available;
  const built = buildUtxoSizeGroups(selected, { maxBytes, mode });
  const batches = built.groups.map((g, i) => ({
    batchId: `batch-${i + 1}-${String(g.firstTxid || '').slice(0, 12)}-${g.inputCount}`,
    batchIndex: i + 1,
    limit: g.inputCount,
    inputCount: g.inputCount,
    coinbaseCount: g.coinbaseCount,
    amount: g.amount,
    satoshis: g.satoshis,
    estimatedBytes: g.estimatedBytes,
    estimatedMB: g.estimatedMB,
    firstHeight: g.firstHeight,
    lastHeight: g.lastHeight,
    utxos: g.utxos
  }));
  return {
    version: 1,
    kind: "coinbase_production_plan",
    selectionMode,
    maxBytes,
    hardLimitBytes: RESCUE_HARD_TX_BYTES,
    totalDetectedCoinbaseUtxos: available.length,
    totalSelectedCoinbaseUtxos: selected.length,
    totalAmount: Number(selected.reduce((sum, u) => sum + Number(u.amount || 0), 0).toFixed(8)),
    totalSatoshis: selected.reduce((sum, u) => sum + Number(u.satoshis || 0), 0),
    expectedBatchCount: batches.length,
    batches
  };
}

function estimateRescueTxBytesForUtxos(utxos = [], opts = {}) {
  const mode = String(opts.mode || "3of3");
  const outputBytes = Number(opts.outputBytes || 260);
  const overheadBytes = Number(opts.overheadBytes || 128);
  const available = [...(utxos || [])].filter((u) => !u.spendRestricted && !isInputLockedByOtherOrder(u.txid, u.vout));
  const inputBytes = available.reduce((sum, u) => sum + estimateRescueInputBytes(u, mode), 0);
  return {
    inputCount: available.length,
    amount: Number(available.reduce((sum, u) => sum + Number(u.amount || 0), 0).toFixed(8)),
    satoshis: available.reduce((sum, u) => sum + Number(u.satoshis || 0), 0),
    coinbaseCount: available.filter((u) => u.coinbase).length,
    estimatedBytes: overheadBytes + outputBytes + inputBytes,
    firstHeight: available.reduce((m, u) => Math.min(m, Number(u.height || Infinity)), Infinity) || null,
    lastHeight: available.reduce((m, u) => Math.max(m, Number(u.height || 0)), 0) || null
  };
}

function estimateBtcz3of3OverwinterBytes(inputCount = 1, outputCount = 2) {
  // Empirical BTCZ v2.2 3-of-3 P2SH Overwinter tx sizing.
  // Proven mainnet samples: 1 input + 2 outputs = 463-464 bytes.
  // Use the high side so 1 sat/byte does not underpay.
  const nIn = Math.max(1, Number(inputCount || 1));
  const nOut = Math.max(1, Number(outputCount || 1));
  return 64 + (332 * nIn) + (34 * nOut);
}

function estimateMinimumBtczFee(estimatedBytes, opts = {}) {
  const feeRateSatByte = Number(opts.feeRateSatByte || opts.satPerByte || 1);
  const minFee = Number(opts.minFee || 0);
  const maxFee = Number(opts.maxFee || 0.001);
  const bytes = Math.max(1, Math.ceil(Number(estimatedBytes || 0)));
  const sats = Math.max(1, Math.ceil(bytes * (feeRateSatByte > 0 ? feeRateSatByte : 1)));
  let fee = satsToBtcz(sats);
  if (minFee > 0) fee = Math.max(fee, minFee);
  if (maxFee > 0) fee = Math.min(fee, maxFee);
  return Number(fee.toFixed(8));
}

function oldestUtxoSort(a, b) {
  const ah = Number(a?.height || 0);
  const bh = Number(b?.height || 0);
  if (ah !== bh) return ah - bh;
  const at = String(a?.txid || '');
  const bt = String(b?.txid || '');
  if (at !== bt) return at.localeCompare(bt);
  return Number(a?.vout || 0) - Number(b?.vout || 0);
}

function isVerifiedTransparentUtxo(u) {
  return !!u && u.coinbase === false && !u.spendRestricted &&
    Number.isSafeInteger(u.satoshis) && u.satoshis > 0 &&
    Number(u.height) > 0 && typeof u.scriptPubKey === 'string' && /^[0-9a-f]+$/i.test(u.scriptPubKey) &&
    ['getrawtransaction-vin-coinbase','getblock-verbosity2-vin-coinbase','getblock-first-txid'].includes(u.coinbaseClassifierMethod);
}

function selectOldestRescueUtxos(utxos = [], opts = {}) {
  const requestedAmount = opts.requestedAmount === null || opts.requestedAmount === undefined ? null : Number(opts.requestedAmount || 0);
  const outputCount = Math.max(1, Number(opts.outputCount || 1));
  const feeRateSatByte = Math.max(1, Number(opts.feeRateSatByte || 1));
  const minFee = Number(opts.minFee || 0);
  const maxFee = Number(opts.maxFee || 0.001);
  const maxBytes = Math.max(250000, Number(opts.maxBytes || RESCUE_GROUP_TARGET_BYTES));
  const includeCoinbase = !!opts.includeCoinbase;
  const available = [...(utxos || [])]
    .filter((u) => includeCoinbase || (!u.coinbase && !u.spendRestricted))
    .filter((u) => !isInputLockedByOtherOrder(u.txid, u.vout))
    .sort(oldestUtxoSort);

  const picked = [];
  let total = 0;
  let fee = 0;
  let estimatedBytes = estimateBtcz3of3OverwinterBytes(1, outputCount);
  const targetMode = requestedAmount !== null && requestedAmount > 0 ? 'amount' : 'fill_to_2mb';

  for (const u of available) {
    const next = picked.concat([u]);
    const nextBytes = estimateBtcz3of3OverwinterBytes(next.length, outputCount);
    if (picked.length > 0 && nextBytes > maxBytes) break;
    const nextFee = estimateMinimumBtczFee(nextBytes, { feeRateSatByte, minFee, maxFee });
    const nextTotal = Number((total + Number(u.amount || 0)).toFixed(8));
    picked.push(u);
    total = nextTotal;
    fee = nextFee;
    estimatedBytes = nextBytes;
    if (targetMode === 'amount' && total >= Number((requestedAmount + fee).toFixed(8))) break;
  }

  // If the estimate somehow overshot the hard target, remove one UTXO at a time.
  while (picked.length > 1 && estimatedBytes > maxBytes) {
    const removed = picked.pop();
    total = Number((total - Number(removed.amount || 0)).toFixed(8));
    estimatedBytes = estimateBtcz3of3OverwinterBytes(picked.length, outputCount);
    fee = estimateMinimumBtczFee(estimatedBytes, { feeRateSatByte, minFee, maxFee });
  }

  const complete = picked.length > 0 && (targetMode === 'fill_to_2mb' ? total > fee : total >= Number((requestedAmount + fee).toFixed(8)));
  return {
    selected: picked,
    totalInputs: Number(total.toFixed(8)),
    feeBtcz: Number(fee.toFixed(8)),
    feeSats: btczToZatoshi(fee),
    estimatedBytes,
    estimatedMB: Number((estimatedBytes / 1000000).toFixed(3)),
    targetMode,
    requestedAmount: requestedAmount === null ? null : Number(requestedAmount.toFixed(8)),
    complete,
    firstHeight: picked[0]?.height ?? null,
    lastHeight: picked[picked.length - 1]?.height ?? null,
    maxBytes
  };
}

app.get("/api/rescue/utxo-groups", async (req, res) => {
  try {
    ensureRescueDir();
    const current = readJson(RESCUE_CURRENT_FILE, null);
    const t3Source = String(req.query.t3Source || current?.plan?.t3Source || "").trim();
    const redeemScript = normalizeHex(req.query.redeemScript || current?.plan?.redeemScript || "");
    if (!t3Source || !redeemScript) return res.status(400).json({ error: "t3Source and redeemScript required" });
    const offset = Math.max(0, Number(req.query.offset || 0));
    const limit = Math.min(50, Math.max(1, Number(req.query.limit || 10)));
    const maxBytes = Math.max(100000, Math.min(RESCUE_HARD_TX_BYTES, Number(req.query.maxBytes || RESCUE_GROUP_TARGET_BYTES)));
    const includeUtxos = String(req.query.includeUtxos || "0") === "1";
    const utxoPreviewLimit = Math.min(200, Math.max(0, Number(req.query.utxoPreviewLimit || 10)));

    const utxos = await getAddressUtxos(t3Source, redeemScript, {
      enrich: true,
      batchSize: Number(req.query.enrichBatchSize || UTXO_ENRICH_BATCH_SIZE),
      delayMs: Number(req.query.enrichDelayMs ?? UTXO_ENRICH_DELAY_MS)
    });
    const built = buildUtxoSizeGroups(utxos, { maxBytes, mode: "3of3" });
    const totalGroups = built.groups.length;
    const page = built.groups.slice(offset, offset + limit).map(g => ({
      ...g,
      utxos: includeUtxos ? g.utxos.slice(0, utxoPreviewLimit) : undefined,
      hasMoreUtxos: g.utxos.length > utxoPreviewLimit
    }));

    res.json({
      ok: true,
      offset,
      limit,
      nextOffset: offset + page.length < totalGroups ? offset + page.length : null,
      totalGroups,
      maxBytes,
      maxMB: Number((maxBytes / 1000000).toFixed(3)),
      totalAvailableUtxos: built.totalAvailableUtxos,
      groups: page
    });
  } catch (err) {
    res.status(500).json({ error: err.message || "rescue utxo groups error" });
  }
});

let rescuePrepareInFlight = false;
app.post("/api/rescue/prepare", async (req, res) => {
  if (rescuePrepareInFlight) return res.status(409).json({error:"RESCUE_PREPARE_IN_PROGRESS"});
  rescuePrepareInFlight = true;
  try {
    ensureRescueDir();
    const previous = readJson(RESCUE_CURRENT_FILE, null);
    // Keep prior session plans and history; the new exact pointer is published only after preparation succeeds.
    // v56: transparent spendable direct-fast path does not need the template daemon.
    // Template readiness is enforced below only when coinbase/z-shield rescue is needed.
    const rescueMode = normalizeRescueMode(String(req.body?.rescueMode || "coinbase_production").trim());
    const streamId = String(req.body?.stream || req.body?.streamId || "").trim().toUpperCase();
    const allowedModes = new Set(["coinbase_production", "t3_transparent_spendable"]);
    if (!allowedModes.has(rescueMode)) return res.status(400).json({ error: "invalid rescueMode" });
    const t3Source = String(req.body?.t3Source || "").trim();
    const redeemScript = normalizeHex(req.body?.redeemScript || "");
    const scanFromHeight = Math.max(0, Number(req.body?.scanFromHeight || 0));
    const productionCoinbaseMode = rescueMode === "coinbase_production";
    const zwalletMode=String(req.body?.zwalletMode||"reuse");
    const returnBackup=zwalletMode==="return";
    const verifyBackup=zwalletMode==="verify" || returnBackup;
    if (returnBackup && (!["BP","ZF","MG"].includes(streamId) || !process.env["STREAM_"+streamId+"_T3"] || t3Source!==process.env["STREAM_"+streamId+"_T3"].trim())) return res.status(400).json({error:"SHAMIR_RETURN_SOURCE_MISMATCH"});
    if (verifyBackup && !productionCoinbaseMode) return res.status(400).json({error:"SHAMIR_VERIFY_REQUIRES_COINBASE_STREAM"});
    let zwalletBackup=null;
    if (productionCoinbaseMode) {
      if (!["reuse","new","verify","return"].includes(zwalletMode)) return res.status(400).json({error:"invalid Z wallet mode"});
      try {
        zwalletBackup=require("./bin/zwallet-registry").chooseBackup(RESCUE_DIR,streamId,t3Source,zwalletMode,req.body?.zwalletManifest);
      } catch (err) {
        const code=String(err.code||"");
        if (["ZWALLET_MANIFEST_NOT_ALLOWED","ZWALLET_MANIFEST_INVALID","ZWALLET_MANIFEST_MISMATCH","ZWALLET_PUBLIC_BACKUP_REQUIRED","ZWALLET_ALREADY_REGISTERED"].includes(code))
          return res.status(409).json({error:code});
        return res.status(409).json({error:"ZWALLET_PUBLIC_REGISTRY_INVALID"});
      }
    }
    // A new dedicated SSH wizard has already reset the selected host. The
    // API only verifies that it is empty; it never deletes Docker state itself.
    // Keep previous coordinator history until the new plan succeeds.
    let freshHostReady=false;
    if (previous?.sessionId && productionCoinbaseMode && previous.plan?.rescueMode==="coinbase_production") {
      const requestedHost=String(req.body?.dedicatedHost||"");
      if (/^[A-Z0-9_]{1,32}$/.test(requestedHost)) {
        try {
          const bound=dedicatedHostIdForSession(safeSessionId(previous.sessionId));
          const active=fs.readFileSync(path.join(DATA_DIR,"wireguard","active-host"),"utf8").trim();
          if ((!bound || bound===requestedHost) && active===requestedHost) {
            const script=path.join(__dirname,"bin","remote-host-orchestrator.sh");
            const env={...process.env,BTCZ_MULTISIG_DIR:__dirname,BTCZ_DEDICATED_HOST_ID:requestedHost,
              BTCZ_DEDICATED_HOST_USER:process.env.BTCZ_DEDICATED_HOST_USER||"btcz-rescue",
              BTCZ_DEDICATED_HOST_SSH_KEY:deployKeyPaths(requestedHost).priv};
            const r=spawnSync(script,["empty-check"],{encoding:"utf8",timeout:15000,env});
            freshHostReady=r.status===0 && String(r.stdout||"").split(/\r?\n/).includes("HOST_EMPTY_FOR_NEW_RESCUE");
          }
        } catch {}
      }
    }
    if (previous?.sessionId && !freshHostReady) {
      const localStatus = readJson(RESCUE_STATUS_FILE, {});
      const hostStatus = readJson(rescueSessionStatusFile(safeSessionId(previous.sessionId)), {});
      const previousStatus = hostStatus.sessionId === previous.sessionId ? hostStatus : localStatus;
      const terminal = ["completed","completed_no_wipe","shamir_recovery_complete","shamir_backup_verified"];
      if (previous.plan?.rescueMode === "t3_transparent_spendable") terminal.push("broadcasted");
      if (previousStatus.sessionId !== previous.sessionId || !terminal.includes(previousStatus.phase)) {
        return res.status(409).json({error:"CURRENT_RESCUE_REQUIRES_REVIEW", message:"Resume current dashboard or verify a safe stop/reset before preparing another rescue."});
      }
      if (previous.plan?.zwalletMode && previous.plan?.rescueMode==="coinbase_production") {
        if (!require("./bin/zwallet-registry").readRecord(RESCUE_DIR,previous.plan.stream,previous.plan.t3Source))
          return res.status(409).json({error:"ZWALLET_PUBLIC_BACKUP_NOT_SYNCED",message:"Preserve the original host and synchronize its public recovery record."});
        if (readJson(path.join(rescueSessionDir(previous.sessionId),"host-cleaned.json"),null)?.sessionId!==previous.sessionId)
          return res.status(409).json({error:"HOST_CLEANUP_PENDING",message:"Wait for verified settlement cleanup or inspect the original host."});
      }
    }
    const canopyLockedReturn = productionCoinbaseMode || isCanopyMultisigT3(t3Source);
    const requestedReturn = validateOptionalReturnAddress(req.body?.returnDestination || req.body?.t3Return || req.body?.destinationT3 || "", t3Source);
    if (returnBackup && requestedReturn!==t3Source) return res.status(400).json({error:"SHAMIR_RETURN_DESTINATION_MISMATCH"});
    if (rescueMode === "t3_transparent_spendable" && canopyLockedReturn && requestedReturn !== t3Source)
      return res.status(400).json({error:"TRANSPARENT_DESTINATION_LOCKED"});
    const t3Return = canopyLockedReturn ? t3Source : requestedReturn;
    const returnAmountBtcz = canopyLockedReturn ? null : normalizeOptionalAmount(req.body?.returnAmountBtcz || req.body?.amountBtcz || "");
    const maxFeeBtcz = Number(req.body?.maxFeeBtcz || 0.001);
    const feeRateSatByte = Math.max(1, Number(req.body?.feeRateSatByte || req.body?.feeRate || 1));
    const minAutoFeeBtcz = Number(req.body?.minAutoFeeBtcz || 0);
    const sshInputs = req.body?.ssh || {};
    const customSshQuorumInput = req.body?.customSshQuorum || sshInputs?._customQuorum || null;

    // v128: transparent spendable rescues are test/direct spend flows and must use
    // an ephemeral custom 3-of-3 SSH quorum uploaded for THIS rescue.  The 6
    // official keyholder pubkeys only grant SSH-jail create/manage permission;
    // they are not signing quorum presets for t3_transparent_spendable.
    if (rescueMode === "t3_transparent_spendable") {
      if (getRequiredSigsFromRedeem(redeemScript) !== 3 || getTotalKeysFromRedeem(redeemScript) !== 3)
        return res.status(400).json({error:"TRANSPARENT_REQUIRES_3_OF_3"});
      const cq = customSshQuorumInput;
      const keys = Array.isArray(cq?.keys) ? cq.keys : [];
      const hasCustom = !!cq?.enabled && keys.length === 3;
      if (!hasCustom && !sshInputs?._customQuorum?.enabled) {
        return res.status(400).json({
          error: "TRANSPARENT_CUSTOM_SSH_QUORUM_REQUIRED"
        });
      }
    }

    const validation = await validateRedeemMatchesT3(t3Source, redeemScript, { mode: rescueMode });
    if (!validation.ok) return res.status(400).json({ error: validation.error });
    if (verifyBackup && (validation.required!==3 || validation.total!==3)) return res.status(400).json({error:"SHAMIR_VERIFY_REQUIRES_3_OF_3"});

    const ssh = {};
    for (const slot of ["k1", "k2", "k3"]) {
      const pubkey = String(sshInputs?.[slot] || "").replace(/[\r\n]+/g, " ").replace(/\s+/g, " ").trim();
      const v = validateSshPubkey(pubkey);
      if (!v.ok) return res.status(400).json({ error: `${slot}: ${v.error}` });
      ssh[slot] = { authorized: true, pubkey, type: v.type, fingerprint: v.fingerprint };
    }
    const customSshQuorum = buildCustomSshQuorum(customSshQuorumInput, ssh, rescueMode, validation);

    let utxoEstimate = { inputCount: 0, estimatedBytes: 0, amount: 0, coinbaseCount: 0, feeBtcz: minAutoFeeBtcz };
    let sourceUtxosForPlan = [];
    let selectedDirectSpendUtxos = [];
    let directSelection = null;
    let coinbasePlan = null;
    let coinbaseUtxosForPlan = [];
    if (verifyBackup) {
      // No UTXO scan, selection, signing or broadcast in a backup verification.
      coinbasePlan={batches:[],totalDetectedCoinbaseUtxos:0,totalSelectedCoinbaseUtxos:0,totalAmount:0,expectedBatchCount:0,selectionMode:"verify-only"};
    } else try {
      const sourceUtxos = await getAddressUtxos(t3Source, validation.redeemScript, { enrich: true, batchSize: 25 });
      if (productionCoinbaseMode) {
        // v224: coinbase_production must plan ONLY coinbase UTXOs.
        // Never fall through to the transparent direct-spend selector, otherwise the
        // plan can display/use normal spendable UTXOs instead of coinbase credits.
        const selectionMode = String(req.body?.coinbaseSelectionMode || req.body?.utxoSelection || 'all').toLowerCase();
        coinbasePlan = buildCoinbaseProductionPlan(sourceUtxos, {
          mode: `${validation.required}of${validation.total}`,
          maxBytes: RESCUE_HARD_TX_BYTES,
          selectionMode
        });
        if (!coinbasePlan.totalDetectedCoinbaseUtxos) {
          return res.status(422).json({
            ok: false,
            retryable: false,
            phase: 'NO_COINBASE_UTXO_FOUND',
            error: 'No coinbase=true UTXO found for coinbase_production. Normal spendable UTXOs are ignored in this mode.',
            message: 'coinbase_production requires at least one coinbase UTXO; choose another stream/address or wait for the correct RPC/index state.',
            stream: streamId,
            t3Source,
            totalScannedUtxos: Array.isArray(sourceUtxos) ? sourceUtxos.length : 0,
            detectedCoinbaseUtxos: 0,
            classifierMethods: Array.from(new Set((sourceUtxos || []).map(u => u.coinbaseClassifierMethod).filter(Boolean))).slice(0, 10),
            firstScannedUtxos: (sourceUtxos || []).slice(0, 5).map(u => ({ txid: u.txid, vout: u.vout, height: u.height, amount: u.amount, coinbase: !!u.coinbase, method: u.coinbaseClassifierMethod || '', error: u.coinbaseClassifierError || '' }))
          });
        }
        coinbaseUtxosForPlan = (coinbasePlan.batches || []).flatMap((b) => b.utxos || []);
        sourceUtxosForPlan = [];
        selectedDirectSpendUtxos = [];
        const firstBatch = (coinbasePlan.batches || [])[0] || {};
        utxoEstimate = {
          inputCount: coinbasePlan.totalDetectedCoinbaseUtxos || 0,
          selectedInputCount: coinbasePlan.totalSelectedCoinbaseUtxos || 0,
          amount: coinbasePlan.totalAmount || 0,
          selectedAmount: coinbasePlan.totalAmount || 0,
          selectedSatoshis: coinbasePlan.totalSatoshis || 0,
          coinbaseCount: coinbasePlan.totalDetectedCoinbaseUtxos || 0,
          selectedCoinbaseCount: coinbasePlan.totalSelectedCoinbaseUtxos || 0,
          expectedBatchCount: coinbasePlan.expectedBatchCount || 0,
          estimatedBytes: firstBatch.estimatedBytes || 0,
          estimatedMB: firstBatch.estimatedMB || 0,
          maxTxBytes: RESCUE_HARD_TX_BYTES,
          selectionMode: coinbasePlan.selectionMode,
          selectionComplete: true,
          feeBtcz: minAutoFeeBtcz
        };
      } else {
        const directOutputCount = (returnAmountBtcz !== null && t3Return !== t3Source) ? 2 : 1;
        // Direct mode may use only positively classified transparent credits.
        const eligibleTransparent = sourceUtxos.filter(isVerifiedTransparentUtxo);
        directSelection = selectOldestRescueUtxos(eligibleTransparent, {
          requestedAmount: returnAmountBtcz,
          outputCount: directOutputCount,
          feeRateSatByte,
          minFee: minAutoFeeBtcz,
          maxFee: maxFeeBtcz,
          maxBytes: RESCUE_GROUP_TARGET_BYTES,
          includeCoinbase: false
        });
        if (!directSelection.complete) {
          return res.status(422).json({
            error: eligibleTransparent.length === 0 ? (sourceUtxos.some(u => !u.coinbase && !isVerifiedTransparentUtxo(u)) ? "TRANSPARENT_CLASSIFICATION_UNAVAILABLE" : "NO_TRANSPARENT_UTXOS") : "INSUFFICIENT_TRANSPARENT_FUNDS",
            scannedCount: sourceUtxos.length,
            eligibleCount: eligibleTransparent.length,
            selectedCount: directSelection.selected.length,
            selectedAmount: directSelection.totalInputs,
            estimatedFeeBtcz: directSelection.feeBtcz
          });
        }
        selectedDirectSpendUtxos = directSelection.selected;
        sourceUtxosForPlan = selectedDirectSpendUtxos;
        const allEstimate = estimateRescueTxBytesForUtxos(eligibleTransparent, { mode: `${validation.required}of${validation.total}` });
        utxoEstimate = {
          ...allEstimate,
          selectedInputCount: selectedDirectSpendUtxos.length,
          selectedAmount: directSelection.totalInputs,
          selectedSatoshis: selectedDirectSpendUtxos.reduce((sum, u) => sum + Number(u.satoshis || 0), 0),
          selectedFirstHeight: directSelection.firstHeight,
          selectedLastHeight: directSelection.lastHeight,
          selectedTargetMode: directSelection.targetMode,
          selectedRequestedAmountBtcz: directSelection.requestedAmount,
          estimatedBytes: directSelection.estimatedBytes || allEstimate.estimatedBytes,
          estimatedMB: directSelection.estimatedMB || Number((allEstimate.estimatedBytes / 1000000).toFixed(3)),
          estimatedOutputCount: directOutputCount,
          estimatedFeeSats: directSelection.feeSats,
          feeBtcz: directSelection.feeBtcz || estimateMinimumBtczFee(allEstimate.estimatedBytes, { minFee: minAutoFeeBtcz, maxFee: maxFeeBtcz, feeRateSatByte }),
          maxTxBytes: RESCUE_GROUP_TARGET_BYTES,
          selectionComplete: directSelection.complete
        };
      }
    } catch (e) {
      // v224: do not silently continue when coinbase_production cannot scan UTXOs.
      // During template/RPC wallet rescans, getaddressutxos/RPC can return HTTP 400/500.
      // Surface a retryable status so the SSH jail shows "waiting for RPC resync response"
      // instead of building a bad package with empty/direct-spend data.
      if (productionCoinbaseMode) {
        return res.status(503).json({
          ok: false,
          retryable: true,
          phase: 'RPC_RESCAN_IN_PROGRESS',
          error: `coinbase_production UTXO scan not ready: ${e.message || e}`,
          message: 'Waiting for RPC resync response before preparing rescue plan',
          stream: streamId,
          t3Source
        });
      }
      return res.status(503).json({error:"TRANSPARENT_UTXO_SCAN_FAILED",retryable:true});
    }

    if (productionCoinbaseMode && (!coinbasePlan || !Array.isArray(coinbasePlan.batches))) {
      return res.status(503).json({
        ok: false,
        retryable: true,
        phase: 'COINBASE_PLAN_NOT_READY',
        error: 'coinbase_production plan was not created yet',
        message: 'Waiting for RPC resync response before preparing rescue plan',
        stream: streamId,
        t3Source
      });
    }

    const directFastLikely = rescueMode === 't3_transparent_spendable' && (selectedDirectSpendUtxos.length || 0) > 0;
    if (!directFastLikely) await assertRescueTemplateSyncReady();

    const currentBlockForExpiry = await getCurrentBlockHeight().catch(() => 0);
    const directExpiryHeight = currentBlockForExpiry > 0 ? currentBlockForExpiry + Number(req.body?.expiryBlocks || 500) : 0;

    const sessionId = `rescue-${Date.now()}-${crypto.randomBytes(4).toString("hex")}`;
    const plan = {
      ...(productionCoinbaseMode ? {zwalletMode,zwalletBackup} : {}),
      type: rescueMode === "t3_transparent_spendable" ? "btcz-t3-transparent-spendable-v1" : "btcz-coinbase-production-v1",
      rescueMode,
      stream: streamId,
      streamId,
      sessionId,
      t3Source,
      t3Return,
      redeemScript: validation.redeemScript,
      required: validation.required,
      total: validation.total,
      pubkeys: validation.pubkeys,
      redeemDecoded: {
        reqSigs: validation.required,
        totalKeys: validation.total,
        p2sh: validation.decodedAddress,
        addresses: Array.isArray(validation.decoded?.addresses) ? validation.decoded.addresses : [],
        asm: validation.decoded?.asm || ""
      },
      coinbasePlan,
      ssh,
      customSshQuorum,
      feePolicy: {
        returnAllMinusFee: (!verifyBackup || returnBackup) && returnAmountBtcz === null,
        requestedAmountBtcz: returnAmountBtcz,
        maxFeeBtcz,
        minAutoFeeBtcz: utxoEstimate.feeBtcz || minAutoFeeBtcz,
        feeRateSatByte,
        estimatedTxBytes: utxoEstimate.estimatedBytes || 0,
        estimatedInputCount: utxoEstimate.inputCount || 0,
        estimatedSourceAmountBtcz: utxoEstimate.amount || 0,
        estimatedReturnBytes: 2500,
        minRelayFeeBtczPerKb: Number(req.body?.minRelayFeeBtczPerKb || 0.00001),
        utxoEstimate,
        feeMode: "auto-minimum-capped-by-estimated-bytes"
      },
      transactionPolicy: {
        canopyLockedReturn,
        returnLockedToSource: canopyLockedReturn,
        source: t3Source,
        destination: t3Return,
        destinationType: t3Return.startsWith("t1") ? "t1" : (t3Return.startsWith("t3") ? "t3" : "z"),
        requestedAmountBtcz: returnAmountBtcz,
        description: returnBackup ? "Recover existing Z wallet and return all confirmed funds minus fee to the original T3 only." : verifyBackup ? "Shamir backup verification only; no transactions." : canopyLockedReturn
          ? "Official Canopy stream multisig: return is locked to the source T3 address."
          : "Non-Canopy T3: creator-selected return/destination address may be t3, t1, or z-address."
      },
      transactionPreview: {
        directSpendLikely: directFastLikely,
        firstLeg: returnBackup ? "Import existing Z wallet (3/3); no T1 keys" : verifyBackup ? "Import and verify existing Z wallet (3/3); no transaction" : directFastLikely ? "spendable T3 -> destination/change directly from oldest selected UTXO; z-temp skipped" : (rescueMode === "t3_transparent_spendable" ? "spendable T3 -> z-temp fallback" : "coinbase T3 -> z-temp via z_shieldcoinbase"),
        finalReturn: returnBackup ? `Recovered Z wallet -> ${t3Source}` : verifyBackup ? "None - backup verification only" : `z-temp -> ${t3Return}`,
        returnAmount: returnBackup ? "ALL_MINUS_AUTO_FEE" : verifyBackup ? 0 : returnAmountBtcz === null ? "ALL_MINUS_AUTO_FEE" : returnAmountBtcz,
        maxFeeBtcz,
        minAutoFeeBtcz: utxoEstimate.feeBtcz || minAutoFeeBtcz,
        feeRateSatByte,
        estimatedTxBytes: utxoEstimate.estimatedBytes || 0,
        estimatedInputCount: utxoEstimate.inputCount || 0,
        estimatedFeeBtcz: utxoEstimate.feeBtcz || minAutoFeeBtcz,
        estimatedFeeSats: utxoEstimate.estimatedFeeSats || Math.ceil(Number(utxoEstimate.estimatedBytes || 0) * feeRateSatByte),
        utxoEstimate,
        scanFromHeight,
        currentBlock: currentBlockForExpiry,
        expiryheight: directExpiryHeight,
        expiryBlocks: Number(req.body?.expiryBlocks || 500),
        rawTxSyntax: productionCoinbaseMode
          ? "coinbase_production plan: coordinator-selected coinbase UTXOs only; rescue executes z_shieldcoinbase batches; no transparent directSpendUtxos"
          : "createrawtransaction inputs outputs 0 expiryheight via synced RPC; no legacy fallback"
      },
      // v56: direct transparent rescue fast path signs offline in the SSH jail.
      // Include only public prevtx metadata needed for createrawtransaction/signrawtransaction.
      directSpendUtxos: sourceUtxosForPlan
        .map((u) => ({
          txid: u.txid,
          vout: u.vout,
          scriptPubKey: u.scriptPubKey,
          amount: Number(u.amount || 0),
          satoshis: Number(u.satoshis || 0),
          height: Number(u.height || 0),
          spendable: u.spendable !== false,
          coinbase: !!u.coinbase
        })),
      scanFromHeight,
      createdAt: nowIso()
    };
    plan.planHash = stablePlanHash(plan);

    const dir = rescueSessionDir(sessionId);
    fs.mkdirSync(path.join(dir, "ssh", "keyholder"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(dir, "ssh", "k1"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(dir, "ssh", "k2"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(dir, "ssh", "k3"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(dir, "inbox"), { recursive: true, mode: 0o700 });
    fs.mkdirSync(path.join(dir, "logs"), { recursive: true, mode: 0o700 });
    fs.writeFileSync(path.join(dir, "plan.json"), JSON.stringify(plan, null, 2), { mode: 0o600 });
    fs.writeFileSync(path.join(dir, "plan.hash"), `${plan.planHash}\n`, { mode: 0o600 });
    const combinedKeyholderPubkeys = [];
    for (const slot of ["k1", "k2", "k3"]) {
      const pub = `${ssh[slot].pubkey || ""}`.trim();
      fs.writeFileSync(path.join(dir, "ssh", slot, "authorized_keys"), `${pub}\n`, { mode: 0o600 });
      if (pub) combinedKeyholderPubkeys.push(pub);
    }
    // v89: also write the single-user layout. init-ssh-users.sh accepts both this and legacy k1/k2/k3 dirs.
    fs.writeFileSync(path.join(dir, "ssh", "keyholder", "authorized_keys"), `${combinedKeyholderPubkeys.join("\n")}\n`, { mode: 0o600 });

    const current = { sessionId, createdAt: nowIso(), plan };
    writeJson(RESCUE_CURRENT_FILE, current);
    writeRescueStatus({
      phase: "prepared",
      sessionId,
      planHash: plan.planHash,
      keyholders: { k1: "authorized", k2: "authorized", k3: "authorized" },
      docker: "stopped",
      transactionPolicy: plan.transactionPolicy,
      transactionPreview: plan.transactionPreview,
      customSshQuorum: sanitizeCustomSshQuorumForPublic(plan.customSshQuorum),
      notes: [
        "HTTP layer stores SSH pubkeys only. BTCZ private keys must enter through Docker SSH jail.",
        returnBackup ? "SHAMIR RECOVERY RETURN: source T3 only, no T1 keys." : verifyBackup ? "SHAMIR BACKUP VERIFICATION ONLY: No T1 or transaction." : rescueMode === "t3_transparent_spendable"
          ? "T3 TRANSPARENT SPENDABLE MODE: spendable t3 UTXO -> direct transparent spend/broadcast; z_shieldcoinbase skipped."
          : "COINBASE PRODUCTION MODE: coordinator pre-plans coinbase batches, keyholders rebuild wallets, original redeemScript is validated, then z_shieldcoinbase returns funds to the source T3."
      ]
    });

    res.json({ ok: true, sessionId, plan: publicRescuePlan(plan) });
  } catch (err) {
    res.status(500).json({ error: err.message || "rescue prepare error" });
  } finally { rescuePrepareInFlight = false; }
});


app.post("/api/rescue/authorize-start", async (req, res) => {
  try {
    // Local/SSH-gate endpoint. This does not accept BTCZ private keys.
    // It only records that an authorized SSH keyholder has approved Docker rescue startup.
    ensureRescueDir();
    const current = readJson(RESCUE_CURRENT_FILE, null);
    const sessionId = safeSessionId(req.body?.sessionId || current?.sessionId || '');
    if (sessionId !== current?.sessionId) return res.status(409).json({error:'CURRENT_SESSION_MISMATCH'});
    const dir = rescueSessionDir(sessionId);
    const plan = readJson(path.join(dir, 'plan.json'), null);
    if (!plan) return res.status(400).json({ error: 'plan missing' });
    // v308: a shared .2 endpoint may never authorize a different dedicated host.
    const requestedHost = String(req.body?.dedicatedHost || req.body?.hostId || '').trim().toUpperCase();
    const priorAuth = readJson(startAuthFile(sessionId), null);
    if (priorAuth?.dedicatedHost && priorAuth.dedicatedHost !== requestedHost)
      return res.status(409).json({error:'RESCUE_HOST_ALREADY_PINNED'});
    if (requestedHost) {
      let activeHost = '';
      try { activeHost = fs.readFileSync(path.join(DATA_DIR,'wireguard','active-host'),'utf8').trim(); } catch {}
      if (!/^[A-Z0-9_]{1,32}$/.test(requestedHost) || requestedHost !== activeHost)
        return res.status(409).json({error:'WIREGUARD_HOST_NOT_ACTIVE'});
    }
    const auth = writeStartAuthorization(sessionId, req.body || {});
    writeRescueStatus({
      phase: 'ssh_start_authorized',
      sessionId,
      startAuthorization: { ok:true, keyholderId: auth.keyholderId, keyholderName: auth.keyholderName, stream: auth.stream, expiresAt: auth.expiresAt },
      updatedAt: nowIso()
    });
    res.json({ ok:true, sessionId, startAuthorization: auth });
  } catch (err) {
    res.status(err.statusCode || 500).json({ error: err.message || 'authorize start error' });
  }
});

app.post("/api/rescue/start", async (req, res) => {
  try {
    ensureRescueDir();
    const current = readJson(RESCUE_CURRENT_FILE, null);
    if (!current?.sessionId) return res.status(400).json({ error: "no prepared rescue session" });
    const dir = rescueSessionDir(current.sessionId);
    if (["verify","return"].includes(current.plan?.zwalletMode)) return res.status(409).json({error:"SHAMIR_VERIFY_REQUIRES_DEDICATED_HOST"});
    if (!fs.existsSync(path.join(dir, "plan.json"))) return res.status(400).json({ error: "session plan missing" });
    const plan = readJson(path.join(dir, "plan.json"), null);
    const authStatus = requireStartAuthorization(current.sessionId, plan);
    // v150: dedicated-host rescues must never start a local VPS rescue Docker.
    // They are deployed/started from the SSH wizard over WireGuard, then exposed through
    // the signing relay.  If the browser START button is pressed after a dedicated-host
    // authorization, fail closed instead of creating btcz-rescue-image locally on the VPS.
    if (authStatus?.auth?.dedicatedHost || ["coinbase_production","coinbase_rescue"].includes(plan?.rescueMode)) {
      writeRescueStatus({
        phase: "dedicated_host_required",
        sessionId: current.sessionId,
        docker: "remote_required",
        dedicatedHost: authStatus?.auth?.dedicatedHost || null,
        error: "This rescue was authorized for a dedicated WireGuard host. Use the SSH Start Rescue Wizard remote deploy/start flow; local VPS Docker start is blocked.",
        updatedAt: nowIso()
      });
      return res.status(409).json({
        error: "dedicated_host_required",
        message: "This rescue is dedicated-host mode. Use the SSH Start Rescue Wizard to deploy/start the remote Docker package; local VPS Docker start is blocked.",
        dedicatedHost: authStatus?.auth?.dedicatedHost || null
      });
    }

    // v95: Docker rescue start is gated by SSH keyholder authorization.
    // The WebUI may prepare a plan, but the rescue Docker can only start after
    // a keyholder proves possession of an authorized SSH private key through
    // bin/keyholder-authorize-start.sh.

    // v76: never hold the browser/nginx request while Docker prepares the rescue node.
    // Some sessions need template copy / daemon warmup / status writes; waiting here caused HTTP 504.
    // Return immediately, then let the UI poll /api/rescue/status while controller work continues.
    writeRescueStatus({
      phase: "start_requested",
      sessionId: current.sessionId,
      docker: "starting",
      startBackground: true,
      startAuthorization: authStatus,
      updatedAt: nowIso()
    });
    res.json({ ok: true, sessionId: current.sessionId, phase: "start_requested", background: true, startAuthorization: authStatus });

    setImmediate(async () => {
      try {
        const controller = await controllerCall("/api/controller/start", { sessionId: current.sessionId });
        writeRescueStatus({
          phase: (controller?.directFast ? "ready_for_keys" : "preparing_node"),
          sessionId: current.sessionId,
          docker: "running",
          container: controller?.container || "",
          sshPort: controller?.sshPort || "",
          sshBind: controller?.sshBind || "",
          sshPublicEndpoint: controller?.sshPublicEndpoint || "",
          pinSet: true,
          controller,
          updatedAt: nowIso()
        });
      } catch (err) {
        writeRescueStatus({
          phase: "start_failed",
          sessionId: current.sessionId,
          docker: "error",
          error: err.message || String(err),
          updatedAt: nowIso()
        });
      }
    });
  } catch (err) {
    res.status(err.statusCode || 500).json({ error: err.message || "rescue start error", authStatus: err.authStatus || null });
  }
});




// v127: purge an explicitly retained debug rescue without PIN.  This endpoint is
// intended for the SSH jail/keyholder UI after the rescue has already reached a
// terminal debug_retained state.  It does not broadcast or spend anything.
app.post("/api/rescue/purge-debug", async (req, res) => {
  try {
    ensureRescueDir();
    const requested = String(req.body?.sessionId || "").trim();
    const active = requested ? { sessionId: safeSessionId(requested), dir: rescueSessionDir(requested), status: readJson(rescueSessionStatusFile(requested), {}) } : getNewestMeaningfulRescueSession();
    if (!active?.sessionId) return res.status(400).json({ error: "no debug rescue session" });
    const st = active.status || readJson(path.join(active.dir, "status.json"), {});
    if (st.purgeAllowed !== true) return res.status(409).json({ error: "purge not authorized by rescue status" });
    if (st.phase !== "debug_retained" && st.debugRetained !== true) return res.status(400).json({ error: "rescue is not debug_retained" });
    const result = await controllerCall("/api/controller/purge-debug", { sessionId: active.sessionId });
    writeRescueStatus({ phase: "idle", docker: "removed", sessionId: "", debugRetained: false, debugReason: "", purgeAllowed: false, purgedAt: nowIso() });
    res.json({ ok: true, result });
  } catch (err) {
    res.status(err.statusCode || 500).json({ error: err.message || "purge debug rescue error" });
  }
});

app.post("/api/rescue/reset", async (req, res) => {
  try {
    ensureRescueDir();
    const current = readJson(RESCUE_CURRENT_FILE, null);
    // A coinbase host may be running even if the coordinator says stopped.
    // Never erase the recovery plan in that ambiguous state.
    if (current?.sessionId && ["coinbase_production","coinbase_rescue"].includes(current?.plan?.rescueMode)) {
      const sid = safeSessionId(current.sessionId);
      const hostStatus = readJson(rescueSessionStatusFile(sid), {});
      if (current.plan.zwalletMode && readJson(path.join(rescueSessionDir(sid),"host-cleaned.json"),null)?.sessionId!==sid)
        return res.status(409).json({error:"HOST_CLEANUP_PENDING"});
      if (hostStatus.sessionId !== sid || !["completed_no_wipe","shamir_recovery_complete","shamir_backup_verified"].includes(hostStatus.phase))
        return res.status(409).json({error:"protected_coinbase_session",message:"Verify remote settlement or preserve the plan and resume the original deployment."});
    }
    // Refuse blind reset if a rescue container is still running; use Safe Kill first.
    const st = readJson(RESCUE_STATUS_FILE, {});
    if (st?.docker === "running" && st?.container) {
      return res.status(400).json({ error: "rescue container still running; use Safe Kill before reset" });
    }
    clearRescueSensitiveFiles(current?.sessionId || "");
    res.json({ ok: true, reset: true });
  } catch (err) {
    res.status(500).json({ error: err.message || "rescue reset error" });
  }
});

app.post("/api/rescue/safe-kill", async (req, res) => {
  try {
    ensureRescueDir();
    const current = readJson(RESCUE_CURRENT_FILE, null);
    if (!current?.sessionId) return res.status(400).json({ error: "no active rescue session" });
    const pin = String(req.body?.pin || "").trim();
    const result = await controllerCall("/api/controller/safe-kill", { sessionId: current.sessionId, pin });
    writeRescueStatus({
      phase: "shutdown_requested",
      docker: "running",
      shutdown: result.shutdown || { state: "shutdown_requested", safe: false }
    });
    res.json({ ok: true, result });
  } catch (err) {
    res.status(500).json({ error: err.message || "rescue safe kill error" });
  }
});

// Backward compatible alias: old endpoint now performs SAFE KILL only.
app.post("/api/rescue/kill", async (req, res) => {
  try {
    ensureRescueDir();
    const current = readJson(RESCUE_CURRENT_FILE, null);
    if (!current?.sessionId) return res.status(400).json({ error: "no active rescue session" });
    const pin = String(req.body?.pin || "").trim();
    const result = await controllerCall("/api/controller/safe-kill", { sessionId: current.sessionId, pin });
    writeRescueStatus({
      phase: "shutdown_requested",
      docker: "running",
      shutdown: result.shutdown || { state: "shutdown_requested", safe: false }
    });
    res.json({ ok: true, result });
  } catch (err) {
    res.status(500).json({ error: err.message || "rescue safe kill error" });
  }
});



// v70: Public JSON status endpoints. These MUST exist before the HTML catch-all.
// The WebUI polls these paths directly; if they fall through to index.html,
// fetch().json()/jq sees HTML and crashes with "Invalid numeric literal".
function jsonNoStore(res) {
  res.set('Cache-Control', 'no-store, no-cache, must-revalidate, proxy-revalidate');
  res.set('Pragma', 'no-cache');
  res.set('Expires', '0');
  return res;
}

function normalizeControllerPayload(data, key) {
  if (!data || typeof data !== 'object') return {};
  return data[key] || data;
}

app.get('/api/template/status', async (req, res) => {
  jsonNoStore(res);
  try {
    let daemon = {};
    try {
      const ctrl = await controllerGet('/api/controller/template-daemon/status');
      daemon = normalizeControllerPayload(ctrl, 'daemon');
    } catch (err) {
      daemon = { ok: false, running: false, exists: false, status: 'stopped', error: err.message };
    }

    const template = readJson(RESCUE_TEMPLATE_STATUS_FILE, { exists: false });

    let network = {};
    try {
      const bc = await getBlockchainInfo();
      network.currentHeight = Number(bc?.blocks || 0);
      network.headers = Number(bc?.headers || 0);
      network.verificationProgress = Number(bc?.verificationprogress || 0);
      network.initialBlockDownload = !!bc?.initialblockdownload;
      network.chain = bc?.chain || '';
      network.rpcOk = true;
      network.kind = 'node-rpc';
      network.source = 'node-rpc';
      network.rpcHost = rpcEnvConfig().host;
      network.rpcPort = rpcEnvConfig().port;
    } catch (err) {
      network.rpcOk = false;
      network.rpcError = err.message;
      network.kind = 'node-rpc';
      network.source = 'node-rpc';
    }

    const tmpl = normalizeTemplateDaemonStatus(daemon, network);
    res.json({
      ok: true,
      template: { ...template, height: tmpl.blocks || template.height || null, behindBlocks: tmpl.behindBlocks, percent: tmpl.percent, status: tmpl.status },
      daemon: tmpl,
      network,
      time: nowIso()
    });
  } catch (err) {
    res.status(500).json({ ok: false, error: err.message || 'template status error' });
  }
});

app.get('/api/binaries/status', async (req, res) => {
  jsonNoStore(res);
  try {
    let binaries = {};
    try {
      const ctrl = await controllerGet('/api/controller/binaries/status');
      binaries = normalizeControllerPayload(ctrl, 'binaries');
    } catch (err) {
      binaries = { ok: false, error: err.message };
    }
    res.json({ ok: true, binaries, time: nowIso() });
  } catch (err) {
    res.status(500).json({ ok: false, error: err.message || 'binaries status error' });
  }
});

app.post("/api/rescue/binaries/update", async (req, res) => {
  try {
    writeRescueStatus({ binaryUpdate: "requested" });
    const result = await controllerCall("/api/controller/binaries/update", {});
    res.json({ ok: true, result });
  } catch (err) {
    res.status(500).json({ error: err.message || "binary update request error" });
  }
});

app.post("/api/rescue/template/sync", async (req, res) => {
  try {
    writeRescueStatus({ templateSync: "requested" });
    const result = await controllerCall("/api/controller/template-sync", {});
    res.json({ ok: true, result });
  } catch (err) {
    res.status(500).json({ error: err.message || "template sync request error" });
  }
});




// v114: Keyholder Hub — read-only guided dashboard for each keyholder.
// This does not expose private keys and does not authorize anything by itself.
// It shows the current public-key fingerprint, copy-paste commands, SSH jail status,
// staging status, and the streams this keyholder controls.
const KEYHOLDER_MAP = {
  HOLDER1: { slot: 'k1', file: 'btcz_rescue_k1.pub', label: 'HOLDER1' },
  HOLDER2: { slot: 'k2', file: 'btcz_rescue_k2.pub', label: 'HOLDER2' },
  HOLDER3: { slot: 'k3', file: 'btcz_rescue_k3.pub', label: 'HOLDER3' },
  HOLDER4: { slot: 'k4', file: 'btcz_rescue_k4.pub', label: 'HOLDER4' },
  HOLDER5: { slot: 'k5', file: 'btcz_rescue_k5.pub', label: 'HOLDER5' },
  HOLDER6: { slot: 'k6', file: 'btcz_rescue_k6.pub', label: 'HOLDER6' },
};
const SSH_PORTAL_DIR = path.join(DATA_DIR, 'ssh-portal');
function cleanKeyholderId(raw) {
  return String(raw || '').toUpperCase().replace(/[^A-Z0-9_]/g, '');
}
function escHtml(v) {
  return String(v ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function keyholderInfo(id) {
  id = cleanKeyholderId(id);
  const known = KEYHOLDER_MAP[id] || { slot: id.toLowerCase(), file: `${id}.pub`, label: id || 'UNKNOWN' };
  const candidates = [
    path.join(__dirname, 'keys', known.file),
    path.join(__dirname, 'keys', known.file.replace(/-/g, '_')),
    path.join(__dirname, 'keys', known.file.replace(/_/g, '-')),
  ];
  return { id, ...known, pubPath: candidates.find((x) => fs.existsSync(x)) || candidates[0], pubCandidates: candidates };
}
function readPubkeyForKeyholder(id) {
  const info = keyholderInfo(id);
  for (const p of (info.pubCandidates || [info.pubPath])) {
    try { return cleanSshPubkeyText(fs.readFileSync(p, 'utf8')); } catch {}
  }
  return '';
}
function streamsForKeyholderWeb(id) {
  id = cleanKeyholderId(id);
  const out = [];
  const streamIds = new Set();
  for (const k of Object.keys(process.env)) {
    const m = k.match(/^STREAM_([A-Z0-9_]+)_KEYHOLDERS$/);
    if (m) streamIds.add(m[1]);
  }
  // Also parse .env because the docker process might not have all stream variables exported.
  try {
    const envText = fs.readFileSync(path.join(__dirname, '.env'), 'utf8');
    for (const raw of envText.split(/\r?\n/)) {
      const line = raw.trim();
      const m = line.match(/^STREAM_([A-Z0-9_]+)_KEYHOLDERS\s*=/);
      if (m) streamIds.add(m[1]);
    }
  } catch {}
  function envVal(name) {
    if (process.env[name] != null) return process.env[name];
    try {
      const envText = fs.readFileSync(path.join(__dirname, '.env'), 'utf8');
      for (const raw of envText.split(/\r?\n/)) {
        const line = raw.trim();
        if (!line || line.startsWith('#') || !line.includes('=')) continue;
        const [k, ...rest] = line.split('=');
        if (k.trim() !== name) continue;
        let v = rest.join('=').trim();
        if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) v = v.slice(1,-1);
        return v;
      }
    } catch {}
    return '';
  }
  for (const sid of [...streamIds].sort()) {
    const holders = envVal(`STREAM_${sid}_KEYHOLDERS`).split(',').map(x => cleanKeyholderId(x)).filter(Boolean);
    if (!holders.includes(id)) continue;
    out.push({
      id: sid,
      name: envVal(`STREAM_${sid}_NAME`) || sid,
      mode: envVal(`STREAM_${sid}_MODE`) || 'coinbase_production',
      t3: envVal(`STREAM_${sid}_T3`) || '',
      quorum: envVal(`STREAM_${sid}_QUORUM`) || '',
      holders,
    });
  }
  return out;
}
function keyholderStatus(id) {
  const info = keyholderInfo(id);
  const pub = readPubkeyForKeyholder(info.id);
  const active = readJson(path.join(SSH_PORTAL_DIR, info.id, 'active.json'), null);
  const closed = readJson(path.join(SSH_PORTAL_DIR, info.id, 'closed.json'), null);
  const stagedPath = path.join(SSH_ROTATE_DIR, info.id, 'staged.pub');
  const staged = fs.existsSync(stagedPath) ? fs.readFileSync(stagedPath, 'utf8') : '';
  const tokensDir = path.join(SSH_ROTATE_DIR, 'tokens');
  let tokens = [];
  try {
    tokens = fs.readdirSync(tokensDir).filter(f => f.endsWith('.json')).map(f => readJson(path.join(tokensDir, f), null)).filter(x => x && cleanKeyholderId(x.keyholderId) === info.id);
  } catch {}
  tokens.sort((a,b) => String(b.createdAt || '').localeCompare(String(a.createdAt || '')));
  return {
    ok: true,
    keyholder: info.id,
    label: info.label,
    slot: info.slot,
    pubFile: `keys/${info.file}`,
    fingerprint: pub ? sshKeyFingerprint(pub) : '',
    pubkeyInstalled: !!pub,
    localBase: `btcz_rescue_${info.label}_current`,
    newBase: `btcz_rescue_${info.label}_new`,
    sshCommand: `ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/btcz_rescue_${info.label}_current btcz-rescue-start@${PUBLIC_HOST}`,
    keygenCommand: `ssh-keygen -t ed25519 -a 100 -f ~/.ssh/btcz_rescue_${info.label}_new -C "${info.label} rescue key"`,
    testCommand: `ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/btcz_rescue_${info.label}_new btcz-rescue-test@${PUBLIC_HOST}`,
    sshScriptCommand: `wget ${PUBLIC_BASE_URL}/ssh/${info.label}.sh -O ${info.label}.sh

sudo chown root:root ${info.label}.sh

sudo chmod 700 ${info.label}.sh

sudo ./${info.label}.sh`,
    active,
    closed,
    staged: staged ? { exists: true, fingerprint: sshKeyFingerprint(staged) || 'fingerprint unavailable' } : { exists: false },
    latestToken: tokens[0] || null,
    streams: streamsForKeyholderWeb(info.id),
    rescue: readJson(path.join(DATA_DIR, 'rescue', 'current-session.json'), null),
    time: nowIso(),
  };
}
function keyholderRootSshHelperScript(label){
  const info = KEYHOLDERS[String(label || '').toUpperCase()];
  if (!info) throw new Error('unknown keyholder');
  const id = info.label;
  return `#!/usr/bin/env bash
set -euo pipefail

KEYHOLDER_ID="${id}"
KEY_DIR="/root/.ssh"
KEY_FILE="$KEY_DIR/btcz_rescue_${id}_new"
CURRENT_FILE="$KEY_DIR/btcz_rescue_${id}_current"

if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: run this SSH key helper as root." >&2
  exit 1
fi

install -d -m 700 -o root -g root "$KEY_DIR"

if [ -e "$KEY_FILE" ] || [ -e "$KEY_FILE.pub" ]; then
  echo "ERROR: $KEY_FILE already exists. Move it away first if you want to rotate again." >&2
  exit 1
fi

ssh-keygen -t ed25519 -a 100 -f "$KEY_FILE" -N '' -C "$KEYHOLDER_ID rescue key"
chown root:root "$KEY_FILE" "$KEY_FILE.pub"
chmod 600 "$KEY_FILE"
chmod 644 "$KEY_FILE.pub"
ln -sfn "$KEY_FILE" "$CURRENT_FILE"

cat <<MSG
BTCZ SSH key generated locally as root for $KEYHOLDER_ID.
Private key: $KEY_FILE
Public key:  $KEY_FILE.pub

PUBLIC KEY TO UPLOAD/STAGE:
------------------------------------------------------------
$(cat "$KEY_FILE.pub")
------------------------------------------------------------

After the public key is staged, connect with:
ssh -tt -o IdentitiesOnly=yes -i $CURRENT_FILE btcz-rescue-start@${PUBLIC_HOST}
MSG
`;
}

app.get('/ssh/:label.sh', (req,res)=>{ try{ const label=safeHostId(req.params.label); const info=KEYHOLDERS[label]; if(!info) return res.status(404).type('text/plain').send('# unknown keyholder\n'); res.setHeader('Cache-Control','no-store'); res.setHeader('Content-Type','text/x-shellscript; charset=utf-8'); res.send(keyholderRootSshHelperScript(label)); }catch(e){ res.status(500).type('text/plain').send('# SSH helper unavailable: '+e.message+'\n'); } });

app.get('/api/keyholder/:id/status', (req, res) => {
  jsonNoStore(res);
  res.json(keyholderStatus(req.params.id));
});
app.get('/keyholder/:id', (req, res) => {
  const info = keyholderInfo(req.params.id);
  const title = `BTCZ Keyholder Hub — ${info.label}`;
  res.setHeader('Content-Type', 'text/html; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.send(`<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escHtml(title)}</title>
<style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0f1320;color:#eef;margin:0;padding:18px;max-width:1080px;margin:auto}h1{margin:4px 0 12px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}.card{background:#171d2d;border:1px solid #303954;border-radius:14px;padding:14px}.ok{color:#6dff9c}.warn{color:#ffd36d}.bad{color:#ff7979}code,pre{background:#080b12;color:#d8f9ff;border:1px solid #27304a;border-radius:9px;padding:8px;display:block;overflow:auto;white-space:pre-wrap}.small{opacity:.78;font-size:.92em}.pill{display:inline-block;padding:4px 8px;border-radius:999px;background:#263250;margin:2px}button{background:#4aa3ff;color:white;border:0;border-radius:8px;padding:8px 10px;font-weight:700;cursor:pointer}</style>
<h1>BTCZ Keyholder Hub</h1>
<p class="small">Dedicated reference page for <b>${escHtml(info.label)}</b>. This page never generates or stores private keys.</p>
<div id="root">Loading...</div>
<script>
const id=${JSON.stringify(info.id)};
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function code(v){return '<pre>'+esc(v)+'</pre>';}
function copyBtn(txt){return '<button onclick="navigator.clipboard.writeText('+JSON.stringify(String(txt)).replace(/"/g,'&quot;')+')">Copy</button>';}
async function load(){
 const r=await fetch('/api/keyholder/'+encodeURIComponent(id)+'/status',{cache:'no-store'}); const s=await r.json();
 const active=s.active&&s.active.pid?'<span class="ok">active</span> pid '+esc(s.active.pid)+' since '+esc(s.active.connectedAt||''):'<span class="warn">not active</span>';
 const streams=(s.streams||[]).map(x=>'<div class="pill">'+esc(x.name)+' · '+esc(x.mode)+' · quorum '+esc(x.quorum||'?')+'</div>').join('')||'<span class="warn">No stream found for this keyholder</span>';
 const token=s.latestToken?('latest token: '+esc(s.latestToken.token||'')+'<br>expires: '+esc(s.latestToken.expiresAt||'')):'no rotation token yet';
 const rescue=s.rescue?JSON.stringify({sessionId:s.rescue.sessionId,rescueMode:s.rescue.rescueMode,stream:s.rescue.stream,phase:s.rescue.phase,expiresAt:s.rescue.expiresAt},null,2):'no current rescue session';
 document.getElementById('root').innerHTML='<div class="grid">'
 +'<div class="card"><h2>Identity</h2><p>Keyholder: <b>'+esc(s.keyholder)+'</b></p><p>Internal slot: <b>'+esc(s.slot)+'</b></p><p>Official backend file: '+esc(s.pubFile)+'</p><p>Suggested local current key: <code style="display:inline;padding:2px 5px">~/.ssh/'+esc(s.localBase)+'</code></p><p>Suggested local new key: <code style="display:inline;padding:2px 5px">~/.ssh/'+esc(s.newBase)+'</code></p><p>Installed pubkey: '+(s.pubkeyInstalled?'<span class="ok">yes</span>':'<span class="bad">missing</span>')+'</p><p>Fingerprint</p>'+code(s.fingerprint||'not available')+'</div>'
 +'<div class="card"><h2>Commands</h2><p>Root-only SSH helper script</p>'+code(s.sshScriptCommand)+copyBtn(s.sshScriptCommand)+'<p>Generate NEW local keypair manually</p>'+code(s.keygenCommand)+copyBtn(s.keygenCommand)+'<p>Open SSH jail with current key</p>'+code(s.sshCommand)+copyBtn(s.sshCommand)+'<p>Test staged NEW key</p>'+code(s.testCommand)+copyBtn(s.testCommand)+'</div>'
 +'<div class="card"><h2>Live SSH tunnel</h2><p>Status: '+active+'</p><p class="small">The SSH jail writes this heartbeat on connect/disconnect.</p></div>'
 +'<div class="card"><h2>Rotation staging</h2><p>Staged key: '+(s.staged&&s.staged.exists?'<span class="ok">yes</span>':'<span class="warn">none</span>')+'</p>'+code((s.staged&&s.staged.fingerprint)||'')+'<p class="small">'+token+'</p></div>'
 +'<div class="card"><h2>Authorized streams</h2>'+streams+'</div>'
 +'<div class="card"><h2>Current rescue</h2>'+code(rescue)+'</div>'
 +'</div><p class="small">Last update: '+esc(s.time)+'</p>';
}
load(); setInterval(load,2000);
</script>`);
});

// v116: Browser-based SSH pubkey rotation upload, with non-JS fallback form.
// The SSH jail creates a short-lived token bound to a keyholder. The browser uploads
// a new .pub file through this route; the old key stays active until the new private
// key successfully connects to btcz-rescue-test. That successful test performs the
// permanent replacement and kills the old jail.
const SSH_ROTATE_DIR = path.join(DATA_DIR, "ssh-rotate");
const QUORUM_UPLOAD_DIR = path.join(DATA_DIR, "quorum-upload");
function escapeHtml(v) {
  return String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
}
function cleanSshPubkeyText(raw) {
  const s = String(raw || "").replace(/^\uFEFF/, "").replace(/\r/g, " ").replace(/\n/g, " ").trim().replace(/\s+/g, " ");
  const parts = s.split(" ").filter(Boolean);
  if (parts.length < 2) throw new Error("empty or incomplete SSH public key");
  const type = parts[0];
  if (!["ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521"].includes(type)) {
    throw new Error("unsupported key type; use ssh-ed25519 when possible");
  }
  if (!/^[A-Za-z0-9+/=]+$/.test(parts[1])) throw new Error("invalid SSH key body");
  return parts.length >= 3 ? `${parts[0]} ${parts[1]} ${parts.slice(2).join(" ")}` : `${parts[0]} ${parts[1]}`;
}
function sshKeyFingerprint(pubkey) {
  try {
    const clean = cleanSshPubkeyText(pubkey);
    const parts = clean.split(/\s+/);
    if (parts.length < 2) return "";
    const blob = Buffer.from(parts[1], "base64");
    if (!blob.length) return "";
    const fp = crypto.createHash("sha256").update(blob).digest("base64").replace(/=+$/g, "");
    const comment = parts.slice(2).join(" ");
    const bits = parts[0] === "ssh-ed25519" ? 256 : "";
    return `${bits ? bits + " " : ""}SHA256:${fp}${comment ? " " + comment : ""} (${parts[0].replace(/^ssh-/, "").toUpperCase()})`;
  } catch {
    return "";
  }
}
function safeRotateToken(t) {
  t = String(t || "").trim();
  if (!/^[a-f0-9]{32,64}$/i.test(t)) return "";
  return t.toLowerCase();
}
function privateKeyHintForKeyholder(keyholderId) {
  const id = cleanKeyholderId(keyholderId || "KEYHOLDER");
  return `~/.ssh/btcz_rescue_${id}_new`;
}
function currentKeyHintForKeyholder(keyholderId) {
  const id = cleanKeyholderId(keyholderId || "KEYHOLDER");
  return `~/.ssh/btcz_rescue_${id}_current`;
}
function uploadedKeyLabel(pubkey, filename) {
  const clean = cleanSshPubkeyText(pubkey || "");
  const parts = clean.split(/\s+/);
  const comment = parts.slice(2).join(" ").trim();
  const file = path.basename(String(filename || "")).replace(/[^A-Za-z0-9._-]/g, "");
  return comment || file || "uploaded public key";
}
function parseMultipartUpload(req) {
  const ct = String(req.headers["content-type"] || "");
  const m = ct.match(/boundary=(?:"([^"]+)"|([^;]+))/i);
  if (!m) return { text: Buffer.isBuffer(req.body) ? req.body.toString("utf8") : String(req.body || ""), filename: "" };
  const boundary = "--" + (m[1] || m[2]);
  const raw = Buffer.isBuffer(req.body) ? req.body.toString("binary") : String(req.body || "");
  const parts = raw.split(boundary);
  let fallback = "";
  for (const part of parts) {
    if (!part || part === "--\r\n" || part === "--") continue;
    const idx = part.indexOf("\r\n\r\n");
    if (idx < 0) continue;
    const header = part.slice(0, idx);
    let content = part.slice(idx + 4);
    content = content.replace(/\r\n--$/g, "").replace(/\r\n$/g, "");
    const name = (header.match(/name="([^"]+)"/i) || [])[1] || "";
    const filename = (header.match(/filename="([^"]*)"/i) || [])[1] || "";
    if (name === "txt" && content.trim()) fallback = content;
    if (name === "file" && filename && content.trim()) return { text: content, filename };
  }
  return { text: fallback, filename: "" };
}
function getRotateMeta(token) {
  const tokenFile = token ? path.join(SSH_ROTATE_DIR, "tokens", `${token}.json`) : "";
  const meta = tokenFile && fs.existsSync(tokenFile) ? readJson(tokenFile, null) : null;
  return { tokenFile, meta };
}
function stageRotateUpload(token, rawText, filename) {
  const { tokenFile, meta } = getRotateMeta(token);
  if (!meta) { const e = new Error("invalid token"); e.status = 404; throw e; }
  if (Date.now() > Date.parse(meta.expiresAt || 0)) { const e = new Error("token expired"); e.status = 410; throw e; }
  const pub = cleanSshPubkeyText(rawText || "");
  const dir = path.join(SSH_ROTATE_DIR, String(meta.keyholderId || "UNKNOWN").replace(/[^A-Z0-9_]/g, ""));
  fs.mkdirSync(dir, { recursive: true, mode: 0o755 });
  try { fs.chmodSync(dir, 0o755); } catch {}
  const staged = path.join(dir, "staged.pub");
  try { fs.rmSync(path.join(dir, "clean.pub"), { force: true }); } catch {}
  fs.writeFileSync(staged, pub + "\n", { mode: 0o600 });
  try { fs.chmodSync(staged, 0o600); } catch {}
  const fingerprint = sshKeyFingerprint(pub) || "fingerprint unavailable";
  const keyHint = privateKeyHintForKeyholder(meta.keyholderId);
  const currentHint = currentKeyHintForKeyholder(meta.keyholderId);
  const label = uploadedKeyLabel(pub, filename);
  meta.uploadedAt = nowIso();
  meta.stagedFile = staged;
  meta.fingerprint = fingerprint;
  meta.uploadFilename = filename || "paste";
  meta.uploadLabel = label;
  meta.privateKeyHint = keyHint;
  meta.currentKeyHint = currentHint;
  writeJson(tokenFile, meta);
  return {
    ok: true,
    keyholderId: meta.keyholderId,
    label,
    fingerprint,
    command: `ssh -tt -o IdentitiesOnly=yes -i ${keyHint} btcz-rescue-test@${PUBLIC_HOST}`,
    warning: "When this new key successfully connects to btcz-rescue-test, the current key is permanently replaced and the old jail is killed."
  };
}
function uploadSuccessHtml(result) {
  return `<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>BTCZ SSH key staged</title>
<body style="font-family:system-ui;background:#10131d;color:#eef;padding:22px;max-width:820px;margin:auto">
<div style="background:#151b2d;border:1px solid #39415f;border-radius:14px;padding:22px;box-shadow:0 10px 30px #0006">
<h2 style="margin-top:0">✅ New SSH public key staged</h2>
<p><b>Keyholder:</b> ${escapeHtml(result.keyholderId)}</p>
<p><b>Uploaded public key label:</b> ${escapeHtml(result.label || "uploaded key")}</p>
<p><b>Fingerprint:</b></p>
<pre style="white-space:pre-wrap;background:#070a12;padding:12px;border-radius:8px;overflow:auto">${escapeHtml(result.fingerprint)}</pre>
<p><b>Test command:</b></p>
<pre style="white-space:pre-wrap;background:#070a12;padding:12px;border-radius:8px;overflow:auto">${escapeHtml(result.command)}</pre>
<div style="background:#3a2308;border:1px solid #80601d;border-radius:10px;padding:12px;margin:14px 0;color:#ffe6a3"><b>Important:</b> ${escapeHtml(result.warning)}</div>
<p style="opacity:.85">Keep the private key that matches this uploaded .pub file. The backend keeps the internal slot file name, but your local file can use any clear name.</p>
<button onclick="alert('OK. Return to the SSH jail and run the test command from another terminal.');" style="padding:12px 18px;border:0;border-radius:8px;background:#4aa3ff;color:white;font-weight:700">OK</button>
</div></body>`;
}

app.get("/key-rotate/:token", (req, res) => {
  const token = safeRotateToken(req.params.token);
  const { meta } = getRotateMeta(token);
  const expired = !meta || Date.now() > Date.parse(meta.expiresAt || 0);
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  if (expired) {
    return res.status(410).send(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><body style="font-family:system-ui;background:#111;color:#eee;padding:24px"><h2>Link expired</h2><p>This SSH key rotation upload link is expired or invalid.</p></body>`);
  }
  const kh = String(meta.keyholderId || "").replace(/[<>&]/g, "");
  res.send(`<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BTCZ SSH key rotation</title>
<body style="font-family:system-ui;background:#10131d;color:#eef;padding:22px;max-width:820px;margin:auto">
<h2>BTCZ SSH key rotation</h2>
<p>Keyholder: <b>${escapeHtml(kh)}</b></p>
<div style="background:#3a2308;border:1px solid #80601d;border-radius:10px;padding:12px;margin:14px 0;color:#ffe6a3"><b>Warning:</b> after the new private key successfully connects to <code>btcz-rescue-test</code>, the old key will be revoked permanently and the old SSH jail will be killed.</div>
<form id="rotForm" method="post" action="/key-rotate/${token}/upload" enctype="multipart/form-data">
  <label style="display:block;margin:16px 0 8px">Upload new <code>.pub</code> file</label>
  <input id="file" name="file" type="file" accept=".pub,text/plain" style="display:block;margin:8px 0 20px">
  <textarea id="txt" name="txt" placeholder="Or paste ssh-ed25519 AAAA... comment here" style="width:100%;min-height:110px;background:#161b29;color:#eef;border:1px solid #39415f;border-radius:8px;padding:10px"></textarea>
  <button id="btn" type="submit" style="margin-top:14px;padding:12px 16px;border:0;border-radius:8px;background:#4aa3ff;color:white;font-weight:700">Stage key for test</button>
</form>
<pre id="out" style="white-space:pre-wrap;background:#070a12;padding:12px;border-radius:8px;margin-top:18px;display:none"></pre>
<script>
(function(){
 const form=document.getElementById('rotForm');
 const out=document.getElementById('out');
 form.addEventListener('submit', async function(ev){
   const ok=confirm('IRREVERSIBLE AFTER TEST SUCCESS:\n\nIf the NEW private key successfully connects to btcz-rescue-test, your current SSH key will be permanently replaced and the old SSH jail will be killed.\n\nStage this new public key for test now?');
   if(!ok){ ev.preventDefault(); return false; }
   if(!window.fetch || !window.FormData) return true;
   ev.preventDefault();
   out.style.display='block'; out.textContent='Uploading and staging key...';
   try{
     const r=await fetch(form.action,{method:'POST',body:new FormData(form),headers:{'Accept':'application/json'}});
     const j=await r.json();
     if(!j.ok) throw new Error(j.error||'upload failed');
     out.innerHTML='✅ New key staged.\\n\\nFingerprint:\\n'+j.fingerprint+'\\n\\nTest command:\\n'+j.command+'\\n\\nIMPORTANT: '+j.warning+'\\n\\nClick OK, return to the SSH jail, then test from another terminal.';
     alert('New key staged. Return to the SSH jail and test the command shown on this page.');
   }catch(e){ out.textContent='ERROR: '+e.message; }
   return false;
 });
})();
</script>
</body>`);
});

// JS/browser form endpoint. Works with JavaScript FormData and with a plain HTML form fallback.
app.post("/key-rotate/:token/upload", express.raw({ type: "*/*", limit: "16kb" }), (req, res) => {
  try {
    const token = safeRotateToken(req.params.token);
    const parsed = parseMultipartUpload(req);
    const result = stageRotateUpload(token, parsed.text, parsed.filename);
    if (String(req.headers.accept || "").includes("application/json")) return res.json(result);
    res.setHeader("Content-Type", "text/html; charset=utf-8");
    return res.send(uploadSuccessHtml(result));
  } catch (err) {
    const status = err.status || 400;
    if (String(req.headers.accept || "").includes("application/json")) return res.status(status).json({ ok: false, error: err.message || "upload failed" });
    res.status(status).setHeader("Content-Type", "text/html; charset=utf-8");
    res.send(`<!doctype html><body style="font-family:system-ui;background:#10131d;color:#eef;padding:22px"><h2>Upload failed</h2><pre>${escapeHtml(err.message || "upload failed")}</pre><button onclick="history.back()">Back</button></body>`);
  }
});

// API endpoint kept for curl/tests.
app.post("/api/key-rotate/:token/upload", express.text({ type: "*/*", limit: "16kb" }), (req, res) => {
  try {
    const result = stageRotateUpload(safeRotateToken(req.params.token), req.body || "", "");
    res.json(result);
  } catch (err) {
    res.status(err.status || 400).json({ ok: false, error: err.message || "upload failed" });
  }
});


// v122: HTTP custom quorum pubkey upload for transparent spendable rescue wizard.
// The SSH jail creates a short-lived token bound to a session/keyholder/stream.
// Browser uploads three SSH public keys; server validates fingerprints and stores
// data/quorum-upload/<token>/custom-keys.json for the jail to consume.
function safeQuorumToken(t) {
  t = String(t || '').trim();
  if (!/^[a-f0-9]{32,64}$/i.test(t)) return '';
  return t.toLowerCase();
}
function quorumTokenFile(token) {
  return path.join(QUORUM_UPLOAD_DIR, 'tokens', `${token}.json`);
}
function quorumSessionDir(token) {
  return path.join(QUORUM_UPLOAD_DIR, token);
}
function getQuorumMeta(token) {
  const f = quorumTokenFile(token);
  return f && fs.existsSync(f) ? readJson(f, null) : null;
}
function parseThreePubkeysFromRequest(req) {
  const ct = String(req.headers['content-type'] || '');
  const raw = Buffer.isBuffer(req.body) ? req.body.toString('binary') : String(req.body || '');
  let values = [];
  if (ct.includes('multipart/form-data')) {
    const boundaryMatch = ct.match(/boundary=(?:"([^"]+)"|([^;]+))/i);
    if (boundaryMatch) {
      const boundary = '--' + (boundaryMatch[1] || boundaryMatch[2]);
      for (const part of raw.split(boundary)) {
        const idx = part.indexOf('\r\n\r\n');
        if (idx < 0) continue;
        const header = part.slice(0, idx);
        let content = part.slice(idx + 4).replace(/\r\n--$/g, '').replace(/\r\n$/g, '');
        const name = (header.match(/name="([^"]+)"/i) || [])[1] || '';
        if (/^(k[123]|pub[123]|file[123]|txt[123])$/.test(name) && content.trim()) values.push(content);
      }
    }
  } else if (ct.includes('application/json')) {
    const j = typeof req.body === 'object' ? req.body : JSON.parse(String(req.body || '{}'));
    values = [j.k1 || j.pub1 || '', j.k2 || j.pub2 || '', j.k3 || j.pub3 || ''];
  } else {
    values = raw.split(/\n(?=ssh-)|\r\n(?=ssh-)/).filter(x => x.trim());
  }
  return values.slice(0,3).map(x => cleanSshPubkeyText(x));
}
function stageQuorumUpload(token, pubkeys) {
  const meta = getQuorumMeta(token);
  if (!meta) { const e = new Error('invalid token'); e.status = 404; throw e; }
  if (Date.now() > Date.parse(meta.expiresAt || 0)) { const e = new Error('token expired'); e.status = 410; throw e; }
  if (!Array.isArray(pubkeys) || pubkeys.length !== 3) throw new Error('exactly 3 SSH public keys are required');
  const cleaned = pubkeys.map(x => cleanSshPubkeyText(x));
  const fingerprints = cleaned.map(x => sshKeyFingerprint(x));
  const fpBare = fingerprints.map(x => (x.match(/SHA256:[^\s]+/) || [''])[0]);
  if (new Set(fpBare).size !== 3) throw new Error('duplicate SSH public keys are not allowed');
  const dir = quorumSessionDir(token);
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const payload = {
    ok: true,
    token,
    keyholderId: meta.keyholderId,
    streamId: meta.streamId,
    streamName: meta.streamName,
    rescueMode: meta.rescueMode,
    required: 3,
    total: 3,
    pubkeys: {
      k1: { pubkey: cleaned[0], fingerprint: fingerprints[0] },
      k2: { pubkey: cleaned[1], fingerprint: fingerprints[1] },
      k3: { pubkey: cleaned[2], fingerprint: fingerprints[2] },
    },
    uploadedAt: nowIso()
  };
  writeJson(path.join(dir, 'custom-keys.json'), payload);
  // Public SSH keys/fingerprints only. Must be readable by the restricted SSH jail user.
  try { fs.chmodSync(path.join(dir, 'custom-keys.json'), 0o644); } catch {}
  meta.uploadedAt = payload.uploadedAt;
  meta.customKeysFile = path.join(dir, 'custom-keys.json');
  meta.fingerprints = fingerprints;
  writeJson(quorumTokenFile(token), meta);
  try { fs.chmodSync(quorumTokenFile(token), 0o644); } catch {}
  return payload;
}
function quorumUploadHtml(meta, error='') {
  const token = escHtml(meta.token || '');
  const title = `BTCZ custom quorum upload — ${escHtml(meta.streamName || meta.streamId || '')}`;
  return `<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>${title}</title>
<style>body{font-family:system-ui;background:#10131d;color:#eef;padding:22px;max-width:850px;margin:auto}textarea{width:100%;min-height:82px;background:#161b29;color:#eef;border:1px solid #39415f;border-radius:8px;padding:10px;margin:8px 0}button{background:#4aa3ff;color:white;border:0;border-radius:8px;padding:12px 16px;font-weight:700}.card{background:#171d2d;border:1px solid #303954;border-radius:14px;padding:14px;margin:12px 0}.bad{color:#ff7979}.warn{color:#ffd36d}pre{background:#070a12;padding:12px;border-radius:8px;white-space:pre-wrap}</style></head><body>
<h1>BTCZ Rescue Custom Quorum</h1>
<div class="card"><b>Keyholder:</b> ${escHtml(meta.keyholderId)}<br><b>Stream:</b> ${escHtml(meta.streamName || meta.streamId)}<br><b>Mode:</b> ${escHtml(meta.rescueMode)}<br><b>Required:</b> 3 / 3</div>
${error ? `<p class="bad"><b>${escHtml(error)}</b></p>` : ''}
<p class="warn">Upload or paste exactly 3 SSH public keys. No private keys are accepted here.</p>
<form method="POST" action="/quorum-upload/${token}/upload" enctype="multipart/form-data">
<div class="card"><h3>Keyholder A</h3><input type="file" name="file1" accept=".pub,text/plain"><textarea name="txt1" placeholder="ssh-ed25519 AAAA... keyholder-A"></textarea></div>
<div class="card"><h3>Keyholder B</h3><input type="file" name="file2" accept=".pub,text/plain"><textarea name="txt2" placeholder="ssh-ed25519 AAAA... keyholder-B"></textarea></div>
<div class="card"><h3>Keyholder C</h3><input type="file" name="file3" accept=".pub,text/plain"><textarea name="txt3" placeholder="ssh-ed25519 AAAA... keyholder-C"></textarea></div>
<button type="submit">Validate and stage 3 pubkeys</button>
</form></body></html>`;
}
function quorumSuccessHtml(result) {
  const fps = Object.entries(result.pubkeys || {}).map(([k,v]) => `${k.toUpperCase()}: ${v.fingerprint}`).join('\n');
  return `<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Quorum staged</title><style>body{font-family:system-ui;background:#10131d;color:#eef;padding:22px;max-width:850px;margin:auto}pre{background:#070a12;padding:12px;border-radius:8px;white-space:pre-wrap}.ok{color:#6dff9c}button{background:#4aa3ff;color:white;border:0;border-radius:8px;padding:12px 16px;font-weight:700}</style></head><body><h1 class="ok">Custom quorum staged</h1><p>Return to the SSH jail. It will display these fingerprints before preparing the rescue.</p><pre>${escHtml(fps)}</pre><button onclick="window.close()">OK</button></body></html>`;
}
app.get('/quorum-upload/:token', (req, res) => {
  const token = safeQuorumToken(req.params.token);
  const meta = getQuorumMeta(token);
  if (!meta || Date.now() > Date.parse(meta.expiresAt || 0)) return res.status(404).setHeader('Content-Type','text/html; charset=utf-8').send('<body style="font-family:system-ui;background:#10131d;color:#eef;padding:22px"><h2>Link expired</h2><p>This quorum upload link is expired or invalid.</p></body>');
  res.setHeader('Content-Type','text/html; charset=utf-8');
  res.setHeader('Cache-Control','no-store');
  res.send(quorumUploadHtml(meta));
});
app.post('/quorum-upload/:token/upload', express.raw({ type: '*/*', limit: '32kb' }), (req, res) => {
  try {
    const token = safeQuorumToken(req.params.token);
    const pubs = parseThreePubkeysFromRequest(req);
    const result = stageQuorumUpload(token, pubs);
    res.setHeader('Content-Type','text/html; charset=utf-8');
    res.send(quorumSuccessHtml(result));
  } catch (err) {
    const token = safeQuorumToken(req.params.token);
    const meta = getQuorumMeta(token) || { token };
    res.status(err.status || 400).setHeader('Content-Type','text/html; charset=utf-8');
    res.send(quorumUploadHtml(meta, err.message || 'upload failed'));
  }
});
app.get('/api/quorum-upload/:token/status', (req, res) => {
  jsonNoStore(res);
  const token = safeQuorumToken(req.params.token);
  const meta = getQuorumMeta(token);
  if (!meta) return res.status(404).json({ ok:false, error:'invalid token' });
  const keys = readJson(path.join(quorumSessionDir(token), 'custom-keys.json'), null);
  res.json({ ok:true, token, meta, staged: !!keys, keys });
});


// =========================
// v129 WireGuard dedicated host model
// =========================
const WG_DIR = path.join(DATA_DIR, 'wireguard');
const WG_HOSTS_FILE = path.join(WG_DIR, 'hosts.json');
const WG_TOKEN_DIR = path.join(WG_DIR, 'tokens');
const WG_HOST_PUB_DIR = path.join(WG_DIR, 'hosts');
const WG_DEPLOY_DIR = path.join(WG_DIR, 'deploy');
function ensureWgDirs(){
  fs.mkdirSync(WG_DIR,{recursive:true});
  fs.mkdirSync(WG_TOKEN_DIR,{recursive:true});
  fs.mkdirSync(WG_HOST_PUB_DIR,{recursive:true});
  fs.mkdirSync(WG_DEPLOY_DIR,{recursive:true});
  for (const d of [WG_DIR, WG_TOKEN_DIR, WG_HOST_PUB_DIR, WG_DEPLOY_DIR]) { try{ fs.chmodSync(d,0o700); }catch{} }
}
function safeHostId(v){ return String(v||'').toUpperCase().replace(/[^A-Z0-9_]/g,'').slice(0,32) || 'UNKNOWN'; }
function wgHosts(){ ensureWgDirs(); return readJson(WG_HOSTS_FILE, {}); }
function saveWgHosts(h){ ensureWgDirs(); writeJson(WG_HOSTS_FILE,h); try{fs.chmodSync(WG_HOSTS_FILE,0o600)}catch{} }
function validWgPubkey(k){ return /^[A-Za-z0-9+/]{40,60}={0,2}$/.test(String(k||'').trim()); }
function wgTokenFile(t){ return path.join(WG_TOKEN_DIR, `${t}.json`); }
function makeWgToken(hostId, createdBy){ ensureWgDirs(); const token=crypto.randomBytes(24).toString('hex'); const meta={ token, hostId:safeHostId(hostId), createdBy:safeHostId(createdBy), createdAt:nowIso(), expiresAt:new Date(Date.now()+10*60*1000).toISOString() }; writeJson(wgTokenFile(token), meta); try{fs.chmodSync(wgTokenFile(token),0o600)}catch{} return meta; }
function readWgToken(t){ const token=String(t||'').replace(/[^a-f0-9]/gi,'').slice(0,64); if(!token) return null; const meta=readJson(wgTokenFile(token), null); if(!meta) return null; if(Date.now()>Date.parse(meta.expiresAt||0)) return null; return meta; }
function wgRuntimeStatus(){
  const out = spawnSync('wg', ['show', 'all', 'dump'], { encoding:'utf8' });
  if(out.status!==0) return { available:false, error:(out.stderr||'wg not available').trim() };
  return { available:true, dump:out.stdout.trim().split('\n').filter(Boolean) };
}

function deployKeyPaths(hostId){ ensureWgDirs(); const id=safeHostId(hostId); return { id, priv:path.join(WG_DEPLOY_DIR, `${id}_deploy`), pub:path.join(WG_DEPLOY_DIR, `${id}_deploy.pub`) }; }
function repairDeployKeyPerms(k){
  // v136: deploy keys are generated inside the controller container but read later by
  // the btcz-rescue-start SSH jail user on the host.  Match the deploy directory owner
  // so host-side ssh can load the private key instead of failing with "Load key ... Permission denied".
  try{
    const st=fs.statSync(WG_DEPLOY_DIR);
    for (const f of [k.priv, k.pub]) {
      if (fs.existsSync(f)) fs.chownSync(f, st.uid, st.gid);
    }
  }catch{}
  try{ if(fs.existsSync(k.priv)) fs.chmodSync(k.priv,0o600); }catch{}
  try{ if(fs.existsSync(k.pub)) fs.chmodSync(k.pub,0o644); }catch{}
}
function repairWgHostPubPerms(filePath){
  // v160: host pubkeys can be written by the WebUI/container, then read by
  // btcz-rescue-start through the native SSH jail. Match the hosts dir owner
  // so option 4 can render/reload WireGuard without Permission denied.
  try{
    const st=fs.statSync(WG_HOST_PUB_DIR);
    if (fs.existsSync(filePath)) fs.chownSync(filePath, st.uid, st.gid);
  }catch{}
  try{ if(fs.existsSync(filePath)) fs.chmodSync(filePath,0o600); }catch{}
}
function ensureDeployKey(hostId){
  const k=deployKeyPaths(hostId);
  if(fs.existsSync(k.priv) && fs.existsSync(k.pub)) { repairDeployKeyPerms(k); return k; }
  try{ fs.rmSync(k.priv,{force:true}); fs.rmSync(k.pub,{force:true}); }catch{}
  const r=spawnSync('ssh-keygen',['-t','ed25519','-f',k.priv,'-N','','-C',`btcz-rescue-deploy-${k.id}`],{encoding:'utf8',timeout:10000});
  if(r.status!==0) throw new Error(`ssh-keygen failed: ${(r.stderr||r.stdout||'').trim()}`);
  repairDeployKeyPerms(k);
  return k;
}

function vpsWireGuardKeyPaths(){
  ensureWgDirs();
  return {
    priv: path.join(WG_DIR, 'vps_private.key'),
    pub: path.join(WG_DIR, 'vps_public.key'),
    conf: path.join(WG_DIR, 'vps-wg0.conf')
  };
}
function ensureVpsWireGuardKeypair(){
  // v159: do NOT run wg genkey inside the WebUI/controller container.
  // WireGuard is managed by the native VPS through the SSH jail helper:
  //   bin/wireguard-lifecycle.sh ensure-vps-keys
  // The web layer only reads the already-generated public key and injects it into host-setup.sh.
  ensureWgDirs();
  const k = vpsWireGuardKeyPaths();

  const envPub = String(process.env.BTCZ_WG_VPS_PUBLIC_KEY || '').trim();
  if (validWgPubkey(envPub)) return envPub;

  try {
    if (fs.existsSync(k.pub)) {
      const existingPub = fs.readFileSync(k.pub, 'utf8').trim();
      if (validWgPubkey(existingPub)) return existingPub;
    }
  } catch {}

  throw new Error('WireGuard VPS public key missing. Return to the SSH jail and run Rescue Host option 1 first; it generates data/wireguard/vps_public.key on the native VPS host.');
}
function getVpsWireGuardPublicKey(){
  return ensureVpsWireGuardKeypair();
}
// V333: outbound host control carries only a generation and desired state.
function readLinkText(file){
  try{return fs.readFileSync(file,'utf8')}catch(e){if(e.code==='ENOENT')return '';throw e}
}
function rescueLinkRequest(hostId){
  const active=readLinkText(path.join(WG_DIR,'active-host')).trim();
  const req=readLinkText(path.join(WG_DIR,'link-request')).trim().split(/ +/);
  return active===hostId && req.length===2 && req[0]===hostId && /^[a-f0-9]{32}$/.test(req[1]) ? req[1] : '';
}
function linkAuthPath(id){return path.join(WG_DIR,'link-auth-'+id+'.sha256')}
function installLinkCredential(meta){
  const secret=crypto.createHash('sha256').update('BTCZ-V333-HOST-LINK:'+meta.token).digest('hex');
  const hash=crypto.createHash('sha256').update(secret).digest('hex');
  const file=linkAuthPath(meta.hostId), tmp=file+'.'+crypto.randomBytes(8).toString('hex');
  fs.writeFileSync(tmp,hash,{mode:0o600,flag:'wx'}); fs.renameSync(tmp,file);
  return secret;
}
app.get('/api/wireguard/host-link/:hostId',(req,res)=>{
  jsonNoStore(res);
  try{
    const id=String(req.params.hostId||'');
    const match=/^Bearer ([a-f0-9]{64})$/.exec(String(req.headers.authorization||''));
    if(!/^[A-Z0-9_]{1,32}$/.test(id)||!match) return res.status(403).end();
    const stored=readLinkText(linkAuthPath(id)).trim();
    const got=crypto.createHash('sha256').update(match[1]).digest('hex');
    if(!/^[a-f0-9]{64}$/.test(stored)||!crypto.timingSafeEqual(Buffer.from(stored,'hex'),Buffer.from(got,'hex'))) return res.status(403).end();
    const nonce=rescueLinkRequest(id);
    res.type('text/plain').send(nonce?'on:'+nonce:'off');
  }catch(e){res.status(503).end();}
});
function hostWireGuardSetupScript(meta, baseUrl){
  const id=safeHostId(meta.hostId);
  const vpsPub=getVpsWireGuardPublicKey();
  let endpointHost=PUBLIC_HOST;
  try { endpointHost = new URL(baseUrl).hostname || endpointHost; } catch {}
  const endpoint = process.env.BTCZ_WG_ENDPOINT || `${endpointHost}:51820`;
  const uploadUrl = `${baseUrl}/wireguard-host/${meta.token}`;
  const hostAddr = '10.99.0.2/32';
  const allowed = '10.99.0.1/32';
  const iface = process.env.BTCZ_WG_HOST_INTERFACE || 'host-wg0';
  if(!/^host-wg[0-9]+$/.test(iface)) throw new Error('Invalid rescue interface');
  const url=new URL(baseUrl);
  const linkUrl='https://'+url.host+'/api/wireguard/host-link/'+id;
  if(!/^[A-Za-z0-9.:-]+$/.test(url.host)) throw new Error('Invalid control URL');
  const linkSecret=installLinkCredential(meta);
  const agentBase64=fs.readFileSync(path.join(__dirname,'bin','rescue-host-link.sh')).toString('base64');
  return `#!/usr/bin/env bash
set -euo pipefail

HOST_ID="${id}"
WG_IF="${iface}"
WG_DIR="/etc/wireguard"
KEY_DIR="/root/btcz-rescue-wireguard"
CONF="$WG_DIR/$WG_IF.conf"
PRIV="$KEY_DIR/${id}_host_private.key"
PUB="$KEY_DIR/${id}_host_public.key"
VPS_PUBLIC_KEY="${vpsPub}"
VPS_ENDPOINT="${endpoint}"
HOST_ADDRESS="${hostAddr}"
ALLOWED_IPS="${allowed}"
UPLOAD_URL="${uploadUrl}"

if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: run this WireGuard setup as root on the dedicated host." >&2
  exit 1
fi

DEFAULT_ROUTE_BEFORE="$(ip route show default 2>/dev/null || true)"
if command -v docker >/dev/null 2>&1; then
  running="$(docker ps --format '{{.Names}}')" || exit 91
  if grep -Fxq btcz-dedicated-rescue-session <<<"$running"; then
    echo "A rescue container is running. Do not reconfigure its WireGuard link." >&2
    exit 75
  fi
fi

# v198 VM-first safety: this bootstrap must not touch the physical host LAN,
# NetworkManager profiles, default gateway, DNS, or ethernet devices. It is safe
# inside a VirtualBox/VMware rescue VM and also safer on bare metal.
# Only the dedicated WireGuard interface and route 10.99.0.0/24 are managed.

if ! command -v wg >/dev/null 2>&1 || ! command -v wg-quick >/dev/null 2>&1; then
  echo "WireGuard tools missing. Installing wireguard..."
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y wireguard iproute2
  else
    echo "ERROR: install WireGuard manually, then rerun this script." >&2
    exit 1
  fi
fi

install -d -m 700 "$KEY_DIR" "$WG_DIR"
if [ ! -s "$PRIV" ]; then
  umask 077
  wg genkey | tee "$PRIV" | wg pubkey > "$PUB"
fi
chmod 600 "$PRIV"
chmod 644 "$PUB"

cat > "$CONF" <<WGCONF
[Interface]
Address = $HOST_ADDRESS
PrivateKey = $(cat "$PRIV")
# wg-quick option: keep WireGuard from installing/replacing any default route.
# IMPORTANT: Table belongs in [Interface], not [Peer]. wg setconf rejects it if it
# leaks into the peer section.
Table = off

[Peer]
PublicKey = $VPS_PUBLIC_KEY
Endpoint = $VPS_ENDPOINT
AllowedIPs = $ALLOWED_IPS
PersistentKeepalive = 25
WGCONF
chmod 600 "$CONF"

# Restart only this dedicated host WG interface. Ignore failures when it is not running yet.
wg-quick down "$WG_IF" >/dev/null 2>&1 || ip link delete "$WG_IF" >/dev/null 2>&1 || true
wg-quick up "$CONF"
# Route only the coordinator endpoint through WireGuard. Never install or
# replace the host default route/gateway.
ip route replace 10.99.0.1/32 dev "$WG_IF" 2>/dev/null || true
if [ -n "$DEFAULT_ROUTE_BEFORE" ] && ! ip route show default | grep -q '^default '; then
  echo "ERROR: default route disappeared after WireGuard up; rolling back only $WG_IF." >&2
  wg-quick down "$WG_IF" >/dev/null 2>&1 || ip link delete "$WG_IF" >/dev/null 2>&1 || true
  ip route replace $DEFAULT_ROUTE_BEFORE 2>/dev/null || true
  echo "The rescue WireGuard setup was aborted to protect the keyholder host/VM internet." >&2
  exit 91
fi

echo
# V333: separate HTTPS wake-up service remains available after WireGuard is deleted.
umask 077
cat > "$KEY_DIR/link.env" <<'LINKCONF'
WG_IF=${iface}
LINK_URL=${linkUrl}
LINKCONF
cat > "$KEY_DIR/link.curl" <<'LINKAUTH'
header = "Authorization: Bearer ${linkSecret}"
LINKAUTH
printf '%s' '${agentBase64}' | base64 -d > "$KEY_DIR/rescue-host-link.sh"
chmod 700 "$KEY_DIR/rescue-host-link.sh"
chmod 600 "$KEY_DIR/link.env" "$KEY_DIR/link.curl"
cat > /etc/systemd/system/btcz-rescue-host-link.service <<'UNIT'
[Unit]
Description=BTCZ dedicated rescue link request
After=network-online.target
[Service]
Type=oneshot
ExecStart=/root/btcz-rescue-wireguard/rescue-host-link.sh
UNIT
cat > /etc/systemd/system/btcz-rescue-host-link.timer <<'UNIT'
[Unit]
Description=BTCZ dedicated rescue link wake-up
[Timer]
OnBootSec=10s
OnUnitActiveSec=5s
AccuracySec=1s
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now btcz-rescue-host-link.timer
echo "Automatic WireGuard link control installed."
echo "BTCZ dedicated host WireGuard setup completed for $HOST_ID"
echo "Interface: $WG_IF"
echo "Config: $CONF"
echo
echo "COPY THIS WIREGUARD PUBLIC KEY INTO THE COORDINATOR SSH JAIL OR HTTPS PAGE:"
echo "------------------------------------------------------------"
cat "$PUB"
echo "------------------------------------------------------------"
echo
echo "HTTPS upload page:"
echo "$UPLOAD_URL"
echo
echo "After staging the public key and running the deploy SSH bootstrap, confirm in the coordinator SSH jail:"
echo "  2) Connect and check Rescue Host (automatic WireGuard)"
echo
`;
}

function hostBootstrapScript(hostId, baseUrl){
  const id=safeHostId(hostId);
  const pubUrl=`${baseUrl}/hostkeys/${id}.pub`;
  return `#!/usr/bin/env bash
set -euo pipefail
USER_NAME="${process.env.BTCZ_DEDICATED_HOST_USER || 'btcz-rescue'}"
BASE_DIR="${process.env.BTCZ_DEDICATED_HOST_BASE || '/opt/btcz-rescue-host'}"
PUBKEY_URL="${pubUrl}"

echo "BTCZ dedicated host bootstrap for ${id}"
if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: run this bootstrap as root." >&2
  exit 1
fi

if ! id "$USER_NAME" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$USER_NAME"
fi

install -d -m 700 -o "$USER_NAME" -g "$USER_NAME" "/home/$USER_NAME/.ssh"
tmp="$(mktemp)"
if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$PUBKEY_URL" -o "$tmp"
else
  wget -qO "$tmp" "$PUBKEY_URL"
fi
ssh-keygen -lf "$tmp" >/dev/null
ak="/home/$USER_NAME/.ssh/authorized_keys"
touch "$ak"
chown "$USER_NAME:$USER_NAME" "$ak"
chmod 600 "$ak"
if ! grep -qxF "$(cat "$tmp")" "$ak"; then
  cat "$tmp" >> "$ak"
fi
rm -f "$tmp"

# Prepare the host-side base path for remote SCP/deploy/start operations.
# This is intentionally limited to /opt/btcz-rescue-host on the dedicated host.
install -d -m 700 -o "$USER_NAME" -g "$USER_NAME" "$BASE_DIR" "$BASE_DIR/incoming" "$BASE_DIR/current" "$BASE_DIR/archive" "$BASE_DIR/logs" "$BASE_DIR/data" "$BASE_DIR/data/packages"
chown -R "$USER_NAME:$USER_NAME" "$BASE_DIR"
chmod 700 "$BASE_DIR" "$BASE_DIR/incoming" "$BASE_DIR/current" "$BASE_DIR/archive" "$BASE_DIR/logs" "$BASE_DIR/data" "$BASE_DIR/data/packages"
# v186: install lightweight deploy tools needed by the VPS sync flow.
# rsync is preferred for blockchain snapshots; tar is used as fallback for params.
if command -v apt-get >/dev/null 2>&1; then
  apt-get update || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y rsync tar gzip curl wget ca-certificates jq python3 || true
  command -v jq >/dev/null && command -v python3 >/dev/null || { echo "Missing required jq/python3" >&2; exit 86; }
fi

if command -v docker >/dev/null 2>&1; then
  usermod -aG docker "$USER_NAME" || true
  echo "Docker found. Added $USER_NAME to docker group. User may need to reconnect for group membership."
else
  echo "WARNING: Docker is not installed yet on this host. Install Docker before remote rescue deployment."
fi

echo "Bootstrap completed. Deploy SSH public key installed for user: $USER_NAME"
`;
}
function publicBaseUrl(req){ return PUBLIC_BASE_URL; }
function wgHostStatus(host){
  const st=wgRuntimeStatus(); const h={...host, connected:false, lastHandshake:null, ipHidden:true};
  if(!st.available || !host?.publicKey) return {...h, wgAvailable:st.available, wgError:st.error||null};
  for(const line of st.dump){ const p=line.split('\t'); if(p[1]===host.publicKey){ const hs=Number(p[5]||0); h.connected=hs>0 && (Date.now()/1000 - hs)<180; h.lastHandshake=hs?new Date(hs*1000).toISOString():null; h.endpointHidden=true; } }
  return h;
}
function wireguardUploadHtml(meta, error='', req=null){
  const base = req ? publicBaseUrl(req) : PUBLIC_BASE_URL;
  const setupUrl = `${base}/wireguard-host/${escHtml(meta.token)}/host-setup.sh`;
  const setupCmd = `wget ${setupUrl} -O host-setup.sh &&

sudo chown root:root host-setup.sh &&

sudo chmod 700 host-setup.sh &&

sudo ./host-setup.sh`;
  const copyJs = `<script>async function copyText(id,btn){try{await navigator.clipboard.writeText(document.getElementById(id).innerText);const o=btn.innerText;btn.innerText='✅ Copied';setTimeout(()=>btn.innerText=o,1800);}catch(e){alert('Copy failed: '+e.message);}}</script>`;
  const css = `body{font-family:system-ui;background:#10131d;color:#eef;padding:22px;max-width:900px;margin:auto}.card{background:#171d2d;border:1px solid #303954;border-radius:14px;padding:14px;margin:12px 0}textarea{width:100%;min-height:90px;background:#090d16;color:#eef;border:1px solid #39415f;border-radius:8px;padding:10px}button{background:#4aa3ff;color:white;border:0;border-radius:8px;padding:12px 16px;font-weight:700;margin:6px 6px 6px 0}.bad{color:#ff7979}.warn{color:#ffd36d}pre{background:#070a12;padding:12px;border-radius:8px;white-space:pre-wrap;overflow:auto}.copy{background:#2fc184}`;
  return `<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>WireGuard host key rotation</title><style>${css}</style>${copyJs}</head><body><h1>WireGuard dedicated host key</h1><div class="card"><b>Host:</b> ${escHtml(meta.hostId)}<br><b>Created by:</b> ${escHtml(meta.createdBy)}<br><b>Expires:</b> ${escHtml(meta.expiresAt)}</div>${error?`<p class="bad"><b>${escHtml(error)}</b></p>`:''}<div class="card"><h2>1) Generate/configure WireGuard on the dedicated host</h2><p>Run this as <b>root</b> on the dedicated host. It generates the host WireGuard private/public key locally, writes the host config, starts the interface, and prints the public key to paste below.</p><button class="copy" type="button" onclick="copyText('wgSetupCmd',this)">📋 Copy setup commands</button><pre id="wgSetupCmd">${escHtml(setupCmd)}</pre><p class="warn">The private key stays on the dedicated host. Only paste the public key in this page.</p></div><div class="card"><h2>2) Stage WireGuard public key</h2><form method="POST" action="/wireguard-host/${escHtml(meta.token)}/upload"><textarea name="wgPublicKey" placeholder="Paste WireGuard public key printed by the host setup script"></textarea><br><button type="submit">Stage WireGuard public key</button></form></div></body></html>`;
}
app.get('/wireguard-host/:token', (req,res)=>{ const meta=readWgToken(req.params.token); if(!meta) return res.status(404).send('WireGuard link expired or invalid'); res.setHeader('Cache-Control','no-store'); res.setHeader('Content-Type','text/html; charset=utf-8'); res.send(wireguardUploadHtml(meta, '', req)); });

app.get('/wireguard-host/:token/host-setup.sh', (req,res)=>{ try{ const meta=readWgToken(req.params.token); if(!meta) return res.status(404).type('text/plain').send('# WireGuard setup link expired or invalid\n'); res.setHeader('Cache-Control','no-store'); res.setHeader('Content-Type','text/x-shellscript; charset=utf-8'); res.send(hostWireGuardSetupScript(meta, publicBaseUrl(req))); }catch(e){ res.status(500).type('text/plain').send('# host WireGuard setup unavailable: '+e.message+'\n'); } });

// v301: the terminal and browser use the same token and staging handler.
function stageWgHostPublicKey(meta, input){
  const pub=String(input||'').trim();
  if(!/^[A-Za-z0-9+/]{43}=$/.test(pub) || Buffer.from(pub,'base64').length!==32 || Buffer.from(pub,'base64').toString('base64')!==pub || Buffer.from(pub,'base64').every(b=>b===0)) throw new Error('invalid WireGuard public key format');
  ensureWgDirs();
  const hosts=wgHosts();
  const prev=hosts[meta.hostId]||{};
  if(meta.stagedPublicKey && (meta.stagedPublicKey!==pub || prev.publicKey!==pub)) throw new Error('This link already staged a key. Generate a fresh link to rotate.');
  // Prepare the existing deploy public/private pair before committing the host key.
  ensureDeployKey(meta.hostId);
  const wgHostPubFile=path.join(WG_HOST_PUB_DIR,`${safeHostId(meta.hostId)}.pub`);
  fs.writeFileSync(wgHostPubFile, pub+'\n', {mode:0o600});
  repairWgHostPubPerms(wgHostPubFile);
  if (prev.publicKey!==pub || !prev.updatedAt) {
    hosts[meta.hostId]={...prev, hostId:meta.hostId, publicKey:pub, updatedAt:nowIso(), updatedBy:meta.createdBy, ipHidden:true, pendingVerification:true, note:'Public key staged/installed. Private key never uploaded.'};
    saveWgHosts(hosts);
  }
  // Same-token/same-key replay is harmless (e.g. browser then SSH jail).
  if(!meta.stagedPublicKey){
    writeJson(wgTokenFile(meta.token), {...meta, stagedPublicKey:pub});
    try{fs.chmodSync(wgTokenFile(meta.token),0o600)}catch{}
  }
  return pub;
}
app.post('/wireguard-host/:token/upload', express.urlencoded({extended:false, limit:'8kb'}), (req,res)=>{
  const json=String(req.headers.accept||'').split(',').some(v=>v.trim()==='application/json');
  jsonNoStore(res);
  try{
    const meta=readWgToken(req.params.token);
    if(!meta) throw new Error('expired token; generate a new link');
    const pub=stageWgHostPublicKey(meta,req.body?.wgPublicKey);
    const base=publicBaseUrl(req);
    const keyUrl=`${base}/hostkeys/${safeHostId(meta.hostId)}.pub`;
    const bootUrl=`${base}/bootstrap-host/${safeHostId(meta.hostId)}.sh`;
    const cmd=`wget ${bootUrl} -O ${safeHostId(meta.hostId)}.sh &&\nsudo chown root:root ${safeHostId(meta.hostId)}.sh &&\nsudo chmod 700 ${safeHostId(meta.hostId)}.sh &&\nsudo ./${safeHostId(meta.hostId)}.sh`;
    if(json) return res.json({ok:true,hostId:meta.hostId,publicKey:pub,bootstrapCommand:cmd,publicKeyUrl:keyUrl});
    res.setHeader('Content-Type','text/html; charset=utf-8'); const copyJs=`<script>async function copyText(id,btn){try{await navigator.clipboard.writeText(document.getElementById(id).innerText);const o=btn.innerText;btn.innerText='✅ Copied';setTimeout(()=>btn.innerText=o,1800);}catch(e){alert('Copy failed: '+e.message);}}</script>`; res.send(`<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{font-family:system-ui;background:#10131d;color:#eef;padding:22px;max-width:900px;margin:auto}pre{background:#070a12;padding:12px;border-radius:8px;white-space:pre-wrap;overflow:auto}button{background:#4aa3ff;color:white;border:0;border-radius:8px;padding:12px 16px;font-weight:700;margin:6px 6px 6px 0}.copy{background:#2fc184}</style>${copyJs}</head><body><h1>WireGuard key staged</h1><p>Host ${escHtml(meta.hostId)} WireGuard public key was saved.</p><p>A dedicated SSH deploy key was generated on the coordinator. The private key stays on the VPS. Install the deploy PUBLIC key on the dedicated host with:</p><button class="copy" type="button" onclick="copyText('bootstrapCmd',this)">📋 Copy bootstrap commands</button><pre id="bootstrapCmd">${escHtml(cmd)}</pre><p>Public key URL:</p><button class="copy" type="button" onclick="copyText('pubUrl',this)">📋 Copy public key URL</button><pre id="pubUrl">${escHtml(keyUrl)}</pre><p>After bootstrap, return to the SSH jail and use Remote host status over WireGuard.</p><button class="copy" type="button" onclick="copyText('wgPub',this)">📋 Copy WireGuard public key</button><pre id="wgPub">${escHtml(pub)}</pre><button onclick="window.close()">OK</button></body></html>`);
  }catch(e){
    if(json) return res.status(400).json({ok:false,error:'WireGuard key staging failed. Check the public key and link expiry; create a fresh link if needed.'});
    const meta=readWgToken(req.params.token)||{token:req.params.token,hostId:'UNKNOWN',createdBy:'UNKNOWN',expiresAt:''};
    res.status(400).setHeader('Content-Type','text/html; charset=utf-8').send(wireguardUploadHtml(meta,e.message,req));
  }
});
app.get('/api/wireguard/hosts', (req,res)=>{ jsonNoStore(res); const hosts=wgHosts(); const out={}; for(const [id,h] of Object.entries(hosts)) out[id]=wgHostStatus(h); res.json({ok:true, hosts:out}); });
app.post('/api/wireguard/host-token', (req,res)=>{ jsonNoStore(res); const hostId=safeHostId(req.body?.hostId); const createdBy=safeHostId(req.body?.createdBy||req.body?.keyholderId); const meta=makeWgToken(hostId, createdBy); res.json({ok:true, url:`/wireguard-host/${meta.token}`, token:meta.token, meta}); });
app.get('/api/wireguard/status/:hostId', (req,res)=>{ jsonNoStore(res); const hosts=wgHosts(); const id=safeHostId(req.params.hostId); res.json({ok:true, host:wgHostStatus(hosts[id]||{hostId:id})}); });
app.get('/hostkeys/:hostId.pub', (req,res)=>{ try{ const id=safeHostId(req.params.hostId); const k=ensureDeployKey(id); res.setHeader('Cache-Control','no-store'); res.setHeader('Content-Type','text/plain; charset=utf-8'); res.send(fs.readFileSync(k.pub,'utf8')); }catch(e){ res.status(500).send('deploy public key unavailable: '+e.message); } });
app.get('/bootstrap-host/:hostId.sh', (req,res)=>{ try{ const id=safeHostId(req.params.hostId); ensureDeployKey(id); res.setHeader('Cache-Control','no-store'); res.setHeader('Content-Type','text/x-shellscript; charset=utf-8'); res.send(hostBootstrapScript(id, publicBaseUrl(req))); }catch(e){ res.status(500).send('# bootstrap unavailable: '+e.message+'\n'); } });
app.get('/api/wireguard/bootstrap/:hostId', (req,res)=>{ try{ jsonNoStore(res); const id=safeHostId(req.params.hostId); const k=ensureDeployKey(id); const base=publicBaseUrl(req); res.json({ok:true, hostId:id, publicKeyUrl:`${base}/hostkeys/${id}.pub`, bootstrapUrl:`${base}/bootstrap-host/${id}.sh`, command:`wget ${base}/bootstrap-host/${id}.sh -O ${id}.sh

sudo chown root:root ${id}.sh

sudo chmod 700 ${id}.sh

sudo ./${id}.sh`, deployPrivateKey:k.priv}); }catch(e){ res.status(500).json({ok:false,error:e.message}); } });



// =========================
// v199 Keyholder VM/Docker setup assistant
// =========================
function setupScriptText(name){
  const f = path.join(__dirname, 'bin', name);
  return fs.readFileSync(f, 'utf8');
}
app.get('/setup/keyholder-setup-menu.sh', (req,res)=>{
  try{
    res.setHeader('Cache-Control','no-store');
    res.setHeader('Content-Type','text/x-shellscript; charset=utf-8');
    res.send(setupScriptText('keyholder-setup-menu.sh'));
  }catch(e){ res.status(500).type('text/plain').send('# setup menu unavailable: '+e.message+'\n'); }
});
app.get('/setup/docker-compose.rescue.yml', (req,res)=>{
  try{
    res.setHeader('Cache-Control','no-store');
    res.setHeader('Content-Type','text/yaml; charset=utf-8');
    res.send(fs.readFileSync(path.join(__dirname,'setup-templates','docker-compose.rescue.yml'),'utf8'));
  }catch(e){ res.status(500).type('text/plain').send('# docker-compose template unavailable: '+e.message+'\n'); }
});

app.get('/setup/tutorials/:name', (req,res)=>{
  try{
    const safe = String(req.params.name||'').replace(/[^A-Za-z0-9_.-]/g,'');
    if (!safe) return res.status(400).type('text/plain').send('bad tutorial name\n');
    const f = path.join(__dirname,'setup-tutorials',safe);
    if (!fs.existsSync(f)) return res.status(404).type('text/plain').send('tutorial not found\n');
    res.setHeader('Cache-Control','no-store');
    res.setHeader('Content-Type','text/markdown; charset=utf-8');
    res.send(fs.readFileSync(f,'utf8'));
  }catch(e){ res.status(500).type('text/plain').send('tutorial unavailable: '+e.message+'\n'); }
});

app.get('/setup-tutorials', (req,res)=>{
  const base=publicBaseUrl(req);
  const menuCmd=`wget ${base}/setup/keyholder-setup-menu.sh -O keyholder-setup-menu.sh\n\nchmod 700 keyholder-setup-menu.sh\n\nsudo ./keyholder-setup-menu.sh`;
  const composeCmd=`wget ${base}/setup/docker-compose.rescue.yml -O docker-compose.yml`;
  const copyJs=`<script>async function copyText(id,btn){try{await navigator.clipboard.writeText(document.getElementById(id).innerText);const o=btn.innerText;btn.innerText='✅ Copied';setTimeout(()=>btn.innerText=o,1600);}catch(e){alert('Copy failed: '+e.message);}}</script>`;
  const css=`body{font-family:system-ui;background:#10131d;color:#eef;padding:22px;max-width:1050px;margin:auto}.card{background:#171d2d;border:1px solid #303954;border-radius:14px;padding:16px;margin:14px 0}pre{background:#070a12;padding:12px;border-radius:8px;white-space:pre-wrap;overflow:auto}button{background:#2fc184;color:white;border:0;border-radius:8px;padding:10px 14px;font-weight:800;margin:6px 6px 6px 0}.warn{color:#ffd36d}.ok{color:#7df59b}code{background:#070a12;padding:2px 6px;border-radius:6px}`;
  res.setHeader('Cache-Control','no-store');
  res.setHeader('Content-Type','text/html; charset=utf-8');
  res.send(`<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>BTCZ Rescue Keyholder Setup</title><style>${css}</style>${copyJs}</head><body>
<h1>BTCZ Rescue Keyholder Setup Tutorials</h1>
<p class="warn">Recommended: run the rescue inside a VM. The physical host network/gateway is not modified.</p>
<div class="card"><h2>Universal setup menu</h2><p>Run inside the Debian VM or dedicated Docker host:</p><button onclick="copyText('menuCmd',this)">📋 Copy setup menu commands</button><pre id="menuCmd">${escHtml(menuCmd)}</pre></div>
<div class="card"><h2>VirtualBox</h2><p>Create/import a Debian minimal VM: 2 CPU, 6-8 GB RAM, 120 GB disk. Network: NAT recommended. Then run the setup menu inside the VM.</p><p class="ok">Best isolation for keyholders.</p></div>
<div class="card"><h2>VMware</h2><p>Create/import a Debian minimal VM with the same resources. NAT recommended. Run the setup menu inside the VM.</p><p class="ok">Same runtime as VirtualBox, different hypervisor.</p></div>
<div class="card"><h2>Docker / docker-compose direct</h2><p>Advanced mode for a dedicated machine only. Do not use on a personal host unless you accept direct host Docker/WireGuard setup.</p><button onclick="copyText('composeCmd',this)">📋 Copy compose template command</button><pre id="composeCmd">${escHtml(composeCmd)}</pre></div>
</body></html>`);
});

app.use('/api', (req, res) => {
  jsonNoStore(res);
  res.status(404).json({ ok: false, error: 'API route not found', path: req.originalUrl });
});

app.get("*", (req, res) => {
  res.sendFile(path.join(__dirname, "public", "index.html"));
});

ensureDataDir();

app.listen(PORT, "0.0.0.0", () => {
  console.log(`btcz-multisig listening on ${PORT}`);
});
