const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const AI_ACTION_LABELS = {
  search: "搜索",
  publish: "发布",
  interact: "互动",
  browse: "养号",
};

const NOTIFICATION_LABELS = {
  mentions: "评论和@",
  likes: "赞和收藏",
  connections: "新增关注",
};

const NOTIFICATION_LIMIT = 10;
const NOTIFICATION_AVATAR_TONES = ["rose", "amber", "green", "blue"];
const QR_HINT_DEFAULT = "切换账号请先退出登录；二维码有效期以服务返回为准。";
const TOP_TABS = ["overview", "today", "notifications", "follow", "commands", "settings"];
const SETTINGS_GROUPS = ["ai", "auto", "security", "publish", "activity", "nurture", "service", "video"];

const state = {
  bridge: null,
  status: null,
  pollTimer: null,
  loadingStatus: false,
  busy: false,
  bannerTimer: null,
  activeTab: "overview",
  notifications: {
    loaded: false,
    loadingUnread: false,
    counts: null,
    lists: {},
    activeTab: "",
    loadingList: "",
    loggedOut: false,
    actioning: "",
  },
  activity: {
    loaded: false,
    loading: false,
    data: null,
  },
  settings: {
    loaded: false,
    loading: false,
    values: null,
  },
};

function setBanner(text, tone = "info", autoHide = true) {
  const banner = $("banner");
  if (!banner) {
    return;
  }
  if (state.bannerTimer) {
    clearTimeout(state.bannerTimer);
    state.bannerTimer = null;
  }
  if (!text) {
    banner.hidden = true;
    banner.textContent = "";
    banner.className = "banner";
    return;
  }
  banner.hidden = false;
  banner.className = `banner ${tone}`;
  banner.textContent = text;
  if (autoHide) {
    state.bannerTimer = setTimeout(() => {
      banner.hidden = true;
      banner.textContent = "";
      state.bannerTimer = null;
    }, 8000);
  }
}

function showError(error) {
  const text = error && error.message ? error.message : String(error || "操作失败");
  setBanner(text, "error");
}

function formatTime(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) {
    return "尚未";
  }
  const date = new Date(value * 1000);
  if (Number.isNaN(date.getTime())) {
    return "尚未";
  }
  return date.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
}

function formatInterval(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) {
    return "--";
  }
  if (value % 3600 === 0) {
    return `${value / 3600} 小时`;
  }
  if (value % 60 === 0) {
    return `${value / 60} 分钟`;
  }
  return `${value} 秒`;
}

function formatRelativeTime(value) {
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) {
    return "";
  }
  const milliseconds = number > 100_000_000_000 ? number : number * 1000;
  const date = new Date(milliseconds);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  const diff = Date.now() - milliseconds;
  if (diff < 60_000) {
    return "刚刚";
  }
  if (diff < 3_600_000) {
    return `${Math.floor(diff / 60_000)} 分钟前`;
  }
  if (diff < 86_400_000) {
    return `${Math.floor(diff / 3_600_000)} 小时前`;
  }
  if (diff < 172_800_000) {
    return "昨天";
  }
  if (diff < 7 * 86_400_000) {
    return `${Math.floor(diff / 86_400_000)} 天前`;
  }
  return `${date.getMonth() + 1}月${date.getDate()}日`;
}

function initialOf(value, fallback = "红") {
  const chars = Array.from(String(value || "").trim());
  return chars[0] || fallback;
}

