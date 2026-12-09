// Passkeys (decision 0064): sign in with one touch, and add a passkey from the Security
// screen. Everything else on these pages works without JavaScript; the passkey buttons
// stay hidden where the browser cannot make or use a passkey.
(function () {
  "use strict";
  if (!window.PublicKeyCredential || !navigator.credentials) return;

  function b64u(buf) {
    var bytes = new Uint8Array(buf), s = "";
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function unb64u(str) {
    str = str.replace(/-/g, "+").replace(/_/g, "/");
    while (str.length % 4) str += "=";
    var bin = atob(str), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }
  function say(el, text) {
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
  }
  function post(url, body, csrf) {
    var headers = { "Content-Type": "application/json" };
    if (csrf) headers["X-CSRF"] = csrf;
    return fetch(url, { method: "POST", headers: headers, credentials: "same-origin",
                        body: body === undefined ? "{}" : JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); });
  }
  function credentialJSON(cred) {
    var r = cred.response, out = { id: cred.id, rawId: b64u(cred.rawId), type: cred.type,
      clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {},
      authenticatorAttachment: cred.authenticatorAttachment || null, response: {} };
    out.response.clientDataJSON = b64u(r.clientDataJSON);
    if (r.attestationObject) {
      out.response.attestationObject = b64u(r.attestationObject);
      if (r.getTransports) out.response.transports = r.getTransports();
    } else {
      out.response.authenticatorData = b64u(r.authenticatorData);
      out.response.signature = b64u(r.signature);
      if (r.userHandle) out.response.userHandle = b64u(r.userHandle);
    }
    return out;
  }

  // Sign in ---------------------------------------------------------------------------------
  var signIn = document.querySelector("[data-passkey-sign-in]");
  if (signIn) {
    var signInNote = document.querySelector("[data-passkey-note]");
    signIn.hidden = false;
    signIn.addEventListener("click", function () {
      say(signInNote, "");
      post("/sign-in/passkey/options").then(function (res) {
        var o = res.body;
        o.challenge = unb64u(o.challenge);
        (o.allowCredentials || []).forEach(function (c) { c.id = unb64u(c.id); });
        return navigator.credentials.get({ publicKey: o });
      }).then(function (cred) {
        return post("/sign-in/passkey", credentialJSON(cred));
      }).then(function (res) {
        if (res.ok) { window.location.assign(res.body.next || "/"); }
        else { say(signInNote, res.body.message); }
      }).catch(function () {
        say(signInNote, "No passkey was used. You can sign in with your password instead.");
      });
    });
  }

  // Add a passkey ---------------------------------------------------------------------------
  var add = document.querySelector("[data-passkey-add]");
  if (add) {
    var form = add.closest("form"), note = document.querySelector("[data-passkey-add-note]");
    var csrf = form.querySelector("input[name=csrf]").value;
    form.hidden = false;
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      say(note, "");
      var name = form.querySelector("input[name=name]").value;
      var code = form.querySelector("input[name=code]").value;
      post("/security/passkeys/options", {}, csrf).then(function (res) {
        var o = res.body;
        o.challenge = unb64u(o.challenge);
        o.user.id = unb64u(o.user.id);
        (o.excludeCredentials || []).forEach(function (c) { c.id = unb64u(c.id); });
        return navigator.credentials.create({ publicKey: o });
      }).then(function (cred) {
        return post("/security/passkeys", { credential: credentialJSON(cred), name: name, code: code }, csrf);
      }).then(function (res) {
        if (res.ok) { window.location.assign(res.body.next); }
        else { say(note, res.body.message); }
      }).catch(function () {
        say(note, "No passkey was made. You can try again whenever you like.");
      });
    });
  }
})();
