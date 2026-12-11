// The team console's two small behaviours (decision 0015). Served from 'self' under the
// strict CSP; every screen works without it.
//
// 1. A column heading marked data-sort sorts its table: click once ascending, again
//    descending. Cells sort by data-v when present (numbers, dates), else by their text.
// 2. A select in a filter bar submits its form on change, so a filter is one gesture.

(function () {
  "use strict";

  function key(cell, numeric) {
    var raw = cell.getAttribute("data-v");
    if (raw === null) raw = cell.textContent.trim();
    if (!numeric) return raw.toLowerCase();
    var n = parseFloat(String(raw).replace(/[^0-9.\-]/g, ""));
    return isNaN(n) ? -Infinity : n;
  }

  document.querySelectorAll("table.sortable").forEach(function (table) {
    var heads = table.querySelectorAll("th[data-sort]");
    heads.forEach(function (th) {
      th.setAttribute("tabindex", "0");
      function sort() {
        var index = Array.prototype.indexOf.call(th.parentNode.children, th);
        var numeric = th.getAttribute("data-sort") === "num";
        var dir = th.getAttribute("aria-sort") === "ascending" ? -1 : 1;
        heads.forEach(function (h) { h.removeAttribute("aria-sort"); });
        th.setAttribute("aria-sort", dir === 1 ? "ascending" : "descending");
        var body = table.tBodies[0];
        var rows = Array.prototype.slice.call(body.rows);
        rows.sort(function (a, b) {
          var x = key(a.cells[index], numeric), y = key(b.cells[index], numeric);
          if (x < y) return -dir;
          if (x > y) return dir;
          return 0;
        });
        rows.forEach(function (r) { body.appendChild(r); });
      }
      th.addEventListener("click", sort);
      th.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); sort(); }
      });
    });
  });

  document.querySelectorAll("form.filterbar select").forEach(function (select) {
    select.addEventListener("change", function () { select.form.submit(); });
  });
  document.querySelectorAll("form.filterbar .apply").forEach(function (b) { b.hidden = true; });
})();

/* Site map placing (decision 0029): with a home site chosen, a tap on the plan fills in
   where it sits and places it. Without script, the fields take the numbers by hand. */
(function () {
  var svg = document.querySelector('svg.plan[data-place]');
  var form = document.querySelector('form[data-placeform]');
  if (!svg || !form) return;
  svg.addEventListener('click', function (e) {
    if (e.target.closest && e.target.closest('a.pin') && !e.altKey) return;
    var pt = svg.createSVGPoint();
    pt.x = e.clientX; pt.y = e.clientY;
    var p = pt.matrixTransform(svg.getScreenCTM().inverse());
    var vb = svg.viewBox.baseVal;
    var x = Math.min(1, Math.max(0, p.x / vb.width));
    var y = Math.min(1, Math.max(0, p.y / vb.height));
    form.elements.x.value = x.toFixed(5);
    form.elements.y.value = y.toFixed(5);
    if (form.requestSubmit) form.requestSubmit(); else form.submit(); // asks first (0078)
  });
})();

// 3. The sidebar folds away and back (decision 0038): the button beside the wordmark, or
//    the [ key when no field has focus. The choice is kept in a cookie so every page
//    opens the same way; without script the button is a link that does the same.
(function () {
  "use strict";
  var tog = document.querySelector(".railtog");
  if (!tog) return;
  function set(closed) {
    document.body.classList.toggle("rail-closed", closed);
    tog.setAttribute("aria-expanded", closed ? "false" : "true");
    var words = (closed ? "Show" : "Hide") + " the sidebar";
    tog.setAttribute("title", words + " ( [ )");
    var sr = tog.querySelector(".sr-only");
    if (sr) sr.textContent = words;
    document.cookie =
      "upp_rail=" + (closed ? "closed" : "open") +
      "; path=/team; max-age=31536000; samesite=lax" +
      (location.protocol === "https:" ? "; secure" : "");
  }
  // The slide plays only when the person folds it, never as a page loads.
  function flip() {
    document.body.classList.add("rail-anim");
    set(!document.body.classList.contains("rail-closed"));
  }
  tog.addEventListener("click", function (e) { e.preventDefault(); flip(); });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "[" || e.metaKey || e.ctrlKey || e.altKey) return;
    var t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    e.preventDefault();
    flip();
  });
})();