function toNumber(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function setToneClass(element, tone, baseClass = "") {
  if (!element) {
    return;
  }
  element.classList.remove("ok", "warn", "bad", "idle");
  if (tone) {
    element.classList.add(tone);
  }
  if (baseClass) {
    element.classList.add(baseClass);
  }
}

function updateLoginChip(elementId, textId, tone, text) {
  const element = $(elementId);
  setToneClass(element, tone);
  $(textId).textContent = text;
}

function setDisabled(button, disabled) {
  if (!button) {
    return;
  }
  button.disabled = Boolean(disabled);
}

async function runBusy(button, label, task) {
  if (state.busy) {
    setBanner("上一项操作还没结束，稍等一下。", "info");
    return false;
  }
  state.busy = true;
  const originalText = button ? button.textContent : "";
  const wasDisabled = button ? button.disabled : false;
  if (button) {
    button.disabled = true;
    if (label) {
      button.textContent = label;
    }
  }
  try {
    await task();
    return true;
  } catch (error) {
    showError(error);
    return false;
  } finally {
    if (button) {
      button.textContent = originalText;
      button.disabled = wasDisabled;
    }
    state.busy = false;
  }
}

function syncModalOpen() {
  const open =
    !$("qr-modal").hidden ||
    !$("logout-modal").hidden ||
    !$("reply-modal").hidden;
  document.body.classList.toggle("modal-open", open);
}

function clearQr() {
  const image = $("qr-image");
  image.hidden = true;
  image.removeAttribute("src");
  $("qr-empty").hidden = false;
  $("qr-empty").textContent = "点下方按钮生成二维码";
  $("qr-hint").textContent = QR_HINT_DEFAULT;
  const button = $("qr-button");
  if (button) {
    button.textContent = "获取登录二维码";
  }
}

function showQr(data) {
  const image = $("qr-image");
  image.src = data.image;
  image.hidden = false;
  $("qr-empty").hidden = true;
  const timeout = data.timeout ? `，有效期约 ${data.timeout}` : "";
  $("qr-hint").textContent = `二维码已生成${timeout}。扫码后点“检查登录”。`;
  const button = $("qr-button");
  if (button) {
    button.textContent = "刷新二维码";
  }
}

function openQrModal() {
  if (state.busy) {
    setBanner("上一项操作还没结束，稍等一下。", "info");
    return;
  }
  clearQr();
  $("qr-modal").hidden = false;
  syncModalOpen();
  $("qr-close-button").focus();
  void requestQr($("qr-button"));
}

function closeQrModal() {
  $("qr-modal").hidden = true;
  syncModalOpen();
  const button = $("qr-open-button");
  if (button) {
    button.focus();
  }
}

function openLogoutModal() {
  if (state.busy) {
    setBanner("上一项操作还没结束，稍等一下。", "info");
    return;
  }
  $("logout-modal").hidden = false;
  syncModalOpen();
  $("logout-cancel").focus();
}

function closeLogoutModal() {
  $("logout-modal").hidden = true;
  syncModalOpen();
  const button = $("logout-button");
  if (button) {
    button.focus();
  }
}

function openReplyModal(commentId) {
  const activeTab = state.notifications.activeTab;
  const list = state.notifications.lists[activeTab];
  const items = list && Array.isArray(list.items) ? list.items : [];
  const item = items.find((entry) => entry.comment_id === commentId);
  if (!item) {
    setBanner("找不到这条评论，刷新列表再试。", "info");
    return;
  }
  const user = item.from && typeof item.from === "object" ? item.from : {};
  const nickname = String(user.nickname || "").trim() || "有人";
  const comment = String(item.comment_text || "").trim();
  const feedTitle = String(item.feed_title || "").trim();
  const lines = [`回复 ${nickname}：${comment || "（无文字）"}`];
  if (feedTitle) {
    lines.push(`笔记：${feedTitle}`);
  }
  state.replyTarget = item;
  $("reply-context").textContent = lines.join("\n");
  $("reply-input").value = "";
  $("reply-modal").hidden = false;
  syncModalOpen();
  $("reply-input").focus();
}

function closeReplyModal() {
  $("reply-modal").hidden = true;
  state.replyTarget = null;
  syncModalOpen();
}

async function submitReply() {
  const target = state.replyTarget;
  if (!target || !target.comment_id) {
    closeReplyModal();
    return;
  }
  const input = $("reply-input");
  const content = String(input.value || "").trim();
  if (!content) {
    setBanner("先写回复内容。", "info");
    input.focus();
    return;
  }
  const succeeded = await runBusy($("reply-submit"), "发送中", async () => {
    const result = await state.bridge.apiPost("notifications/reply", {
      comment_id: target.comment_id,
      content,
    });
    setBanner((result && result.message) || "回复已发送。", "ok");
  });
  if (succeeded) {
    closeReplyModal();
  }
}

async function toggleNotificationLike(commentId) {
  if (state.notifications.actioning) {
    return;
  }
  const activeTab = state.notifications.activeTab;
  const list = state.notifications.lists[activeTab];
  const items = list && Array.isArray(list.items) ? list.items : [];
  const item = items.find((entry) => entry.comment_id === commentId);
  if (!item) {
    setBanner("找不到这条评论，刷新列表再试。", "info");
    return;
  }
  const previous = Boolean(item.liked);
  state.notifications.actioning = commentId;
  $$(".notif-action").forEach((button) => {
    button.disabled = true;
  });
  try {
    const result = await state.bridge.apiPost("notifications/like", {
      comment_id: commentId,
      unlike: previous,
    });
    item.liked = !previous;
    setBanner(
      (result && result.message) || (previous ? "已取消点赞。" : "点赞成功。"),
      "ok",
    );
  } catch (error) {
    showError(error);
  } finally {
    state.notifications.actioning = "";
    renderNotificationList();
  }
}

async function requestQr(button) {
  const succeeded = await runBusy(button, "获取中", async () => {
    const result = await state.bridge.apiPost("login/qr", {});
    if (result && result.already) {
      clearQr();
      $("qr-empty").textContent = "当前已经登录";
      $("qr-hint").textContent = "当前已经登录，无需扫码；切换账号请先退出登录。";
      setBanner("当前已经登录，无需扫码。", "ok");
      return;
    }
    if (!result || !result.image) {
      throw new Error("服务没有返回二维码。");
    }
    showQr(result);
    setBanner("二维码已生成，扫码后点“检查登录”。", "info");
  });
  if (succeeded) {
    const hasImage = !$("qr-image").hidden;
    $("qr-button").textContent = hasImage ? "刷新二维码" : "获取登录二维码";
  }
}

async function checkLogin(button, options = {}) {
  let loggedInNow = false;
  const succeeded = await runBusy(button, "检查中", async () => {
    const login = await state.bridge.apiPost("login/check", {});
    loggedInNow = Boolean(login && login.is_logged_in);
    if (loggedInNow) {
      setBanner("登录检查完成：已登录。", "ok");
    } else {
      setBanner("登录检查完成：当前未登录。", "info");
    }
  });
  await loadStatus();
  if (succeeded && loggedInNow && (!options || options.closeQr !== false)) {
    if (!$("qr-modal").hidden) {
      closeQrModal();
    }
  }
  return succeeded && loggedInNow;
}

function setNotificationNumber(id, value) {
  const element = $(id);
  if (!element) {
    return;
  }
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) {
    element.hidden = true;
    element.textContent = "";
    return;
  }
  element.hidden = false;
  element.textContent = number > 99 ? "99+" : String(number);
}

function getNotificationTotal(counts) {
  if (!counts) {
    return null;
  }
  if (counts.unread !== null && counts.unread !== undefined && counts.unread !== "") {
    const total = Number(counts.unread);
    if (Number.isFinite(total)) {
      return Math.max(0, total);
    }
  }
  const parts = ["mentions", "likes", "connections"].map((key) =>
    Math.max(0, toNumber(counts[key], 0)),
  );
  return parts.reduce((sum, value) => sum + value, 0);
}

function updateNotificationBadges() {
  const counts = state.notifications.counts;
  const total = getNotificationTotal(counts);
  for (const [key, id] of Object.entries({
    mentions: "badge-mentions",
    likes: "badge-likes",
    connections: "badge-connections",
  })) {
    if (!counts) {
      const badge = $(id);
      if (badge) {
        badge.hidden = true;
        badge.textContent = "";
      }
      continue;
    }
    setNotificationNumber(id, counts[key]);
  }
  const totalElement = $("notification-total");
  if (total !== null) {
    totalElement.textContent = total > 0 ? `${total} 条未读` : "没有未读";
  } else if (state.notifications.loggedOut) {
    totalElement.textContent = "未登录";
  } else if (state.notifications.loadingUnread) {
    totalElement.textContent = "读取中";
  } else {
    totalElement.textContent = "未读取";
  }
  const tabCount = $("tab-unread-count");
  if (total !== null && total > 0) {
    tabCount.hidden = false;
    tabCount.textContent = total > 99 ? "99+" : String(total);
  } else {
    tabCount.hidden = true;
    tabCount.textContent = "";
  }
}

