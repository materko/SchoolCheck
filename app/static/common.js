// - This file holds the code that the tablet app and the admin app share.
// - h() builds DOM elements, and Pad is the drawing pad for the finger.
// - renderSheet() builds a task sheet from the parsed lines and calls hooks for the fields.
"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const h = (tag, attrs = {}, ...kids) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (v !== false && v != null) el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(kid));
  return el;
};
const fmtDate = ts => new Date(ts * 1000).toLocaleString("sk-SK", { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" });
/* On a touch screen a button acts when the finger is lifted on it, not on the click of the browser.
   Chrome on the tablet often sent no click for the first tap: when the finger stayed a little longer,
   or when the screen moved under it (the keyboard closing), and the child had to tap twice.
   preventDefault keeps the focus where it is, so an open keyboard does not close and move the screen.
   The click that the browser may still send after such a tap is dropped. A mouse works as before. */
(function tapOnRelease() {
  let btn = null, x = 0, y = 0, tapped = 0;
  document.addEventListener("pointerdown", e => {
    const b = e.target.closest?.("button");
    if (!b || b.disabled || e.button !== 0 || e.pointerType === "mouse") return;
    e.preventDefault(); btn = b; x = e.clientX; y = e.clientY;
    try { b.setPointerCapture(e.pointerId); } catch {}
  }, true);
  document.addEventListener("pointerup", e => {
    const b = btn; btn = null;
    if (!b || Math.hypot(e.clientX - x, e.clientY - y) > 40) return;
    tapped = Date.now(); b.click();
  }, true);
  document.addEventListener("pointercancel", () => { btn = null; }, true);
  document.addEventListener("click", e => {
    if (e.isTrusted && Date.now() - tapped < 800 && e.target.closest?.("button")) { e.stopPropagation(); e.preventDefault(); }
  }, true);
})();
function toast(msg) { const t = h("div", { class: "toast" }, msg); document.body.append(t); setTimeout(() => t.remove(), 2800); }
function confirmDialog(text, yes = "Áno", no = "Ešte nie") {
  return new Promise(res => {
    const ov = h("div", { class: "overlay center" }, h("div", { class: "dialog" }, h("p", {}, text),
      h("div", { class: "actions", style: "justify-content:center;margin:0" },
        h("button", { class: "btn big", onclick: () => { ov.remove(); res(false); } }, no),
        h("button", { class: "btn primary big", onclick: () => { ov.remove(); res(true); } }, yes))));
    document.body.append(ov);
  });
}
const STATUS_LABEL = { assigned: "Nové", submitted: "Čaká na kontrolu", returned: "Na opravu", approved: "Hotové ✓" };

/* ------------------------------------------------------------ drawing pad */
const SMALL = [800, 360];   // drawing size for one blank
const LARGE = [1200, 400];  // drawing size for a [[...]] field without a picture

class Pad {
  // bg: a loaded HTMLImageElement (or null); bgUrl: its URL for the CSS background
  constructor(canvas, w, hgt, strokes, onChange, bg = null, bgUrl = null) {
    this.c = canvas; this.w = w; this.h = hgt; this.strokes = strokes || []; this.onChange = onChange;
    this.cur = null; this.lineWidth = Math.max(5, w / 150);
    canvas.style.aspectRatio = `${w} / ${hgt}`;
    this.red = !!bg;
    if (bg && bgUrl) { canvas.classList.add("has-bg"); canvas.style.backgroundImage = `url("${bgUrl}")`; }
    this.resize();
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(canvas);
    canvas.addEventListener("pointerdown", e => this.down(e));
    canvas.addEventListener("pointermove", e => this.move(e));
    for (const ev of ["pointerup", "pointercancel"]) canvas.addEventListener(ev, e => this.up(e));
  }
  resize() {
    const r = this.c.getBoundingClientRect(); if (!r.width) return;
    const dpr = window.devicePixelRatio || 1;
    this.c.width = Math.round(r.width * dpr); this.c.height = Math.round(r.width * dpr * this.h / this.w);
    this.redraw();
  }
  pt(e) { const r = this.c.getBoundingClientRect(); return [Math.round((e.clientX - r.left) * this.w / r.width * 10) / 10, Math.round((e.clientY - r.top) * this.h / r.height * 10) / 10]; }
  down(e) { e.preventDefault(); this.c.setPointerCapture(e.pointerId); this.cur = [this.pt(e)]; this.strokes.push(this.cur); this.redraw(); }
  move(e) {
    if (!this.cur) return; e.preventDefault();
    const evs = (e.getCoalescedEvents && e.getCoalescedEvents()) || [];
    for (const ce of (evs.length ? evs : [e])) this.cur.push(this.pt(ce));
    this.redraw();
  }
  up() { if (!this.cur) return; this.cur = null; this.onChange && this.onChange(this.strokes); }
  undo() { this.strokes.pop(); this.redraw(); this.onChange && this.onChange(this.strokes); }
  clear() { this.strokes.length = 0; this.redraw(); this.onChange && this.onChange(this.strokes); }
  redraw() { Pad.paint(this.c.getContext("2d"), this.strokes, this.c.width / this.w, this.lineWidth, false, null, 0, 0, this.red); }
  static paint(ctx, strokes, scale, lw, whiteBg, bg = null, w = 0, hgt = 0, red = !!bg) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
    if (whiteBg) { ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, ctx.canvas.width, ctx.canvas.height); }
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    if (bg) ctx.drawImage(bg, 0, 0, w, hgt);
    ctx.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue("--pen").trim() || "#1a3c8f";
    if (red) ctx.strokeStyle = "#d42a2a";
    ctx.fillStyle = ctx.strokeStyle; ctx.lineWidth = lw; ctx.lineCap = "round"; ctx.lineJoin = "round";
    for (const s of strokes) {
      if (!s.length) continue;
      if (s.length === 1) { ctx.beginPath(); ctx.arc(s[0][0], s[0][1], lw / 2, 0, Math.PI * 2); ctx.fill(); continue; }
      ctx.beginPath(); ctx.moveTo(s[0][0], s[0][1]);
      for (let i = 1; i < s.length - 1; i++) {
        const mx = (s[i][0] + s[i + 1][0]) / 2, my = (s[i][1] + s[i + 1][1]) / 2;
        ctx.quadraticCurveTo(s[i][0], s[i][1], mx, my);
      }
      const last = s[s.length - 1]; ctx.lineTo(last[0], last[1]); ctx.stroke();
    }
  }
  static toPng(strokes, w, hgt, bg = null) {
    const c = document.createElement("canvas"); c.width = w; c.height = hgt;
    Pad.paint(c.getContext("2d"), strokes, 1, Math.max(5, w / 150), true, bg, w, hgt);
    return c.toDataURL("image/png");
  }
  // small preview for a blank: crops to the drawn area so the strokes stay readable
  static thumb(strokes, height = 104, whiteBg = false) {
    const pts = strokes.flat(); if (!pts.length) return "";
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const [x, y] of pts) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
    const lw = Math.max(5, SMALL[0] / 150), pad = lw * 3;
    x0 -= pad; y0 -= pad;
    const bw = Math.max(x1 + pad - x0, 40), bh = Math.max(y1 + pad - y0, 40);
    const scale = height / bh, c = document.createElement("canvas");
    c.width = Math.ceil(bw * scale); c.height = height;
    const moved = strokes.map(s => s.map(([x, y]) => [x - x0, y - y0]));
    Pad.paint(c.getContext("2d"), moved, scale, Math.max(lw, (height / 15) / scale), whiteBg);
    return c.toDataURL("image/png");
  }
}

