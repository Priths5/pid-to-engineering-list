// Deep-zoom drawing viewer: a tiled sheet on one canvas, highlights on another.
// View state is (cx, cy) in page points at the middle of the view, and scale in CSS px per point.

const MAX_TILES = 300;
const reduced = matchMedia("(prefers-reduced-motion: reduce)");

export class Viewer {
  constructor(el, { onPick, onDraw, onHover }) {
    Object.assign(this, { el, onPick, onDraw, onHover });
    this.base = el.appendChild(document.createElement("canvas"));
    this.base.className = "sheet";
    this.over = el.appendChild(document.createElement("canvas"));
    this.tiles = new Map();
    this.boxes = [];
    this.path = [];      // traced pipe of the selected row, as [x0, y0, x1, y1] pieces
    this.selected = null;
    this.drawing = false;
    this.page = null;
    this.colors = {};
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(el);
    this.bind();
  }

  destroy() { this.ro.disconnect(); cancelAnimationFrame(this.raf); cancelAnimationFrame(this.anim); }

  setPage(page, urlFor) {
    this.page = page;
    this.urlFor = urlFor;
    this.tiles.clear();
    const w = Math.round(page.width_pt * page.scale), h = Math.round(page.height_pt * page.scale);
    this.levels = [[w, h]];
    while (Math.max(...this.levels.at(-1)) > page.tile) {
      this.levels.push(this.levels.at(-1).map(v => Math.ceil(v / 2)));
    }
    this.resize();
    this.fit(false);
  }

  setBoxes(boxes, selected, path = []) { Object.assign(this, { boxes, selected, path }); this.request(); }

  refreshColors() {
    const s = getComputedStyle(document.documentElement);
    for (const k of ["pending", "accepted", "edited", "rejected", "select"]) this.colors[k] = s.getPropertyValue("--" + k).trim();
    this.request();
  }

  resize() {
    const r = this.el.getBoundingClientRect();
    const wasFit = this.isFit;
    this.w = r.width; this.h = r.height;
    this.dpr = window.devicePixelRatio || 1;
    for (const c of [this.base, this.over]) { c.width = Math.round(this.w * this.dpr); c.height = Math.round(this.h * this.dpr); }
    if (!this.page || !this.w) return;
    if (wasFit) this.fit(false); else this.request();
  }

  // ----- moving -----
  fitScale() { return Math.min(this.w / this.page.width_pt, this.h / this.page.height_pt) * 0.97; }

  fit(animate = true) {
    this.go(this.page.width_pt / 2, this.page.height_pt / 2, this.fitScale(), animate);
    this.isFit = true;
  }

  focus(box, context = 7) {
    const bw = Math.max(box[2] - box[0], 8), bh = Math.max(box[3] - box[1], 8);
    // small symbols get surroundings, big ones (tables, vessels) just fit
    const want = Math.max(Math.max(bw, bh) * 1.25, Math.min(Math.max(bw, bh) * context, this.page.height_pt / 3));
    const s = Math.min(this.w, this.h) / want;
    this.go((box[0] + box[2]) / 2, (box[1] + box[3]) / 2, this.clampScale(s), true);
  }

  clampScale(s) { return Math.min(Math.max(s, this.fitScale() * 0.6), this.page.scale * 4); }

  go(cx, cy, scale, animate) {
    cancelAnimationFrame(this.anim);
    this.isFit = false;
    if (!animate || reduced.matches || document.hidden || !this.scale) {
      Object.assign(this, { cx, cy, scale });
      return this.request();
    }
    const from = { cx: this.cx, cy: this.cy, k: Math.log(this.scale) }, to = Math.log(scale), t0 = performance.now();
    const step = now => {
      const t = Math.min(1, Math.max(0, (now - t0) / 260)), e = 1 - (1 - t) ** 3;
      this.cx = from.cx + (cx - from.cx) * e;
      this.cy = from.cy + (cy - from.cy) * e;
      this.scale = Math.exp(from.k + (to - from.k) * e);
      this.request();
      if (t < 1) this.anim = requestAnimationFrame(step);
    };
    this.anim = requestAnimationFrame(step);
  }