function notificationEmpty(text) {
  const element = document.createElement("div");
  element.className = "notif-empty";
  element.textContent = text;
  return element;
}

function renderNotificationList() {
  const container = $("notif-list");
  container.textContent = "";
  if (state.notifications.loadingList) {
    const label = NOTIFICATION_LABELS[state.notifications.loadingList] || "通知";
    container.appendChild(notificationEmpty(`正在读取「${label}」列表...`));
    return;
  }
  const activeTab = state.notifications.activeTab;
  if (!activeTab) {
    container.appendChild(notificationEmpty("点上面的分类查看通知列表。"));
    return;
  }
  const data = state.notifications.lists[activeTab];
  if (!data) {
    container.appendChild(notificationEmpty("这个分区还没有读取。"));
    return;
  }
  if (data.filtered > 0) {
    const filtered = document.createElement("p");
    filtered.className = "notif-filtered";
    filtered.textContent = `有 ${data.filtered} 条不可见通知被过滤。`;
    container.appendChild(filtered);
  }
  if (!Array.isArray(data.items) || data.items.length === 0) {
    container.appendChild(notificationEmpty("这个分区暂时没有可见通知。"));
    return;
  }
  data.items.forEach((item, index) => {
    const row = document.createElement("div");
    row.className = "notif-row";

    const user = item && item.from && typeof item.from === "object" ? item.from : {};
    const nickname = String(user.nickname || "").trim() || "有人";
    const tone = NOTIFICATION_AVATAR_TONES[index % NOTIFICATION_AVATAR_TONES.length];

    const avatar = document.createElement("div");
    avatar.className = `notif-avatar ${tone}`;
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = initialOf(nickname, "?");

    const body = document.createElement("div");
    body.className = "notif-body";

    const line = document.createElement("div");
    line.className = "notif-line";
    const nameElement = document.createElement("strong");
    nameElement.textContent = nickname;
    const action = document.createElement("span");
    action.textContent = String(item.title || "").trim() || "有通知";
    const time = document.createElement("span");
    time.className = "time";
    time.textContent = formatRelativeTime(item.time);
    line.append(nameElement, action, time);
    body.appendChild(line);

    const commentText = String(item.comment_text || "").trim();
    if (commentText) {
      const text = document.createElement("div");
      text.className = "notif-text";
      text.textContent = commentText;
      body.appendChild(text);
    }

    const feedTitle = String(item.feed_title || "").trim();
    if (feedTitle) {
      const note = document.createElement("div");
      note.className = "notif-note";
      note.textContent = feedTitle;
      body.appendChild(note);
    }

    const commentId = String(item.comment_id || "").trim();
    if (commentId) {
      const actions = document.createElement("div");
      actions.className = "notif-actions";
      const replyButton = document.createElement("button");
      replyButton.className = "notif-action";
      replyButton.type = "button";
      replyButton.dataset.action = "reply";
      replyButton.dataset.commentId = commentId;
      replyButton.textContent = "回复";
      const likeButton = document.createElement("button");
      likeButton.className = `notif-action${item.liked ? " liked" : ""}`;
      likeButton.type = "button";
      likeButton.dataset.action = "like";
      likeButton.dataset.commentId = commentId;
      likeButton.textContent = item.liked ? "取消赞" : "赞";
      actions.append(replyButton, likeButton);
      body.appendChild(actions);
    }

    row.appendChild(avatar);
    row.appendChild(body);

    if (feedTitle) {
      const thumb = document.createElement("span");
      thumb.className = `notif-thumb ${tone}`;
      thumb.setAttribute("aria-hidden", "true");
      thumb.textContent = initialOf(feedTitle, "笔");
      row.appendChild(thumb);
    }
    container.appendChild(row);
  });
}

function setActiveCategory(tab) {
  state.notifications.activeTab = tab;
  $$(".category").forEach((button) => {
    const active = button.dataset.category === tab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  });
}

function markNotificationTabRead(tab) {
  const counts = state.notifications.counts;
  if (!counts) {
    return;
  }
  const before = Math.max(0, toNumber(counts[tab], 0));
  counts[tab] = 0;
  const total = getNotificationTotal(counts);
  if (total !== null) {
    counts.unread = Math.max(0, total - before);
  }
  updateNotificationBadges();
}

function applyNotificationUnread(unread) {
  if (!unread || typeof unread !== "object") {
    throw new Error("通知未读数返回格式不对。");
  }
  const counts = {
    mentions: Math.max(0, toNumber(unread.mentions, 0)),
    likes: Math.max(0, toNumber(unread.likes, 0)),
    connections: Math.max(0, toNumber(unread.connections, 0)),
    unread: 0,
  };
  if (unread.unread !== null && unread.unread !== undefined && unread.unread !== "") {
    counts.unread = Math.max(0, toNumber(unread.unread, 0));
  } else {
    counts.unread = counts.mentions + counts.likes + counts.connections;
  }
  state.notifications.counts = counts;
  state.notifications.loaded = true;
  state.notifications.loadedAt = Date.now();
  updateNotificationBadges();
}

function resetNotifications() {
  state.notifications.loaded = false;
  state.notifications.counts = null;
  state.notifications.lists = {};
  state.notifications.activeTab = "";
  state.notifications.loadingList = "";
  setActiveCategory("");
  updateNotificationBadges();
  renderNotificationList();
}

