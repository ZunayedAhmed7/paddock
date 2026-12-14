import {SessionBuilder, contentImage} from "./session-builder.mjs";

const $ = (id) => document.getElementById(id);
const all = (selector) => [...document.querySelectorAll(selector)];
const state = { me: null, catalog: null, info: null, current: null, filter: "all", running: false, busy: false };
const delays = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function message(text) {
  $("notice").hidden = false;
  $("notice").textContent = text;
  clearTimeout(message.timer);
  message.timer = setTimeout(() => { $("notice").hidden = true; }, 6500);
}

async function api(path, config = {}) {
  const headers = { ...config.headers };
  const options = { ...config, headers, cache: "no-store", signal: AbortSignal.timeout(config.timeout || 9000) };
  if (config.json !== undefined) {
    options.body = JSON.stringify(config.json);
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch("/api" + path, options);
  if (response.status === 401) {
    window.location.replace("/login");
    throw new Error("Sign in to Paddock.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const description = Array.isArray(data.detail) ? data.detail.map((item) => item.msg).join(" ") : data.detail;
    throw new Error(description || `Request failed (${response.status}).`);
  }
  return data;
}

function run(action) {
  return async (event) => {
    try { await action(event); } catch (error) { message(error.message); }
  };
}

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(text, action) {
  const element = make("button", text, "button secondary compact");
  element.type = "button";
  element.addEventListener("click", run(action));
  return element;
}

function bytes(value) {
  return value < 1024 ** 3 ? `${(value / 1024 ** 2).toFixed(1)} MiB` : `${(value / 1024 ** 3).toFixed(1)} GiB`;
}

function itemLabel(id) {
  return id.replace(/^ks_/, "").replace(/[_-]+/g, " ").replace(/\b\w/g, (value) => value.toUpperCase());
}

function liveTrack(id) {
  if (!state.catalog) return null;
  return state.catalog.tracks.find((item) => id === item.id || item.layouts.some(({id: layout}) => id === item.id + "-" + layout));
}

function renderStatus() {
  const info = state.info;
  const track = info && liveTrack(info.track);
  $("feature").dataset.circuit = track?.id || (info ? info.track : "offline");
  const layout = track?.layouts.find((item) => info.track === track.id + "-" + item.id) ||
    track?.layouts.find((item) => state.current?.track === track.id && item.id === state.current.layout) ||
    track?.layouts.find((item) => !item.id) || track?.layouts[0];
  const photo = layout && Object.hasOwn(layout, "image") ? layout.image : track?.image;
  const outline = layout && Object.hasOwn(layout, "outline") ? layout.outline : track?.outline;
  const artwork = photo || outline || "";
  if (state.liveArtwork !== artwork) {
    state.liveArtwork = artwork;
    $("feature-image").replaceChildren(...(artwork ? [contentImage(artwork, {contain:!photo})] : []));
  }
  $("feature-image").classList.toggle("has-content-art", !!artwork);
  $("live-track").textContent = info ? track?.name || itemLabel(info.track) : "Server offline";
  $("live-layout").textContent = info ? info.name : "Launch a session to start the lobby.";
  $("service-state").dataset.state = info ? "online" : "offline";
  $("service-label").textContent = info ? "Online" : "Offline";
  $("driver-count").textContent = info ? String(info.clients).padStart(2, "0") : "–";
  $("driver-cap").textContent = info ? "/ " + String(info.maxclients).padStart(2, "0") : "";
  $("driver-state").textContent = !info ? "Waiting for live data." : info.clients === 0 ? "Lobby empty." : `${info.clients} connected.`;
  $("live-facts").hidden = !info;
  if (info) {
    const type = info.sessiontypes[info.session];
    const clock = info.timeleft > 0 && (type === 1 || type === 2 || info.timed)
      ? `${Math.floor(info.timeleft / 60)}:${String(info.timeleft % 60).padStart(2, "0")} left` : "";
    const cars = info.cars.map((id) => state.catalog?.cars.find((car) => car.id === id)?.name || itemLabel(id));
    const labels = [{1:"Practice",2:"Qualifying",3:"Race"}[type] || "Session", clock,
      cars.length > 1 ? `${cars.length} car models` : cars[0],
      info.pass_required ? "Game password required" : "Open lobby"].filter(Boolean);
    $("live-facts").replaceChildren(...labels.map((text) => make("span", text)));
  }
  $("join-address").hidden = !info || !info.join_address;
  $("server-toggle").hidden = state.me?.role !== "owner";
  $("server-toggle").textContent = info ? "Stop server" : "Start server";
  $("server-toggle").disabled = state.busy || !!info?.clients;
  updatePreview();
}

async function refreshStatus() {
  try { state.info = await api("/session"); }
  catch { state.info = null; }
  renderStatus();
  window.dispatchEvent(new CustomEvent("paddock-status-updated", {detail:state.info}));
}

async function poll() {
  await refreshStatus();
  setTimeout(poll, 4000);
}

window.addEventListener("paddock-status-refresh", refreshStatus);

function options(element, entries, chosen) {
  element.replaceChildren(...entries.map(({id,name}) => new Option(name, id)));
  if (entries.some((item) => item.id === chosen)) element.value = chosen;
}

const builder = new SessionBuilder({onChange: (config) => {
  const current = state.current;
  const same = current && Object.entries(config).every(([key, value]) =>
    JSON.stringify(value) === JSON.stringify(current[key]));
  $("draft-status").textContent = same || !config.track && !config.cars.length ? "" : "Unapplied changes";
}});
function loadSetup(saved) { builder.load(saved); }
function selection() { return builder.selection(); }
function updatePreview() { builder.setStatus({busy:state.busy, occupied:!!state.info?.clients}); }

async function awaitJob(id) {
  for (let attempt = 0; attempt < 450; attempt++) {
    const job = await api("/jobs/" + id);
    if (job.state === "done") { message(job.message); return; }
    if (job.state === "failed") throw new Error(job.message);
    await delays(1000);
  }
  throw new Error("This job is still queued or running on the Dell.");
}

async function reloadPresets() {
  const presets = await api("/presets");
  state.presets = presets;
  options($("saved-presets"), [{id:"", name:"Select a setup"}, ...presets.map(({name}) => ({id:name,name}))], "");
}

function renderStorage() {
  const {used, limit, free, staged} = state.catalog.storage;
  all("[data-used]").forEach((node) => { node.textContent = bytes(used); });
  all("[data-limit]").forEach((node) => { node.textContent = "of " + bytes(limit); });
  all("[data-remaining]").forEach((node) => { node.textContent = bytes(Math.max(0, limit - used)); });
  $("disk-free").textContent = free === null ? "—" : bytes(free);
  $("disk-staged").textContent = bytes(staged);
  all(".meter").forEach((node) => {
    const percent = Math.min(used / limit * 100, 100);
    node.style.setProperty("--fill", percent + "%");
    node.setAttribute("aria-valuemax", "100");
    node.setAttribute("aria-valuenow", String(Math.round(percent)));
  });
}

function renderMods() {
  const search = $("mod-search").value.trim().toLowerCase();
  const uploads = ["cars","tracks"].flatMap((kind) => state.catalog[kind].map((item) => ({...item, kind})))
    .filter((item) => item.upload);
  const rows = uploads
    .filter((item) => (state.filter === "all" || state.filter === item.kind.slice(0,-1)) &&
        `${item.name} ${item.id} ${item.upload.uploader}`.toLowerCase().includes(search));
  $("mod-rows").replaceChildren(...rows.map((item) => {
    const card = make("article", undefined, "mod-card uploaded-mod-card");
    const media = make("div", undefined, "media-preview");
    media.append(contentImage(item.image || item.outline, {contain:!item.image && !!item.outline}));
    const content = make("div", undefined, "mod-copy");
    const facts = [bytes(item.upload.size), "Uploaded by " + item.upload.uploader];
    const heading = make("div", undefined, "mod-heading");
    if (item.badge) {
      const badge = make("img", undefined, "content-badge");
      badge.src = item.badge;
      badge.alt = "";
      badge.loading = "lazy";
      badge.onerror = () => badge.remove();
      heading.append(badge);
    }
    heading.append(make("h3", item.name));
    content.append(make("span", item.kind === "cars" ? "Car" : "Track", "mod-kind"), heading,
      make("p", facts.join(" · "), "help"));
    const actions = make("div", undefined, "mod-actions");
    const download = make("a", "Download", "button secondary compact");
    download.href = `/api/mods/${item.kind}/${encodeURIComponent(item.id)}/download`;
    download.download = item.id + ".zip";
    download.setAttribute("aria-label", "Download " + item.name);
    download.title = "Download mod as a ZIP";
    actions.append(download);
    if (state.me.role === "owner") {
      const remove = button("Remove mod", async () => {
        if (!confirm("Remove " + item.name + " from the server?")) return;
        const result = await api(`/mods/${item.kind}/${item.id}`, {method:"DELETE"});
        await awaitJob(result.job);
        await loadCatalog();
      });
      remove.setAttribute("aria-label", "Remove " + item.name);
      actions.append(remove);
    }
    card.append(media, content, actions);
    return card;
  }));
  if (!rows.length) {
    const empty = make("div", undefined, "mods-empty");
    empty.append(make("h2", uploads.length ? "No matching uploads" : "No uploaded mods yet"),
      make("p", uploads.length ? "Try another search or mod type." : "Cars and tracks uploaded by your group appear here after installation.", "help"));
    $("mod-rows").append(empty);
  }
}

async function loadCatalog() {
  const previous = state.catalog ? selection() : null;
  state.catalog = await api("/catalog");
  builder.setCatalog(state.catalog);
  loadSetup(previous || state.current || (state.info ? {
    track:liveTrack(state.info.track)?.id, cars:state.info.cars, drivers:Math.min(24,state.info.maxclients),
  } : null));
  renderStorage();
  renderMods();
}

async function loadAccounts() {
  const users = await api("/accounts");
  $("friend-list").replaceChildren(...users.map((user) => {
    const row = make("label", undefined, "friend-row");
    const box = make("input");
    box.type = "checkbox";
    box.checked = user.can_upload;
    box.disabled = user.disabled || user.role === "owner";
    box.addEventListener("change", run(async () => {
      box.disabled = true;
      const before = !box.checked;
      try { await api(`/accounts/${encodeURIComponent(user.username)}/uploads`, {method:"PUT", json:{allowed:box.checked}}); }
      catch (error) { box.checked = before; throw error; }
      finally { box.disabled = false; }
    }));
    row.append(make("strong", user.username), make("span", user.disabled ? "Disabled" : "Upload access"), box);
    return row;
  }));
}

async function showUploads() {
  const transfers = await api("/uploads");
  state.transfers = transfers;
  $("pending-uploads").replaceChildren(...transfers.map((transfer) => {
    const row = make("div", undefined, "friend-row");
    row.append(make("span", `${transfer.filename} · ${Math.round(transfer.offset / transfer.total * 100)}%`));
    if (transfer.state === "uploading") {
      row.append(button("Cancel transfer", async () => {
        await api("/uploads/" + transfer.id, {method:"DELETE"});
        await showUploads();
        await loadCatalog();
      }));
    } else if (transfer.job) {
      row.append(button("Check import", async () => {
        await awaitJob(transfer.job);
        await showUploads();
        await loadCatalog();
      }));
    }
    return row;
  }));
}

async function transfer(file) {
  const localKey = "paddock-upload:" + file.name + ":" + file.size + ":" + file.lastModified;
  const local = localStorage.getItem(localKey);
  const previous = state.transfers?.find((item) => item.id === local || item.filename === file.name && item.total === file.size);
  let upload = previous && await api("/uploads/" + previous.id);
  if (!upload) {
    upload = await api("/uploads", {method:"POST", json:{
      filename:file.name, total:file.size, replace: $("replace-upload").checked,
    }});
    localStorage.setItem(localKey, upload.id);
  }
  if (upload.job) {
    await awaitJob(upload.job);
  } else {
    while (upload.offset < file.size) {
      const end = Math.min(file.size, upload.offset + (upload.chunk_bytes || 50_000_000));
      const next = await api(`/uploads/${upload.id}/chunk/${upload.offset}`, {
        method:"PUT", headers:{"Content-Type":"application/octet-stream"},
        body:file.slice(upload.offset,end), timeout:180000,
      });
      upload.offset = next.offset;
      $("upload-progress").value = upload.offset / file.size * 100;
      $("progress-status").textContent = `${Math.floor($("upload-progress").value)}% uploaded`;
    }
    $("progress-status").textContent = "Checking and installing mod…";
    const queued = await api(`/uploads/${upload.id}/finish`, {method:"POST"});
    await awaitJob(queued.job);
  }
  localStorage.removeItem(localKey);
}

function navigate() {
  const route = location.hash.slice(1);
  const active = route === "mods" || route === "admin" && state.me?.role === "owner" ? route : "race";
  all("[data-page]").forEach((section) => { section.hidden = section.id !== active; });
  all("nav a").forEach((link) => {
    if (link.hash === "#" + active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (active === "admin") loadAccounts().catch((error) => message(error.message));
  if (active === "mods") showUploads().catch((error) => message(error.message));
}

$("join-address").onclick = () => {
  $("join-details").textContent = "Add this address in Content Manager Online. " + state.info.join_address;
  $("join-details").hidden = false;
};
$("server-toggle").onclick = run(async () => {
  state.busy = true;
  renderStatus();
  try {
    const {job} = await api(`/game/${state.info ? "stop" : "start"}`, {method:"POST"});
    await awaitJob(job);
  } finally {
    state.busy = false;
    await refreshStatus();
  }
});
$("build-form").addEventListener("submit", run(async (event) => {
  event.preventDefault();
  if (state.busy || !builder.validate(true)) return;
  state.busy = true;
  renderStatus();
  try {
    const settings = selection();
    const {job} = await api("/sessions", {method:"POST",json:settings});
    await awaitJob(job);
    state.current = settings;
  } finally {
    state.busy = false;
    await refreshStatus();
  }
}));
$("reset-draft").onclick = () => loadSetup(state.current);
$("save-preset").onclick = run(async () => {
  if (builder.firstIssue()) { builder.validate(true); return; }
  await api("/presets", {method:"PUT",json:{name:$("preset-name").value,settings:selection()}});
  await reloadPresets();
  message("Setup saved.");
});
$("load-preset").onclick = () => {
  const preset = state.presets?.find(({name}) => name === $("saved-presets").value);
  if (preset) loadSetup(preset.settings);
};
$("delete-preset").onclick = run(async () => {
  if ($("saved-presets").value) {
    await api("/presets/" + encodeURIComponent($("saved-presets").value), {method:"DELETE"});
    await reloadPresets();
  }
});
all("[data-lineup]").forEach((item) => { item.onclick = () => {
  if (!state.catalog) return;
  const set = {
    gt3: ["bmw_z4_gt3","mercedes_sls_gt3","mclaren_mp412c_gt3"],
    cup: ["ks_mazda_mx5_cup"], drift: ["bmw_m3_e30_drift","bmw_z4_drift"], clear: [],
  }[item.dataset.lineup];
  const chosen = state.catalog.cars.filter((car) => set.includes(car.id)).map((car) => car.id);
  if (!chosen.length && set.length) message("No cars from that lineup are installed.");
  else builder.setCars(chosen);
  updatePreview();
}; });
all("[data-filter]").forEach((item) => { item.onclick = () => {
  state.filter = item.dataset.filter;
  all("[data-filter]").forEach((other) => other.setAttribute("aria-pressed", String(other === item)));
  renderMods();
}; });
$("mod-search").oninput = renderMods;
$("open-upload").onclick = run(async () => { await showUploads(); $("upload-dialog").showModal(); });
$("close-upload").onclick = () => $("upload-dialog").close();
$("upload-form").addEventListener("submit", run(async (event) => {
  event.preventDefault();
  const file = $("mod-file").files[0];
  if (!file || !file.name.toLowerCase().endsWith(".zip")) throw new Error("Select a ZIP file.");
  $("start-upload").disabled = true;
  $("progress-status").textContent = "Opening transfer…";
  try {
    await transfer(file);
    $("upload-dialog").close();
    await showUploads();
    await loadCatalog();
  } catch (error) {
    $("progress-status").textContent = "Transfer paused. Retry with the same file to resume.";
    throw error;
  } finally { $("start-upload").disabled = false; }
}));
window.addEventListener("hashchange", navigate);

(async () => {
  try {
    state.me = await api("/me");
    $("admin-nav").hidden = state.me.role !== "owner";
    $("replace-row").hidden = state.me.role !== "owner";
    $("open-upload").hidden = !state.me.can_upload;
    $("upload-permission").hidden = state.me.can_upload;
    const [config, info] = await Promise.all([api("/configuration"),api("/session").catch(() => null)]);
    state.current = config.selection;
    state.info = info;
    await Promise.all([loadCatalog(),reloadPresets()]);
    navigate();
    poll();
  } catch (error) { message(error.message); }
})();
