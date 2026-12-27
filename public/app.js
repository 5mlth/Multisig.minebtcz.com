const STREAMS = {
  BP: { label: "BP Stream", address: "" },
  ZF: { label: "ZF Stream", address: "" },
  MG: { label: "MG Stream", address: "" },
  CUSTOM: { label: "Custom Multisig", address: "" }
};

const HEX_LIMIT_BYTES = 2621440;
const UTXO_PAGE_SIZE = 100;
const UTXO_SHOW_ALL_PAGE_SIZE = 100;
const UTXO_SHOW_ALL_DELAY_MS = 350;
function sleep(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }
const state = {
  streamKey: "BP",
  utxos: [],
  orders: [],
  history: [],
  currentOrder: null,
  currentCli: null,
  utxoRenderCount: 0,
  utxoOffset: 0,
  utxoTotal: 0,
  utxoHasMore: false,
  utxoLoading: false,
  historyOffset: 0,
  historyHasMore: false,
  historyTotal: 0,
  pinAuthorized: false,
  spendableUtxos: [],
  coinbaseUtxos: []
};

function ownerTokensKey() {
  return `btcz-multisig-owner-tokens-${state.streamKey}`;
}

function readOwnerTokens() {
  try {
    return JSON.parse(localStorage.getItem(ownerTokensKey()) || '{}') || {};
  } catch {
    return {};
  }
}

function writeOwnerTokens(map) {
  localStorage.setItem(ownerTokensKey(), JSON.stringify(map || {}));
}

function saveOwnerToken(orderId, ownerToken) {
  if (!orderId || !ownerToken) return;
  const map = readOwnerTokens();
  map[orderId] = ownerToken;
  writeOwnerTokens(map);
}

function getOwnerToken(orderId) {
  const map = readOwnerTokens();
  return sessionStorage.getItem(`btcz-handoff-${state.streamKey}-${orderId}`) || map[orderId] || '';
}

function updateStreamType(order = null) {
  const el = $("streamType");
  if (!el) return;

  if (order && order.requiredSigs && order.totalKeys) {
    el.textContent = `${order.requiredSigs}of${order.totalKeys}`;
    return;
  }

  const redeem = isCustomStream()
    ? getValue("customRedeemScript", "")
    : "";

  if (redeem) {
    const first = redeem.trim().slice(0, 2).toLowerCase();
    const reqMap = { "51": 1, "52": 2, "53": 3, "54": 4, "55": 5, "56": 6 };
    const required = reqMap[first] || "?";
    const total = (redeem.match(/21[0-9a-fA-F]{66}/g) || []).length || 3;
    el.textContent = `${required}of${total}`;
    return;
  }

  el.textContent = "-";
}
function qs(key) {
  return new URLSearchParams(location.search).get(key);
}

function $(id) {
  return document.getElementById(id);
}

function getValue(id, fallback = "") {
  return $(id) ? String($(id).value ?? fallback).trim() : fallback;
}

function setValue(id, value) {
  if ($(id)) $(id).value = value ?? "";
}

function setText(id, value) {
  if ($(id)) $(id).textContent = value ?? "";
}

function currentOrderPin() {
  return getValue('orderPinInput', '');
}

function detectAddressType(addr) {
  const v = String(addr || "").trim();
  if (!v) return "unknown";
  if (v.startsWith("zs") || v.startsWith("z")) return "z";
  if (v.startsWith("t1") || v.startsWith("t3")) return "t";
  return "unknown";
}

function updateDestinationModeHint() {
  const input = $("toAddress");
  if (!input) return;
  const value = String(input.value || "").trim();
  const type = detectAddressType(value);

  input.style.borderColor = "";
  if (type === "z") {
    input.style.borderColor = "#a855f7";
    setValue("selectedInfo", "For coinbase shielding, use Coinbase Rescue.");
  } else if (type === "t") {
    input.style.borderColor = "#2f81f7";
  }
}

function setOrderPinUi(order = null) {
  const display = $('orderPinDisplay');
  const ownerHint = $('orderOwnerHint');
  const input = $('orderPinInput');
  const customInput = $('customPin');
  const pin = String(order?.pin || '').trim();
  const ownerAuthorized = !!order?.ownerAuthorized;
  const pinAuthorized = !!state.pinAuthorized;

  if (display) display.textContent = pin && ownerAuthorized ? pin : '---';
  if (ownerHint) {
    ownerHint.textContent = ownerAuthorized
      ? 'Owner session active. PIN restored.'
      : (pinAuthorized
          ? 'PIN accepted. Submit, finalize, broadcast, or delete are now unlocked.'
          : 'Enter the order PIN to unlock submit, finalize, broadcast, or delete.');
  }
  if (input && ownerAuthorized && pin) input.value = pin;
  if (customInput && !state.currentOrder) customInput.value = '';
}

