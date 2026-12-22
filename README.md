# PickVoice

Hands-free warehouse dispatcher you talk to on a real phone call. Built for the
Twilio Voice AI Hackathon (Track 1: The Voice AI Agent) with Twilio
ConversationRelay.

Warehouse and small-shop workers often have both hands full of stock. PickVoice
lets them call one number and do real inventory work by voice: check stock,
reserve items and create a picking task, record a bin count, and report damage.
Every number the agent speaks comes from the inventory data, never from a
guess, and every write happens only after the caller confirms out loud
(say "yes", or press 1; "no" or 2 cancels and writes nothing). A live web
dashboard shows stock, reservations, picking tasks and damage reports changing
as the call happens.

## Try it

Call **+1 (251) 254-2469** and say for example:

- "Check black pants size 32"
- "Reserve two black pants size 32 for order A17" then confirm with "yes"
- "Bin B3 count is eleven"
- "One damaged black pants size 32"
- "Summary" to hear the recap and end the call

Calls are capped at 3 minutes to protect the hackathon promo credit. The
inventory is demo seed data (clothing SKUs), not real stock.

## How it works

```
Caller -> Twilio number -> POST /twiml -> ConversationRelay (speech in/out)
       -> wss://<host>/ws -> PickVoice session -> inventory + dashboard
```

- `pickvoice.py` is the brain: seed inventory, a deterministic intent parser
  (so answers are fast and never invented), oral confirmation before writes,
  DTMF 1/2 support, and the TwiML builder. Interruption (barge-in) is enabled
  in the ConversationRelay TwiML.
- `server.py` is a pure Python standard-library server (no pip installs):
  the `/twiml` webhook, a hand-rolled RFC 6455 WebSocket endpoint for
  ConversationRelay messages, `/health`, `/api/state`, and the live dashboard
  at `/`. When `TWILIO_AUTH_TOKEN` is set, Twilio request signatures are
  validated on both the webhook and the WebSocket handshake.
- `src/worker.js` is the permanent-host version for Cloudflare Workers. One
  SQLite-backed Durable Object owns the shared inventory and dashboard state,
  and hibernatable WebSockets carry ConversationRelay messages without a
  server process that can sleep or disappear on restart.
- `tests/` covers stock checks, confirmation rules, refusal to over-reserve,
  count and damage writes, DTMF, TwiML shape, and a full simulated
  ConversationRelay call over a real socket. `tests-js/` covers the Worker
  dialog logic.

## Run it yourself

Requires Python 3.10 or newer, a Twilio account with the AI/ML addendum
accepted, and a phone number with Voice enabled.

```bash
python3 server.py            # listens on PORT, default 8080
python3 -m unittest discover -s tests -v
```

For a stable public URL, deploy the Cloudflare Worker version. The Workers
Free plan includes Durable Objects with SQLite storage and a permanent
`workers.dev` URL, and the Worker does not sleep between calls:

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/cunong05/pickvoice)

After deployment, point the number webhook at
`https://pickvoice.<your-subdomain>.workers.dev/twiml`. The Worker derives
`wss://pickvoice.<your-subdomain>.workers.dev/ws` automatically. Optionally
add `TWILIO_AUTH_TOKEN` as a Worker secret to enable signature validation;
never commit it.

As a local fallback, ngrok's free plan assigns one static dev domain that
does not change when its agent restarts. Run the Python server, then:

```bash
ngrok http 8080
```

That keeps the Python process on your own machine, so the machine and agent
must stay online. A Cloudflare quick tunnel also works for testing, but its
URL changes on every restart.

Then in the Twilio Console, open your number, set Voice "A call comes in" to
Webhook, `https://<tunnel-host>/twiml`, HTTP POST, and save. The server derives
the `wss://<tunnel-host>/ws` URL from the request host automatically.

Environment variables (never commit real values):

| Variable | Purpose |
| --- | --- |
| `PORT` | Listen port, default `8080` |
| `PUBLIC_WS_URL` | Override the WebSocket URL sent to Twilio |
| `TWILIO_AUTH_TOKEN` | Enables Twilio signature validation when set |
| `MAX_CALL_SECONDS` | Hard per-call cap, default `180` |

## License

MIT. See [LICENSE](LICENSE).
