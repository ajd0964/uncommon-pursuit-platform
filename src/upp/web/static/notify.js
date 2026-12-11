// Notification Settings (decision 0078): turning on web push for this device. Everything
// else on the page is a plain form; this only appears where the browser can do push and
// the server has its keys. Served from 'self' under the strict CSP.
(function () {
  "use strict";
  var box = document.getElementById("devices");
  var button = document.getElementById("push-on");
  var note = document.getElementById("push-note");
  if (!box || !button) return;
  var key = box.getAttribute("data-push-key");
  if (!key || !("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) return;
  button.hidden = false;

  function toKey(b64u) {
    var pad = "=".repeat((4 - (b64u.length % 4)) % 4);
    var raw = atob((b64u + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  button.addEventListener("click", function () {
    button.disabled = true;
    note.textContent = "Asking your browser...";
    navigator.serviceWorker.register("/notify-sw.js", { scope: "/" }).then(function (reg) {
      return Notification.requestPermission().then(function (perm) {
        if (perm !== "granted") throw new Error("Your browser did not allow notifications.");
        return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: toKey(key) });
      });
    }).then(function (sub) {
      return fetch("/notifications/push", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF": box.getAttribute("data-csrf") },
        body: JSON.stringify(sub.toJSON())
      });
    }).then(function (r) {
      if (!r.ok) throw new Error("The platform could not keep this device.");
      note.textContent = "This device will now receive push.";
      window.location.reload();
    }).catch(function (err) {
      button.disabled = false;
      note.textContent = err.message || "Push could not be turned on.";
    });
  });
})();