async function loadNotificationUnread(button = null, options = {}) {
  if (state.notifications.loadingUnread) {
    return false;
  }
  const quiet = Boolean(options && options.quiet);
  state.notifications.loadingUnread = true;
  const originalText = button ? button.textContent : "";
  const wasDisabled = button ? button.disabled : false;
  if (button) {
    button.disabled = true;
    button.textContent = "读取中";
  }
  if (!state.notifications.loaded) {
    $("notification-total").textContent = "读取中";
  }
  try {
    const result = await state.bridge.apiPost("notifications/unread", {});
    applyNotificationUnread(result && result.unread);
    if (!quiet) {
      setBanner("通知未读数已刷新。", "ok");
    }
    return true;
  } catch (error) {
    showError(error);
    return false;
  } finally {
    state.notifications.loadingUnread = false;
    if (button) {
      button.disabled = wasDisabled;
      button.textContent = originalText;
    }
    if (!state.notifications.loaded) {
      updateNotificationBadges();
    }
  }
}

async function loadNotificationList(tab) {
  if (state.notifications.loadingList) {
    return;
  }
  state.notifications.loadingList = tab;
  renderNotificationList();
  try {
    const result = await state.bridge.apiPost("notifications/list", {
      tab,
      limit: NOTIFICATION_LIMIT,
    });
    const items = result && Array.isArray(result.items) ? result.items : [];
    const filtered = Math.max(0, toNumber(result && result.filtered, 0));
    state.notifications.lists[tab] = { items, filtered };
    state.notifications.activeTab = tab;
    setActiveCategory(tab);
    if (state.notifications.counts) {
      markNotificationTabRead(tab);
    }
    setBanner(
      `${NOTIFICATION_LABELS[tab] || "通知"}列表已读取，这个分区已变成已读。`,
      "info",
    );
    return true;
  } catch (error) {
    showError(error);
    return false;
  } finally {
    state.notifications.loadingList = "";
    renderNotificationList();
    if (!state.notifications.loaded && !state.notifications.loadingUnread) {
      void loadNotificationUnread(null, { quiet: true });
    }
  }
}

function maybeLoadNotificationUnread() {
  if (state.notifications.loaded || state.notifications.loadingUnread) {
    return;
  }
  if (state.notifications.loggedOut) {
    $("notification-total").textContent = "未登录";
    return;
  }
  void loadNotificationUnread(null, { quiet: true });
}

function renderActivity() {
  const data = state.activity.data || {};
  const labels = data.labels && typeof data.labels === "object" ? data.labels : {};
  const today = data.today && typeof data.today === "object" ? data.today : {};
  const week = data.week && typeof data.week === "object" ? data.week : {};
  $("today-date").textContent = data.date || "今天";

  const countsElement = $("today-counts");
  countsElement.textContent = "";
  const counts = today.counts && typeof today.counts === "object" ? today.counts : {};
  const countRows = Object.entries(counts)
    .filter(([, count]) => Number(count) > 0)
    .sort((left, right) => Number(right[1]) - Number(left[1]));
  for (const [kind, count] of countRows) {
    const chip = document.createElement("span");
    chip.className = "activity-chip";
    const label = document.createElement("span");
    label.textContent = labels[kind] || kind;
    const value = document.createElement("strong");
    value.textContent = String(count);
    chip.append(label, value);
    countsElement.appendChild(chip);
  }

  const eventsElement = $("today-events");
  eventsElement.textContent = "";
  const events = Array.isArray(today.events) ? today.events : [];
  if (events.length === 0) {
    eventsElement.appendChild(notificationEmpty("今天还没有活动记录。"));
  } else {
    for (const event of [...events].reverse()) {
      const row = document.createElement("div");
      row.className = "activity-row";
      const timestamp = Number(event.ts);
      const time = document.createElement("div");
      time.className = "activity-time";
      if (Number.isFinite(timestamp) && timestamp > 0) {
        const date = new Date(timestamp * 1000);
        time.textContent = date.toLocaleTimeString("zh-CN", {
          hour: "2-digit",
          minute: "2-digit",
          hourCycle: "h23",
        });
      }
      const body = document.createElement("div");
      body.className = "activity-body";
      const kind = document.createElement("span");
      kind.className = "activity-kind";
      kind.textContent = event.label || labels[event.kind] || event.kind || "活动";
      const summary = document.createElement("div");
      summary.className = "activity-summary";
      summary.textContent = String(event.summary || "");
      body.append(kind, summary);
      row.append(time, body);
      eventsElement.appendChild(row);
    }
  }

  const weekCount = Number(week.events_count);
  const report = String(week.report || "最近 7 天还没有活动记录。");
  const countNote = Number.isFinite(weekCount) ? `共 ${weekCount} 条 · 周报` : "周报";
  const weekNote = $("today-events").parentElement.querySelector(".weekly-head .page-note");
  if (weekNote) {
    weekNote.textContent = countNote;
  }
  $("weekly-report").textContent = report;
}

async function loadActivity() {
  if (state.activity.loading) {
    return;
  }
  state.activity.loading = true;
  try {
    const data = await state.bridge.apiGet("activity");
    state.activity.data = data || {};
    state.activity.loaded = true;
    renderActivity();
  } catch (error) {
    showError(error);
  } finally {
    state.activity.loading = false;
  }
}

function activateTab(name) {
  if (!TOP_TABS.includes(name)) {
    return;
  }
  state.activeTab = name;
  $$(".app-tab").forEach((tab) => {
    const active = tab.dataset.tab === name;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", active ? "true" : "false");
  });
  for (const tabName of TOP_TABS) {
    const panel = $(`panel-${tabName}`);
    if (panel) {
      panel.hidden = tabName !== name;
    }
  }
  if (name === "today") {
    void loadActivity();
  }
  if (name === "notifications") {
    maybeLoadNotificationUnread();
  }
  if (name === "settings") {
    ensureSettingsLoaded();
  }
}

function showSettingsGroup(name) {
  if (!SETTINGS_GROUPS.includes(name)) {
    return;
  }
  $$(".settings-tab").forEach((tab) => {
    const active = tab.dataset.settingsTab === name;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", active ? "true" : "false");
  });
  $$(".settings-group").forEach((group) => {
    group.hidden = group.dataset.settingsGroup !== name;
  });
}

