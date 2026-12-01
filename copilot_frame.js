// Runs inside Copilot's frame (m365copilotapp.svc.cloud.microsoft); copilot.py
// reads this file on every use, so it can be corrected without a restart.
// Mapped live (structure only, 2026-11-30): the editor is a Lexical
// contenteditable #m365-chat-editor-target-element that takes text through
// execCommand once a selection is inside it (the DOM catches up a moment
// later); "Send" and "Stop generating" buttons by name; replies are
// [data-testid="copilot-message-reply-div"]; [data-testid="loading-message"]
// while one is being written; "New chat" starts over.
// ACTION: "state" | "new" | "type" | "typed" | "send" | "answer". D: { q }.
const shown = e => !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));
const byName = name => [...document.querySelectorAll('button')].filter(shown)
  .filter(b => (b.getAttribute('aria-label') || '').trim().toLowerCase() === name);
const editor = document.getElementById('m365-chat-editor-target-element');
const replies = [...document.querySelectorAll('[data-testid="copilot-message-reply-div"]')];
const busy = byName('stop generating').length > 0
  || [...document.querySelectorAll('[data-testid="loading-message"]')].some(shown);
if (ACTION === 'state') return JSON.stringify({ ready: shown(editor), busy, answers: replies.length,
                                               visible: document.visibilityState === 'visible' });
if (ACTION === 'new') {
  const b = byName('new chat');
  if (b.length === 1) b[0].click();
  return JSON.stringify({ pressed: b.length === 1 });
}
if (ACTION === 'type') {
  if (!shown(editor)) return JSON.stringify({ typed: false });
  editor.focus();
  const r = document.createRange(); r.selectNodeContents(editor);
  const s = getSelection(); s.removeAllRanges(); s.addRange(r);
  return JSON.stringify({ typed: document.execCommand('insertText', false, D.q) });
}
const norm = t => (t || '').replace(/[\u00a0\u200b]/g, ' ').replace(/\s+/g, ' ').trim();
if (ACTION === 'typed') return JSON.stringify({ typed: !!editor && norm(editor.innerText) === norm(D.q) });
if (ACTION === 'send') {
  const b = byName('send');
  if (b.length === 1 && !busy) b[0].click();
  return JSON.stringify({ sent: b.length === 1 && !busy, n: b.length });
}
if (ACTION === 'answer') {
  const last = replies[replies.length - 1];
  return JSON.stringify({ text: last ? (last.innerText || '').slice(0, 2000) : '' });
}
return JSON.stringify({});
