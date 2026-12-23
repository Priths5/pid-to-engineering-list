export const $ = (s, el = document) => el.querySelector(s);

/** Build an element. Text always goes in as text, never as HTML: it comes off a drawing. */
export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list" && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter(k => k != null && k !== false));
  return el;
}

export async function api(path, { method = "GET", body, raw } = {}) {
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: { ...(method !== "GET" && { "X-PID-App": "1" }), ...(body && { "Content-Type": "application/json" }) },
      body: raw || (body && JSON.stringify(body)),
    });
  } catch {
    throw new Error("The app is not responding. Is it still running in the terminal?");
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : `Request failed (${res.status}).`);
  return data;
}

let timer;
export function toast(text, kind = "") {
  const t = $("#toast");
  t.textContent = text;
  t.className = "show " + kind;
  clearTimeout(timer);
  timer = setTimeout(() => { t.className = ""; }, kind === "error" ? 7000 : 2600);
}

export const money = v => "$" + Number(v).toFixed(2);

export function themeButton(onChange) {
  const label = () => document.documentElement.dataset.theme === "dark" ? "Light theme" : "Dark theme";
  const b = h("button", { class: "quiet", type: "button", onclick: () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("theme", next);
    b.textContent = label();
    onChange?.();
  } }, label());
  return b;
}

export const demoBanner = () => h("div", { class: "demo", role: "note" },
  h("strong", {}, "Demo data: the tags are made up."), " Nothing here was read from the drawing. Do not use these lists.");
