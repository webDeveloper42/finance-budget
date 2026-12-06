"use strict";
// Every value from your budget goes in through textContent or .value, never as HTML.
const app = document.getElementById("app");
const dialog = document.getElementById("dialog");
const toastEl = document.getElementById("toast");
const FILTERS = [["all", "All"], ["under", "Underfunded"], ["over", "Overfunded"], ["money", "Money Available"]];
const view = { screen: "plan", account: null, month: null, filter: "all", selected: null, editing: null, hidden: false, search: "", category: null, reportTab: "spending", span: 3 };
let S = null, regData = null, schedData = null, reportData = null, planData = null, busy = false, toastTimer = null;
let rendering = false; // replacing the page takes focus from a box, which isn't you leaving it
let shut = new Set();
try { shut = new Set(JSON.parse(localStorage.getItem("budget-shut") || "[]")); } catch (e) { /* reload just reopens groups */ }

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "disabled" || k === "checked") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) el.append(kid);
  return el;
}
function ic(name, size) { const t = document.createElement("template"); t.innerHTML = icon(name, size); return t.content.firstChild; }
const money = (c) => `${c < 0 ? "-" : ""}${S ? S.currency : "$"}${(Math.abs(c) / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const input = (c) => (c ? (c / 100).toFixed(2) : "");
const shortDate = (d) => { const [y, m, day] = d.split("-"); return `${m}/${day}/${y}`; };

async function get(path) {
  const r = await fetch(path); const data = await r.json();
  if (!r.ok) throw new Error(data.error || "Something went wrong");
  return data;
}
async function act(action, data = {}) {
  const r = await fetch("/api/budget/do", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action, ...data }) });
  const out = await r.json();
  if (!r.ok) throw new Error(out.error || "Something went wrong");
  return out;
}
function toast(text, bad) {
  if (!text) return;
  toastEl.textContent = text; toastEl.className = bad ? "bad" : ""; toastEl.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { toastEl.hidden = true; }, bad ? 6000 : 2500);
}
async function run(action, data) {
  try { const out = await act(action, data); toast(out.message); await load(); return out; }
  catch (error) { toast(error.message, true); await load().catch(() => {}); return null; }
}
async function load() {
  S = await get(`/api/budget/state?${view.month ? `month=${view.month}&` : ""}${view.hidden ? "hidden=1" : ""}`);
  view.month = S.month;
  if (view.screen === "register") regData = await get(`/api/budget/register${view.account ? `?account=${view.account}` : ""}`);
  if (view.screen === "scheduled") schedData = await get("/api/budget/scheduled");
  if (view.screen === "reports") reportData = await get(`/api/budget/reports?month=${S.month}&span=${view.span}`);
  if (view.screen === "budgetplan") planData = await get(`/api/budget/plan?month=${S.month}`);
  render();
}
function goScreen(screen, account = null, category = null) {
  view.screen = screen; view.account = account; view.category = category; view.selected = null; view.search = "";
  load().catch(fail);
}

// ---------- status: every color also says what it means in words ----------
function status(c) {
  if (c.cash_over || c.available < 0 && !c.credit_over) return { pill: "o", note: `Overspent by ${money(-c.available)}`, cls: "bad", bar: "r" };
  if (c.credit_over) return { pill: "w", note: `${money(c.credit_over)} of credit spending isn't covered`, cls: "warn", bar: "y" };
  if (c.goal && c.goal.underfunded) return { pill: "w", note: `${money(c.goal.underfunded)} more needed this month`, cls: "warn", bar: "y" };
  if (c.goal) return { pill: c.available ? "g" : "n", note: "Fully funded", cls: "", bar: "" };
  return { pill: c.available > 0 ? "g" : "n", note: "", cls: "", bar: "" };
}
function matches(c) {
  if (view.filter === "under") return c.goal && c.goal.underfunded > 0;
  if (view.filter === "over") return c.goal && c.available > c.goal.target;
  if (view.filter === "money") return c.available > 0;
  return true;
}