// Size of the pad for a [[...]] field: the picture keeps its aspect ratio.
function padSize(bg) {
  if (!bg || !bg.naturalWidth) return LARGE;
  const w = 1200, hgt = Math.round(w * bg.naturalHeight / bg.naturalWidth);
  return [w, Math.min(Math.max(hgt, 200), 2400)];
}

function loadImage(url) {
  return new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = rej; i.src = url; });
}

/* ------------------------------------------------------------ sheet */
// hooks: { imageUrl(ref) -> Promise<url|null>, blank(seg, line) -> Node, draw(seg, line) -> Node }
function renderSheet(lines, hooks) {
  const sheet = h("div", { class: "sheet" });
  for (const line of lines) {
    if (line.kind === "empty") { sheet.append(h("div", { class: "row empty" })); continue; }
    let row = h("div", { class: "row " + line.kind });
    for (const seg of line.segments) {
      if (seg.t === "text") row.append(seg.text);
      else if (seg.t === "image") row.append(pictureEl(seg, hooks.imageUrl));
      else if (seg.t === "blank") row.append(hooks.blank(seg, line));
      else if (seg.t === "draw") {
        if (row.childNodes.length) { sheet.append(row); row = h("div", { class: "row " + line.kind }); }
        sheet.append(hooks.draw(seg, line));
      }
    }
    if (row.childNodes.length) sheet.append(row);
  }
  return sheet;
}

function pictureEl(seg, imageUrl) {
  const img = h("img", { class: "pic", alt: seg.alt || "", title: seg.alt || "" });
  if (seg.height) img.style.height = seg.height + "px"; else img.style.maxHeight = "50vh";
  if (!seg.src.startsWith("img:")) return h("span", { class: "pic missing" }, `obrázok ${seg.src} sa uloží pri vytvorení`);
  imageUrl(seg.src).then(u => { if (u) img.src = u; else img.replaceWith(h("span", { class: "pic missing" }, "obrázok chýba")); })
    .catch(() => img.replaceWith(h("span", { class: "pic missing" }, "obrázok chýba")));
  return img;
}
