import { DurableObject } from "cloudflare:workers";
import {
  createSession,
  freshState,
  handleMessage,
  publicState,
  twiml,
} from "./pickvoice.js";

const DASHBOARD = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>PickVoice dashboard</title><meta name="viewport" content="width=device-width">
<style>body{font-family:system-ui;margin:2rem;background:#fff8f0;color:#2b2b2b}
table{border-collapse:collapse}td,th{border:1px solid #dd9ba2;padding:.4rem .7rem}
h1{color:#9b8ec4}</style></head><body>
<h1>PickVoice live dashboard</h1>
<p>Call the PickVoice number and watch stock, tasks and reports change here.</p>
<div id="app">Loading...</div>
<script>
async function refresh(){
  const s = await (await fetch('/api/state')).json();
  let h = '<h2>Inventory</h2><table><tr><th>SKU</th><th>Item</th><th>Bin</th>'
        + '<th>Stock</th><th>Reserved</th><th>Available</th></tr>';
  for (const i of s.items) h += '<tr><td>'+i.sku+'</td><td>'+i.color+' '+i.name+' '+i.size+'</td>'
    + '<td>'+i.bin+'</td><td>'+i.stock+'</td><td>'+i.reserved+'</td><td>'+i.available+'</td></tr>';
  h += '</table><h2>Picking tasks</h2><ul>';
  for (const t of s.tasks) h += '<li>Order '+t.order+': '+t.qty+' x '+t.sku+' from bin '+t.bin+' ('+t.status+')</li>';
  h += '</ul><h2>Damage reports</h2><ul>';
  for (const r of s.reports) h += '<li>'+r.qty+' x '+r.sku+' in bin '+r.bin+'</li>';
  h += '</ul><h2>Call log</h2><ul>';
  for (const line of s.log) h += '<li>'+line+'</li>';
  document.getElementById('app').innerHTML = h + '</ul>';
}
refresh(); setInterval(refresh, 2000);
</script></body></html>`;

function base64(bytes) {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

async function validTwilioSignature(request, env, params = {}) {
  if (!env.TWILIO_AUTH_TOKEN) return true;
  const signature = request.headers.get("X-Twilio-Signature") || "";
  const sorted = Object.keys(params).sort().map((key) => `${key}${params[key]}`).join("");
  const data = new TextEncoder().encode(`${request.url}${sorted}`);
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(env.TWILIO_AUTH_TOKEN),
    { name: "HMAC", hash: "SHA-1" },
    false,
    ["sign"],
  );
  const digest = new Uint8Array(await crypto.subtle.sign("HMAC", key, data));
  return base64(digest) === signature;
}

export class PickVoiceRoom extends DurableObject {
  async loadState() {
    return (await this.ctx.storage.get("state")) || freshState();
  }

  async saveState(state) {
    await this.ctx.storage.put("state", state);
  }

  async fetch(request) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return Response.json({ ok: true, host: "cloudflare-workers" });
    }

    if (url.pathname === "/api/state") {
      return Response.json(publicState(await this.loadState()));
    }

    if (url.pathname === "/") {
      return new Response(DASHBOARD, {
        headers: { "content-type": "text/html; charset=utf-8" },
      });
    }

    if (url.pathname === "/twiml") {
      let params = {};
      if (request.method === "POST") {
        try {
          const form = await request.formData();
          params = Object.fromEntries([...form.entries()].map(([k, v]) => [k, String(v)]));
        } catch {
          params = {};
        }
      }
      if (!(await validTwilioSignature(request, this.env, params))) {
        return new Response("bad signature", { status: 403 });
      }
      const wsUrl = this.env.PUBLIC_WS_URL || `wss://${url.host}/ws`;
      return new Response(twiml(wsUrl), {
        headers: { "content-type": "text/xml; charset=utf-8" },
      });
    }

    if (url.pathname === "/ws") {
      if (request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
        return new Response("expected websocket", { status: 426 });
      }
      if (!(await validTwilioSignature(request, this.env))) {
        return new Response("bad signature", { status: 403 });
      }
      const pair = new WebSocketPair();
      const [client, server] = Object.values(pair);
      this.ctx.acceptWebSocket(server);
      server.serializeAttachment(createSession());
      return new Response(null, { status: 101, webSocket: client });
    }

    return new Response("not found", { status: 404 });
  }

  async webSocketMessage(ws, rawMessage) {
    let msg;
    try {
      msg = JSON.parse(typeof rawMessage === "string" ? rawMessage : new TextDecoder().decode(rawMessage));
    } catch {
      return;
    }

    const session = ws.deserializeAttachment() || createSession();
    const maxCallSeconds = Number(this.env.MAX_CALL_SECONDS || 180);
    let replies;
    if (Date.now() - session.startedAt > maxCallSeconds * 1000) {
      replies = [
        { type: "text", last: true, token: "Time limit reached. Goodbye." },
        { type: "end", handoffData: "time-limit" },
      ];
    } else {
      const state = await this.loadState();
      replies = handleMessage(state, session, msg);
      await this.saveState(state);
    }

    ws.serializeAttachment(session);
    for (const reply of replies) {
      ws.send(JSON.stringify(reply));
      if (reply.type === "end") ws.close(1000, "done");
    }
  }

  async webSocketClose(ws, code, reason) {
    try {
      ws.close(code, reason);
    } catch {
      // The peer may already have completed the close handshake.
    }
  }

  async webSocketError(ws) {
    try {
      ws.close(1011, "error");
    } catch {
      // Nothing else can be delivered on a failed socket.
    }
  }
}

export default {
  async fetch(request, env) {
    const stub = env.PICKVOICE.getByName("warehouse");
    return stub.fetch(request);
  },
};