// Unsubmitted signed HEX is a tab-local draft, scoped to the exact stream/order.
function signingDraftKey(orderId, slot) {
  return `btcz-sign-draft-${state.streamKey}-${orderId}-${slot}`;
}
function validSigningHex(value) {
  return typeof value === "string" && value.length > 0 && value.length % 2 === 0 && value.length <= HEX_LIMIT_BYTES * 2 && /^[0-9a-f]+$/i.test(value);
}
function parseSigningHex(text) {
  let hex = String(text || "").trim();
  if (hex.startsWith("{")) hex = JSON.parse(hex).hex;
  if (!validSigningHex(hex)) throw new Error("Paste transaction HEX or the signrawtransaction JSON result");
  return hex;
}
function readSigningDraft(orderId, slot) {
  try { return sessionStorage.getItem(signingDraftKey(orderId, slot)) || ""; } catch { return ""; }
}
function saveSigningDraft(orderId, slot, hex) {
  if (!orderId) return;
  try {
    const key = signingDraftKey(orderId, slot);
    if (validSigningHex(hex)) sessionStorage.setItem(key, hex);
    else sessionStorage.removeItem(key);
  } catch { /* server-submitted signatures remain persistent */ }
}
// Only the PIN already accepted by the server is remembered, in this tab.
function rememberedOrderPin(orderId) {
  try { return sessionStorage.getItem(signingDraftKey(orderId, "pin")) || ""; } catch { return ""; }
}
function rememberOrderPin(orderId, pin) {
  if (!orderId) return;
  try {
    const key = signingDraftKey(orderId, "pin");
    if (/^\d{3}$/.test(pin)) sessionStorage.setItem(key, pin);
    else sessionStorage.removeItem(key);
  } catch {}
}
function clearSigningDrafts(orderId) {
  for (const slot of [1,2,3,"final"]) saveSigningDraft(orderId, slot, "");
  rememberOrderPin(orderId, "");
}
function signingFeedback(message, error = false) {
  setText("signingFeedback", message);
  $("signingFeedback")?.classList.toggle("danger-text", error);
  setValue("selectedInfo", message);
}
function applySigningFields(order) {
  for (const slot of [1,2,3,"final"]) {
    const id = slot === "final" ? "finalHex" : `keyholder${slot}Hex`;
    const saved = order?.[id] || "";
    if (state.pinAuthorized && validSigningHex(saved)) {
      saveSigningDraft(order.id, slot, "");
      setValue(id, saved);
    } else if (state.pinAuthorized && !saved) {
      setValue(id, readSigningDraft(order.id, slot));
    } else {
      setValue(id, saved); // server mask until authorized
    }
  }
}
let pinRequest = 0;
async function refreshPinAuthority() {
  const orderId = getValue('currentOrderId', '');
  const pin = currentOrderPin();
  const ownerToken = getOwnerToken(orderId);
  const request = ++pinRequest;
  if (!orderId || (!ownerToken && pin.length !== 3)) {
    state.pinAuthorized = false;
    rememberOrderPin(orderId, "");
    if (state.currentOrder) {
      // Never retain accepted HEX in the display after access is lost.
      for (const field of ["keyholder1Hex","keyholder2Hex","keyholder3Hex","finalHex"])
        setValue(field, state.currentOrder[field] ? "[LOCKED - PIN REQUIRED]" : "");
      setOrderPinUi(state.currentOrder);
    }
    applyOrderUiState(state.currentOrder || { signedCount: 0, requiredSigs: 2, totalKeys: 3 });
    return;
  }
  try {
    const data = await postJson(`/api/stream/${state.streamKey}/order/${orderId}/access`, {
      pin: pin.length === 3 ? pin : "", ownerToken
    });
    if (request !== pinRequest || getValue('currentOrderId','') !== orderId) return;
    state.pinAuthorized = !!(data?.ownerAuthorized || data?.pinAccepted);
    rememberOrderPin(orderId, data?.pinAccepted ? pin : "");
    if (!state.pinAuthorized) signingFeedback("PIN not accepted.", true);
    if (data?.order) {
      state.currentOrder = data.order;
      applySigningFields(data.order);
      setOrderPinUi(data.order);
      setText("sharedStatus", data.order.status || "pending");
      if (data.cli) displayCLI(data.cli);
      updateHexMeta();
    }
  } catch {
    if (request !== pinRequest || getValue('currentOrderId','') !== orderId) return;
    // A temporary network failure must not erase locally staged or accepted HEX.
    return;
  }
  applyOrderUiState(state.currentOrder || { signedCount: 0, requiredSigs: 2, totalKeys: 3 });
}

function setStreamAddressDisplay(address) {
  const el = $("streamAddress");
  if (!el) return;
  if (!address) { el.textContent = ""; return; }
  el.innerHTML = explorerLink("address", address, address);
}

function setTxidDisplay(txid) {
  const el = $("txidBox");
  if (!el) return;
  if (!txid || txid === '-') { el.textContent = '-'; return; }
  el.innerHTML = explorerLink("tx", txid, txid);
}
function setCurrentBlockDisplay(blockValue) {
  const input = $("currentBlockBox");
  const link = $("currentBlockLink");
  const val = String(blockValue || '').trim();
  if (input) input.value = val;
  if (!link) return;
  if (!val) {
    link.textContent = '';
    return;
  }
  link.innerHTML = explorerLink("block", val, `Open block ${val}`);
}



function fmt8(n) {
  return Number(n || 0).toFixed(8);
}

function explorerBase() {
  return "https://explorer.example.invalid";
}

function explorerLink(type, value, label = null) {
  const safe = String(value || '').trim();
  if (!safe || safe === '-') return '-';
  return `<a href="${explorerBase()}/${type}/${encodeURIComponent(safe)}" target="_blank" rel="noopener noreferrer" class="mono">${label || safe}</a>`;
}


function estimateBytes(inputCount, outputCount) {
  const base = 32;
  const perInput = 180;
  const perOutput = 60;
  return base + inputCount * perInput + outputCount * perOutput;
}

function hexByteLength(hex) {
  const clean = String(hex || "").trim();
  if (!clean) return 0;
  return Math.ceil(clean.length / 2);
}

function updateHexMeta() {
  const bytes = hexByteLength(getValue("unsignedHex", ""));
  const el = $("unsignedHexBytes");
  if (!el) return;

  el.textContent = `HEX bytes: ${bytes} / ${HEX_LIMIT_BYTES}`;
  if (bytes > HEX_LIMIT_BYTES) {
    el.classList.add("danger-text");
  } else {
    el.classList.remove("danger-text");
  }
}

function displayCLI(cli) {
  state.currentCli = cli || null;
  if (!cli) {
    setValue("cliLinuxCreate", "");
    setValue("cliLinuxSign", "");
    setValue("cliPSCreate", "");
    setValue("cliPSSign", "");
  state.currentCli = null;
    return;
  }

  // Use the newest available cumulative HEX; a private-key placeholder stays local.
  const order = state.currentOrder || {};
  const hex = [order.keyholder3Hex,order.keyholder2Hex,order.keyholder1Hex,order.unsignedHex]
    .find(v=>typeof v==="string" && /^[a-f0-9]+$/i.test(v));
  if (hex && order.transparentHandoff) {
    cli = {...cli};
    for (const k of ["linuxSign","linuxSignWithFileOutput","powershellSign","powershellSignWithFileOutput"])
      if (cli[k]) cli[k] = cli[k].replace(/(signrawtransaction\s+)"(?:HEX|[a-f0-9]+)"/i, (_,prefix) => prefix+'"'+hex+'"');
    state.currentCli = cli;
  }
  setValue("cliLinuxCreate", cli.linuxCreate || "");
  setValue("cliLinuxSign", cli.linuxSign || "");
  setValue("cliPSCreate", cli.powershellCreate || "");
  setValue("cliPSSign", cli.powershellSign || "");
}

