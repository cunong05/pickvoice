// PickVoice dialog and inventory logic for Cloudflare Workers.
// This mirrors pickvoice.py: numbers always come from inventory state and
// writes only happen after the caller confirms the spoken summary.

const WORDS = {
  zero: 0, one: 1, two: 2, three: 3, four: 4, five: 5,
  six: 6, seven: 7, eight: 8, nine: 9, ten: 10,
  eleven: 11, twelve: 12, thirteen: 13, fourteen: 14,
  fifteen: 15, sixteen: 16, seventeen: 17, eighteen: 18,
  nineteen: 19, twenty: 20, thirty: 30,
};

export const SEED_ITEMS = [
  { sku: "PNT-BLK-32", name: "pants", size: "32", color: "black", bin: "B3", stock: 14, reserved: 0 },
  { sku: "PNT-BLK-30", name: "pants", size: "30", color: "black", bin: "B3", stock: 9, reserved: 0 },
  { sku: "PNT-NVY-32", name: "pants", size: "32", color: "navy", bin: "B4", stock: 3, reserved: 0 },
  { sku: "SHT-WHT-M", name: "shirt", size: "M", color: "white", bin: "A1", stock: 22, reserved: 0 },
  { sku: "SHT-BLU-L", name: "shirt", size: "L", color: "blue", bin: "A2", stock: 6, reserved: 0 },
  { sku: "JKT-GRY-L", name: "jacket", size: "L", color: "grey", bin: "C1", stock: 2, reserved: 0 },
  { sku: "DRS-PNK-S", name: "dress", size: "S", color: "pink", bin: "C2", stock: 8, reserved: 0 },
  { sku: "SKT-BLK-M", name: "skirt", size: "M", color: "black", bin: "C3", stock: 11, reserved: 0 },
];

export function freshState() {
  return {
    items: SEED_ITEMS.map((item) => ({ ...item })),
    tasks: [],
    reports: [],
    log: [],
  };
}

