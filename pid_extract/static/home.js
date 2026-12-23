import { api, h, money, themeButton } from "./util.js";

export async function home(root) {
  document.title = "P&ID lists";
  let up = null, poll = null, alive = true;
  const [status, runs] = await Promise.all([api("/api/status"), api("/api/runs")]);

  const file = h("input", { type: "file", accept: "application/pdf,.pdf", id: "file", class: "sr", onchange: () => take(file.files[0]) });
  const drop = h("label", { class: "drop", for: "file" },
    h("strong", {}, "Drop a P&ID here, or choose a PDF"),
    h("span", {}, "You see the cost before anything is sent."));
  const panel = h("section", { "aria-live": "polite" });
  const list = h("section", {});

  drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", e => { e.preventDefault(); drop.classList.remove("over"); take(e.dataTransfer.files[0]); });

  async function take(f) {
    if (!f) return;
    file.value = "";
    up = null;
    panel.replaceChildren(h("p", { class: "muted" }, `Opening ${f.name}…`));
    try {
      up = await api(`/api/uploads?name=${encodeURIComponent(f.name)}`, { method: "POST", raw: f });
      Object.assign(status, await api("/api/status"));
      showEstimate();
    } catch (e) { panel.replaceChildren(h("p", { class: "problem", role: "alert" }, e.message)); }
  }

  function showEstimate(problem) {
    const cost = money(up.est_usd_first_pass);
    panel.replaceChildren(h("div", { class: "card" },
      h("h2", {}, up.name),
      h("dl", { class: "facts" },
        ...[["Pages", up.pages], ["Tiles to read", up.tiles], ["Estimated cost", `about ${cost}`],
          ["Stops at", money(status.max_run_usd)], ["Model", status.model], ["Sent to", status.host]]
          .map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, String(v))))),
      (problem || status.problem) && h("p", { class: "problem", role: "alert" }, problem || status.problem),
      h("div", { class: "actions" },
        h("button", { class: "primary", type: "button", disabled: !status.ready, onclick: () => start(false) }, `Extract lists for about ${cost}`),
        h("button", { type: "button", onclick: () => start(true) }, "Try with made-up data (free)"))));
  }

  async function start(demo) {
    try { showJob(await api("/api/runs", { method: "POST", body: { upload_id: up.upload_id, demo } })); }
    catch (e) { showEstimate(e.message); }
  }

  function showJob(job) {
    clearTimeout(poll);
    if (!alive) return;
    if (job.state === "done") { location.hash = `#/run/${job.run_id}`; return; }
    if (job.state !== "running") {
      panel.replaceChildren(h("div", { class: "card" },
        h("h2", {}, job.state === "cancelled" ? "Extraction stopped" : "Extraction failed"),
        job.error && h("p", { class: "problem", role: "alert" }, job.error),
        h("p", { class: "muted" }, `Spent ${money(job.spent)}. Tiles already read are kept, so trying again does not pay for them twice.`),
        up && h("div", { class: "actions" }, h("button", { type: "button", onclick: () => showEstimate() }, "Back to the estimate"))));
      return;
    }
    panel.replaceChildren(h("div", { class: "card" },
      h("h2", {}, job.name),
      h("progress", { max: job.tiles_total || 1, value: job.tiles_done, "aria-label": "Tiles read" }),
      h("p", {}, `${job.phase}. ${job.tiles_done} of ${job.tiles_total || "?"} tiles read, ${money(job.spent)} spent.`),
      job.tile_errors.length > 0 && h("p", { class: "problem" }, `${job.tile_errors.length} tiles failed. Latest: ${job.tile_errors.at(-1)}`),
      h("div", { class: "actions" }, h("button", { type: "button", onclick: async () => showJob(await api("/api/job/cancel", { method: "POST" })) }, "Stop"))));
    poll = setTimeout(async () => {
      try { showJob(await api("/api/job")); } catch (e) { panel.replaceChildren(h("p", { class: "problem", role: "alert" }, e.message)); }
    }, 600);
  }

  list.append(h("h2", {}, "Drawings"), runs.length ? h("div", { class: "scroll" }, h("table", { class: "runs" },
    h("thead", {}, h("tr", {}, ...["Drawing", "Extracted", "Reviewed", "Cost"].map(t => h("th", { scope: "col" }, t)))),
    h("tbody", {}, ...runs.map(r => h("tr", {},
      h("td", {}, h("a", { href: `#/run/${r.run_id}` }, r.source), r.demo && h("span", { class: "tag-demo" }, "Demo data")),
      h("td", {}, r.created), h("td", {}, `${r.reviewed} of ${r.rows} rows`), h("td", {}, money(r.spent)))))))
    : h("p", { class: "muted" }, "Nothing yet. Drawings you extract are listed here."));

  root.replaceChildren(h("main", { class: "home" },
    h("header", {}, h("img", { src: "/static/icon.svg", alt: "", width: "28", height: "28" }), h("h1", {}, "P&ID lists"), themeButton()),
    h("p", { class: "lede" }, "Turn a piping and instrumentation diagram into instrument, valve, line and equipment lists, and check every row against the drawing."),
    file, drop, panel, list,
    h("footer", { class: "muted" }, `Spent so far on this computer: ${money(status.spent_total)}`)));
  if (status.job?.state === "running") showJob(status.job);
  return () => { alive = false; clearTimeout(poll); };
}
