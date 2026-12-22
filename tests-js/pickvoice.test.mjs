import assert from "node:assert/strict";
import test from "node:test";
import {
  createSession,
  freshState,
  handleMessage,
  publicState,
  twiml,
} from "../src/pickvoice.js";

function prompt(state, session, voicePrompt) {
  return handleMessage(state, session, { type: "prompt", voicePrompt });
}

test("stock answer comes from seed inventory", () => {
  const state = freshState();
  const replies = prompt(state, createSession(), "check white shirt size M");
  assert.match(replies[0].token, /22 available in bin A1/);
});

test("reserve writes only after spoken confirmation", () => {
  const state = freshState();
  const session = createSession();
  prompt(state, session, "reserve two black pants size 32 for order A17");
  assert.equal(publicState(state).items[0].reserved, 0);
  const replies = prompt(state, session, "yes");
  assert.match(replies[0].token, /Reserved 2 from bin B3/);
  assert.equal(publicState(state).items[0].reserved, 2);
  assert.equal(state.tasks.length, 1);
});

test("cancel writes nothing", () => {
  const state = freshState();
  const session = createSession();
  prompt(state, session, "one damaged black pants size 32");
  prompt(state, session, "no");
  assert.equal(state.items[0].stock, 14);
  assert.equal(state.reports.length, 0);
});

test("dtmf 1 confirms and summary ends the call", () => {
  const state = freshState();
  const session = createSession();
  prompt(state, session, "bin B3 count is eleven");
  const confirmed = handleMessage(state, session, { type: "dtmf", digit: "1" });
  assert.match(confirmed[0].token, /count updated from 14 to 11/);
  const done = prompt(state, session, "summary");
  assert.equal(done[1].type, "end");
});

test("twiml points ConversationRelay at the websocket", () => {
  assert.match(twiml("wss://pickvoice.example.workers.dev/ws"), /ConversationRelay url="wss:\/\/pickvoice\.example\.workers\.dev\/ws"/);
});
