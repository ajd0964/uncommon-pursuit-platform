// Voice notes on a request (decision 0049). Where the browser can record, a Record button
// fills the form's audio field with the recording; elsewhere the field takes a recording
// made on the phone. Nothing is sent until the form is submitted.
(function () {
  "use strict";
  var canRecord = !!(window.MediaRecorder && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.DataTransfer);
  function pickType() {
    var kinds = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
    for (var i = 0; i < kinds.length; i++) {
      if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(kinds[i])) return kinds[i];
    }
    return "";
  }
  function fmt(s) { var m = Math.floor(s / 60), r = Math.floor(s % 60); return m + ":" + (r < 10 ? "0" : "") + r; }
  document.querySelectorAll("[data-voice]").forEach(function (box) {
    var file = box.querySelector("input[type=file]");
    var secs = box.querySelector("input[name=voice_seconds]");
    var btn = box.querySelector(".voicerec");
    var state = box.querySelector(".voicestate");
    var audio = box.querySelector("audio");
    if (!canRecord || !btn) return;
    btn.hidden = false;
    var rec = null, chunks = [], started = 0, tick = null, stream = null;
    btn.addEventListener("click", function () {
      if (rec && rec.state === "recording") { rec.stop(); return; }
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (s) {
        stream = s; chunks = [];
        var type = pickType();
        rec = type ? new MediaRecorder(s, { mimeType: type }) : new MediaRecorder(s);
        rec.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
        rec.onstop = function () {
          clearInterval(tick);
          stream.getTracks().forEach(function (t) { t.stop(); });
          var kind = (rec.mimeType || "audio/webm").split(";")[0];
          var ext = kind.indexOf("mp4") > -1 ? "m4a" : kind.indexOf("ogg") > -1 ? "ogg" : "webm";
          var blob = new Blob(chunks, { type: kind });
          var dt = new DataTransfer();
          dt.items.add(new File([blob], "voice-note." + ext, { type: kind }));
          file.files = dt.files;
          var took = (Date.now() - started) / 1000;
          if (secs) secs.value = took.toFixed(1);
          if (audio) { audio.src = URL.createObjectURL(blob); audio.hidden = false; }
          btn.textContent = "Record again";
          btn.classList.remove("recording");
          state.textContent = "Recorded " + fmt(took) + ". It is sent with the form.";
        };
        rec.start();
        started = Date.now();
        btn.textContent = "Stop";
        btn.classList.add("recording");
        state.textContent = "Recording 0:00";
        tick = setInterval(function () {
          var took = (Date.now() - started) / 1000;
          state.textContent = "Recording " + fmt(took);
          if (took >= 600) rec.stop();
        }, 500);
      }).catch(function () {
        state.textContent = "The microphone is not available. Choose a recording instead.";
      });
    });
  });
})();
