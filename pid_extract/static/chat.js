import { api, h, toast } from "./util.js";

const LIKELY = { drawing: "Likely a drawing issue", misread: "Likely a misread", unsure: "Cause not clear" };
const cents = v => v > 0 && v < 0.01 ? "under $0.01" : "$" + v.toFixed(2);

/** The assistant panel. `host` is what it may do in the review screen: look rows up, show them, apply a suggestion. */
export function chatPanel(base, host) {
  let state = { messages: [], problem: null, cap: 0, spent: 0 }, waiting = null, open = false, gone = false;
  const log = h("div", { class: "log", role: "log", "aria-live": "polite", tabindex: "0", "aria-label": "Conversation" });
  const input = h("textarea", { rows: 2, maxlength: 2000, placeholder: "Ask about this drawing", "aria-label": "Ask about this drawing",
    onkeydown: e => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
      if (e.key === "Escape") toggle(false);
    } });
  const sendBtn = h("button", { type: "submit", class: "primary" }, "Send");
  const checkBtn = h("button", { type: "button", class: "wide", onclick: () => send(true) }, "Check this drawing for mistakes");
  const cost = h("p", { class: "muted cost" });
  const clear = h("button", { type: "button", class: "quiet", onclick: async () => {
    try { state = await api(`${base}/chat`, { method: "DELETE" }); render(); input.focus(); } catch (e) { toast(e.message, "error"); }
  } }, "Clear");
  const el = h("aside", { class: "chat", hidden: true, "aria-label": "Assistant" },
    h("header", {}, h("h2", {}, "Assistant"), clear, h("button", { type: "button", class: "quiet", onclick: () => toggle(false) }, "Close")),
    log, h("form", { onsubmit: e => { e.preventDefault(); send(); } }, checkBtn, h("div", { class: "ask" }, input, sendBtn), cost));
  const button = h("button", { type: "button", "aria-expanded": "false", onclick: () => toggle() }, "Assistant");

  async function toggle(next = !open) {
    open = next;
    el.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    localStorage.setItem("chat", open ? "1" : "");
    if (!open) return button.focus();
    try { state = await api(`${base}/chat`); } catch (e) { toast(e.message, "error"); }
    render();
    input.focus();
  }

  async function send(check = false) {
    const text = input.value.trim();
    if (waiting || state.problem || (!check && !text)) return;
    waiting = check ? "Check this drawing for mistakes" : text;
    if (!check) input.value = "";
    render();
    try {
      state = await api(`${base}/chat`, { method: "POST", body: { text, check, page: host.page() } });
    } catch (e) {
      if (!check) input.value = text;      // nothing is lost: it can be sent again
      if (!gone) toast(e.message, "error");
    }
    waiting = null;
    if (!gone) render();
  }

  /** Model text goes in as text. Only **bold**, "- " bullets and [ROW-001] are given a meaning. */
  function inline(text) {
    return text.split(/(\*\*[^*]+\*\*|\[[A-Z]{2,5}-\d{2,5}\])/).map(part => {
      const id = part.match(/^\[(.+)\]$/)?.[1];
      if (id && host.row(id)) return chip(id);
      return part.startsWith("**") && part.endsWith("**") && part.length > 4 ? h("strong", {}, part.slice(2, -2)) : part;
    });
  }
  const chip = id => h("button", { type: "button", class: "ref", title: "Show on the drawing", onclick: () => host.show(id) }, host.name(id));
  function prose(text) {
    const out = [];
    for (const line of text.split("\n").map(l => l.trim()).filter(Boolean)) {
      const bullet = line.match(/^[-•*] (.*)/);
      if (!bullet) out.push(h("p", {}, ...inline(line)));
      else {
        if (out.at(-1)?.tagName !== "UL") out.push(h("ul", {}));
        out.at(-1).append(h("li", {}, ...inline(bullet[1])));
      }
    }
    return out;
  }

  const act = (label, work, done, doneLabel) => done ? h("span", { class: "done" }, doneLabel)
    : h("button", { type: "button", onclick: async e => { e.target.disabled = true; await work(); render(); } }, label);

  function suggestion(s) {
    const row = s.row_id && host.row(s.row_id);
    if (s.row_id && !row) return null;
    const head = s.action === "edit" ? [chip(s.row_id), ` ${host.column(s.row_id, s.column)}: `, h("del", {}, s.old || "(blank)"), " → ", h("strong", {}, s.value || "(blank)")]
      : s.action === "reject" ? ["Reject ", chip(s.row_id)]
        : ["Add missing ", h("strong", {}, s.value || "item with no tag"), ` to ${host.listName(s.list)}`];
    return h("div", { class: "tip-card" }, h("p", {}, ...head), h("p", { class: "muted" }, s.reason),
      h("div", { class: "actions" },
        s.action === "missing" && h("button", { type: "button", onclick: () => host.showBox(s.page, s.box) }, "Show"),
        act(s.action === "missing" ? "Add" : s.action === "reject" ? "Reject" : "Apply", () => host.apply(s), host.applied(s), "Done")));
  }
  const issue = f => h("div", { class: "tip-card " + f.severity },
    h("p", {}, ...inline(f.message)), f.evidence && h("p", { class: "muted" }, ...inline(f.evidence)),
    h("p", { class: "refs" }, ...f.rows.filter(host.row).map(chip)),
    h("p", { class: "muted small" }, LIKELY[f.likely], f.seen ? "" : ". Not every row was viewed close up"),
    h("div", { class: "actions" }, act("Add to checks", () => host.addCheck(f), host.hasCheck(f), "In checks")));

  function render() {
    if (!open) return;
    const items = state.messages.map(m => m.role === "user" ? h("div", { class: "me" }, m.text)
      : h("div", { class: "it" }, ...prose(m.text), ...(m.suggestions || []).map(suggestion).filter(Boolean), ...(m.issues || []).map(issue),
        h("p", { class: "muted small" }, state.demo ? "Demo reply, free" :
          `${cents(m.usd)} · ${m.looks ? `looked closely at ${m.looks} spot${m.looks > 1 ? "s" : ""}` : "answered without a close look"}`)));
    if (waiting) items.push(h("div", { class: "me" }, waiting), h("p", { class: "muted busy" }, "Looking at the drawing. This can take a minute."));
    if (!items.length) items.push(h("p", { class: "muted" }, "Ask what a tag is, what is on a line, or whether something looks wrong. "
      + "I look at the drawing and your corrected lists. I never change a row unless you apply a suggestion."),
    ...["What does this system do?", "Which control loops look incomplete?"].map(q =>
      h("button", { type: "button", class: "wide", onclick: () => { input.value = q; input.focus(); } }, q)));
    if (state.problem) items.push(h("p", { class: "problem" }, state.problem));
    log.replaceChildren(...items);
    // read from the start of the newest answer, not from its end
    if (waiting) log.scrollTop = log.scrollHeight;
    else if (state.messages.length) log.scrollTop = log.children[Math.max(0, state.messages.length - 2)].offsetTop - log.offsetTop;
    const off = !!waiting || !!state.problem;
    sendBtn.disabled = checkBtn.disabled = off;
    clear.hidden = !state.messages.length || !!waiting;
    cost.textContent = state.demo ? "Demo data: replies are canned and free."
      : `Uses your API key. ${cents(state.spent || 0)} of the $${state.cap.toFixed(2)} limit used for this drawing.`;
  }

  if (localStorage.getItem("chat")) queueMicrotask(() => toggle(true).then(() => document.activeElement === input && input.blur()));
  return { el, button, refresh() { const at = log.scrollTop; render(); log.scrollTop = at; }, close() { gone = true; } };
}