function setInputValue(id, value) {
  const input = $(id);
  if (input) {
    input.value = value === null || value === undefined ? "" : String(value);
  }
}

function applySettingsForm(values) {
  const data = values && typeof values === "object" ? values : {};
  $("setting-ai-enabled").checked = Boolean(data.ai_enabled);
  const actions = new Set(Array.isArray(data.ai_actions) ? data.ai_actions : []);
  $$('[data-settings-group="ai"] .choice-chip input').forEach((input) => {
    input.checked = actions.has(input.value);
  });
  $("setting-auto-reply-enabled").checked = Boolean(data.auto_reply_enabled);
  $("setting-auto-reply-whitelist-only").checked = Boolean(
    data.auto_reply_whitelist_only,
  );
  setInputValue("setting-auto-reply-daily-limit", data.auto_reply_daily_limit);
  setInputValue("setting-auto-reply-max-chars", data.auto_reply_max_chars);
  setInputValue("setting-automation-poll-seconds", data.automation_poll_seconds);
  $("setting-automation-process-existing").checked = Boolean(
    data.automation_process_existing,
  );
  setInputValue("setting-auto-reply-prompt", data.auto_reply_prompt);
  $("setting-owner-notify-enabled").checked = Boolean(
    data.owner_notify_enabled,
  );
  setInputValue("setting-owner-notify-target", data.owner_notify_target);
  const notifyTabs = new Set(
    Array.isArray(data.owner_notify_tabs) ? data.owner_notify_tabs : [],
  );
  $$(".owner-tab-input").forEach((input) => {
    input.checked = notifyTabs.has(input.value);
  });
  $("setting-write-confirm-enabled").checked = Boolean(
    data.write_confirm_enabled,
  );
  setInputValue("setting-user-whitelist", data.user_whitelist);
  setInputValue("setting-user-blacklist", data.user_blacklist);
  setInputValue(
    "setting-publish-visibility",
    data.publish_default_visibility || "公开可见",
  );
  $("setting-publish-original").checked = Boolean(
    data.publish_default_is_original,
  );
  $("setting-publish-ai").checked = Boolean(
    data.publish_default_is_ai_generated,
  );
  setInputValue("setting-publish-products", data.publish_default_products);
  $("setting-activity-enabled").checked = Boolean(data.activity_enabled);
  setInputValue("setting-activity-retention", data.activity_retention_days);
  $("setting-weekly-report-enabled").checked = Boolean(
    data.weekly_report_enabled,
  );
  setInputValue("setting-weekly-report-weekday", data.weekly_report_weekday || 7);
  setInputValue("setting-weekly-report-hour", data.weekly_report_hour);
  $("setting-nurture-enabled").checked = Boolean(data.nurture_enabled);
  $("setting-nurture-auto").checked = Boolean(data.nurture_auto);
  setInputValue("setting-nurture-interval", data.nurture_interval);
  setInputValue("setting-nurture-rounds", data.nurture_rounds);
  setInputValue("setting-nurture-wait", data.nurture_wait);
  const likePercent = Number(data.nurture_like_prob);
  const collectPercent = Number(data.nurture_collect_prob);
  setInputValue(
    "setting-nurture-like",
    Number.isFinite(likePercent) ? Number((likePercent * 100).toFixed(1)) : "",
  );
  setInputValue(
    "setting-nurture-collect",
    Number.isFinite(collectPercent)
      ? Number((collectPercent * 100).toFixed(1))
      : "",
  );
  setInputValue("setting-service-url", data.service_url);
  setInputValue("setting-request-timeout", data.request_timeout);
  setInputValue("setting-publish-timeout", data.publish_timeout);
  setInputValue("setting-video-path", data.video_service_data_dir);
  const tokenInput = $("setting-service-token");
  tokenInput.value = "";
  tokenInput.placeholder = data.service_token_configured
    ? "已配置，留空不修改"
    : "未配置，填写后保存";
}

async function loadSettings() {
  if (state.settings.loading) {
    return;
  }
  state.settings.loading = true;
  setDisabled($("settings-save"), true);
  setDisabled($("settings-cancel"), true);
  try {
    const response = await state.bridge.apiGet("settings");
    const values = response && response.settings ? response.settings : response;
    if (!values || typeof values !== "object") {
      throw new Error("设置返回格式不对。");
    }
    state.settings.values = values;
    state.settings.loaded = true;
    applySettingsForm(values);
  } catch (error) {
    showError(error);
  } finally {
    state.settings.loading = false;
    if (state.settings.loaded) {
      setDisabled($("settings-save"), false);
      setDisabled($("settings-cancel"), false);
    }
  }
}

function ensureSettingsLoaded() {
  if (!state.settings.loaded && !state.settings.loading) {
    void loadSettings();
  }
}

function readInputText(id, label, options = {}) {
  const text = String($(id).value || "").trim();
  if (options.required && !text) {
    throw new Error(`${label}不能为空。`);
  }
  return text;
}

function readInputNumber(id, label, options = {}) {
  const raw = String($(id).value || "").trim();
  if (!raw) {
    throw new Error(`${label}不能为空。`);
  }
  const number = Number(raw);
  if (!Number.isFinite(number)) {
    throw new Error(`${label}必须是数字。`);
  }
  if (options.integer && !Number.isInteger(number)) {
    throw new Error(`${label}必须是整数。`);
  }
  if (options.minimum !== undefined && number < options.minimum) {
    throw new Error(`${label}不能小于 ${options.minimum}。`);
  }
  if (options.maximum !== undefined && number > options.maximum) {
    throw new Error(`${label}不能大于 ${options.maximum}。`);
  }
  return number;
}

