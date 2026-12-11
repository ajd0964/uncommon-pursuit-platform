// The Uncommon Pursuit: shows a push notification and opens what it is about.
self.addEventListener("push", function (e) {
  var data = {};
  try { data = e.data ? e.data.json() : {}; } catch (err) { data = { title: "The Uncommon Pursuit", body: e.data ? e.data.text() : "" }; }
  e.waitUntil(self.registration.showNotification(data.title || "The Uncommon Pursuit", {
    body: data.body || "", data: { href: data.href || "/notifications" },
    tag: data.tag || undefined
  }));
});
self.addEventListener("notificationclick", function (e) {
  e.notification.close();
  var href = (e.notification.data && e.notification.data.href) || "/notifications";
  e.waitUntil(clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) { if ("focus" in list[i]) { list[i].navigate(href); return list[i].focus(); } }
    return clients.openWindow(href);
  }));
});
