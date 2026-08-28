/* Dedicated Chrome-like login popup for LinkedIn / Medium */
(function () {
  var id = window.SM_SESSION_ID;
  var prefix = (window.SM_PREFIX || "/screen-mirror").replace(/\/$/, "");
  if (!id) return;

  var frame = document.getElementById("ah-pop-frame");
  var urlEl = document.getElementById("ah-pop-url");
  var status = document.getElementById("ah-pop-status");
  var doneBtn = document.getElementById("ah-pop-done");
  var ws = null;
  var lastMove = 0;
  var fatal = false;

  function send(msg) {
    if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg));
  }

  function coords(e) {
    var r = frame.getBoundingClientRect();
    var nw = frame.naturalWidth || 0;
    var nh = frame.naturalHeight || 0;
    if (!r.width || !r.height) return null;
    if (!nw || !nh) {
      return {
        x: (e.clientX - r.left) / r.width,
        y: (e.clientY - r.top) / r.height
      };
    }
    var scale = Math.min(r.width / nw, r.height / nh);
    var dw = nw * scale;
    var dh = nh * scale;
    var ox = r.left + (r.width - dw) / 2;
    var oy = r.top + (r.height - dh) / 2;
    var x = (e.clientX - ox) / dw;
    var y = (e.clientY - oy) / dh;
    if (x < 0 || x > 1 || y < 0 || y > 1) return null;
    return { x: x, y: y };
  }

  var proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(
    proto + "//" + location.host + prefix + "/"
    + encodeURIComponent(id) + "/ws"
  );

  ws.onmessage = function (ev) {
    var msg;
    try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (msg.t === "status") {
      if (status) status.textContent = msg.message || "Starting…";
      if (urlEl && !frame.src) urlEl.textContent = msg.message || "Starting Chrome…";
      return;
    }
    if (msg.t === "error") {
      fatal = true;
      if (status) status.textContent = msg.message || "login failed";
      return;
    }
    if (msg.t === "frame") {
      frame.src = "data:image/jpeg;base64," + msg.b64;
      if (urlEl) urlEl.textContent = msg.url || "";
      document.title = (msg.url || "Sign in").replace(/^https?:\/\//, "");
      if (status) {
        if (msg.logged_in) {
          status.textContent = "Signed in — session is ready. Click Relogin done to close.";
        } else if (msg.hint) {
          status.textContent = msg.hint;
        } else if (window.SM_PLATFORM === "medium") {
          status.textContent = "Prefer Sign in with Google here. Email magic links often stick on /m/callback — open the link only in this window.";
        } else {
          status.textContent = "This is the " + (window.SM_PLATFORM || "site") + " login. Click and type here.";
        }
      }
      if (msg.logged_in) frame.focus();
    }
  };
  ws.onerror = function () {
    if (status) status.textContent = "Could not open the login window.";
  };
  ws.onclose = function () {
    if (fatal) return;
    if (status && status.textContent.indexOf("Saved") !== 0) {
      status.textContent = "Login window closed.";
    }
  };

  frame.addEventListener("mousedown", function (e) {
    e.preventDefault();
    var c = coords(e);
    if (!c) return;
    send({ t: "down", x: c.x, y: c.y, button: e.button === 2 ? "right" : "left" });
    frame.focus();
  });
  frame.addEventListener("mouseup", function (e) {
    var c = coords(e);
    if (!c) return;
    send({
      t: "up",
      x: c.x,
      y: c.y,
      button: e.button === 2 ? "right" : "left",
      dbl: e.detail > 1
    });
  });
  frame.addEventListener("contextmenu", function (e) {
    e.preventDefault();
  });
  frame.addEventListener("mousemove", function (e) {
    var now = Date.now();
    if (now - lastMove < 24) return;
    lastMove = now;
    var c = coords(e);
    if (c) send({ t: "move", x: c.x, y: c.y });
  });
  frame.addEventListener("wheel", function (e) {
    e.preventDefault();
    send({ t: "wheel", dx: e.deltaX, dy: e.deltaY });
  }, { passive: false });
  frame.addEventListener("keydown", function (e) {
    e.preventDefault();
    send({
      t: "key",
      key: e.key,
      ctrl: e.ctrlKey,
      alt: e.altKey,
      meta: e.metaKey,
      shift: e.shiftKey
    });
  });
  window.addEventListener("keydown", function (e) {
    if (document.activeElement === frame) return;
    if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;
    e.preventDefault();
    send({
      t: "key",
      key: e.key,
      ctrl: e.ctrlKey,
      alt: e.altKey,
      meta: e.metaKey,
      shift: e.shiftKey
    });
  });

  function post(path) {
    return fetch(path, {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: "{}",
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); });
  }

  if (doneBtn) {
    doneBtn.addEventListener("click", function () {
      doneBtn.disabled = true;
      if (status) status.textContent = "Saving session…";
      post(prefix + "/" + encodeURIComponent(id) + "/done")
        .then(function (res) {
          if (res.ok) {
            if (status) status.textContent = "Saved. You can close this window.";
            try { if (window.opener && !window.opener.closed) window.opener.location.reload(); } catch (e) {}
            setTimeout(function () { window.close(); }, 400);
            return;
          }
          doneBtn.disabled = false;
          var detail = (res.j && (res.j.detail || res.j.error || res.j.message)) || "Could not save session.";
          if (status) status.textContent = typeof detail === "string" ? detail : "Could not save session.";
        })
        .catch(function () {
          doneBtn.disabled = false;
          if (status) status.textContent = "Could not save session.";
        });
    });
  }

  setTimeout(function () { frame.focus(); }, 400);
})();
