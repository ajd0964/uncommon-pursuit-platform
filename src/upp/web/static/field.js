// Field mode (decisions 0021 and 0022). Every action is saved on the phone first: each
// posted form gets an id made on the phone and the phone's time, and is sent at once if
// there is signal. With no signal it waits on the phone and is sent, in the order it was
// made, when signal returns. The server records each id once, so nothing is sent twice.
(() => {
  const DB = "upp-field", STORE = "queue";
  const net = document.getElementById("net");

  function db() {
    return new Promise((ok, no) => {
      const r = indexedDB.open(DB, 1);
      r.onupgradeneeded = () => r.result.createObjectStore(STORE, { keyPath: "seq", autoIncrement: true });
      r.onsuccess = () => ok(r.result);
      r.onerror = () => no(r.error);
    });
  }
  async function tx(mode, fn) {
    const d = await db();
    return new Promise((ok, no) => {
      const t = d.transaction(STORE, mode);
      const out = fn(t.objectStore(STORE));
      t.oncomplete = () => ok(out && out.result !== undefined ? out.result : out);
      t.onerror = () => no(t.error);
    });
  }
  const all = () => tx("readonly", (s) => s.getAll());
  const add = (item) => tx("readwrite", (s) => s.add(item));
  const drop = (seq) => tx("readwrite", (s) => s.delete(seq));

  function show(text, warn) {
    if (!net) return;
    net.hidden = !text;
    net.classList.toggle("ok", !warn);
    net.querySelector("span").textContent = text || "";
  }
  async function status(extra) {
    const items = await all().catch(() => []);
    if (items.length) {
      const n = items.length;
      show(`${navigator.onLine ? "Sending" : "No signal"} · ${n} ${n === 1 ? "change" : "changes"} saved on this phone${extra ? " · " + extra : ""}`, true);
    } else if (!navigator.onLine) {
      show("No signal · what you save stays on this phone until signal returns", true);
    } else {
      show("");
    }
  }

  function send(item) {
    const fd = new FormData();
    for (const [k, v, name] of item.entries) {
      if (v instanceof Blob) fd.append(k, v, name || "photo.jpg"); else fd.append(k, v);
    }
    return fetch(item.url, {
      method: "POST", body: fd, credentials: "same-origin",
      headers: { "X-Field-Client-Id": item.id, "X-Field-Taken-At": item.at },
    });
  }

  let flushing = false;
  async function flush() {
    if (flushing || !navigator.onLine) return status();
    flushing = true;
    try {
      for (const item of await all()) {
        let res;
        try { res = await send(item); } catch { break; }  // still no signal
        // A signed-out request is sent to the sign-in page; keep the queue until it can be recorded.
        if (res.redirected && ["/", "/sign-in"].includes(new URL(res.url).pathname)) {
          await status("sign in to send them"); flushing = false; return;
        }
        if (res.status === 403) { await status("sign in again to send them"); flushing = false; return; }
        await drop(item.seq);  // recorded, or refused for good: the server answered
      }
    } finally { flushing = false; }
    status();
  }

  async function capture(form, submitter) {
    const entries = [];
    // The button pressed says where a note goes (request or office).
    if (submitter && submitter.name) entries.push([submitter.name, submitter.value]);
    for (const [k, v] of new FormData(form).entries()) {
      if (v instanceof File) { if (v.size) entries.push([k, v, v.name]); } else entries.push([k, v]);
    }
    return { url: form.action, entries, id: crypto.randomUUID(), at: new Date().toISOString(),
             label: form.dataset.label || "" };
  }

  // Show on the page that the step is saved on the phone, and clear what was typed.
  function queued(form) {
    const li = form.closest("li");
    const anchor = form.closest("details") || form;
    (li || form).classList.add("queued");
    let note = anchor.previousElementSibling;
    if (!note || !note.classList.contains("saved-here")) {
      note = document.createElement("span");
      note.className = "t2 saved-here";
      anchor.parentNode.insertBefore(note, anchor);
    }
    note.textContent = "Saved on this phone · sends when signal returns";
    form.reset();
    form.querySelectorAll(".shotbtn span").forEach((x) => { x.textContent = "Take a photo"; });
    if (anchor !== form) anchor.open = false;
    // A one-tap step (I'm here, OK) is done once saved: take the button away.
    if (!form.querySelector("input:not([type=hidden]), textarea, select")) form.hidden = true;
    if (!form.closest(".walk")) window.scrollTo({ top: 0, behavior: "smooth" });
  }

  document.querySelectorAll("form[method=post]").forEach((form) => {
    if (form.closest(".ftabs")) return;
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const item = await capture(form, e.submitter);
      const waiting = (await all().catch(() => [])).length;
      if (!navigator.onLine || waiting) {
        await add(item); queued(form); await status(); flush(); return;
      }
      try {
        const res = await send(item);
        window.location.assign(res.url);
      } catch {
        await add(item); queued(form); await status();
      }
    });
  });

  // A photo chosen from the camera is sent at once; the Save button stays for phones that
  // do not run this script.
  // A checklist step's photo: say it is ready; the step is saved with its mark.
  document.querySelectorAll("form.pmcheck input[type=file]").forEach((input) => {
    input.addEventListener("change", () => {
      const label = input.closest("label");
      if (label && input.files.length) label.firstChild.textContent = "Photo ready ";
    });
  });

  document.querySelectorAll("form.snap input[type=file]").forEach((input) => {
    input.addEventListener("change", () => { if (input.files.length) input.form.requestSubmit(); });
    const btn = input.form.querySelector("button");
    if (btn) btn.hidden = true;
  });

  // A walk note's photo: say it is ready, since the note is saved with its words.
  document.querySelectorAll(".shotbtn input[type=file]").forEach((input) => {
    input.addEventListener("change", () => {
      const label = input.previousElementSibling;
      if (label) label.textContent = input.files.length ? "Photo ready · tap to retake" : "Take a photo";
    });
  });

  window.addEventListener("online", flush);
  window.addEventListener("offline", () => status());
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/field/sw.js", { scope: "/field" });
  flush();
})();
