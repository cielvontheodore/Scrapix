(function () {
  "use strict";

  var MAX_UPLOAD_BYTES = 50 * 1024 * 1024;
  var COLORS = ["teal", "blue", "amber", "purple", "rose"];
  var ICON = {
    download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11"/><path d="m8 11 4 4 4-4"/><path d="M5 20h14"/></svg>',
    file: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/></svg>',
    pdf: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/><path d="M9 14h6M9 17h4"/></svg>',
    image: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.5"/><path d="m21 16-5-5-9 9"/></svg>',
    audio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>',
    zip: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/><path d="M10 7v1M10 10v1M10 13v1"/></svg>',
    video: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3V9Z"/></svg>'
  };

  function $(sel) { return document.querySelector(sel); }

  var state = {
    user: null,
    view: "chat",
    lastChatId: 0,
    lastDayKey: "",
    lastMsg: null,
    filesSig: "",
    files: [],
    members: [],
    timers: {},
    busy: { chat: false, files: false, members: false, sending: false },
    epoch: 0,
    uploadQueue: Promise.resolve(),
    toastTimer: 0
  };

  var loginView, appView, loginCard, loginForm, usernameInput, pinInput, loginError, loginBtn, loginBtnLabel;
  var navUser, navAvatar, navName, logoutBtn, connDot, connText;
  var chatPane, filesPane, messagesEl, chatForm, chatInput, sendBtn;
  var fileList, filesSummary, uploadList, dropzone, fileInput, pickFilesBtn;
  var membersTitle, membersList, fileBadge, mobFileBadge, toastEl;

  function pad2(n) { return String(n).padStart(2, "0"); }

  function formatSize(value) {
    var n = Math.max(0, Number(value) || 0);
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1).replace(".", ",") + " KB";
    if (n < 1073741824) return (n / 1048576).toFixed(1).replace(".", ",") + " MB";
    return (n / 1073741824).toFixed(1).replace(".", ",") + " GB";
  }

  function formatTime(ms) {
    var d = new Date(Number(ms) || Date.now());
    if (isNaN(d.getTime())) d = new Date();
    return pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }

  function dateLabel(date) {
    var today = new Date();
    var yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
    if (date.toDateString() === today.toDateString()) return "Hari ini";
    if (date.toDateString() === yesterday.toDateString()) return "Kemarin";
    try {
      return date.toLocaleDateString("id-ID", { day: "numeric", month: "long", year: "numeric" });
    } catch (e) {
      return date.toDateString();
    }
  }

  function setConn(ok) {
    if (!connDot || !connText) return;
    connDot.classList.toggle("off", !ok);
    connText.textContent = ok ? "Terhubung" : "Terputus";
  }

  function showToast(message, isError) {
    if (!toastEl) return;
    if (state.toastTimer) clearTimeout(state.toastTimer);
    toastEl.textContent = String(message || "");
    toastEl.classList.toggle("error", !!isError);
    toastEl.hidden = false;
    state.toastTimer = setTimeout(function () {
      toastEl.hidden = true;
      state.toastTimer = 0;
    }, isError ? 4200 : 2800);
  }

  async function api(path, options) {
    var opts = Object.assign({ cache: "no-store", credentials: "same-origin" }, options || {});
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof Blob) && !(opts.body instanceof File) && !(opts.body instanceof FormData)) {
      opts.headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
      opts.body = JSON.stringify(opts.body);
    }
    var res;
    try {
      res = await fetch(path, opts);
      setConn(true);
    } catch (err) {
      setConn(false);
      throw new Error("Tidak bisa terhubung ke server.");
    }
    var data = {};
    try { data = await res.json(); } catch (e) {}
    if (!res.ok) {
      var error = new Error((data && data.error) || ("HTTP " + res.status));
      error.status = res.status;
      throw error;
    }
    return data || {};
  }

  function avatarInitial(name) {
    var text = String(name || "").trim();
    if (!text) return "?";
    return text[0].toUpperCase();
  }

  function avatarColor(name, isSelf) {
    if (isSelf) return "";
    var lower = String(name || "").trim().toLowerCase();
    if (lower === "pemilik") return "amber";
    var hash = 0;
    for (var i = 0; i < lower.length; i++) hash = (hash * 31 + lower.charCodeAt(i)) >>> 0;
    return COLORS[hash % COLORS.length];
  }

  function makeAvatar(name, sizeClass, isSelf) {
    var span = document.createElement("span");
    var color = avatarColor(name, isSelf);
    span.className = "avatar " + sizeClass + (color ? " " + color : "");
    span.textContent = avatarInitial(name);
    span.setAttribute("aria-hidden", "true");
    return span;
  }

  function setUserUi(user) {
    navAvatar.className = "avatar a-sm" + (avatarColor(user.name, true) ? " " + avatarColor(user.name, true) : "");
    navAvatar.textContent = avatarInitial(user.name);
    navName.textContent = user.name;
    navUser.hidden = false;
  }

  function showLoginError(message) {
    loginError.textContent = message || "";
    loginError.hidden = !message;
  }

  function prefillUsername() {
    try {
      var saved = localStorage.getItem("nebeng_username") || "";
      if (saved && !usernameInput.value) usernameInput.value = saved;
    } catch (e) {}
  }

  function setLoginBusy(busy) {
    loginBtn.disabled = !!busy;
    loginBtnLabel.textContent = busy ? "Memeriksa..." : "Masuk";
  }

  function stopPolling() {
    Object.keys(state.timers).forEach(function (key) {
      clearInterval(state.timers[key]);
    });
    state.timers = {};
    state.busy.chat = false;
    state.busy.files = false;
    state.busy.members = false;
    state.busy.sending = false;
  }

  function startPolling() {
    stopPolling();
    state.timers.chat = setInterval(function () {
      if (!document.hidden && state.user) loadChat(false);
    }, 2000);
    state.timers.files = setInterval(function () {
      if (!document.hidden && state.user) loadFiles(false);
    }, 3000);
    state.timers.members = setInterval(function () {
      if (!document.hidden && state.user) loadMembers();
    }, 5000);
  }

  function leaveApp(message) {
    stopPolling();
    state.epoch += 1;
    state.user = null;
    state.files = [];
    state.filesSig = "";
    state.members = [];
    state.uploadQueue = Promise.resolve();
    appView.hidden = true;
    loginView.hidden = false;
    document.body.classList.add("login-mode");
    document.body.classList.remove("mobile-show-members");
    navUser.hidden = true;
    pinInput.value = "";
    if (uploadList) uploadList.textContent = "";
    if (chatInput) chatInput.value = "";
    showLoginError(message || "");
    prefillUsername();
    if (usernameInput.value) pinInput.focus(); else usernameInput.focus();
  }

  function authExpired(err) {
    if (err && err.status === 401) {
      leaveApp(err.message || "Sesi berakhir. Silakan masuk lagi.");
      return true;
    }
    return false;
  }

  function resetChatUi() {
    state.lastChatId = 0;
    state.lastDayKey = "";
    state.lastMsg = null;
    messagesEl.textContent = "";
    var empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "Belum ada pesan. Mulai obrolan pertama.";
    messagesEl.appendChild(empty);
  }

  function setView(view) {
    if (view !== "chat" && view !== "files" && view !== "members") view = "chat";
    state.view = view;
    document.body.classList.toggle("mobile-show-members", view === "members");
    chatPane.hidden = view !== "chat";
    filesPane.hidden = view !== "files";
    document.querySelectorAll("[data-view]").forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.view === view);
    });
    if (view === "chat") scrollMessagesToBottom();
    if (view === "files") loadFiles(false);
    if (view === "members") loadMembers();
  }

  function enterApp(user) {
    state.epoch += 1;
    state.user = user;
    try { localStorage.setItem("nebeng_username", user.name); } catch (e) {}
    document.body.classList.remove("login-mode");
    loginView.hidden = true;
    appView.hidden = false;
    showLoginError("");
    setUserUi(user);
    resetChatUi();
    setView("chat");
    startPolling();
    loadChat(true);
    loadFiles(true);
    loadMembers();
  }

  function nearBottom() {
    return messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 100;
  }

  function scrollMessagesToBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function addDateRow(date) {
    var row = document.createElement("div");
    row.className = "date-row";
    row.textContent = dateLabel(date);
    messagesEl.appendChild(row);
  }

  function appendMessage(msg) {
    if (!msg || typeof msg.text !== "string") return;
    var at = Number(msg.at) || Date.now();
    var date = new Date(at);
    if (isNaN(date.getTime())) date = new Date();
    var dayKey = date.toDateString();
    var empty = messagesEl.querySelector(".empty-state");
    if (empty) empty.remove();
    if (state.lastDayKey !== dayKey) {
      addDateRow(date);
      state.lastDayKey = dayKey;
      state.lastMsg = null;
    }
    var prev = state.lastMsg;
    var isSelf = !!(state.user && msg.name === state.user.name);
    var sameSender = !!prev && prev.name === msg.name && at >= prev.at && (at - prev.at) < 5 * 60 * 1000;
    var row = document.createElement("div");
    row.className = "msg" + (sameSender ? " grouped" : "");
    if (!sameSender) {
      row.appendChild(makeAvatar(msg.name, "a-md", isSelf));
    }
    var body = document.createElement("div");
    body.className = "msg-body";
    if (!sameSender) {
      var top = document.createElement("div");
      top.className = "msg-top";
      var name = document.createElement("span");
      name.className = "msg-name";
      name.textContent = msg.name || "Tamu";
      top.appendChild(name);
      if (isSelf) {
        var role = document.createElement("span");
        role.className = "msg-role";
        role.textContent = "Kamu";
        top.appendChild(role);
      } else if (String(msg.name || "").trim().toLowerCase() === "pemilik") {
        var hostRole = document.createElement("span");
        hostRole.className = "msg-role";
        hostRole.textContent = "Host";
        top.appendChild(hostRole);
      }
      var time = document.createElement("span");
      time.className = "msg-time";
      time.textContent = formatTime(at);
      top.appendChild(time);
      body.appendChild(top);
    }
    var text = document.createElement("p");
    text.className = "msg-text";
    text.textContent = msg.text;
    body.appendChild(text);
    row.appendChild(body);
    messagesEl.appendChild(row);
    state.lastMsg = { name: msg.name || "Tamu", at: at };
    state.lastChatId = Math.max(state.lastChatId, Number(msg.id) || 0);
  }

  async function loadChat(initial) {
    if (!state.user || state.busy.chat) return;
    state.busy.chat = true;
    var wasAtBottom = initial ? true : nearBottom();
    try {
      var data = await api("/api/chat?after=" + (initial ? 0 : state.lastChatId));
      var msgs = Array.isArray(data.messages) ? data.messages : [];
      if (initial) {
        resetChatUi();
        msgs.forEach(appendMessage);
        scrollMessagesToBottom();
      } else if (msgs.length) {
        msgs.forEach(function (msg) {
          if (Number(msg.id) > state.lastChatId) appendMessage(msg);
        });
        if (wasAtBottom) scrollMessagesToBottom();
      }
    } catch (e) {
      if (!authExpired(e)) { /* network errors handled by connection pill */ }
    } finally {
      state.busy.chat = false;
    }
  }

  function fileIcon(name) {
    var ext = String(name || "").split(".").pop().toLowerCase();
    var type = "file";
    if (["jpg", "jpeg", "png", "webp", "gif", "bmp", "svg", "heic"].indexOf(ext) >= 0) type = "image";
    else if (ext === "pdf") type = "pdf";
    else if (["mp3", "m4a", "wav", "ogg", "opus", "flac", "aac"].indexOf(ext) >= 0) type = "audio";
    else if (["zip", "rar", "7z", "tar", "gz"].indexOf(ext) >= 0) type = "zip";
    else if (["mp4", "webm", "mkv", "mov", "avi"].indexOf(ext) >= 0) type = "video";
    var span = document.createElement("span");
    var cls = type === "image" ? "img" : type;
    span.className = "file-ico" + (cls ? " " + cls : "");
    span.innerHTML = type === "image" ? ICON.image : ICON[type] || ICON.file;
    return span;
  }

  function updateFileBadges() {
    var count = state.files.length;
    [fileBadge, mobFileBadge].forEach(function (el) {
      if (!el) return;
      el.textContent = String(count);
      el.hidden = count === 0;
    });
  }

  function renderFiles() {
    var files = state.files;
    var total = files.reduce(function (sum, f) { return sum + (Number(f.size) || 0); }, 0);
    filesSummary.textContent = files.length ? (files.length + " file · " + formatSize(total)) : "0 file";
    fileList.textContent = "";
    updateFileBadges();
    if (!files.length) {
      var empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "Belum ada file.";
      fileList.appendChild(empty);
      return;
    }
    files.forEach(function (f) {
      var row = document.createElement("div");
      row.className = "file-row";
      var icon = fileIcon(f.name);
      var main = document.createElement("div");
      main.className = "file-main";
      var name = document.createElement("div");
      name.className = "file-name";
      name.textContent = f.name;
      var meta = document.createElement("div");
      meta.className = "file-meta";
      var parts = [formatSize(f.size)];
      if (f.at) parts.push("diunggah " + formatTime(f.at));
      var line = parts.join(" · ");
      if (f.uploader) line += " oleh " + f.uploader;
      meta.textContent = line;
      main.appendChild(name);
      main.appendChild(meta);
      var link = document.createElement("a");
      link.className = "file-dl";
      link.href = "/download?name=" + encodeURIComponent(f.name);
      link.setAttribute("download", f.name);
      link.title = "Download";
      link.setAttribute("aria-label", "Download " + f.name);
      link.innerHTML = ICON.download;
      row.appendChild(icon);
      row.appendChild(main);
      row.appendChild(link);
      fileList.appendChild(row);
    });
  }

  async function loadFiles(force) {
    if (!state.user || state.busy.files) return;
    state.busy.files = true;
    try {
      var data = await api("/api/files");
      var files = Array.isArray(data.files) ? data.files : [];
      var sig = JSON.stringify(files);
      if (force || sig !== state.filesSig) {
        state.filesSig = sig;
        state.files = files;
        renderFiles();
      }
    } catch (e) {
      if (!authExpired(e)) { /* network errors handled by connection pill */ }
    } finally {
      state.busy.files = false;
    }
  }

  function renderMembers(members) {
    membersTitle.textContent = "Online — " + members.length;
    membersList.textContent = "";
    if (!members.length) {
      var empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "Belum ada anggota aktif.";
      membersList.appendChild(empty);
      return;
    }
    members.forEach(function (member) {
      var row = document.createElement("div");
      row.className = "member";
      var colorIsHost = member.role === "host";
      var color = member.self ? "" : (colorIsHost ? "amber" : avatarColor(member.name, false));
      var avatar = document.createElement("span");
      avatar.className = "avatar a-sm" + (color ? " " + color : "");
      avatar.textContent = avatarInitial(member.name);
      avatar.setAttribute("aria-hidden", "true");
      var info = document.createElement("div");
      info.className = "member-info";
      var name = document.createElement("div");
      name.className = "member-name";
      name.textContent = member.name;
      if (member.self) {
        var you = document.createElement("span");
        you.className = "you";
        you.textContent = "Kamu";
        name.appendChild(you);
      }
      var role = document.createElement("div");
      role.className = "member-role";
      role.textContent = member.role === "host" ? "Host perangkat" : "Tamu";
      info.appendChild(name);
      info.appendChild(role);
      row.appendChild(avatar);
      row.appendChild(info);
      membersList.appendChild(row);
    });
  }

  async function loadMembers() {
    if (!state.user || state.busy.members) return;
    state.busy.members = true;
    try {
      var data = await api("/api/members");
      var members = Array.isArray(data.members) ? data.members : [];
      state.members = members;
      renderMembers(members);
    } catch (e) {
      if (!authExpired(e)) { /* network errors handled by connection pill */ }
    } finally {
      state.busy.members = false;
    }
  }

  function createUploadRow(name) {
    var el = document.createElement("div");
    el.className = "upload-progress";
    var top = document.createElement("div");
    top.className = "upload-top";
    var title = document.createElement("b");
    title.textContent = "Mengunggah " + name;
    var meta = document.createElement("span");
    meta.textContent = "Menyiapkan...";
    top.appendChild(title);
    top.appendChild(meta);
    var bar = document.createElement("div");
    bar.className = "upload-bar";
    var fill = document.createElement("i");
    bar.appendChild(fill);
    el.appendChild(top);
    el.appendChild(bar);
    return {
      el: el,
      setProgress: function (pct, text) {
        fill.style.width = Math.max(0, Math.min(100, pct)) + "%";
        meta.textContent = text;
      },
      setDone: function (text) {
        fill.style.width = "100%";
        meta.textContent = text;
      },
      setError: function (text) {
        el.classList.add("error");
        meta.textContent = text;
      }
    };
  }

  function uploadFile(file, epoch) {
    return new Promise(function (resolve) {
      if (!state.user || state.epoch !== epoch) { resolve(); return; }
      var row = createUploadRow(file.name);
      uploadList.appendChild(row.el);
      var settle = function (remove, delay) {
        if (remove) {
          setTimeout(function () { row.el.remove(); }, delay || 1200);
        }
        resolve();
      };
      if (file.size > MAX_UPLOAD_BYTES) {
        row.setError("Maksimal 50 MB");
        showToast("Ukuran file maksimal 50 MB.", true);
        settle(false);
        return;
      }
      var xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/upload?name=" + encodeURIComponent(file.name), true);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = function (ev) {
        if (!ev.lengthComputable) return;
        var pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
        row.setProgress(pct, pct + "% · " + formatSize(ev.loaded) + " / " + formatSize(ev.total));
      };
      xhr.onload = function () {
        if (state.epoch !== epoch) { resolve(); return; }
        var data = {};
        try { data = JSON.parse(xhr.responseText); } catch (e) {}
        if (xhr.status === 401) {
          row.el.remove();
          leaveApp((data && data.error) || "Sesi berakhir. Silakan masuk lagi.");
          resolve();
          return;
        }
        if (xhr.status < 200 || xhr.status >= 300) {
          var message = (data && data.error) || ("HTTP " + xhr.status);
          row.setError(message);
          showToast(message, true);
          settle(false);
          return;
        }
        setConn(true);
        row.setDone("Terunggah");
        showToast("Terunggah: " + ((data && data.name) || file.name));
        loadFiles(true);
        settle(true, 1600);
      };
      xhr.onerror = function () {
        if (state.epoch !== epoch) { resolve(); return; }
        setConn(false);
        row.setError("Tidak bisa terhubung ke server.");
        showToast("Gagal mengunggah file.", true);
        settle(false);
      };
      xhr.onabort = function () {
        row.setError("Dibatalkan.");
        resolve();
      };
      xhr.send(file);
    });
  }

  function queueFiles(fileListLike) {
    var files = Array.prototype.slice.call(fileListLike || []);
    if (!files.length) return;
    var epoch = state.epoch;
    files.forEach(function (file) {
      state.uploadQueue = state.uploadQueue.then(function () {
        if (state.epoch !== epoch) return null;
        return uploadFile(file, epoch);
      }).catch(function () {});
    });
  }

  async function logout() {
    stopPolling();
    try { await api("/api/logout", { method: "POST", body: {} }); } catch (e) {}
    leaveApp("");
  }

  function bindEvents() {
    loginForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      if (loginBtn.disabled) return;
      var username = usernameInput.value.trim();
      var pin = pinInput.value.trim();
      if (!username) {
        showLoginError("Username wajib diisi.");
        usernameInput.focus();
        return;
      }
      if (!/^[0-9]{6}$/.test(pin)) {
        showLoginError("PIN harus 6 digit angka.");
        pinInput.focus();
        return;
      }
      showLoginError("");
      setLoginBusy(true);
      try {
        var data = await api("/api/login", { method: "POST", body: { username: username, pin: pin } });
        pinInput.value = "";
        setLoginBusy(false);
        enterApp(data.user || { name: username });
      } catch (err) {
        setLoginBusy(false);
        if (err.status === 403 && err.message === "PIN salah.") {
          pinInput.value = "";
          pinInput.focus();
        }
        showLoginError(err.message || "Gagal masuk.");
      }
    });

    logoutBtn.addEventListener("click", logout);

    document.querySelectorAll("[data-view]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setView(btn.dataset.view);
      });
    });
    $("#chatToFilesBtn").addEventListener("click", function () { setView("files"); });
    $("#composerFileBtn").addEventListener("click", function () { setView("files"); });
    $("#filesRefreshBtn").addEventListener("click", function () { loadFiles(true); });

    chatForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      if (!state.user || state.busy.sending) return;
      var text = chatInput.value.trim();
      if (!text) { chatInput.focus(); return; }
      state.busy.sending = true;
      sendBtn.disabled = true;
      try {
        var data = await api("/api/chat", { method: "POST", body: { text: text } });
        chatInput.value = "";
        if (data.message) {
          if (Number(data.message.id) > state.lastChatId) appendMessage(data.message);
          scrollMessagesToBottom();
        } else {
          loadChat(false);
        }
      } catch (err) {
        if (!authExpired(err)) showToast(err.message || "Gagal mengirim pesan.", true);
      } finally {
        state.busy.sending = false;
        sendBtn.disabled = false;
        if (state.user) chatInput.focus();
      }
    });

    pickFilesBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      fileInput.click();
    });
    dropzone.addEventListener("click", function (ev) {
      if (ev.target.closest("button") || ev.target.closest("input")) return;
      fileInput.click();
    });
    dropzone.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        fileInput.click();
      }
    });
    fileInput.addEventListener("change", function () {
      var files = fileInput.files;
      queueFiles(files);
      fileInput.value = "";
    });
    ["dragenter", "dragover"].forEach(function (evtName) {
      dropzone.addEventListener(evtName, function (ev) {
        ev.preventDefault();
        dropzone.classList.add("dragover");
      });
    });
    ["dragleave", "dragend"].forEach(function (evtName) {
      dropzone.addEventListener(evtName, function (ev) {
        ev.preventDefault();
        dropzone.classList.remove("dragover");
      });
    });
    dropzone.addEventListener("drop", function (ev) {
      ev.preventDefault();
      dropzone.classList.remove("dragover");
      if (ev.dataTransfer) queueFiles(ev.dataTransfer.files);
    });
    window.addEventListener("dragover", function (ev) {
      if (!dropzone.contains(ev.target)) ev.preventDefault();
    });
    window.addEventListener("drop", function (ev) {
      if (!dropzone.contains(ev.target)) ev.preventDefault();
    });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden || !state.user) return;
      loadChat(false);
      loadFiles(false);
      loadMembers();
    });
  }

  async function init() {
    loginView = $("#loginView");
    appView = $("#appView");
    loginCard = $("#loginCard");
    loginForm = $("#loginForm");
    usernameInput = $("#username");
    pinInput = $("#pin");
    loginError = $("#loginError");
    loginBtn = $("#loginBtn");
    loginBtnLabel = $("#loginBtnLabel");
    navUser = $("#navUser");
    navAvatar = $("#navAvatar");
    navName = $("#navName");
    logoutBtn = $("#logoutBtn");
    connDot = $("#connDot");
    connText = $("#connText");
    chatPane = $("#chatPane");
    filesPane = $("#filesPane");
    messagesEl = $("#messages");
    chatForm = $("#chatForm");
    chatInput = $("#chatInput");
    sendBtn = $("#chatSendBtn");
    fileList = $("#fileList");
    filesSummary = $("#filesSummary");
    uploadList = $("#uploadList");
    dropzone = $("#dropzone");
    fileInput = $("#fileInput");
    pickFilesBtn = $("#pickFilesBtn");
    membersTitle = $("#membersTitle");
    membersList = $("#membersList");
    fileBadge = $("#fileBadge");
    mobFileBadge = $("#mobFileBadge");
    toastEl = $("#toast");

    bindEvents();
    prefillUsername();
    if (usernameInput.value) pinInput.focus(); else usernameInput.focus();

    try {
      var me = await api("/api/me");
      if (me && me.authenticated && me.user) {
        enterApp(me.user);
      } else {
        leaveApp("");
      }
    } catch (err) {
      leaveApp(err.message || "Tidak bisa terhubung ke server.");
    }
  }

  init();
})();