function collectSettingsForm() {
  if (!state.settings.loaded) {
    throw new Error("设置还没读取完，稍等一下。");
  }
  const serviceUrl = readInputText("setting-service-url", "服务地址", {
    required: true,
  });
  let parsedUrl;
  try {
    parsedUrl = new URL(serviceUrl);
  } catch (error) {
    throw new Error("服务地址要以 http:// 或 https:// 开头，并包含主机名。");
  }
  if (!["http:", "https:"].includes(parsedUrl.protocol)) {
    throw new Error("服务地址要以 http:// 或 https:// 开头。");
  }

  const payload = {
    ai_enabled: $("setting-ai-enabled").checked,
    ai_actions: $$('[data-settings-group="ai"] .choice-chip input')
      .filter((input) => input.checked)
      .map((input) => input.value),
    automation_poll_seconds: readInputNumber(
      "setting-automation-poll-seconds",
      "自动检查间隔",
      { minimum: 60, maximum: 3600, integer: true },
    ),
    automation_process_existing: $("setting-automation-process-existing").checked,
    auto_reply_enabled: $("setting-auto-reply-enabled").checked,
    auto_reply_whitelist_only: $("setting-auto-reply-whitelist-only").checked,
    auto_reply_daily_limit: readInputNumber(
      "setting-auto-reply-daily-limit",
      "每天最多自动回复",
      { minimum: 1, maximum: 200, integer: true },
    ),
    auto_reply_max_chars: readInputNumber(
      "setting-auto-reply-max-chars",
      "自动回复最多字数",
      { minimum: 10, maximum: 300, integer: true },
    ),
    auto_reply_prompt: readInputText(
      "setting-auto-reply-prompt",
      "自动回复补充提示词",
    ),
    owner_notify_enabled: $("setting-owner-notify-enabled").checked,
    owner_notify_target: readInputText(
      "setting-owner-notify-target",
      "转告目标会话",
    ),
    owner_notify_tabs: $$(".owner-tab-input")
      .filter((input) => input.checked)
      .map((input) => input.value),
    write_confirm_enabled: $("setting-write-confirm-enabled").checked,
    user_whitelist: readInputText("setting-user-whitelist", "自动回复白名单"),
    user_blacklist: readInputText("setting-user-blacklist", "自动操作黑名单"),
    publish_default_visibility: readInputText(
      "setting-publish-visibility",
      "默认可视范围",
    ),
    publish_default_is_original: $("setting-publish-original").checked,
    publish_default_is_ai_generated: $("setting-publish-ai").checked,
    publish_default_products: readInputText(
      "setting-publish-products",
      "默认带货商品关键词",
    ),
    activity_enabled: $("setting-activity-enabled").checked,
    activity_retention_days: readInputNumber(
      "setting-activity-retention",
      "活动记录保留天数",
      { minimum: 1, maximum: 365, integer: true },
    ),
    weekly_report_enabled: $("setting-weekly-report-enabled").checked,
    weekly_report_weekday: readInputNumber(
      "setting-weekly-report-weekday",
      "周报星期",
      { minimum: 1, maximum: 7, integer: true },
    ),
    weekly_report_hour: readInputNumber(
      "setting-weekly-report-hour",
      "周报发送小时",
      { minimum: 0, maximum: 23, integer: true },
    ),
    nurture_enabled: $("setting-nurture-enabled").checked,
    nurture_auto: $("setting-nurture-auto").checked,
    nurture_interval: readInputNumber("setting-nurture-interval", "养号间隔", {
      minimum: 600,
      integer: true,
    }),
    nurture_rounds: readInputNumber("setting-nurture-rounds", "每轮浏览条数", {
      minimum: 1,
      maximum: 15,
      integer: true,
    }),
    nurture_wait: readInputNumber("setting-nurture-wait", "每条等待", {
      minimum: 1,
      maximum: 120,
      integer: true,
    }),
    nurture_like_prob:
      readInputNumber("setting-nurture-like", "点赞概率", {
        minimum: 0,
        maximum: 100,
      }) / 100,
    nurture_collect_prob:
      readInputNumber("setting-nurture-collect", "收藏概率", {
        minimum: 0,
        maximum: 100,
      }) / 100,
    service_url: serviceUrl,
    request_timeout: readInputNumber("setting-request-timeout", "请求超时", {
      minimum: 5,
    }),
    publish_timeout: readInputNumber("setting-publish-timeout", "发布超时", {
      minimum: 30,
    }),
    video_service_data_dir: readInputText("setting-video-path", "视频共享路径"),
  };
  const token = String($("setting-service-token").value || "").trim();
  if (token) {
    payload.service_token = token;
  }
  return payload;
}

async function saveSettings() {
  if (state.busy) {
    setBanner("上一项操作还没结束，稍等一下。", "info");
    return;
  }
  let payload;
  try {
    payload = collectSettingsForm();
  } catch (error) {
    showError(error);
    return;
  }
  const succeeded = await runBusy($("settings-save"), "保存中", async () => {
    const result = await state.bridge.apiPost("settings", payload);
    if (!result || !result.settings) {
      throw new Error("设置保存后没有返回当前配置。");
    }
    state.settings.values = result.settings;
    state.settings.loaded = true;
    applySettingsForm(result.settings);
    setBanner(result.message || "设置已保存。", "ok");
  });
  if (succeeded) {
    await loadStatus();
  }
}

function restoreSettingsForm() {
  if (state.settings.values) {
    applySettingsForm(state.settings.values);
    setBanner("已还原到保存前的设置。", "info");
  } else {
    void loadSettings();
  }
}

function setHeaderService(service) {
  const ok = Boolean(service && service.ok);
  const status = $("header-service");
  if (status) {
    status.classList.toggle("bad", !ok);
  }
  const text = $("header-service-text");
  if (text) {
    text.textContent = ok ? "服务正常" : "服务异常";
  }
}