// ---------- plan ----------
function assignedCell(c) {
  const start = () => { view.editing = c.id; render(); };
  if (view.editing !== c.id) return h("div", { class: "num" }, h("button", { class: "amtbtn", onclick: start, "aria-label": `Assigned to ${c.name}: ${money(c.assigned)}. Edit` }, money(c.assigned)));
  let done = false;
  const finish = async (save, moveBy) => {
    if (done) return; done = true;
    const value = field.value;
    const next = moveBy ? neighbor(c.id, moveBy) : null;
    view.editing = next;
    if (save && value.trim() !== input(c.assigned)) await run("assign", { month: S.month, cat: c.id, amount: value });
    else render();
  };
  const field = h("input", { class: "amtin", value: input(c.assigned), inputmode: "decimal", "aria-label": `Assigned to ${c.name}`,
    onkeydown: (e) => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.stopPropagation(); finish(false); }
      else if (e.key === "Tab") { e.preventDefault(); finish(true, e.shiftKey ? -1 : 1); }
    },
    onblur: () => { if (!rendering) finish(true); } });
  setTimeout(() => { field.focus(); field.select(); });
  return h("div", { class: "num" }, field);
}
function neighbor(id, by) {
  const ids = S.groups.filter((g) => !shut.has(g.id)).flatMap((g) => g.cats.filter(matches).map((c) => c.id));
  return ids[ids.indexOf(id) + by] ?? null;
}
function row(c) {
  const st = status(c);
  const pct = c.goal ? Math.round(Math.max(0, Math.min(1, c.goal.progress)) * 100) : 0;
  const barCls = st.bar || (c.goal && pct < 100 ? "b" : "");
  const pick = () => { view.selected = view.selected === c.id ? null : c.id; render(); };
  return h("div", { class: `r row ${view.selected === c.id ? "sel" : ""}` },
    h("button", { class: "ck", onclick: pick, "aria-label": `Select ${c.name}`, "aria-pressed": String(view.selected === c.id) }),
    h("div", {}, h("button", { class: "catname", onclick: pick }, c.name, c.hidden ? h("span", { class: "hiddentag" }, " · hidden") : null, c.note ? h("span", { class: "notetag", title: c.note }, " ✎") : null),
      c.goal && h("div", { class: "meter", role: "img", "aria-label": `${c.name}: ${pct}% of target` }, h("i", { class: barCls, style: `width:${c.available < 0 ? 100 : pct}%` })),
      (st.note || c.goal) && h("div", { class: `note ${st.cls}` }, st.note)),
    assignedCell(c),
    h("div", { class: "num amt" }, money(c.activity)),
    h("div", { class: "av" }, h("button", { class: `pill ${st.pill}`, onclick: () => moveDialog(c), "aria-label": `${c.name} available ${money(c.available)}. Move money` }, money(c.available))));
}
function groupRows(g) {
  const cats = g.cats.filter(matches);
  if (view.filter !== "all" && !cats.length) return [];
  const closed = shut.has(g.id);
  const toggle = () => {
    closed ? shut.delete(g.id) : shut.add(g.id);
    try { localStorage.setItem("budget-shut", JSON.stringify([...shut])); } catch (e) { /* remembered until reload */ }
    render();
  };
  return [h("div", { class: `r grp ${closed ? "shut" : ""}` }, h("span"),
    h("span", { class: "name" }, h("button", { class: "tog", onclick: toggle, "aria-expanded": String(!closed) }, ic("down", 13), g.name),
      !g.system && h("button", { class: "add", onclick: () => categoryDialog(g.id) }, "+ Category"),
      !g.system && h("button", { class: "add", "aria-label": `Manage ${g.name}`, onclick: () => groupMenu(g) }, "Manage")),
    h("span", { class: "num" }, money(g.assigned)), h("span", { class: "num" }, money(g.activity)), h("span", { class: "num" }, money(g.available))),
    closed ? [] : cats.map(row)];
}
function plan() {
  const rtaCls = S.rta < 0 ? "neg" : S.rta === 0 ? "zero" : "";
  const banners = [];
  if (S.uncategorized) banners.push(`${money(Math.abs(S.uncategorized))} of transactions this month don't have a category yet. Pick one in All Accounts.`);
  if (S.overspent_prev) banners.push(`${money(S.overspent_prev)} was overspent last month and came out of Ready to Assign.`);
  const go = (m) => { view.month = m; view.selected = null; load().catch(fail); };
  const rows = S.groups.flatMap(groupRows);
  return h("main", {},
    h("div", { class: "top" },
      h("div", { class: "month" }, h("button", { class: "arrow", onclick: () => go(S.prev), "aria-label": "Previous month" }, ic("left", 14)),
        h("div", {}, h("b", {}, S.label), S.month !== S.current ? h("button", { class: "here", onclick: () => go(S.current) }, "Back to this month") : h("small", {}, S.age_of_money != null ? `Age of Money: ${S.age_of_money} days` : "This month")),
        h("button", { class: "arrow", onclick: () => go(S.next), "aria-label": "Next month" }, ic("right", 14))),
      h("div", { class: `rta ${rtaCls}` }, h("div", {}, h("b", {}, money(S.rta)), h("small", {}, S.rta < 0 ? "Assigned too much" : S.rta === 0 ? "All money assigned" : "Ready to Assign")),
        h("button", { type: "button", onclick: autoDialog }, "Assign ", ic("down", 11))),
      h("div", { class: "undo" }, h("button", { disabled: !S.undo, title: S.undo ? `Undo ${S.undo}` : "Nothing to undo", onclick: () => run("undo") }, "Undo"),
        h("button", { disabled: !S.redo, title: S.redo ? `Redo ${S.redo}` : "Nothing to redo", onclick: () => run("redo") }, "Redo"))),
    banners.map((b) => h("div", { class: "banner" }, b)),
    h("div", { class: "filters" }, h("button", { class: "addg", onclick: groupDialog }, ic("plus", 13), "Category Group"),
      FILTERS.map(([id, label]) => h("button", { class: `pillf ${view.filter === id ? "on" : ""}`, "aria-pressed": String(view.filter === id), onclick: () => { view.filter = id; render(); } }, label)),
      h("span", { class: "fillr" }),
      h("button", { class: "pillf", onclick: () => { const all = S.groups.every((g) => shut.has(g.id)); S.groups.forEach((g) => (all ? shut.delete(g.id) : shut.add(g.id))); try { localStorage.setItem("budget-shut", JSON.stringify([...shut])); } catch (e) { /* until reload */ } render(); } }, S.groups.every((g) => shut.has(g.id)) ? "Expand All" : "Collapse All"),
      h("button", { class: `pillf ${view.hidden ? "on" : ""}`, "aria-pressed": String(view.hidden), onclick: () => { view.hidden = !view.hidden; load().catch(fail); } }, "Show Hidden")),
    h("div", { class: "body" },
      h("div", { class: "tablewrap" },
        h("div", { class: "r head" }, h("span"), h("span", {}, "CATEGORY"), h("span", { class: "num" }, "ASSIGNED"), h("span", { class: "num" }, "ACTIVITY"), h("span", { class: "num" }, "AVAILABLE")),
        rows.length ? rows : h("p", { class: "empty" }, view.filter === "all" ? "No categories yet. Add a category group to start." : "Nothing matches this filter.")),
      inspector()));
}
function inspector() {
  const c = view.selected && S.groups.flatMap((g) => g.cats).find((x) => x.id === view.selected);
  if (c) return h("div", { class: "side", id: "inspect" }, categoryPanel(c));
  const s = S.summary;
  const kv = (k, v, cls) => h("div", { class: `kv ${cls || ""}` }, h("span", {}, k), h("b", {}, v));
  return h("div", { class: "side" },
    h("div", { class: "box" }, h("h3", {}, `${S.label}'s Summary`),
      kv("Left Over from Last Month", money(s.carry)), kv("Assigned This Month", money(s.assigned)), kv("Activity", money(s.activity)), kv("Available", money(s.available), "total"),
      s.future ? kv("Assigned in Future Months", money(s.future)) : null),
    h("div", { class: "box" }, h("h3", {}, "Targets"),
      kv("Needed This Month", money(S.targets)), kv(`Underfunded (${S.underfunded_count})`, money(S.underfunded))),
    S.underfunded ? h("button", { class: "auto", onclick: () => run("auto_all", { month: S.month, mode: "under" }) }, h("span", {}, "Fund All Underfunded"), h("b", {}, money(S.underfunded))) : null,
    S.unplanned.length ? h("div", { class: "box", id: "unplanned" }, h("h3", {}, "Unplanned Spending"), h("p", { class: "note", style: "margin:0 0 8px;font-size:12px" }, "Spending with no target in the last 3 months. A small goal keeps it from surprising you."),
      S.unplanned.map((u) => h("div", { class: "unp" }, h("div", {}, h("b", {}, u.name), h("span", {}, `${money(u.spent)} in ${u.months} month${u.months === 1 ? "" : "s"}`)),
        h("div", { class: "unpbtn" }, h("button", { class: "btn", onclick: () => run("target", { cat: u.id, kind: "monthly", amount: (u.suggest / 100).toFixed(2) }) }, `Set ${money(u.suggest)}/month`), h("button", { class: "linkish", onclick: () => run("dismiss_unplanned", { cat: u.id }) }, "Not needed"))))) : null);
}
function categoryPanel(c) {
  const holder = h("div", { class: "box" }, h("h3", {}, "Auto-Assign"), h("p", { class: "note" }, "Loading…"));
  get(`/api/budget/category?month=${S.month}&id=${c.id}`).then((d) => {
    holder.replaceChildren(h("h3", {}, "Auto-Assign"), ...d.options.map((o) => h("button", { class: "auto", onclick: () => run("auto_one", { month: S.month, cat: c.id, mode: o.mode }) }, h("span", {}, o.label), h("b", {}, money(o.value)))));
  }).catch((e) => holder.replaceChildren(h("p", { class: "note bad" }, e.message)));
  const kv = (k, v) => h("div", { class: "kv" }, h("span", {}, k), h("b", {}, v));
  return [h("h2", {}, c.name),
    h("div", { class: "box" }, h("h3", {}, "Available Balance"), kv("Left Over", money(c.carry)), kv("Assigned", money(c.assigned)), kv("Activity", money(c.activity)), h("div", { class: "kv total" }, h("span", {}, "Available"), h("b", {}, money(c.available)))),
    h("div", { class: "box" }, h("h3", {}, "Target"), c.goal ? h("p", { class: "note", style: "font-size:13px;margin:0 0 8px" }, c.goal.text) : h("p", { class: "note", style: "font-size:13px;margin:0 0 8px" }, "No target yet."),
      c.is_cc ? null : h("button", { class: "btn", onclick: () => targetDialog(c) }, c.goal ? "Edit Target" : "Create Target")),
    holder,
    c.is_cc ? null : h("div", { class: "box" }, h("h3", {}, "Manage"), c.note ? h("p", { class: "note", style: "font-size:13px;margin:0 0 8px;white-space:pre-wrap" }, c.note) : null,
      h("div", { class: "mgrid" },
        h("button", { class: "btn", onclick: () => nameDialog("Rename category", c.name, async (name) => (await act("rename_category", { cat: c.id, name })).message) }, "Rename"),
        h("button", { class: "btn", onclick: () => noteDialog(c) }, c.note ? "Edit Note" : "Add Note"),
        h("button", { class: "btn", onclick: () => run("move_category", { cat: c.id, step: -1 }) }, "Move Up"),
        h("button", { class: "btn", onclick: () => run("move_category", { cat: c.id, step: 1 }) }, "Move Down"),
        h("button", { class: "btn", onclick: () => moveToGroup(c) }, "Change Group"),
        h("button", { class: "btn", onclick: () => run("hide_category", { cat: c.id }) }, c.hidden ? "Unhide" : "Hide"),
        h("button", { class: "btn", onclick: () => goScreen("register", null, c.id) }, "Transactions"),
        h("button", { class: "btn danger", onclick: () => deleteCategory(c) }, "Delete"))),
    c.is_cc ? h("button", { class: "btn", style: "width:100%", onclick: () => goScreen("register", null, c.id) }, "Transactions") : null];
}