async function fetchJson(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { raw: text };
  }
  if (!res.ok) {
    throw new Error(data.error || data.message || data.raw || `HTTP ${res.status}`);
  }
  return data;
}

async function postJson(url, body) {
  return fetchJson(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  });
}

async function deleteJson(url, body = null) {
  const options = { method: "DELETE" };
  if (body) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  return fetchJson(url, options);
}

async function copyText(text) {
  if (!text) return;

  try {
    await navigator.clipboard.writeText(text);
    console.log("Copied");
  } catch (err) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "absolute";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
  }
}

function modeIsConsolidate() {
  return getValue("txMode", "send") === "consolidate";
}

function isCustomStream() {
  return state.streamKey === "CUSTOM";
}

function getRuntimeStreamPayload() {
  if (!isCustomStream()) return {};
  return {
    address: getValue("customAddress", ""),
    redeemScript: getValue("customRedeemScript", "")
  };
}

function currentStreamAddress() {
  if (isCustomStream()) return getValue("customAddress", "");
  return STREAMS[state.streamKey].address;
}

function renderModeUi() {
  const consolidate = modeIsConsolidate();

  if ($("toAddress")) {
    $("toAddress").disabled = consolidate;
    if (consolidate) {
      $("toAddress").value = "";
      $("toAddress").placeholder = "Ignored in consolidate mode";
    } else {
      $("toAddress").placeholder = "t1...";
    }
  }

  if ($("selectedInfo") && consolidate) {
    $("selectedInfo").value = "CONSOLIDATE MODE\n- amount is ignored\n- destination is ignored\n- all selected inputs return to the same t3 address\n- inputs are swept until the current limit";
  }
}

function ensureCustomFields() {
  if ($("customStreamConfig")) return;

  const host = $("streamAddress")?.parentElement;
  if (!host) return;

  const box = document.createElement("div");
  box.id = "customStreamConfig";
  box.style.marginTop = "14px";
  box.innerHTML = `
    <div class="grid" style="margin-top:12px;">
      <div>
        <label for="customAddress">Custom Address</label>
        <input id="customAddress" class="mono" placeholder="t3..." />
      </div>
      <div>
        <label for="customRedeemScript">Custom RedeemScript</label>
        <input id="customRedeemScript" class="mono" placeholder="52... / 53..." />
      </div>
    </div>
    <div class="button-row">
      <button id="loadCustomBtn" type="button">Load Custom Multisig</button>
    </div>
  `;
  host.appendChild(box);
updateStreamType(null);
  $("loadCustomBtn")?.addEventListener("click", async () => {
    await loadStreamSummary();
    await loadUtxos();
    await loadOrders();
    await loadHistory();
    clearOrderFormOnly();
updateStreamType(state.currentOrder);
  });
}

function toggleCustomFields() {
  ensureCustomFields();
  const box = $("customStreamConfig");
  if (!box) return;
  box.style.display = isCustomStream() ? "block" : "none";
}

async function loadStreamSummary() {
  const stream = state.streamKey;

  if (isCustomStream()) {
    const payload = getRuntimeStreamPayload();
    if (!payload.address) {
      setText("streamTitle", STREAMS[stream].label);
      setStreamAddressDisplay("");
      setText("sumBalance", "0.00000000 BTCZ");
      setText("sumUtxoCount", "0");
      setText("currentStatus", "dynamic");
      return;
    }

    const data = await postJson(`/api/stream/${stream}/summary`, payload);
    setText("streamTitle", STREAMS[stream].label);
    setStreamAddressDisplay(data.address || payload.address);
    setText("sumBalance", `${fmt8(data.balance)} BTCZ`);
    setText("sumUtxoCount", String(data.utxoCount || 0));
    setText("currentStatus", data.status || "idle");
    return;
  }

  const data = await postJson(`/api/stream/${stream}/summary`, {});
  setText("streamTitle", STREAMS[stream].label);
  STREAMS[stream].address = data.address || "";
  setStreamAddressDisplay(STREAMS[stream].address);
  setText("sumBalance", `${fmt8(data.balance)} BTCZ`);
  setText("sumUtxoCount", String(data.utxoCount || 0));
  setText("currentStatus", data.status || "idle");
}

function utxoRowHtml(u) {
  const statusClass = u.coinbase ? 'danger-text' : (u.locked ? 'warn' : 'ok');
  const statusText = u.coinbase ? 'coinbase - shield only' : (u.locked ? 'locked' : 'free');
  return `
    <div class="utxo-item">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
        <strong>${fmt8(u.amount)} BTCZ</strong>
        <span class="pill ${statusClass}">${statusText}</span>
      </div>
      <div class="small mono" style="margin-top:6px;">${u.txid}</div>
      <div class="small">vout: ${u.vout} | height: ${u.height || 0}</div>
      ${u.coinbase ? `<div class="small danger-text">${u.restrictionReason || 'coinbase - must be shielded to z-address first'}</div>` : ''}
      ${u.lock ? `<div class="small">order: ${u.lock.orderId || "?"}</div>` : ""}
    </div>
  `;
}

function renderMoreUtxos() {
  const box = $("utxoList");
  if (!box) return;

  const spendable = state.spendableUtxos.length ? state.spendableUtxos : state.utxos.filter((u) => !u.coinbase);
  const coinbase = state.coinbaseUtxos.length ? state.coinbaseUtxos : state.utxos.filter((u) => !!u.coinbase);

  if (!state.utxos.length) {
    box.innerHTML = `<div class="small">Aucun UTXO détecté pour ce stream.</div>`;
    setText("utxoMeta", `0 / ${state.utxoTotal || 0} shown`);
    return;
  }

  box.innerHTML = `
    <div class="small" style="margin-bottom:8px;">Loaded UTXO</div>
    ${spendable.map(utxoRowHtml).join("")}
    ${coinbase.length ? `<div style="margin-top:12px;"><div class="small danger-text" style="margin-bottom:8px;">Coinbase UTXO (z-wallet shield only)</div>${coinbase.map(utxoRowHtml).join("")}</div>` : ''}
  `;

  setText("utxoMeta", `${state.utxos.length} / ${state.utxoTotal} shown · ${spendable.length} spendable loaded · ${coinbase.length} coinbase loaded${state.utxoHasMore ? ' · scroll for more' : ''}`);
}