function render(status) {
  const data = status || {};
  const service = data.service || {};
  const login = data.login || {};
  const follow = data.follow || {};
  const nurture = data.nurture || {};
  const ai = data.ai || {};

  $("app-version").textContent = `v${data.version || "?"}`;
  setHeaderService(service);

  const loginError = String(login.error || "").trim();
  const checked = Boolean(login.checked);
  const loggedIn = Boolean(login.is_logged_in);
  const username = String(login.username || "").trim();
  const userId = String(login.user_id || "").trim();
  const followAvailable = Boolean(follow.available);
  const followLabel = followAvailable ? "关注适配器可用" : "关注适配器未启用";

  let loginTone;
  let loginText;
  let accountName;
  let headerName;
  if (loginError) {
    loginTone = "bad";
    loginText = "检查失败";
    accountName = username ? `${username}（状态待确认）` : "登录检查失败";
    headerName = username || "检查失败";
  } else if (!checked) {
    loginTone = "idle";
    loginText = "未检查";
    accountName = "还没有检查登录";
    headerName = "未检查";
  } else if (loggedIn) {
    loginTone = "ok";
    loginText = "已登录";
    accountName = username || "已登录";
    headerName = username || "已登录";
  } else {
    loginTone = "warn";
    loginText = "未登录";
    accountName = "当前未登录";
    headerName = "未登录";
  }

  updateLoginChip("account-state", "account-state-text", loginTone, loginText);
  $("account-name").textContent = accountName;
  $("header-account-name").textContent = headerName;
  const avatarText = initialOf(username || (loggedIn ? "已" : "红"));
  $("header-avatar").textContent = avatarText;
  $("profile-avatar").textContent = avatarText;
  $("follow-avatar").textContent = avatarText;
  $("follow-name").textContent = accountName;
  updateLoginChip(
    "follow-account-state",
    "follow-account-state-text",
    loginTone,
    loginText,
  );

  const servicePart = service.ok
    ? `服务 v${service.version || "?"}`
    : "服务不可用";
  const primaryParts = [];
  if (loggedIn && userId) {
    primaryParts.push(`账号 ID：${userId}`);
  }
  primaryParts.push(servicePart);
  $("account-meta-primary").textContent = primaryParts.join(" · ");

  let secondary = "";
  if (loginError) {
    secondary = `${loginError} · ${followLabel}`;
  } else if (!checked) {
    secondary = `点“检查登录”确认当前状态 · ${followLabel}`;
  } else if (loggedIn) {
    secondary = `上次检查：${formatTime(login.checked_at)} · ${followLabel}`;
  } else {
    secondary = `上次检查：${formatTime(login.checked_at)} · 当前未登录`;
  }
  $("account-meta-secondary").textContent = secondary;

  const serviceBits = [
    service.url || "未配置服务地址",
    service.version ? `v${service.version}` : "",
    service.token_configured ? "令牌已配置" : "令牌未配置",
  ].filter(Boolean);
  $("service-desc").textContent = serviceBits.join(" · ");
  const serviceSide = $("service-side");
  if (serviceSide) {
    serviceSide.classList.toggle("ok", Boolean(service.ok));
    serviceSide.classList.toggle("bad", !service.ok);
    $("service-state-text").textContent = service.ok ? "正常" : "异常";
  }

  const actions = Array.isArray(ai.actions) ? ai.actions : [];
  const actionLabels = actions.map((action) => AI_ACTION_LABELS[action] || action);
  $("ai-desc").textContent = ai.enabled
    ? actionLabels.length
      ? actionLabels.join(" / ")
      : "已开启，未允许动作"
    : "已关闭";
  $("ai-side").textContent = ai.enabled ? "开" : "关";
  $("stat-ai-actions").textContent = String(actions.length);

  const nurtureStats = nurture.stats || {};
  $("stat-nurture-rounds").textContent =
    nurture.rounds === null || nurture.rounds === undefined
      ? "--"
      : String(nurture.rounds);
  $("stat-browse-total").textContent = String(toNumber(nurtureStats.views, 0));

  const nurtureParts = [];
  if (!nurture.enabled) {
    nurtureParts.push("总开关关闭");
  } else if (nurture.auto) {
    nurtureParts.push("自动开启");
  } else {
    nurtureParts.push("自动关闭");
  }
  if (nurture.running) {
    nurtureParts.push("正在浏览");
  }
  nurtureParts.push(`每轮 ${nurture.rounds ?? "--"} 条`);
  nurtureParts.push(`间隔 ${formatInterval(nurture.interval)}`);
  nurtureParts.push(
    `累计浏览 ${toNumber(nurtureStats.views, 0)} / 赞 ${toNumber(nurtureStats.likes, 0)} / 藏 ${toNumber(nurtureStats.collects, 0)}`,
  );
  $("nurture-desc").textContent = nurtureParts.join(" · ");

  const nurtureButton = $("nurture-button");
  nurtureButton.disabled = Boolean(nurture.running) || !nurture.enabled;
  nurtureButton.textContent = nurture.running ? "浏览中" : "立即浏览一次";
  nurtureButton.title = !nurture.enabled
    ? "养号总开关已关闭"
    : nurture.running
      ? "正在浏览养号"
      : "";

  const notes = [];
  if (!service.ok) {
    notes.push(`服务：${service.error || "连接失败"}`);
  }
  if (!nurture.enabled) {
    notes.push("养号总开关已关闭。");
  } else if (nurture.running) {
    notes.push("正在浏览推荐流。");
  } else if (nurture.auto && nurture.next_at) {
    notes.push(`下次自动浏览：${formatTime(nurture.next_at)}`);
  } else if (!nurture.auto) {
    notes.push("自动养号未开启，可以手动浏览。");
  }
  if (nurture.last_result) {
    notes.push(`最近一次：${nurture.last_result}`);
  } else if (nurture.last_error) {
    notes.push(`上次错误：${nurture.last_error}`);
  }
  $("overview-note").textContent = notes.join(" · ");

  $("follow-page-note").textContent = followAvailable ? "适配器已加载" : "未启用";
  const followInput = $("follow-input");
  const followButton = $("follow-button");
  followInput.disabled = !followAvailable;
  followButton.disabled = !followAvailable;
  followInput.placeholder = followAvailable
    ? "小红书用户主页链接或用户 ID"
    : "先在平台配置里启用“小红书私信”";
  $("follow-hint").textContent = followAvailable
    ? "关注复用“小红书私信”平台适配器的同号浏览器；它要处于启用并已登录。"
    : "还没有加载“小红书私信”平台适配器；启用后关注才能用。";

  if (checked && !loggedIn) {
    state.notifications.loggedOut = true;
    resetNotifications();
  } else {
    state.notifications.loggedOut = false;
    updateNotificationBadges();
  }
}