// ---------- dialogs ----------
function openDialog(title, body, submitLabel, onSubmit, danger) {
  const err = h("p", { class: "err", role: "alert" });
  const form = h("form", { method: "dialog", onsubmit: async (e) => {
    e.preventDefault();
    if (busy) return;
    busy = true; err.textContent = "";
    try { const message = await onSubmit(); dialog.close(); toast(message); await load(); }
    catch (error) { err.textContent = error.message; }
    finally { busy = false; }
  } }, h("h2", {}, title), body, err,
    h("div", { class: "actions" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"),
      submitLabel && h("button", { type: "submit", class: `btn ${danger ? "danger" : "primary"}` }, submitLabel)));
  dialog.replaceChildren(form);
  if (!dialog.open) dialog.showModal();
}
const fieldOf = (label, control) => h("label", { class: "field" }, label, control);
function catOptions(extra, selected) {
  return [extra, S.groups.filter((g) => g.cats.length).map((g) => { const o = h("optgroup", { label: g.name }); o.append(...g.cats.map((c) => h("option", { value: c.id }, `${c.name} (${money(c.available)})`))); return o; })].flat();
}
function moveDialog(c) {
  const toRta = c.available > 0;
  const amount = h("input", { value: toRta ? input(c.available) : input(-c.available), inputmode: "decimal", required: true });
  const from = h("select", {}, catOptions(h("option", { value: "" }, `Ready to Assign (${money(S.rta)})`)));
  const to = h("select", {}, catOptions(h("option", { value: "" }, `Ready to Assign (${money(S.rta)})`)));
  if (toRta) { from.value = c.id; to.value = ""; } else { from.value = ""; to.value = c.id; }
  const id = (el) => (el.value === "" ? null : Number(el.value));
  openDialog(`Move money`, [fieldOf("Amount", amount), fieldOf("From", from), fieldOf("To", to)], "Move",
    async () => (await act("move", { month: S.month, from: id(from), to: id(to), amount: amount.value })).message);
  amount.select();
}
function autoDialog() {
  const pick = (mode, label, detail, warn) => h("button", { type: "button", class: "menuitem", onclick: () => {
    if (!warn) { dialog.close(); run("auto_all", { month: S.month, mode }); return; }
    openDialog(label, h("p", {}, warn), "Replace", async () => (await act("auto_all", { month: S.month, mode })).message, true);
  } }, h("span", {}, label), h("small", {}, detail));
  const replaced = `This replaces what's assigned in every category for ${S.label}. You can undo it right after.`;
  openDialog("Assign", h("div", {},
    pick("under", "Fund underfunded targets", `${S.underfunded_count} · ${money(S.underfunded)}`),
    pick("last", "Same as assigned last month", "", replaced),
    pick("spent", "Same as spent last month", "", replaced),
    pick("average", "Average spent, 3 months", "", replaced),
    pick("zero", "Reset all assigned to zero", "", replaced)), null);
}
function targetDialog(c) {
  get(`/api/budget/category?month=${S.month}&id=${c.id}`).then((d) => {
    const kind = h("select", {}, S.goal_types.map((t) => h("option", { value: t.id || "" }, t.name)));
    kind.value = d.goal_type || "";
    const pct = d.goal_type === "income_pct";
    const amount = h("input", { value: pct ? "" : input(d.goal_amount || 0), inputmode: "decimal" });
    const date = h("input", { type: "date", value: d.goal_date || "" });
    const percent = h("input", { value: pct ? String((d.goal_amount || 0) / 100) : "", inputmode: "decimal" });
    const payee = h("input", { value: d.goal_payee || "" });
    const rows = { amount: fieldOf("Amount", amount), date: fieldOf("By date", date), percent: fieldOf("Percent", percent), payee: fieldOf("Deposits from (words in the payee or memo)", payee) };
    const sync = () => {
      const k = kind.value;
      rows.amount.hidden = !k || k === "income_pct"; rows.date.hidden = k !== "by_date"; rows.percent.hidden = rows.payee.hidden = k !== "income_pct";
    };
    kind.onchange = sync; sync();
    openDialog(`Target · ${c.name}`, [fieldOf("Target", kind), Object.values(rows)], "Save", async () => (await act("target", {
      cat: c.id, kind: kind.value || null, amount: amount.value, date: date.value, percent: percent.value, payee: payee.value })).message);
  }).catch(fail);
}
function groupDialog() {
  const name = h("input", { required: true, maxlength: 80 });
  openDialog("New category group", fieldOf("Name", name), "Add", async () => (await act("add_group", { name: name.value })).message);
}
function categoryDialog(group) {
  const name = h("input", { required: true, maxlength: 80 });
  openDialog("New category", fieldOf("Name", name), "Add", async () => (await act("add_category", { group, name: name.value })).message);
}

// ---------- managing categories and groups ----------
function nameDialog(title, initial, save) {
  const name = h("input", { value: initial, required: true, maxlength: 80 });
  openDialog(title, fieldOf("Name", name), "Save", () => save(name.value));
  name.select();
}
function noteDialog(c) {
  const note = h("textarea", { rows: 4, maxlength: 1000, "aria-label": "Note" }); note.value = c.note || "";
  openDialog(`Note · ${c.name}`, fieldOf("Anything to remember", note), "Save", async () => (await act("category_note", { cat: c.id, note: note.value })).message);
}
function moveToGroup(c) {
  const group = h("select", {}, S.group_options.map((g) => h("option", { value: g.id }, g.name))); group.value = String(c.group_id);
  openDialog(`Move ${c.name}`, fieldOf("To group", group), "Move", async () => (await act("move_category", { cat: c.id, group: Number(group.value) })).message);
}
function deleteCategory(c) {
  const others = S.groups.flatMap((g) => g.cats).filter((x) => x.id !== c.id && !x.is_cc);
  const to = h("select", {}, h("option", { value: "" }, "Choose a category"), others.map((x) => h("option", { value: x.id }, x.name)));
  openDialog(`Delete ${c.name}?`, [h("p", {}, "If it has transactions or assigned money, they move to the category you pick. You can undo this right after."), fieldOf("Move its history to", to)], "Delete", async () => {
    const out = await act("delete_category", { cat: c.id, replacement: to.value ? Number(to.value) : null });
    view.selected = null;
    return out.message;
  }, true);
}
function groupMenu(g) {
  const item = (label, action) => h("button", { type: "button", class: "menuitem", onclick: action }, h("span", {}, label));
  openDialog(g.name, h("div", {},
    item("Rename", () => nameDialog("Rename group", g.name, async (name) => (await act("rename_group", { group: g.id, name })).message)),
    item("Move Up", () => { dialog.close(); run("move_group", { group: g.id, step: -1 }); }),
    item("Move Down", () => { dialog.close(); run("move_group", { group: g.id, step: 1 }); }),
    item("Delete", () => openDialog(`Delete ${g.name}?`, h("p", {}, g.cats.length ? "Move or delete the categories in this group first." : "This empty group will be deleted."), g.cats.length ? null : "Delete", async () => (await act("delete_group", { group: g.id })).message, true))), null);
}

// ---------- accounts and transactions ----------
const currentAccount = () => (view.account ? [...S.accounts, ...S.closed_accounts].find((a) => a.id === view.account) : null);
const statusLabel = { u: "Not cleared", c: "Cleared", r: "Reconciled" };
function matchesSearch(t) {
  if (view.category && t.category !== view.category && !t.splits.some((x) => x.category === view.category)) return false;
  const q = view.search.trim().toLowerCase();
  if (!q) return true;
  return [t.payee, t.memo, t.category_name, t.account_name, t.date, money(t.amount), ...t.splits.map((x) => x.category_name)].some((v) => String(v || "").toLowerCase().includes(q));
}
function register() {
  const account = currentAccount();
  const shown = account ? [account] : S.accounts;
  const totals = ["cleared", "uncleared", "balance"].map((k) => shown.reduce((n, a) => n + a[k], 0));
  const catName = view.category && regData.categories.concat(S.groups.flatMap((g) => g.cats)).find((c) => c.id === view.category);
  const rows = regData.rows.filter(matchesSearch);
  const search = h("input", { class: "filterbox", value: view.search, placeholder: "Filter transactions", "aria-label": "Filter transactions", oninput: () => { view.search = search.value; paintRows(); } });
  const body = h("tbody", {});
  const paintRows = () => body.replaceChildren(...regData.rows.filter(matchesSearch).map(viewRow));
  paintRows();
  return h("main", {},
    h("div", { class: "rtop" }, h("h1", {}, account ? account.name : catName ? catName.name : "All Accounts"),
      h("div", { class: "bal" }, h("b", {}, money(totals[0])), "Cleared"), h("div", { class: "bal" }, h("b", {}, money(totals[1])), "Uncleared"), h("div", { class: "bal" }, h("b", {}, money(totals[2])), "Working Balance"),
      h("div", { class: "rbtns" },
        h("button", { class: "linkbtn", disabled: !S.undo, title: S.undo ? `Undo ${S.undo}` : "Nothing to undo", onclick: () => run("undo") }, "Undo"),
        h("button", { class: "linkbtn", disabled: !S.redo, title: S.redo ? `Redo ${S.redo}` : "Nothing to redo", onclick: () => run("redo") }, "Redo"),
        h("button", { class: "btn", disabled: !S.accounts.length, onclick: () => startImport(view.account) }, "Import"),
        h("button", { class: "btn primary", disabled: !S.accounts.length, onclick: () => txnDialog(null) }, "Add Transaction"))),
    h("div", { class: "subbar" }, search,
      catName ? h("button", { class: "pillf on", onclick: () => goScreen("register") }, `Only ${catName.name} ×`) : null,
      account ? [h("button", { class: "linkbtn", onclick: () => reconcileDialog(account) }, "Reconcile"), h("button", { class: "linkbtn", onclick: () => accountEditDialog(account) }, "Edit Account"),
        h("button", { class: "linkbtn", onclick: () => closeAccount(account) }, account.closed ? "Reopen" : "Close Account"), h("button", { class: "linkbtn dangerlink", onclick: () => deleteAccount(account) }, "Delete Account")] : null,
      account && account.reconciled ? h("span", { class: "muted2" }, `Reconciled ${shortDate(account.reconciled)}`) : null,
      account && account.note ? h("span", { class: "muted2", title: account.note }, account.note) : null),
    h("div", { class: "regwrap" }, h("table", { class: "reg" },
      h("thead", {}, h("tr", {}, h("th", {}, "ACCOUNT"), h("th", {}, "DATE"), h("th", {}, "PAYEE"), h("th", {}, "CATEGORY"), h("th", {}, "MEMO"), h("th", { class: "num" }, "OUTFLOW"), h("th", { class: "num" }, "INFLOW"), h("th"), h("th"))), body),
      rows.length ? null : h("p", { class: "empty" }, view.search || view.category ? "Nothing matches." : "No transactions yet.")));
}
function viewRow(t) {
  const edit = () => txnDialog(t);
  const uncat = !t.category_name && t.on_budget && t.kind === "normal" && !t.transfer_account;
  const parts = t.splits.map((s) => `${s.category_name || "No category"}: ${money(s.amount)}${s.memo ? ` (${s.memo})` : ""}`).join("\n");
  return h("tr", { class: "view", ondblclick: edit },
    h("td", {}, t.account_name), h("td", {}, shortDate(t.date)),
    h("td", {}, h("button", { class: "catname", onclick: edit, "aria-label": `Edit ${t.payee || "transaction"}` }, t.payee || "—")),
    h("td", { class: uncat ? "muted" : "", title: parts || null }, t.category_name || (uncat ? "Needs a category" : "")),
    h("td", {}, t.memo), h("td", { class: "num" }, t.amount < 0 ? money(-t.amount) : ""), h("td", { class: "num in" }, t.amount > 0 ? money(t.amount) : ""),
    h("td", {}, h("button", { class: `clr ${t.cleared}`, title: statusLabel[t.cleared], "aria-label": statusLabel[t.cleared], disabled: t.cleared === "r", onclick: () => run("set_cleared", { id: t.id, state: t.cleared === "c" ? "u" : "c" }) }, ic("check", 11))),
    h("td", {}, h("button", { class: "rowbtn", "aria-label": `Delete ${t.payee || "transaction"}`, onclick: () => deleteTxn(t) }, ic("trash", 15))));
}
function deleteTxn(t) {
  openDialog("Delete this transaction?", h("p", {}, `${t.payee || "Transaction"}, ${money(t.amount)} on ${shortDate(t.date)}.${t.transfer_account ? " Both sides of the transfer will be removed." : ""} You can undo this right after.`), "Delete", async () => (await act("delete_txn", { id: t.id })).message, true);
}
function categorySelect(selected, options, blank) {
  const groups = {}; for (const c of options) (groups[c.group] ||= []).push(c);
  const sel = h("select", {}, h("option", { value: "" }, blank), Object.entries(groups).map(([g, list]) => { const o = h("optgroup", { label: g }); o.append(...list.map((c) => h("option", { value: c.id }, c.name))); return o; }));
  sel.value = selected == null ? "" : String(selected);
  return sel;
}
// Used for new, edited and duplicated transactions. Splits and transfers follow the same rules as the terminal.
function txnDialog(t, duplicating) {
  const isEdit = t && !duplicating;
  const allAccounts = [...S.accounts, ...S.closed_accounts.filter((a) => t && a.id === t.account)];
  const account = h("select", {}, allAccounts.map((a) => h("option", { value: a.id }, a.name)));
  account.value = String(t ? t.account : view.account || (S.accounts[0] && S.accounts[0].id));
  const date = h("input", { type: "date", value: t && !duplicating ? t.date : S.today, required: true });
  const payee = h("input", { value: t ? t.plain_payee || "" : "", list: "payees", placeholder: "Payee", autocomplete: "off" });
  const transfer = h("select", { "aria-label": "Transfer to" }, h("option", { value: "" }, "Not a transfer"), S.accounts.map((a) => h("option", { value: a.id }, `Transfer: ${a.name}`)));
  transfer.value = t && t.transfer_account ? String(t.transfer_account) : "";
  const category = categorySelect(t ? t.category : null, regData.categories, isEdit ? "No category" : "Choose from payee history");
  const memo = h("input", { value: t ? t.memo : "" });
  const out = h("input", { value: t && t.amount < 0 ? input(-t.amount) : "", inputmode: "decimal", placeholder: "12.50+3.25", "aria-label": "Outflow" });
  const into = h("input", { value: t && t.amount > 0 ? input(t.amount) : "", inputmode: "decimal", "aria-label": "Inflow" });
  const status = h("select", { "aria-label": "Status" }, Object.entries(statusLabel).map(([k, label]) => h("option", { value: k }, label))); status.value = t && !duplicating ? t.cleared : "u";
  // split lines
  let lines = t && t.splits.length ? t.splits.map((s) => ({ category: s.category, amount: input(Math.abs(s.amount)), memo: s.memo })) : null;
  const splitBox = h("div", { class: "splits" });
  const left = h("p", { class: "splitleft", role: "status" });
  const toCents = (text) => { const v = parseFloat(String(text).replace(/[,$]/g, "")); return Number.isFinite(v) ? Math.round(v * 100) : 0; };
  const showLeft = () => {
    if (!lines) { left.textContent = ""; return; }
    const total = toCents(out.value || into.value), used = lines.reduce((n, l) => n + toCents(l.amount), 0);
    left.textContent = total === used ? "The lines add up." : `${money(Math.abs(total - used))} ${total > used ? "left to split" : "too much"}`;
  };
  const paintSplits = () => {
    category.closest && (category.parentNode.hidden = !!lines);
    splitToggle.textContent = lines ? "Remove split" : "Split this";
    if (!lines) { splitBox.replaceChildren(); left.textContent = ""; return; }
    splitBox.replaceChildren(...lines.map((line, i) => {
      const cat = categorySelect(line.category, regData.categories, "No category"); cat.setAttribute("aria-label", `Split ${i + 1} category`);
      cat.onchange = () => { line.category = cat.value ? Number(cat.value) : null; };
      const amt = h("input", { value: line.amount, inputmode: "decimal", placeholder: "0.00", "aria-label": `Split ${i + 1} amount`, oninput: () => { line.amount = amt.value; showLeft(); } });
      const note = h("input", { value: line.memo || "", placeholder: "Memo", "aria-label": `Split ${i + 1} memo`, oninput: () => { line.memo = note.value; } });
      return h("div", { class: "splitline" }, cat, amt, note, h("button", { type: "button", class: "x2", "aria-label": `Remove split ${i + 1}`, disabled: lines.length < 3, onclick: () => { lines.splice(i, 1); paintSplits(); } }, "×"));
    }), h("button", { type: "button", class: "linkbtn", onclick: () => { lines.push({ category: null, amount: "", memo: "" }); paintSplits(); } }, "+ Add line"), left);
    showLeft();
  };
  const splitToggle = h("button", { type: "button", class: "linkbtn", onclick: () => { lines = lines ? null : [{ category: null, amount: "", memo: "" }, { category: null, amount: "", memo: "" }]; paintSplits(); } });
  transfer.onchange = () => { payee.disabled = !!transfer.value; splitToggle.hidden = !!transfer.value; if (transfer.value) { lines = null; paintSplits(); } };
  out.oninput = showLeft; into.oninput = showLeft;
  const catField = fieldOf("Category", category);
  const list = h("datalist", { id: "payees" }, regData.payees.map((p) => h("option", { value: p })));
  const extra = isEdit ? [h("button", { type: "button", class: "btn danger", onclick: () => deleteTxn(t) }, "Delete"), h("button", { type: "button", class: "btn", onclick: () => txnDialog(t, true) }, "Duplicate")] : null;
  dialog.classList.add("wide");
  dialog.addEventListener("close", () => dialog.classList.remove("wide"), { once: true });
  openDialog(isEdit ? "Edit transaction" : "New transaction", [list, h("div", { class: "fgrid" }, fieldOf("Account", account), fieldOf("Date", date), fieldOf("Payee", payee), fieldOf("Or a transfer", transfer), catField, fieldOf("Memo", memo), fieldOf("Outflow", out), fieldOf("Inflow", into), fieldOf("Status", status)), h("div", { class: "splitrow" }, splitToggle), splitBox], "Save", async () => {
    const dir = into.value.trim() && !out.value.trim() ? "inflow" : "outflow";
    const out2 = await act("save_txn", { id: isEdit ? t.id : null, account: Number(account.value), date: date.value, payee: payee.value, memo: memo.value, outflow: out.value, inflow: into.value, cleared: status.value,
      transfer_account: transfer.value ? Number(transfer.value) : null, category: lines || !category.value ? null : Number(category.value),
      splits: lines ? lines.map((l) => ({ category: l.category, memo: l.memo, [dir]: l.amount })) : null });
    return out2.message;
  });
  if (extra) dialog.querySelector(".actions").prepend(h("span", { class: "leftacts" }, extra));
  transfer.onchange(); paintSplits();
}
function accountEditDialog(a) {
  const name = h("input", { value: a.name, required: true, maxlength: 80 }), note = h("input", { value: a.note || "", maxlength: 500 });
  openDialog(`Edit ${a.name}`, [fieldOf("Name", name), fieldOf("Note", note)], "Save", async () => (await act("edit_account", { id: a.id, name: name.value, note: note.value })).message);
}
function closeAccount(a) {
  if (a.closed) { run("close_account", { id: a.id }); return; }
  openDialog(`Close ${a.name}?`, h("p", {}, `It moves to the Closed section.${a.balance ? ` Its balance is ${money(a.balance)}; usually you'd transfer that out first.` : ""}`), "Close Account", async () => (await act("close_account", { id: a.id })).message);
}
function deleteAccount(a) {
  openDialog(`Delete ${a.name}?`, h("p", {}, "This permanently deletes the account and its transactions. Transfers into other accounts are kept as plain transactions. You can undo this right after."), "Delete", async () => {
    const out = await act("delete_account", { id: a.id });
    view.account = null; view.screen = "plan";
    return out.message;
  }, true);
}
function reconcileDialog(a) {
  const balance = h("input", { value: input(Math.abs(a.cleared)), inputmode: "decimal", required: true });
  const owed = h("select", {}, h("option", { value: "1" }, "Owed"), h("option", { value: "0" }, "In credit"));
  const result = h("p", {});
  const actual = () => { const cents = Math.round(parseFloat(balance.value.replace(/[,$]/g, "")) * 100) || 0; return a.owed && owed.value === "1" ? -Math.abs(cents) : cents; };
  const show = () => { const diff = actual() - a.cleared; result.textContent = diff ? `This adds a ${money(diff)} adjustment so they match. If that looks wrong, cancel and look for a missing transaction first.` : "This matches. Your cleared transactions will be locked as reconciled."; };
  balance.oninput = show; owed.onchange = show;
  openDialog(`Reconcile ${a.name}`, [h("p", {}, `Your cleared balance here is ${money(a.cleared)}. Enter the current balance from your bank.`), fieldOf("Bank balance", balance), a.owed ? fieldOf("That is", owed) : null, result], "Reconcile", async () => (await act("reconcile", { id: a.id, balance: balance.value, owed: owed.value === "1" })).message);
  show();
}

// ---------- scheduled ----------
function scheduledPage() {
  const label = Object.fromEntries(schedData.frequencies.map((f) => [f.id, f.name]));
  return h("main", {}, h("div", { class: "rtop" }, h("h1", {}, "Scheduled"), h("div", { class: "rbtns" }, h("button", { class: "linkbtn", disabled: !S.undo, onclick: () => run("undo") }, "Undo"), h("button", { class: "btn primary", disabled: !S.accounts.length, onclick: () => schedDialog(null) }, "Schedule a Transaction"))),
    h("div", { class: "regwrap" }, schedData.rows.length ? h("table", { class: "reg" }, h("thead", {}, h("tr", {}, h("th", {}, "NEXT"), h("th", {}, "REPEATS"), h("th", {}, "ACCOUNT"), h("th", {}, "PAYEE"), h("th", {}, "CATEGORY"), h("th", { class: "num" }, "AMOUNT"), h("th"))),
      h("tbody", {}, schedData.rows.map((r) => h("tr", { class: "view" }, h("td", {}, shortDate(r.next_date)), h("td", {}, label[r.frequency] || r.frequency), h("td", {}, r.account_name),
        h("td", {}, h("button", { class: "catname", onclick: () => schedDialog(r) }, r.transfer_account ? `Transfer: ${r.transfer_name}` : r.payee || "—")), h("td", {}, r.category_name), h("td", { class: `num ${r.amount > 0 ? "in" : ""}` }, money(r.amount)),
        h("td", {}, h("button", { class: "linkbtn", onclick: () => run("enter_scheduled", { id: r.id }) }, "Enter Now")))))) : h("p", { class: "empty" }, "Nothing scheduled. Add rent, paychecks or subscriptions and they enter themselves when they come due.")));
}
function schedDialog(r) {
  const account = h("select", {}, S.accounts.map((a) => h("option", { value: a.id }, a.name))); account.value = String(r ? r.account : view.account || (S.accounts[0] && S.accounts[0].id));
  const date = h("input", { type: "date", value: r ? r.next_date : addDay(S.today), required: true });
  const freq = h("select", {}, schedData.frequencies.map((f) => h("option", { value: f.id }, f.name))); freq.value = r ? r.frequency : "monthly";
  const payee = h("input", { value: r ? r.payee : "", list: "payees2", placeholder: "Payee", autocomplete: "off" });
  const transfer = h("select", {}, h("option", { value: "" }, "Not a transfer"), S.accounts.map((a) => h("option", { value: a.id }, `Transfer: ${a.name}`))); transfer.value = r && r.transfer_account ? String(r.transfer_account) : "";
  const category = categorySelect(r ? r.category : null, schedData.categories, "No category");
  const memo = h("input", { value: r ? r.memo : "" });
  const out = h("input", { value: r && r.amount < 0 ? input(-r.amount) : "", inputmode: "decimal" }), into = h("input", { value: r && r.amount > 0 ? input(r.amount) : "", inputmode: "decimal" });
  openDialog(r ? "Edit scheduled" : "Schedule a transaction", [h("datalist", { id: "payees2" }, schedData.payees.map((p) => h("option", { value: p }))), h("div", { class: "fgrid" }, fieldOf("Account", account), fieldOf("Next date", date), fieldOf("Repeats", freq), fieldOf("Payee", payee), fieldOf("Or a transfer", transfer), fieldOf("Category", category), fieldOf("Memo", memo), fieldOf("Outflow", out), fieldOf("Inflow", into))], "Save", async () => (await act("save_scheduled", {
    id: r ? r.id : null, account: Number(account.value), next_date: date.value, frequency: freq.value, payee: payee.value, memo: memo.value, outflow: out.value, inflow: into.value,
    transfer_account: transfer.value ? Number(transfer.value) : null, category: category.value ? Number(category.value) : null })).message);
  if (r) dialog.querySelector(".actions").prepend(h("span", { class: "leftacts" }, h("button", { type: "button", class: "btn danger", onclick: () => openDialog("Delete this schedule?", h("p", {}, "Transactions it already entered stay. You can undo this right after."), "Delete", async () => (await act("delete_scheduled", { id: r.id })).message, true) }, "Delete")));
}
const addDay = (s) => { const [y, m, d] = s.split("-").map(Number); const x = new Date(y, m - 1, d + 1); return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`; };

// ---------- reports ----------
function monthBar(prev, next, label) {
  const go = (m) => { view.month = m; load().catch(fail); };
  return h("div", { class: "month" }, h("button", { class: "arrow", onclick: () => go(prev), "aria-label": "Previous month" }, ic("left", 14)), h("div", {}, h("b", {}, label)), h("button", { class: "arrow", onclick: () => go(next), "aria-label": "Next month" }, ic("right", 14)));
}
function reportsPage() {
  const r = reportData;
  const tab = (id, label) => h("button", { class: `pillf ${view.reportTab === id ? "on" : ""}`, "aria-pressed": String(view.reportTab === id), onclick: () => { view.reportTab = id; render(); } }, label);
  const span = (n) => h("button", { class: `pillf ${view.span === n ? "on" : ""}`, "aria-pressed": String(view.span === n), onclick: () => { view.span = n; load().catch(fail); } }, n === 1 ? "1 mo" : `${n} mo`);
  const body = view.reportTab === "spending" ? spendingReport(r) : view.reportTab === "income" ? incomeReport(r) : worthReport(r);
  return h("main", {}, h("div", { class: "top" }, monthBar(S.prev, S.next, r.span === 1 ? r.label : `${r.first_label} – ${r.label}`)),
    h("div", { class: "filters" }, tab("spending", "Spending"), tab("income", "Income vs Expense"), tab("worth", "Net Worth"), h("span", { class: "fillr" }), [1, 3, 6, 12].map(span)),
    h("div", { class: "tablewrap report" }, body));
}
function stat(label, value) { return h("div", { class: "statt" }, h("span", {}, label), h("b", {}, value)); }
function spendingReport(r) {
  const total = r.spending.reduce((n, g) => n + g.amount, 0);
  if (!total) return h("p", { class: "empty" }, "No spending in this period.");
  const most = Math.max(...r.spending.flatMap((g) => g.items.map((i) => i.amount)));
  return [h("div", { class: "stats" }, stat("Total spending", money(total)), r.span > 1 ? stat("Average per month", money(Math.round(total / r.span))) : null),
    r.spending.map((g) => h("div", { class: "repgroup" }, h("div", { class: "reph" }, h("span", {}, g.group), h("b", {}, `${money(g.amount)} · ${Math.round(g.amount / total * 100)}%`)),
      g.items.map((i) => h("div", { class: "repline", title: `${i.name}: ${money(i.amount)}` }, h("span", { class: "repname" }, i.name), h("span", { class: "reptrack" }, h("i", { style: `width:${Math.max(1, i.amount / most * 100)}%` })), h("span", { class: "repval" }, money(i.amount))))))];
}
function incomeReport(r) {
  const rows = r.income;
  if (!rows.length) return h("p", { class: "empty" }, "Nothing in this period.");
  const inc = rows.reduce((n, x) => n + x.income, 0), exp = rows.reduce((n, x) => n + x.expense, 0), top = Math.max(1, ...rows.flatMap((x) => [x.income, x.expense]));
  return [h("div", { class: "stats" }, stat("Income", money(inc)), stat("Expenses", money(exp)), stat("Net", money(inc - exp))),
    h("div", { class: "legend" }, h("span", {}, h("i", { class: "swatch inc" }), "Income"), h("span", {}, h("i", { class: "swatch exp" }), "Expenses")),
    h("div", { class: "chart", role: "img", "aria-label": "Income and expenses by month. The same numbers are in the table below." }, rows.map((x) => h("div", { class: "barcol" }, h("div", { class: "bars" }, h("i", { class: "inc", style: `height:${x.income / top * 100}%`, title: `${x.label} income: ${money(x.income)}` }), h("i", { class: "exp", style: `height:${x.expense / top * 100}%`, title: `${x.label} expenses: ${money(x.expense)}` })), h("span", {}, x.label)))),
    dataTable(["Month", "Income", "Expenses", "Net"], rows.map((x) => [x.label, money(x.income), money(x.expense), money(x.net)]))];
}
function worthReport(r) {
  const rows = r.net_worth;
  if (!rows.length) return h("p", { class: "empty" }, "No history yet.");
  const last = rows[rows.length - 1], first = rows[0], top = Math.max(1, ...rows.map((x) => Math.abs(x.net)));
  return [h("div", { class: "stats" }, stat("Net worth", money(last.net)), stat("Assets", money(last.assets)), stat("Debts", money(last.debts)), stat("Change", money(last.net - first.net))),
    h("div", { class: "chart", role: "img", "aria-label": "Net worth by month. The same numbers are in the table below." }, rows.map((x) => h("div", { class: "barcol" }, h("div", { class: "bars" }, h("i", { class: x.net < 0 ? "neg" : "inc", style: `height:${Math.abs(x.net) / top * 100}%`, title: `${x.label}: ${money(x.net)}` })), h("span", {}, x.label)))),
    dataTable(["Month", "Assets", "Debts", "Net worth"], rows.map((x) => [x.label, money(x.assets), money(x.debts), money(x.net)]))];
}
function dataTable(heads, rows) {
  return h("table", { class: "reg datat" }, h("thead", {}, h("tr", {}, heads.map((x, i) => h("th", { class: i ? "num" : "" }, x)))), h("tbody", {}, rows.map((row) => h("tr", {}, row.map((x, i) => h("td", { class: i ? "num" : "" }, x))))));
}

// ---------- 70/20/10 plan ----------
function planPage() {
  const p = planData;
  const save = async (buckets, income) => {
    try { await act("save_plan", { buckets, income: income === undefined ? (p.fixed == null ? "" : input(p.fixed)) : income }); await load(); } catch (error) { toast(error.message, true); }
  };
  const list = () => p.buckets.map((b) => ({ name: b.name, percent: b.percent }));
  const colors = ["#2f9e44", "#3b5bdb", "#a26bd6", "#e8590c", "#0c8599"];
  const incomeInput = h("input", { class: "planin", value: p.fixed == null ? "" : input(p.fixed), placeholder: "Use actual income", inputmode: "decimal", "aria-label": "Planned monthly income", onchange: () => save(list(), incomeInput.value) });
  const left = 100 - p.total;
  return h("main", {}, h("div", { class: "top" }, monthBar(p.prev, p.next, p.label), h("div", { class: "undo" }, h("span", { class: "muted2" }, "A visual plan only. It never changes your budget."))),
    h("div", { class: "tablewrap report" },
      h("div", { class: "stats" }, stat(p.fixed == null ? `Income in ${p.label}` : "Planned income", money(p.income)), h("label", { class: "field", style: "margin:0" }, "Set a fixed amount", incomeInput)),
      h("div", { class: "stack", role: "img", "aria-label": `${p.buckets.map((b) => `${b.name} ${b.percent}%`).join(", ")}` }, p.buckets.map((b, i) => h("i", { style: `width:${b.percent}%;background:${colors[i % colors.length]}`, title: `${b.name}: ${b.percent}%` }))),
      p.total !== 100 ? h("p", { class: "note warn", style: "font-size:13px" }, left > 0 ? `${left}% left to plan` : `${-left}% over 100`) : null,
      p.buckets.map((b, i) => {
        const name = h("input", { class: "planname", value: b.name, "aria-label": `Bucket ${i + 1} name`, onchange: () => { const all = list(); all[i].name = name.value; save(all); } });
        const pct = h("input", { class: "planpct", type: "number", min: 0, max: 100, value: b.percent, "aria-label": `${b.name} percent`, onchange: () => { const all = list(); all[i].percent = Math.max(0, Math.min(100, parseInt(pct.value, 10) || 0)); save(all); } });
        const nudge = (by) => { const all = list(); all[i].percent = Math.max(0, Math.min(100, b.percent + by)); save(all); };
        return h("div", { class: "planrow" }, h("span", { class: "planswatch", style: `background:${colors[i % colors.length]}` }), name, h("span", { class: "pctbox" }, h("button", { class: "arrow", "aria-label": `${b.name} less`, onclick: () => nudge(-1) }, "−"), pct, "%", h("button", { class: "arrow", "aria-label": `${b.name} more`, onclick: () => nudge(1) }, "+")), h("b", {}, money(b.amount)));
      }),
      h("button", { class: "btn", style: "margin-top:12px", onclick: () => save([{ name: "Living expenses", percent: 70 }, { name: "Savings & investing", percent: 20 }, { name: "Debt / giving", percent: 10 }]) }, "Reset to 70 / 20 / 10")));
}
function settingsDialog() {
  const name = h("input", { value: S.name, maxlength: 80 }), cur = h("input", { value: S.currency, maxlength: 5 });
  openDialog("Budget settings", [fieldOf("Budget name", name), fieldOf("Currency symbol (blank for none)", cur), h("p", {}, h("a", { href: "/api/budget/export", download: "budget-transactions.csv", class: "linkbtn" }, "Export all transactions to CSV"))], "Save", async () => (await act("settings", { name: name.value, currency: cur.value })).message);
}

// ---------- adding an account ----------
function accountDialog() {
  const name = h("input", { required: true, maxlength: 80, placeholder: "e.g. Chase Checking" });
  const kind = h("select", {}, S.account_types.map((t) => h("option", { value: t.id }, t.name)));
  const label = h("span", {}, "Balance today");
  const balance = h("input", { inputmode: "decimal", placeholder: "0.00" });
  const date = h("input", { type: "date", value: S.today, required: true });
  kind.onchange = () => { label.textContent = S.account_types.find((t) => t.id === kind.value).owed ? "Amount owed" : "Balance today"; };
  openDialog("Add account", [
    h("p", {}, "No bank connection: you add transactions by hand or import a file from your bank."),
    fieldOf("Name", name), fieldOf("Type", kind), h("label", { class: "field" }, label, balance), fieldOf("Balance as of", date)], "Add",
  async () => {
    const out = await act("add_account", { name: name.value, type: kind.value, balance: balance.value, date: date.value });
    view.screen = "register"; view.account = out.id; view.selected = null; view.category = null;
    return out.message;
  });
}

// ---------- importing a bank file ----------
// Sent with the same upload the Files tab uses, so a copy lands in ~/incoming too.
function startImport(account) {
  if (account) { pickFile(account); return; }
  if (S.accounts.length === 1) { pickFile(S.accounts[0].id); return; }
  const choose = h("select", {}, S.accounts.map((a) => h("option", { value: a.id }, a.name)));
  openDialog("Import a bank file", fieldOf("Into which account?", choose), "Choose File", async () => {
    pickFile(Number(choose.value));
    return "";
  });
  dialog.addEventListener("close", () => { pendingPicker && pendingPicker(); pendingPicker = null; }, { once: true });
}
let pendingPicker = null;
function pickFile(account) {
  const open = () => {
    const picker = h("input", { type: "file", accept: ".csv,.ofx,.qfx,.txt", style: "display:none" });
    picker.onchange = () => { if (picker.files[0]) sendFile(picker.files[0], account); picker.remove(); };
    document.body.append(picker);
    picker.click();
  };
  if (dialog.open) pendingPicker = open; else open();
}
async function sendFile(file, account) {
  try {
    toast(`Sending ${file.name}…`);
    const response = await fetch(`/api/upload?path=${encodeURIComponent(file.name)}`, { method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-Capture-Upload": "1" }, body: file });
    const sent = await response.json();
    if (!response.ok) throw new Error(sent.error || "The upload failed");
    await previewImport({ account, file: sent.name });
  } catch (error) { toast(error.message, true); }
}
async function importCall(step, data) {
  const r = await fetch(`/api/budget/import/${step}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
  const out = await r.json();
  if (!r.ok) throw new Error(out.error || "Something went wrong");
  return out;
}
async function previewImport(params) {
  const p = await importCall("preview", params);
  const fresh = { ...params, start: p.start, invert: p.invert };
  const kept = new Set(p.rows.map((r) => r.id));
  const chosen = new Map(p.rows.map((r) => [r.id, r.category]));
  const selects = new Map();
  const skipped = [p.imported_before && `${p.imported_before} imported before`, p.entered && `${p.entered} you already entered`,
    p.counted && `${p.counted} already in the starting balance`, p.before_start && `${p.before_start} before the start date`].filter(Boolean);
  const totals = h("p", { class: "impsum" });
  const refreshTotals = () => {
    const rows = p.rows.filter((r) => kept.has(r.id));
    const money_in = rows.filter((r) => r.amount > 0).reduce((n, r) => n + r.amount, 0);
    const money_out = rows.filter((r) => r.amount < 0).reduce((n, r) => n - r.amount, 0);
    const missing = rows.filter((r) => p.on_budget && chosen.get(r.id) == null).length;
    totals.textContent = `${rows.length} of ${p.rows.length} chosen · ${money(money_in)} in · ${money(money_out)} out${missing ? ` · ${missing} without a category` : ""}`;
    if (submit) { submit.textContent = `Import ${rows.length}`; submit.disabled = !rows.length; }
  };
  const catSelect = (r) => {
    const groups = {}; for (const c of p.categories) (groups[c.group] ||= []).push(c);
    const s = h("select", { "aria-label": `Category for ${r.payee}`, onchange: () => {
      const value = s.value === "" ? null : Number(s.value);
      chosen.set(r.id, value);
      // Choosing for one fills in the same payee's other uncategorized rows, like the terminal app.
      if (value != null) for (const o of p.rows) if (o.id !== r.id && chosen.get(o.id) == null && (o.payee.toLowerCase() === r.payee.toLowerCase() || (r.key && o.key === r.key))) { chosen.set(o.id, value); selects.get(o.id).value = String(value); }
      refreshTotals();
    } }, h("option", { value: "" }, "Needs a category"), Object.entries(groups).map(([g, list2]) => { const o = h("optgroup", { label: g }); o.append(...list2.map((c) => h("option", { value: c.id }, c.name))); return o; }));
    s.value = r.category == null ? "" : String(r.category);
    selects.set(r.id, s);
    return s;
  };
  const table = p.rows.length ? h("div", { class: "impwrap" }, h("table", { class: "reg imp" },
    h("thead", {}, h("tr", {}, h("th", {}), h("th", {}, "DATE"), h("th", {}, "PAYEE"), p.on_budget && h("th", {}, "CATEGORY"), h("th", { class: "num" }, "AMOUNT"))),
    h("tbody", {}, p.rows.map((r) => h("tr", {},
      h("td", {}, h("input", { type: "checkbox", checked: true, "aria-label": `Import ${r.payee}`, onchange: (e) => { e.target.checked ? kept.add(r.id) : kept.delete(r.id); refreshTotals(); } })),
      h("td", { class: "nowrap" }, shortDate(r.date)), h("td", {}, r.payee || r.memo || "(no description)", r.pending ? " (pending)" : ""),
      p.on_budget && h("td", {}, catSelect(r)), h("td", { class: `num ${r.amount > 0 ? "in" : ""}` }, money(r.amount))))))) : h("p", { class: "impnone" }, "Nothing new: every transaction in this file is already in this account.");
  const options = [];
  if (p.is_first) {
    const start = h("input", { type: "date", value: p.start, min: p.first, max: p.last });
    start.onchange = () => reload({ start: start.value });
    options.push(h("label", { class: "field" }, "Start from", start));
  }
  const flip = h("input", { type: "checkbox", checked: p.invert });
  flip.onchange = () => reload({ invert: flip.checked });
  options.push(h("label", { class: "check" }, flip, "Flip signs (for cards that list charges as positive numbers)"));
  const reload = (over) => previewImport({ ...fresh, ...over }).catch((error) => toast(error.message, true));
  const notes = [`This file covers ${shortDate(p.first)} to ${shortDate(p.last)} (${p.total} transactions).`];
  if (p.is_first && p.starting) notes.push(`Your starting balance of ${money(p.starting.amount)} on ${shortDate(p.starting.date)} already counts anything before that day, so check the start date.`);
  if (skipped.length) notes.push(`Skipped: ${skipped.join(", ")}.`);
  dialog.classList.add("wide");
  dialog.addEventListener("close", () => dialog.classList.remove("wide"), { once: true });
  openDialog(`Import into ${p.account_name}`, [h("p", {}, notes.join(" ")), h("div", { class: "impopts" }, options), table, p.rows.length ? totals : null], p.rows.length ? "Import" : null, async () => {
    const out = await importCall("commit", { ...fresh, keep: [...kept], categories: Object.fromEntries(chosen) });
    view.screen = "register"; view.account = p.account; view.category = null;
    return `${out.message}. Undo is at the top, and Plan flags any unplanned spending.`;
  });
  const submit = dialog.querySelector('button[type="submit"]');
  refreshTotals();
}

// ---------- shell ----------
function sidebar() {
  const go = (screen, account) => () => goScreen(screen, account);
  const onBudget = S.accounts.filter((a) => a.on_budget), tracking = S.accounts.filter((a) => !a.on_budget), closed = S.closed_accounts;
  const on = (screen) => view.screen === screen && !view.account && !view.category;
  const section = (title, list2) => (list2.length ? [h("div", { class: "acct" }, h("span", {}, title), h("span", {}, money(list2.reduce((n, a) => n + a.balance, 0)))),
    list2.map((a) => h("button", { class: `a ${view.screen === "register" && view.account === a.id ? "on" : ""}`, onclick: go("register", a.id) }, h("span", {}, a.name), h("span", {}, money(a.balance))))] : []);
  return h("aside", {},
    h("div", { class: "bud" }, S.name, h("button", { class: "gear", "aria-label": "Budget settings", onclick: settingsDialog }, ic("gear", 15))),
    h("button", { class: `nav ${on("plan") ? "on" : ""}`, onclick: go("plan", null) }, ic("wallet", 17), "Plan"),
    h("button", { class: `nav ${on("reports") ? "on" : ""}`, onclick: go("reports", null) }, ic("chart", 17), "Reflect"),
    h("button", { class: `nav ${on("register") ? "on" : ""}`, onclick: go("register", null) }, ic("book", 17), "All Accounts"),
    h("button", { class: `nav ${on("scheduled") ? "on" : ""}`, onclick: go("scheduled", null) }, ic("clock", 17), "Scheduled"),
    h("button", { class: `nav ${on("budgetplan") ? "on" : ""}`, onclick: go("budgetplan", null) }, ic("grid", 17), "70/20/10 Plan"),
    section("BUDGET", onBudget), section("TRACKING", tracking), section("CLOSED", closed),
    h("button", { class: "addacct", onclick: accountDialog }, ic("plus", 13), "Add Account"));
}
const inUse = () => view.editing != null || dialog.open || ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement && document.activeElement.tagName);
function render() {
  if (!S) return;
  rendering = true;
  const scroll = app.querySelector(".tablewrap, .regwrap");
  const top = scroll ? scroll.scrollTop : 0;
  const page = { plan, register, scheduled: scheduledPage, reports: reportsPage, budgetplan: planPage }[view.screen]();
  app.replaceChildren(sidebar(), page);
  const again = app.querySelector(".tablewrap, .regwrap");
  if (again) again.scrollTop = top;
  rendering = false;
}
function fail(error) {
  toast(error.message || "Can't reach the server. Is the tunnel still open?", true);
}
document.addEventListener("keydown", (e) => {
  const typing = /INPUT|SELECT|TEXTAREA/.test(e.target.tagName) || dialog.open;
  if (typing || !(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "z" || !S) return;
  e.preventDefault();
  if (e.shiftKey ? S.redo : S.undo) run(e.shiftKey ? "redo" : "undo");
});
// Pick up changes from other tabs when you come back, without disturbing anything you're typing.
window.addEventListener("focus", async () => {
  if (inUse()) return;
  try { await load(); } catch (error) { fail(error); }
});
load().catch(fail);
