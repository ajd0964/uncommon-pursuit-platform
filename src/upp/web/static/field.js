// Field mode: a photo chosen from the camera is saved at once; the Save button stays for
// browsers that do not run this script.
document.querySelectorAll("form.snap input[type=file]").forEach((input) => {
  input.addEventListener("change", () => { if (input.files.length) input.form.submit(); });
  const btn = input.form.querySelector("button");
  if (btn) btn.hidden = true;
});