async function loadStatus() {
  if (!state.bridge || state.loadingStatus) {
    return;
  }
  state.loadingStatus = true;
  try {
    const data = await state.bridge.apiGet("status");
    state.status = data || {};
    render(state.status);
  } catch (error) {
    showError(error);
  } finally {
    state.loadingStatus = false;
    scheduleNextPoll();
  }
}

function scheduleNextPoll() {
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  const nurture = state.status && state.status.nurture;
  const delay = nurture && nurture.running ? 5000 : 20000;
  state.pollTimer = setTimeout(async () => {
    if (document.hidden || state.busy) {
      scheduleNextPoll();
      return;
    }
    await loadStatus();
  }, delay);
}

async function waitForBridge() {
  for (let index = 0; index < 120; index += 1) {
    const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
    if (bridge) {
      return bridge;
    }
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error("没有找到 AstrBot 页面桥接接口，请从插件页面打开。");
}

function bindEvents() {
  $$(".app-tab").forEach((tab) => {
    tab.addEventListener("click", () => activateTab(tab.dataset.tab));
  });

  $$(".settings-tab").forEach((tab) => {
    tab.addEventListener("click", () => showSettingsGroup(tab.dataset.settingsTab));
  });

  $("refresh-button").addEventListener("click", async () => {
    await loadStatus();
  });

  $("today-refresh").addEventListener("click", async () => {
    await loadActivity();
  });

  $("check-button").addEventListener("click", async () => {
    await checkLogin($("check-button"));
  });

  $("qr-open-button").addEventListener("click", openQrModal);
  $("qr-button").addEventListener("click", async () => {
    await requestQr($("qr-button"));
  });
  $("qr-check-button").addEventListener("click", async () => {
    await checkLogin($("qr-check-button"));
  });
  $("qr-close-button").addEventListener("click", closeQrModal);
  $("qr-modal").addEventListener("click", (event) => {
    if (event.target === $("qr-modal")) {
      closeQrModal();
    }
  });

  $("nurture-button").addEventListener("click", async () => {
    const button = $("nurture-button");
    await runBusy(button, "启动中", async () => {
      await state.bridge.apiPost("nurture/run", {});
      setBanner("已开始浏览推荐流。", "info");
    });
    await loadStatus();
  });

  $("follow-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("follow-input");
    const target = input.value.trim();
    const resultElement = $("follow-result");
    if (!target) {
      setBanner("先填小红书用户主页链接或用户 ID。", "info");
      input.focus();
      return;
    }
    if (input.disabled) {
      return;
    }
    resultElement.textContent = "";
    resultElement.classList.remove("bad");
    const button = $("follow-button");
    const succeeded = await runBusy(button, "关注中", async () => {
      const result = await state.bridge.apiPost("follow", { url: target });
      const message = result && result.message ? result.message : "关注请求已提交。";
      resultElement.textContent = message;
      const unverified = Boolean(result && result.status === "followed_unverified");
      resultElement.classList.toggle("bad", unverified);
      setBanner(message, unverified ? "info" : "ok");
      if (!unverified) {
        input.value = "";
      }
    });
    if (succeeded) {
      await loadStatus();
    }
  });

  $("notification-refresh").addEventListener("click", async () => {
    await loadNotificationUnread($("notification-refresh"));
  });

  $$(".category").forEach((button) => {
    button.addEventListener("click", async () => {
      const tab = button.dataset.category;
      if (!tab) {
        return;
      }
      if (state.notifications.loadingList) {
        return;
      }
      await loadNotificationList(tab);
    });
  });

  $("notif-list").addEventListener("click", async (event) => {
    const button = event.target.closest(".notif-action");
    if (!button) {
      return;
    }
    const commentId = String(button.dataset.commentId || "").trim();
    const action = String(button.dataset.action || "");
    if (!commentId) {
      return;
    }
    if (action === "reply") {
      openReplyModal(commentId);
    } else if (action === "like") {
      await toggleNotificationLike(commentId);
    }
  });

  $("logout-button").addEventListener("click", openLogoutModal);
  $("logout-cancel").addEventListener("click", closeLogoutModal);
  $("logout-close-button").addEventListener("click", closeLogoutModal);
  $("logout-modal").addEventListener("click", (event) => {
    if (event.target === $("logout-modal")) {
      closeLogoutModal();
    }
  });
  $("logout-confirm").addEventListener("click", async () => {
    const button = $("logout-confirm");
    const succeeded = await runBusy(button, "退出中", async () => {
      await state.bridge.apiPost("logout", {});
      clearQr();
      resetNotifications();
      setBanner("已退出小红书登录。", "ok");
    });
    if (succeeded) {
      closeLogoutModal();
    }
    await loadStatus();
  });

  $("reply-close-button").addEventListener("click", closeReplyModal);
  $("reply-cancel").addEventListener("click", closeReplyModal);
  $("reply-submit").addEventListener("click", submitReply);
  $("reply-modal").addEventListener("click", (event) => {
    if (event.target === $("reply-modal")) {
      closeReplyModal();
    }
  });
  $("reply-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void submitReply();
    }
  });

  $("settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    await saveSettings();
  });
  $("settings-cancel").addEventListener("click", restoreSettingsForm);

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") {
      return;
    }
    if (!$("reply-modal").hidden) {
      closeReplyModal();
    } else if (!$("qr-modal").hidden) {
      closeQrModal();
    } else if (!$("logout-modal").hidden) {
      closeLogoutModal();
    }
  });

  document.addEventListener("visibilitychange", async () => {
    if (!document.hidden) {
      await loadStatus();
    }
  });
}

async function init() {
  setDisabled($("settings-save"), true);
  setDisabled($("settings-cancel"), true);
  try {
    state.bridge = await waitForBridge();
    await state.bridge.ready();
  } catch (error) {
    $("app-version").textContent = "未连接";
    setBanner(error.message || "没有找到 AstrBot 页面桥接接口。", "error", false);
    return;
  }
  bindEvents();
  await loadStatus();
  void loadSettings();
}

init();