async function loadMoreUtxos(showAll = false) {
  if (state.utxoLoading || (!showAll && !state.utxoHasMore && state.utxoOffset !== 0)) return;

  const stream = state.streamKey;
  const payload = isCustomStream() ? getRuntimeStreamPayload() : {};
  if (isCustomStream() && !payload.address) {
    state.utxos = [];
    state.spendableUtxos = [];
    state.coinbaseUtxos = [];
    state.utxoOffset = 0;
    state.utxoTotal = 0;
    state.utxoHasMore = false;
    renderMoreUtxos();
    return;
  }

  state.utxoLoading = true;
  try {
    const limit = showAll ? UTXO_SHOW_ALL_PAGE_SIZE : UTXO_PAGE_SIZE;
    const data = await postJson(`/api/stream/${stream}/utxos?offset=${state.utxoOffset}&limit=${limit}${showAll ? '&showAll=true&enrichBatchSize=3&enrichDelayMs=120' : ''}`, payload);
    const items = Array.isArray(data.items) ? data.items : [];

    state.utxoTotal = Number(data.total || 0);
    state.utxoOffset = Number(data.nextOffset || (state.utxoOffset + items.length));
    state.utxoHasMore = !!data.hasMore;
    state.utxos = state.utxos.concat(items);
    state.spendableUtxos = state.utxos.filter((u) => !u.coinbase);
    state.coinbaseUtxos = state.utxos.filter((u) => !!u.coinbase);
    setText("sumUtxoCount", String(state.utxoTotal));
    renderMoreUtxos();
  } finally {
    state.utxoLoading = false;
  }
}

function bindUtxoScroll() {
  const box = $("utxoList");
  if (!box) return;

  box.onscroll = () => {
    const nearBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 150;
    if (nearBottom && state.utxoHasMore && !state.utxoLoading) {
      loadMoreUtxos(false);
    }
  };
}