// 4. The sidebar is a tree (decision 0044): a section label folds its section, the small
//    arrow beside a page folds its sub-pages. The cookie lists only what differs from the
//    default (sections open, sub-pages closed), matching upp.web.rail on the server.
(function () {
  "use strict";
  var rail = document.getElementById("console-rail");
  if (!rail) return;
  var NAME = "upp_rail_fold";
  function read() {
    var m = document.cookie.match(/(?:^|;\s*)upp_rail_fold=([^;]*)/);
    return m && m[1] ? m[1].split(".") : [];
  }
  function write(keys) {
    document.cookie =
      NAME + "=" + keys.sort().join(".") +
      "; path=/team; max-age=31536000; samesite=lax" +
      (location.protocol === "https:" ? "; secure" : "");
  }
  rail.addEventListener("click", function (e) {
    var tog = e.target.closest ? e.target.closest("[data-fold]") : null;
    if (!tog || !rail.contains(tog)) return;
    e.preventDefault();
    var box = tog.parentElement;
    var folded = !box.classList.contains("folded");
    box.classList.toggle("folded", folded);
    tog.setAttribute("aria-expanded", folded ? "false" : "true");
    var isSection = tog.classList.contains("section");
    if (!isSection) {
      var label = (tog.getAttribute("title") || "").replace(/^(Hide|Show) /, "");
      var words = (folded ? "Show " : "Hide ") + label;
      tog.setAttribute("title", words);
      var sr = tog.querySelector(".sr-only");
      if (sr) sr.textContent = words;
    }
    var key = tog.getAttribute("data-fold");
    var differs = isSection ? folded : !folded;
    var keys = read().filter(function (k) { return k && k !== key; });
    if (differs) keys.push(key);
    write(keys);
  });
})();

// 4. Nothing is added, changed or removed without a confirmation (decision 0078). A form
//    carrying the hidden _confirm field stops, asks in a dialog named for its own button,
//    and on Confirm is sent with _confirmed=1. Without script the server asks instead.
(function () {
  "use strict";
  var DESTROY = /^(retire|remove|delete|void|cancel|end|withdraw|revoke|discard|reverse|reopen|refund|take)\b/i;
  var dialog = null, pending = null;

  function build() {
    dialog = document.createElement("dialog");
    dialog.className = "confirm";
    dialog.setAttribute("aria-labelledby", "confirm-h");
    dialog.innerHTML =
      '<form method="dialog"><div class="cbody"><h2 id="confirm-h"></h2><p class="cmsg"></p></div>' +
      '<div class="cacts"><button class="btn quiet" value="no" type="submit">Go Back</button>' +
      '<button class="btn" value="yes" type="submit"></button></div></form>';
    document.body.appendChild(dialog);
    dialog.addEventListener("close", function () {
      var p = pending; pending = null;
      if (!p || dialog.returnValue !== "yes") return;
      var done = p.form.querySelector('input[name="_confirmed"]');
      if (!done) {
        done = document.createElement("input");
        done.type = "hidden"; done.name = "_confirmed";
        p.form.appendChild(done);
      }
      done.value = "1";
      if (p.form.requestSubmit) p.form.requestSubmit(p.submitter || undefined);
      else p.form.submit();
    });
  }

  function label(form, submitter) {
    var t = submitter ? (submitter.value && submitter.tagName === "INPUT" ? submitter.value : submitter.textContent) : "";
    t = (t || "").replace(/\s+/g, " ").trim();
    return t || "Save";
  }

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.querySelector || !form.querySelector('input[name="_confirm"]')) return;
    var done = form.querySelector('input[name="_confirmed"]');
    if (done && done.value === "1") return;
    if (typeof HTMLDialogElement === "undefined") return; // the server will ask instead
    e.preventDefault();
    if (!dialog) build();
    var submitter = e.submitter || form.querySelector('button[type="submit"], button:not([type])');
    var what = label(form, submitter);
    var destroy = DESTROY.test(what);
    dialog.querySelector("h2").textContent = form.getAttribute("data-confirm-title") || ("Confirm: " + what);
    dialog.querySelector(".cmsg").textContent = form.getAttribute("data-confirm") ||
      (destroy ? "This takes the record out of use. It stays on the audit trail and cannot be undone from here."
               : "Nothing is saved until you confirm. The change is recorded on the audit trail under your name.");
    dialog.querySelector('button[value="yes"]').textContent = what;
    pending = { form: form, submitter: submitter };
    dialog.returnValue = "";
    dialog.showModal();
    dialog.querySelector('button[value="yes"]').focus();
  }, true);
})();

// 5. Add Filter (decision 0078): the Test list offers only the tests that fit the field
//    chosen. Without script every test is listed and the server drops one that does not fit.
(function () {
  "use strict";
  document.querySelectorAll("form.vform select[name=vf]").forEach(function (field) {
    var tests = field.form.querySelector("select[name=vo]");
    var value = field.form.querySelector("input[name=vv]");
    function fit() {
      var kind = field.options[field.selectedIndex].getAttribute("data-kind");
      var first = null;
      tests.querySelectorAll("optgroup").forEach(function (g) {
        var on = g.getAttribute("data-kind") === kind;
        g.hidden = !on; g.disabled = !on;
        if (on && !first) first = g.querySelector("option");
      });
      if (first && tests.selectedOptions[0] && tests.selectedOptions[0].parentNode.disabled) first.selected = true;
      value.type = kind === "number" ? "number" : kind === "date" ? "date" : "text";
      value.hidden = kind === "flag";
    }
    field.addEventListener("change", fit);
    tests.addEventListener("change", function () {
      var v = tests.value; value.hidden = (v === "empty" || v === "set" || v === "yes" || v === "no");
    });
    fit();
  });
})();