  zoomAt(factor, x = this.w / 2, y = this.h / 2) {
    cancelAnimationFrame(this.anim);
    const [px, py] = this.toPage(x, y);
    this.scale = this.clampScale(this.scale * factor);
    this.cx = px - (x - this.w / 2) / this.scale;
    this.cy = py - (y - this.h / 2) / this.scale;
    this.isFit = false;
    this.request();
  }

  toPage(x, y) { return [this.cx + (x - this.w / 2) / this.scale, this.cy + (y - this.h / 2) / this.scale]; }
  toView(x, y) { return [(x - this.cx) * this.scale + this.w / 2, (y - this.cy) * this.scale + this.h / 2]; }

  // ----- input -----
  setDrawing(on) {
    this.drawing = on;
    this.rubber = null;
    this.el.classList.toggle("drawing", on);
    this.request();
  }

  hit(x, y) {
    const [px, py] = this.toPage(x, y), pad = 3 / this.scale;
    return this.boxes
      .filter(b => px >= b.box[0] - pad && px <= b.box[2] + pad && py >= b.box[1] - pad && py <= b.box[3] + pad)
      .sort((a, b) => area(a.box) - area(b.box))[0] || null;
  }

  bind() {
    const at = e => { const r = this.el.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    const pointers = new Map();
    let moved = 0, pinch = 0;
    this.over.addEventListener("wheel", e => {
      e.preventDefault();
      const d = e.deltaMode === 1 ? e.deltaY * 32 : e.deltaY;
      this.zoomAt(Math.exp(-Math.max(-240, Math.min(240, d)) * 0.0022), ...at(e));
    }, { passive: false });
    this.over.addEventListener("pointerdown", e => {
      if (e.button > 1) return;
      this.over.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, at(e));
      moved = 0;
      cancelAnimationFrame(this.anim);
      if (this.drawing && pointers.size === 1) { const p = this.toPage(...at(e)); this.rubber = [...p, ...p]; }
    });
    this.over.addEventListener("pointermove", e => {
      const p = at(e), prev = pointers.get(e.pointerId);
      if (!prev) {
        const h = this.drawing ? null : this.hit(...p);
        this.over.style.cursor = this.drawing ? "crosshair" : h ? "pointer" : "grab";
        return this.onHover(h, p);
      }
      moved += Math.abs(p[0] - prev[0]) + Math.abs(p[1] - prev[1]);
      pointers.set(e.pointerId, p);
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
        if (pinch) this.zoomAt(d / pinch, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2);
        pinch = d;
        this.rubber = null;
      } else if (this.rubber) {
        const q = this.toPage(...p);
        this.rubber[2] = q[0]; this.rubber[3] = q[1];
        this.request();
      } else if (moved > 4) {
        this.over.style.cursor = "grabbing";
        this.onHover(null);
        this.cx -= (p[0] - prev[0]) / this.scale;
        this.cy -= (p[1] - prev[1]) / this.scale;
        this.isFit = false;
        this.request();
      }
    });
    const up = e => {
      if (!pointers.delete(e.pointerId)) return;
      pinch = 0;
      if (this.rubber) {
        const [a, b, c, d] = this.rubber;
        this.rubber = null;
        this.request();
        if (Math.abs(c - a) * this.scale > 6 && Math.abs(d - b) * this.scale > 6) {
          this.onDraw([Math.min(a, c), Math.min(b, d), Math.max(a, c), Math.max(b, d)]);
        }
      } else if (moved <= 4 && e.type === "pointerup" && !this.drawing) {
        const h = this.hit(...at(e));
        if (h) this.onPick(h.id);
      }
    };
    this.over.addEventListener("pointerup", up);
    this.over.addEventListener("pointercancel", up);
    this.over.addEventListener("pointerleave", () => this.onHover(null));
    this.over.addEventListener("dblclick", e => { if (!this.hit(...at(e))) this.zoomAt(2, ...at(e)); });
  }

  // ----- painting -----
  request() {
    if (this.queued) return;
    this.queued = true;
    const run = () => { this.queued = false; this.paint(); };
    if (document.hidden) setTimeout(run, 0); else this.raf = requestAnimationFrame(run);
  }

  tile(level, x, y) {
    const key = `${level}/${x}/${y}`;
    let t = this.tiles.get(key);
    if (t) { this.tiles.delete(key); this.tiles.set(key, t); return t; }
    t = new Image();
    t.onload = () => { t.ok = true; this.request(); };
    t.src = this.urlFor(level, x, y);
    this.tiles.set(key, t);
    if (this.tiles.size > MAX_TILES) this.tiles.delete(this.tiles.keys().next().value);
    return t;
  }

  paint() {
    if (!this.page || !this.w) return;
    const g = this.base.getContext("2d");
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, this.base.width, this.base.height);
    g.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    const [ox, oy] = this.toView(0, 0);
    g.fillStyle = "#fff";
    g.fillRect(ox, oy, this.page.width_pt * this.scale, this.page.height_pt * this.scale);
    const need = this.page.scale / (this.scale * this.dpr);           // full-size px per device px
    const best = Math.max(0, Math.min(this.levels.length - 1, Math.floor(Math.log2(need) + 0.3)));
    const last = this.levels.length - 1;
    for (const level of new Set([last, Math.min(last, best + 2), best])) this.paintLevel(g, level, ox, oy);
    this.paintBoxes();
  }

  paintLevel(g, level, ox, oy) {
    const [W, H] = this.levels[level], T = this.page.tile;
    const kx = this.page.width_pt * this.scale / W, ky = this.page.height_pt * this.scale / H;
    const x0 = Math.max(0, Math.floor(-ox / kx / T)), x1 = Math.min(Math.ceil(W / T) - 1, Math.floor((this.w - ox) / kx / T));
    const y0 = Math.max(0, Math.floor(-oy / ky / T)), y1 = Math.min(Math.ceil(H / T) - 1, Math.floor((this.h - oy) / ky / T));
    for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) {
      const t = this.tile(level, x, y);
      if (!t.ok) continue;
      // land tile edges on whole device pixels, or hairline seams show between tiles
      const snap = v => Math.round(v * this.dpr) / this.dpr;
      const l = snap(ox + x * T * kx), r = snap(ox + (x * T + t.naturalWidth) * kx);
      const u = snap(oy + y * T * ky), d = snap(oy + (y * T + t.naturalHeight) * ky);
      g.drawImage(t, l, u, r - l, d - u);
    }
  }

  paintBoxes() {
    const g = this.over.getContext("2d");
    g.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    g.clearRect(0, 0, this.w, this.h);
    const rect = (box, pad) => {
      const [x0, y0] = this.toView(box[0], box[1]), [x1, y1] = this.toView(box[2], box[3]);
      return [x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad];
    };
    if (this.path.length) {
      g.beginPath();
      for (const [x0, y0, x1, y1] of this.path) { g.moveTo(...this.toView(x0, y0)); g.lineTo(...this.toView(x1, y1)); }
      g.lineCap = "round"; g.lineWidth = Math.max(5, Math.min(12, 7 * this.scale));
      g.globalAlpha = 0.35; g.strokeStyle = this.colors.select; g.stroke();
      g.lineCap = "butt"; g.globalAlpha = 1;
    }
    const chosen = [];
    for (const b of this.boxes) {
      if (b.id === this.selected) { chosen.push(b); continue; }
      const c = this.colors[b.status] || "#888";
      g.globalAlpha = 0.13; g.fillStyle = c; g.fillRect(...rect(b.box, 1));
      g.globalAlpha = 0.85; g.strokeStyle = c; g.lineWidth = 1.25;
      g.setLineDash(b.status === "rejected" ? [4, 3] : []);
      g.strokeRect(...rect(b.box, 1));
    }
    g.setLineDash([]);
    g.globalAlpha = 1;
    for (const b of chosen) {
      const r = rect(b.box, 5);
      g.strokeStyle = "#fff"; g.lineWidth = 6; g.strokeRect(...r);
      g.strokeStyle = this.colors.select; g.lineWidth = 3; g.strokeRect(...r);
    }
    if (this.rubber) {
      const [a, b, c, d] = this.rubber;
      g.strokeStyle = this.colors.select; g.lineWidth = 2; g.setLineDash([6, 4]);
      g.strokeRect(...rect([Math.min(a, c), Math.min(b, d), Math.max(a, c), Math.max(b, d)], 0));
      g.setLineDash([]);
    }
  }
}

const area = b => (b[2] - b[0]) * (b[3] - b[1]);