async function showAllUtxos() {
  const btn = $("showAllUtxoBtn");
  if (btn) btn.disabled = true;
  try {
    while (state.utxoHasMore && !state.utxoLoading) {
      await loadMoreUtxos(true);
      if (!state.utxoHasMore) break;
      await sleep(UTXO_SHOW_ALL_DELAY_MS);
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadUtxos() {
  state.utxos = [];
  state.spendableUtxos = [];
  state.coinbaseUtxos = [];
  state.utxoOffset = 0;
  state.utxoTotal = 0;
  state.utxoHasMore = false;
  state.utxoLoading = false;
  renderMoreUtxos();
  await loadMoreUtxos(false);
  bindUtxoScroll();
}

async function loadOrders() {
  const stream = state.streamKey;
  const data = await fetchJson(`/api/stream/${stream}/orders`);
  state.orders = Array.isArray(data.orders) ? data.orders : [];
  renderOrders();
  const current = state.currentOrder;
  const remote = current && state.orders.find(o => o.id === current.id);
  if (remote && (remote.signedCount !== current.signedCount || remote.status !== current.status)) {
    if (state.pinAuthorized) await refreshPinAuthority();
    else {
      state.currentOrder = remote;
      applySigningFields(remote);
      applyOrderUiState(remote);
      setText("sharedStatus", remote.status || "pending");
    }
  }
}
async function loadOrderDetails(orderId) {
  const stream = state.streamKey;
  const ownerToken = getOwnerToken(orderId);
  const pin = getValue("currentOrderId", "") === orderId ? currentOrderPin() : rememberedOrderPin(orderId);
  if (ownerToken || pin.length===3) {
    const data = await postJson(`/api/stream/${stream}/order/${orderId}/access`, {ownerToken,pin});
    rememberOrderPin(orderId, data.pinAccepted ? pin : "");
    if (data.order) data.order.pinAccepted = !!data.pinAccepted;
    return data;
  }
  return fetchJson(`/api/stream/${stream}/order/${orderId}`);
}

function signedBadge(order) {
  const count = Number(order?.signedCount || 0);
  const total = Number(order?.totalKeys || 3);
  return `${count}of${total} signed`;
}

function statusDot(ok = false) {
  return `<span class="status-dot ${ok ? 'ok' : ''}"></span>`;
}

function keyholderStatusHtml(slot, count, order = {}) {
  const total = Number(order?.totalKeys || 3);
  const required = Number(order?.requiredSigs || 2);
  const signed = Number(count || 0) >= slot;
  const complete = Number(count || 0) >= required;
  return `${statusDot(signed)} <strong>${slot}of${total} signed</strong> <span class="small">${signed ? 'true' : 'false'}${slot >= Math.min(2, total) ? ` · Complete: ${complete ? 'true' : 'false'}` : ''}</span>`;
}

function applyOrderUiState(order) {
  const count = Number(order?.signedCount || 0);
  const total = Number(order?.totalKeys || 3);
  const required = Number(order?.requiredSigs || 2);
  const pinOk = !!state.pinAuthorized;
  const setBtn = (id, disabled, label) => {
    const el = $(id);
    if (!el) return;
    el.disabled = !!disabled;
    if (label) el.textContent = label;
    el.classList.toggle('secondary', !!disabled);
  };

  for (const slot of [1,2,3]) {
    const pending = submissionsInFlight.has(signingDraftKey(order?.id || "", slot));
    setBtn(`submitK${slot}Btn`, !pinOk || required < slot || total < slot || count !== slot - 1 || pending,
      count >= slot ? `K${slot} Accepted` : pending ? `Submitting K${slot}...` : `Submit K${slot}`);
    if ($(`keyholder${slot}Hex`)) $(`keyholder${slot}Hex`).readOnly = count >= slot;
  }
  setBtn('finalizeBtn', !pinOk || (!!order?.transparentHandoff && count < required), 'Finalize');
  setBtn('broadcastBtn', !pinOk || (!!order?.transparentHandoff && count < required), 'Broadcast');

  if ($('deleteHint')) $('deleteHint').textContent = pinOk ? 'PIN holder can cancel this order at any time before broadcast.' : 'PIN required to cancel, finalize, or broadcast this order.';
  if ($('k1Status')) $('k1Status').innerHTML = keyholderStatusHtml(1, count, order);
  if ($('k2Status')) $('k2Status').innerHTML = keyholderStatusHtml(2, count, order);
  if ($('k3Status')) $('k3Status').innerHTML = keyholderStatusHtml(3, count, order);
  if ($('finalStatus')) $('finalStatus').innerHTML = `${statusDot(count >= required)} <strong>${count >= required ? 'Complete' : 'Incomplete'}</strong> <span class="small">${signedBadge(order || {})} · type ${required}of${total}</span>`;
}

function renderKeyholderActivity(keyholders = []) {
  const el = $('keyholderActivity');
  if (!el) return;
  el.innerHTML = keyholders.map((k) => {
    const label = k.lastSignedAt ? new Date(k.lastSignedAt).toLocaleString() : 'never';
    return `<div class="summary-item"><div class="k">Keyholder ${k.slot}</div><div class="v" style="font-size:14px;">${label}</div></div>`;
  }).join('');
}

function remainingLabel(order) {
  if (!order || !order.expiresAtTs) return "-";
  const left = Number(order.expiresAtTs) - Date.now();
  if (left <= 0) return "expired";
  const days = Math.floor(left / 86400000);
  const hours = Math.floor((left % 86400000) / 3600000);
  const mins = Math.floor((left % 3600000) / 60000);
  const secs = Math.floor((left % 60000) / 1000);

  if (days > 0) return `${days}d ${hours}h`;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function renderOrders() {
  const items = state.orders;

  if (!items.length) {
    $("ordersList").innerHTML = `<div class="small">Aucun order actif.</div>`;
    if (!state.currentOrder) {
      setText("sharedStatus", "none");
      setText("currentTimer", "--:--");
    }
    return;
  }

  $("ordersList").innerHTML = items.map((order) => {
    const selected = state.currentOrder?.id === order.id;
    const deleteDisabled = false;
    return `
      <div class="order-item">
        <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
          <strong>${order.mode}</strong>
          <span class="pill ${order.status === "openorder" ? "warn" : order.complete ? "ok" : ""}">${order.status}</span>
        </div>
        <div class="small mono" style="margin-top:6px;">${order.id}</div>${order.txid ? `<div class="small mono">${explorerLink("tx", order.txid, order.txid)}</div>` : ""}
        <div class="small mono">${explorerLink("address", order.address || "", order.address || "")}</div>
        <div class="small">amount: ${fmt8(order.amount)} | fee: ${fmt8(order.fee)} | change: ${fmt8(order.change)}</div>
        <div class="small">type: ${order.requiredSigs || '?'}of${order.totalKeys || 3} | inputs: ${(order.inputs || []).length} | expires: ${remainingLabel(order)}</div>
        ${order.currentBlock ? `<div class="small">block: ${explorerLink("block", order.currentBlock, order.currentBlock)}</div>` : ''}
        <div class="small ok" style="margin-top:6px;">${signedBadge(order)}${order.complete ? ' · complete' : ''}</div>
        <div class="button-row">
          <button type="button" data-action="load-order" data-id="${order.id}">${selected ? "Loaded" : "Load"}</button>
          <button type="button" class="secondary" data-action="copy-order-hex" data-id="${order.id}">Copy Unsigned</button>
          <button type="button" class="danger" data-action="delete-order" data-id="${order.id}">Delete</button>
        </div>
      </div>
    `;
  }).join("");

  $("ordersList").querySelectorAll("button[data-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      const action = btn.dataset.action;
      const order = state.orders.find((o) => o.id === id);
      if (!order) return;

      if (action === "load-order") {
        try {
          const data = await loadOrderDetails(id);
          loadOrderIntoForm(data.order, data.cli);
        } catch (err) {
          setValue("selectedInfo", `Erreur load order: ${err.message}`);
        }
        return;
      }

      if (action === "copy-order-hex") {
        await copyText(order.unsignedHex || "");
        return;
      }

      if (action === "delete-order") {
        try {
          let pin = currentOrderPin();
          const ownerToken = getOwnerToken(id);
          if (!pin && ownerToken) {
            const access = await postJson(`/api/stream/${state.streamKey}/order/${id}/access`, { ownerToken });
            if (access?.order?.pin) {
              pin = String(access.order.pin || '').trim();
              setValue('orderPinInput', pin);
            }
          }
          await deleteJson(`/api/stream/${state.streamKey}/order/${id}`, { pin, ownerToken });
          clearSigningDrafts(id);
          if (state.currentOrder?.id === id) {
            state.currentOrder = null;
            state.currentCli = null;
            clearOrderFormOnly();
          }
          await loadOrders();
          await loadUtxos();
          await loadStreamSummary();
        } catch (err) {
          setValue("selectedInfo", `Erreur delete order: ${err.message}`);
        }
      }
    });
  });
}

function historyRowHtml(h) {
  return `
    <div class="history-item">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
        <strong>${h.txid ? explorerLink("tx", h.txid, h.txid) : h.id}</strong>
        <span class="pill ${h.complete ? 'ok' : ''}">${signedBadge(h)}</span>
      </div>
      <div class="small">${h.broadcastAt || h.createdAt || ''}</div>
      <div class="small">mode: ${h.mode} · ${h.status} · ${h.requiredSigs || '?'}of${h.totalKeys || 3}</div>
      ${h.address ? `<div class="small mono">${explorerLink("address", h.address, h.address)}</div>` : ''}
      ${h.currentBlock ? `<div class="small">block: ${explorerLink("block", h.currentBlock, h.currentBlock)}</div>` : ''}
      <div class="button-row">
        <button type="button" class="secondary" data-history-copy="final" data-id="${h.id}">Copy Final</button>
        <button type="button" class="secondary" data-history-copy="unsigned" data-id="${h.id}">Copy Unsigned</button>
      </div>
    </div>`;
}

function renderHistory() {
  const el = $("historyList");
  if (!el) return;
  if (!state.history.length) {
    el.innerHTML = `<div class="small">No history</div>`;
    return;
  }
  el.innerHTML = state.history.map(historyRowHtml).join('') + `<div class="button-row"><button id="loadMoreHistoryBtn" type="button" class="secondary" ${state.historyHasMore ? '' : 'disabled'}>${state.historyHasMore ? 'Load more history' : 'History complete'}</button></div>`;
  el.querySelectorAll('button[data-history-copy]').forEach((btn) => btn.addEventListener('click', async () => {
    const item = state.history.find((h) => h.id === btn.dataset.id);
    if (!item) return;
    await copyText(btn.dataset.historyCopy === 'final' ? (item.finalHex || '') : (item.unsignedHex || ''));
  }));
  $('loadMoreHistoryBtn')?.addEventListener('click', async () => {
    await loadHistory(true);
  });
}

async function loadHistory(append = false) {
  const stream = state.streamKey;
  const offset = append ? state.historyOffset : 0;
  const data = await fetchJson(`/api/stream/${stream}/history?offset=${offset}&limit=25`);
  const batch = Array.isArray(data.history) ? data.history : [];
  if (append) state.history = [...state.history, ...batch];
  else state.history = batch;
  state.historyOffset = offset + batch.length;
  state.historyHasMore = !!data.hasMore;
  state.historyTotal = Number(data.total || state.history.length);
  renderHistory();
}

function clearOrderFormOnly() {
  ++pinRequest;
  const url = new URL(location.href);
  url.searchParams.delete("order");
  history.replaceState(null, "", url.pathname + url.search);
  setValue("currentOrderId", "");
  setValue("unsignedHex", "");
  setValue("keyholder1Hex", "");
  setValue("keyholder2Hex", "");
  setValue("keyholder3Hex", "");
  setValue("finalHex", "");
  setValue("decodeResult", "");
  setValue("selectedInfo", "");
  setValue("cliLinuxCreate", "");
  setValue("cliLinuxSign", "");
  setValue("cliPSCreate", "");
  setValue("cliPSSign", "");
  state.currentCli = null;
  setCurrentBlockDisplay("");
  setValue("expiryheight", "");
  setTxidDisplay("-");
  setText("sharedStatus", "none");
  setText("sumSelected", "0");
  setText("sumHexBytes", "0");
  setText("currentTimer", "--:--");
  renderKeyholderActivity([]);
  state.pinAuthorized = false;
  applyOrderUiState({ signedCount: 0, requiredSigs: 2, totalKeys: 3 });
  updateHexMeta();
  setOrderPinUi(null);
updateStreamType(null);
}


function loadOrderIntoForm(order, cli = null) {
  state.feeTouched = false;
  const previousId = state.currentOrder?.id;
  if (previousId !== order?.id) {
    state.pinAuthorized = false;
    if (previousId) setValue("orderPinInput","");
  }
  state.currentOrder = order || null;

  if (!order) {
    clearOrderFormOnly();
    renderOrders();
    return;
  }

  if (isCustomStream()) {
    setValue("customAddress", order.address || "");
    setValue("customRedeemScript", order.redeemScript || "");
    setStreamAddressDisplay(order.address || "");
  }

  setValue("txMode",order.mode || "send");
  renderModeUi();
  setValue("amount", Number(order.amount || 0).toFixed(8));
  setValue("fee", Number(order.fee || 0).toFixed(8));
  setValue("toAddress", order.destination || Object.keys(order.outputs || {}).find(a=>a!==order.address) || (order.mode==="send"?order.address:""));
  if (order.address) setStreamAddressDisplay(order.address);
  setValue("currentOrderId", order.id || "");
  if (previousId !== order.id) setValue("decodeResult", "");
  const url = new URL(location.href);
  url.searchParams.set("order", order.id);
  history.replaceState(null, "", url.pathname + url.search);
  setValue("unsignedHex", order.unsignedHex || "");
  state.pinAuthorized = !!(order.ownerAuthorized || order.pinAccepted);
  if (order.pinAccepted) setValue("orderPinInput", rememberedOrderPin(order.id));
  if (previousId !== order.id) setText("signingFeedback", "");
  applySigningFields(order);
  setText("sharedStatus", order.status || "pending");
  setOrderPinUi(order);
  setTxidDisplay(order.txid || "-");
  setText("sumSelected", String((order.inputs || []).length));
  setText("sumHexBytes", String(order.estimatedBytes ?? estimateBytes((order.inputs || []).length, Object.keys(order.outputs || {}).length)));

  setCurrentBlockDisplay(order.currentBlock || "");
  setValue("expiryheight", order.expiryheight || "");
  if ($("expiryPreset") && order.expiryPreset) {
    $("expiryPreset").value = order.expiryPreset;
  }

  setValue("selectedInfo", JSON.stringify({
    id: order.id,
    status: order.status,
    mode: order.mode,
    address: order.address,
    redeemScript: order.redeemScript,
    totalInputs: order.totalInputs,
    amount: order.amount,
    fee: order.fee,
    change: order.change,
    currentBlock: order.currentBlock,
    expiryPreset: order.expiryPreset,
    expiryheight: order.expiryheight,
    inputs: order.inputs,
    outputs: order.outputs
  }, null, 2));

  displayCLI(cli);
  renderCurrentTimer();
  renderOrders();
  applyOrderUiState(order);
  updateHexMeta();
updateStreamType(order);
  // A successful access response already restored the PIN and signed HEX.
  if (!state.pinAuthorized) refreshPinAuthority();
}


function renderCurrentTimer() {
  if (!state.currentOrder) {
    setText("currentTimer", "--:--");
    return;
  }
  setText("currentTimer", remainingLabel(state.currentOrder));
}


async function buildAutoTransaction() {
  try {
    const stream = state.streamKey;
    const mode = getValue("txMode", "send");
    const amount = Number(getValue("amount", "0"));
    const fee = Number(getValue("fee", "0.0001"));
    const destination = getValue("toAddress", "");
    const maxInputs = Number(getValue("maxInputs", "180"));
    const maxEstimatedBytes = Number(getValue("maxEstimatedBytes", String(HEX_LIMIT_BYTES)));
    const expiryPreset = getValue("expiryPreset", "24h");
    const expiryheightRaw = getValue("expiryheight", "");

    const destinationType = detectAddressType(destination);
    if (destinationType === "z") throw new Error("Use Coinbase Rescue for shielded transactions");

    const payload = {
      mode,
      amount,
      fee,
      feeTouched: !!state.feeTouched,
      destination,
      maxInputs,
      maxEstimatedBytes,
      expiryPreset,
      expiryheight: expiryheightRaw ? Number(expiryheightRaw) : 0,
      customPin: getValue('customPin', ''),
      ...getRuntimeStreamPayload()
    };

    const data = await postJson(`/api/stream/${stream}/build`, payload);

    const order = data.order || null;
    if (!order) throw new Error("Aucun order retourné");
    if (data.ownerToken) saveOwnerToken(order.id, data.ownerToken);

await loadOrders();
await loadUtxos();
await loadStreamSummary();

const detail = await loadOrderDetails(order.id);
const fresh = detail?.order || order;
loadOrderIntoForm(fresh, detail?.cli || data.cli);

    setValue("selectedInfo", JSON.stringify({
      mode: fresh.mode,
      address: fresh.address,
      redeemScript: fresh.redeemScript,
      totalInputs: data.totalInputs,
      amount: data.amount,
      fee: data.fee,
      change: data.change,
      currentBlock: data.currentBlock,
      expiryPreset: data.expiryPreset,
      expiryheight: data.expiryheight,
      inputs: data.inputs,
      outputs: data.outputs,
      selectedUtxos: data.selectedUtxos,
      summaryText: data.summaryText
    }, null, 2));

    updateHexMeta();
  } catch (err) {
    setValue("selectedInfo", `Erreur build: ${err.message}`);
  }
}

async function decodeCurrentUnsigned() {
  const orderId = getValue("currentOrderId", "");
  try {
    let hex = getValue("unsignedHex", "");
    if (!hex) return;
    hex = parseSigningHex(hex);
    const data = await postJson("/api/decoderawtransaction", { hex, orderId, stream: state.streamKey });
    if (getValue("currentOrderId", "") !== orderId) return;
    setValue("decodeResult", JSON.stringify(data.result || data, null, 2));
    if (!orderId || !data.signing || !data.signing.signedCount) return;
    const slot = Number(data.signing.signedCount);
    const accepted = Number(state.currentOrder?.signedCount || 0);
    if (slot <= accepted) return;
    if (slot !== accepted + 1 || slot > Math.min(3, Number(data.signing.requiredSigs))) {
      throw new Error("Load the latest accepted signature stage first");
    }
    saveSigningDraft(orderId, slot, hex);
    if (state.pinAuthorized) setValue(`keyholder${slot}Hex`, hex);
    // Keep the draft separate from the accepted stage; Submit still validates and saves it.
    setValue("unsignedHex", state.currentOrder?.unsignedHex || hex);
    updateHexMeta();
    applyOrderUiState(state.currentOrder);
    if (state.pinAuthorized) await submitKeyholder(slot);
    else signingFeedback(`K${slot} HEX decoded. Enter the order PIN, then Submit K${slot}.`);
  } catch (err) {
    setValue("decodeResult", `Erreur decode: ${err.message}`);
    signingFeedback(`Decode: ${err.message}`, true);
  }
}

const submissionsInFlight = new Set();
async function submitKeyholder(slot) {
  const orderId = getValue("currentOrderId", "");
  const key = signingDraftKey(orderId, slot);
  if (submissionsInFlight.has(key)) return;
  submissionsInFlight.add(key);
  try {
    const field = `keyholder${slot}Hex`;
    if (!orderId) throw new Error("Aucun order chargé");
    if (!state.pinAuthorized) throw new Error("Enter the order PIN first");
    const hex = parseSigningHex(getValue(field, ""));
    if (slot !== Number(state.currentOrder?.signedCount || 0) + 1) throw new Error("Load the current signature stage");
    saveSigningDraft(orderId, slot, hex);
    applyOrderUiState(state.currentOrder);
    signingFeedback(`Submitting K${slot}...`);

    const submitted = await postJson(`/api/stream/${state.streamKey}/submit-keyholder`, {
      orderId,
      slot,
      hex,
      pin: currentOrderPin(),
      ownerToken: getOwnerToken(orderId)
    });

    saveSigningDraft(orderId, slot, "");
    if (getValue("currentOrderId", "") === orderId && submitted.order) {
      state.currentOrder = submitted.order;
      applySigningFields(submitted.order);
      applyOrderUiState(submitted.order);
      displayCLI(state.currentCli);
      await refreshPinAuthority();
      signingFeedback(`K${slot} accepted and saved. ${submitted.order.complete ? "Ready to broadcast." : "Next keyholder can sign."}`);
    }
    await Promise.allSettled([loadStreamSummary(), loadUtxos(), loadOrders()]);
  } catch (err) {
    signingFeedback(`Submit K${slot}: ${err.message}`, true);
  } finally {
    submissionsInFlight.delete(key);
    if (getValue("currentOrderId", "") === orderId) applyOrderUiState(state.currentOrder);
  }
}

function pasteKeyholderHex(slot, event) {
  const orderId = getValue("currentOrderId", "");
  if (!orderId) return;
  event.preventDefault();
  if (slot !== Number(state.currentOrder?.signedCount || 0) + 1) return signingFeedback("Use the next signature slot.", true);
  try {
    const hex = parseSigningHex(event.clipboardData.getData("text"));
    setValue(`keyholder${slot}Hex`, hex);
    saveSigningDraft(orderId, slot, hex);
    if (state.pinAuthorized) return submitKeyholder(slot);
    signingFeedback(`K${slot} HEX staged. Enter the order PIN, then Submit K${slot}.`);
  } catch (err) {
    signingFeedback(err.message, true);
  }
}

async function finalizeCurrent() {
  try {
    const orderId = getValue("currentOrderId", "");
    const finalHex = getValue("finalHex", "");

    if (!orderId) throw new Error("Aucun order chargé");
    if (!finalHex) throw new Error("Final hex vide");

    await postJson(`/api/stream/${state.streamKey}/finalize`, {
      orderId,
      finalHex,
      pin: currentOrderPin(),
      ownerToken: getOwnerToken(orderId)
    });

    const detail = await loadOrderDetails(orderId);
    loadOrderIntoForm(detail.order, detail.cli);
    await loadOrders();
  } catch (err) {
    setValue("selectedInfo", `Erreur finalize: ${err.message}`);
  }
}

async function broadcastCurrent() {
  try {
    const orderId = getValue("currentOrderId", "");
    const finalHex = getValue("finalHex", "");

    if (!orderId) throw new Error("Aucun order chargé");
    if (!finalHex) throw new Error("Final hex vide");

    const data = await postJson(`/api/stream/${state.streamKey}/broadcast`, {
      orderId,
      finalHex,
      pin: currentOrderPin(),
      ownerToken: getOwnerToken(orderId)
    });

    clearSigningDrafts(orderId);
    setTxidDisplay(data.txid || "-");
    state.currentOrder = null;
    clearOrderFormOnly();

    await loadOrders();
    await loadHistory();
    await loadUtxos();
    await loadStreamSummary();
  } catch (err) {
    setValue("selectedInfo", `Erreur broadcast: ${err.message}`);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  state.streamKey = (qs("stream") || "BP").toUpperCase();
  if (!STREAMS[state.streamKey]) state.streamKey = "BP";
  const linkedOrder = qs("order");
  const handoffOwner = new URLSearchParams(location.hash.slice(1)).get("owner");
  if (handoffOwner) {
    if (/^[a-f0-9]{24}$/.test(linkedOrder || "") && /^[a-f0-9]{48}$/.test(handoffOwner))
      sessionStorage.setItem(`btcz-handoff-${state.streamKey}-${linkedOrder}`, handoffOwner);
    history.replaceState(null,"",location.pathname+location.search);
  }

  setText("streamTitle", STREAMS[state.streamKey].label);
  setStreamAddressDisplay(currentStreamAddress());
updateStreamType(null);
  toggleCustomFields();
  updateDestinationModeHint();

  $("txMode")?.addEventListener("change", () => {
    renderModeUi();
    setValue("unsignedHex", "");
    setValue("currentOrderId", "");
    setText("sumSelected", "0");
    setText("sumHexBytes", "0");
    updateHexMeta();
  });

  $("unsignedHex")?.addEventListener("input", updateHexMeta);
  for (const slot of [1,2,3,"final"]) {
    const field = slot === "final" ? "finalHex" : `keyholder${slot}Hex`;
    if (slot !== "final") $(field)?.addEventListener("paste", event => pasteKeyholderHex(slot, event));
    $(field)?.addEventListener("input", () => {
      if (state.pinAuthorized && !validSigningHex(state.currentOrder?.[field]))
        saveSigningDraft(getValue("currentOrderId", ""), slot, getValue(field, ""));
    });
  }

  $("reloadSummaryBtn")?.addEventListener("click", loadStreamSummary);
  $("reloadUtxosBtn")?.addEventListener("click", loadUtxos);
  $("showAllUtxoBtn")?.addEventListener("click", showAllUtxos);
  $("reloadOrdersBtn")?.addEventListener("click", loadOrders);
  $("buildAutoBtn")?.addEventListener("click", buildAutoTransaction);
  $("decodeBtn")?.addEventListener("click", decodeCurrentUnsigned);

  $("submitK1Btn")?.addEventListener("click", () => submitKeyholder(1));
  $("submitK2Btn")?.addEventListener("click", () => submitKeyholder(2));
  $("submitK3Btn")?.addEventListener("click", () => submitKeyholder(3));

  $("finalizeBtn")?.addEventListener("click", finalizeCurrent);
  $("broadcastBtn")?.addEventListener("click", broadcastCurrent);
  $("orderPinInput")?.addEventListener('input', () => { refreshPinAuthority(); });
  $("fee")?.addEventListener('input', () => { state.feeTouched = true; });
  $("toAddress")?.addEventListener('input', updateDestinationModeHint);

  $("copyUnsignedBtn")?.addEventListener("click", async () => {
    await copyText(getValue("unsignedHex", ""));
  });
  $("copyK1Btn")?.addEventListener("click", async () => {
    await copyText(getValue("keyholder1Hex", ""));
  });
  $("copyK2Btn")?.addEventListener("click", async () => {
    await copyText(getValue("keyholder2Hex", ""));
  });
  $("copyK3Btn")?.addEventListener("click", async () => {
    await copyText(getValue("keyholder3Hex", ""));
  });
  $("copyFinalBtn")?.addEventListener("click", async () => {
    await copyText(getValue("finalHex", ""));
  });

  $("copyCliLinuxCreateBtn")?.addEventListener("click", async () => {
    await copyText(getValue("cliLinuxCreate", ""));
  });
  $("copyCliLinuxSignBtn")?.addEventListener("click", async () => {
    await copyText(getValue("cliLinuxSign", ""));
  });
  $("copyCliLinuxSignFileBtn")?.addEventListener("click", async () => {
    await copyText(state.currentCli?.linuxSignWithFileOutput || getValue("cliLinuxSign", ""));
  });
  $("copyCliPSCreateBtn")?.addEventListener("click", async () => {
    await copyText(getValue("cliPSCreate", ""));
  });
  $("copyCliPSSignBtn")?.addEventListener("click", async () => {
    await copyText(getValue("cliPSSign", ""));
  });
  $("copyCliPSSignFileBtn")?.addEventListener("click", async () => {
    await copyText(state.currentCli?.powershellSignWithFileOutput || getValue("cliPSSign", ""));
  });

  if ($("txMode")) $("txMode").value = "send";
  if ($("expiryPreset")) $("expiryPreset").value = "24h";

  renderModeUi();

  if (linkedOrder === null) {
    await loadStreamSummary();
    await loadUtxos();
    await loadOrders();
    await loadHistory();
  }

  if (linkedOrder !== null) {
    try {
      if (!/^[a-f0-9]{24}$/.test(linkedOrder)) throw new Error("Invalid order link");
      const detail = await loadOrderDetails(linkedOrder);
      loadOrderIntoForm(detail.order, detail.cli);
    } catch (err) {
      clearOrderFormOnly();
      setValue("selectedInfo", "Linked order unavailable or expired. No other order was selected. "+err.message);
    }
  } else if (state.orders.length) {
    const detail = await loadOrderDetails(state.orders[0].id);
    loadOrderIntoForm(detail.order, detail.cli);
  } else {
    updateHexMeta();
  }

  if (linkedOrder !== null) {
    // Load all side panels independently; RPC or history failure must not hide the linked HEX.
    Promise.allSettled([loadStreamSummary(),loadUtxos(),loadOrders(),loadHistory()]);
  }

  setInterval(() => { loadStreamSummary().catch(() => {}); }, 15000);
  let pollingOrders = false;
  setInterval(async () => {
    if (pollingOrders) return;
    pollingOrders = true;
    try { await loadOrders(); renderCurrentTimer(); }
    catch {} finally { pollingOrders = false; }
  }, 5000);

  setInterval(renderCurrentTimer, 1000);
});