export function publicState(state) {
  return {
    items: state.items.map((item) => ({
      ...item,
      available: item.stock - item.reserved,
    })),
    tasks: state.tasks,
    reports: state.reports,
    log: state.log,
  };
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function findItem(state, text) {
  const t = text.toLowerCase();
  let best = null;
  let bestScore = 0;
  for (const item of state.items) {
    let score = 0;
    if (t.includes(item.name)) score += 2;
    if (t.includes(item.color)) score += 2;
    if (new RegExp(`\\b${escapeRegExp(item.size.toLowerCase())}\\b`).test(t)) score += 2;
    if (t.includes(item.sku.toLowerCase())) score += 6;
    if (score > bestScore) {
      best = item;
      bestScore = score;
    }
  }
  return bestScore >= 4 ? best : null;
}

function parseNumber(text) {
  const t = text.toLowerCase();
  const digits = t.match(/\b(\d{1,3})\b/);
  if (digits) return Number(digits[1]);
  for (const [word, value] of Object.entries(WORDS)) {
    if (new RegExp(`\\b${word}\\b`).test(t)) return value;
  }
  return null;
}

function say(text) {
  return { type: "text", token: text, last: true };
}

export function createSession() {
  return { pending: null, actions: [], interrupted: false, startedAt: Date.now() };
}

export function handleMessage(state, session, msg) {
  const kind = msg?.type || "";
  if (kind === "setup" || kind === "connected") return [];
  if (kind === "interrupt") {
    session.interrupted = true;
    return [];
  }
  if (kind === "dtmf") {
    const digit = String(msg.digit || "");
    if (digit === "1") return [say(respond(state, session, "yes"))];
    if (digit === "2") {
      session.pending = null;
      return [say("Cancelled. Nothing was written.")];
    }
    return [];
  }
  if (kind === "prompt") {
    const prompt = String(msg.voicePrompt || "");
    const replies = [say(respond(state, session, prompt))];
    if (/\b(summary|done|finish|goodbye|bye)\b/i.test(prompt) && !session.pending) {
      replies.push({ type: "end", handoffData: "caller-done" });
    }
    return replies;
  }
  return [];
}

export function respond(state, session, text) {
  const t = String(text).toLowerCase().split(/\s+/).filter(Boolean).join(" ");
  if (!t) return "I did not catch that. Please say it again.";

  if (session.pending) {
    if (/\b(yes|yeah|confirm|correct|ok|okay)\b/.test(t)) return applyPending(state, session);
    if (/\b(no|cancel|stop|wrong)\b/.test(t)) {
      session.pending = null;
      return "Cancelled. Nothing was written. What next?";
    }
    return "Please say yes to confirm, or no to cancel.";
  }

  if (/\b(summary|done|finish|goodbye|bye)\b/.test(t)) return summary(session);
  if (/damage|damaged|broken/.test(t)) return stageDamage(state, session, t);
  if (t.includes("count")) return stageCount(state, session, t);
  if (t.includes("reserve") || t.includes("pick")) return stageReserve(state, session, t);

  if (t.includes("low") && t.includes("stock")) {
    const low = state.items.filter((item) => item.stock - item.reserved <= 3);
    if (!low.length) return "No low stock alerts right now.";
    const parts = low.map((item) =>
      `${item.color} ${item.name} size ${item.size}, ${item.stock - item.reserved} left in bin ${item.bin}`);
    return `Low stock: ${parts.join("; ")}.`;
  }

  if (/check|stock|where|how many/.test(t)) {
    const item = findItem(state, t);
    if (!item) {
      return "I could not match that item. Say the item, color, and size, for example black pants size 32.";
    }
    const available = item.stock - item.reserved;
    return `${item.color[0].toUpperCase()}${item.color.slice(1)} ${item.name} size ${item.size}: ${available} available in bin ${item.bin}, ${item.reserved} reserved.`;
  }

  return "I can check stock, reserve items, count a bin, or report damage. Which one?";
}

function stageReserve(state, session, t) {
  const item = findItem(state, t);
  if (!item) {
    return "Which item? Say the item, color, and size, for example reserve two black pants size 32.";
  }
  const withoutSize = t.replace(new RegExp(`\\b${escapeRegExp(item.size.toLowerCase())}\\b`, "g"), "");
  const qty = parseNumber(withoutSize) || 1;
  const orderMatch = t.match(/order\s+([a-z0-9]+)/);
  const order = orderMatch ? orderMatch[1].toUpperCase() : "walk-in";
  const available = item.stock - item.reserved;
  if (qty > available) return `Only ${available} available in bin ${item.bin}, so I cannot reserve ${qty}.`;
  session.pending = { kind: "reserve", sku: item.sku, qty, order };
  return `Reserve ${qty} ${item.color} ${item.name} size ${item.size} from bin ${item.bin} for order ${order}, and create a picking task. Say yes to confirm, or no to cancel.`;
}

function stageCount(state, session, t) {
  const binMatch = t.match(/bin\s+([a-z]\d)/);
  const qty = parseNumber(t.replace(/bin\s+[a-z]\d/g, ""));
  if (!binMatch || qty === null) return "Say it like this: bin B3 count is eleven.";
  const bin = binMatch[1].toUpperCase();
  const item = state.items.find((candidate) => candidate.bin === bin);
  if (!item) return `Bin ${bin} is not in the system.`;
  session.pending = { kind: "count", sku: item.sku, qty };
  return `Set ${item.color} ${item.name} size ${item.size} in bin ${item.bin} to ${qty}. System shows ${item.stock}. Say yes to confirm, or no to cancel.`;
}

function stageDamage(state, session, t) {
  const item = findItem(state, t);
  if (!item) return "Which item is damaged? Say the item, color, and size.";
  const withoutSize = t.replace(new RegExp(`\\b${escapeRegExp(item.size.toLowerCase())}\\b`, "g"), "");
  const qty = parseNumber(withoutSize) || 1;
  session.pending = { kind: "damage", sku: item.sku, qty };
  return `Report ${qty} damaged ${item.color} ${item.name} size ${item.size} in bin ${item.bin}. Say yes to confirm, or no to cancel.`;
}

function applyPending(state, session) {
  const pending = session.pending;
  session.pending = null;
  const item = state.items.find((candidate) => candidate.sku === pending.sku);
  let message;
  if (pending.kind === "reserve") {
    if (pending.qty > item.stock - item.reserved) {
      return "Stock changed, so that reservation was not written.";
    }
    item.reserved += pending.qty;
    state.tasks.push({
      order: pending.order,
      sku: item.sku,
      qty: pending.qty,
      bin: item.bin,
      status: "open",
    });
    message = `Done. Reserved ${pending.qty} from bin ${item.bin} for order ${pending.order}. Picking task created.`;
  } else if (pending.kind === "count") {
    const old = item.stock;
    item.stock = pending.qty;
    item.reserved = Math.min(item.reserved, item.stock);
    message = `Done. Bin ${item.bin} count updated from ${old} to ${item.stock}.`;
  } else {
    item.stock = Math.max(0, item.stock - pending.qty);
    item.reserved = Math.min(item.reserved, item.stock);
    state.reports.push({ sku: item.sku, qty: pending.qty, bin: item.bin });
    message = `Done. Damage report saved. ${item.stock} left in bin ${item.bin}.`;
  }
  session.actions.push(message);
  state.log.push(message);
  return `${message} What next?`;
}

function summary(session) {
  if (!session.actions.length) return "No actions this call. Goodbye.";
  const noun = session.actions.length === 1 ? "action" : "actions";
  return `This call: ${session.actions.length} ${noun} completed. ${session.actions.join(" ")} Goodbye.`;
}

export function twiml(wsUrl) {
  const escaped = String(wsUrl).replace(/&/g, "&amp;").replace(/"/g, "&quot;");
  return `<?xml version="1.0" encoding="UTF-8"?>\n<Response><Connect><ConversationRelay url="${escaped}" welcomeGreeting="PickVoice here. What do you need?" language="en-US" interruptible="true" dtmfDetection="true" hints="pants,shirt,jacket,dress,skirt,bin,reserve,picking" /></Connect></Response>`;
}
