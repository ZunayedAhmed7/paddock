"use strict";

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
  $("feature-image").replaceChildren();
  if (track?.image && track.id !== "monza") {
    const image = make("img");
    image.src = track.image;
    image.alt = "";
    $("feature-image").append(image);
  }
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

async function poll() {
  try { state.info = await api("/session"); }
  catch { state.info = null; }
  renderStatus();
  setTimeout(poll, 4000);
}

function options(element, entries, chosen) {
  element.replaceChildren(...entries.map(({id,name}) => new Option(name, id)));
  if (entries.some((item) => item.id === chosen)) element.value = chosen;
}

const fields = {
  drivers:"driver-slots", practice:"practice-minutes", qualifying:"qualify-minutes", laps:"race-laps",
  grid_wait:"grid-wait", time_rate:"time-rate", air:"air-temperature", road:"road-temperature",
  wind:"wind-speed", grip:"track-grip", abs:"abs-mode", tc:"tc-mode", damage:"damage-rate",
  fuel:"fuel-rate", wear:"tyre-rate",
};
const toggles = { stability:"stability", clutch:"auto-clutch", blankets:"tyre-blankets" };
const defaults = {
  drivers:3, practice:30, qualifying:8, laps:5, grid_wait:45, time_rate:1, air:24, road:31,
  wind:5, grip:100, abs:1, tc:1, damage:50, fuel:100, wear:100,
  stability:false, clutch:true, blankets:true, mode:"practice", engine:"base", clock:"17:15", weather:"clear", layout:"",
};

function selectedCars() { return all("#car-options input:checked").map((field) => field.value); }

function setCars(ids) {
  $("car-options").replaceChildren(...state.catalog.cars.map((car) => {
    const choice = make("label");
    const field = make("input");
    field.type = "checkbox";
    field.value = car.id;
    field.checked = ids.includes(car.id);
    choice.append(field, make("span", car.name));
    return choice;
  }));
}

function setLayouts(chosen) {
  const track = state.catalog.tracks.find((item) => item.id === $("track-select").value);
  options($("layout-select"), track?.layouts || [], chosen);
}

function setWeather(chosen) {
  const profiles = state.catalog.weather_profiles;
  $("weather-engine").options[0].disabled = profiles.length === 0;
  if ($("weather-engine").value === "sol" && !profiles.length) $("weather-engine").value = "base";
  const isSol = $("weather-engine").value === "sol";
  options($("conditions"), isSol ? profiles : state.catalog.weather, chosen);
  $("weather-note").textContent = isSol ? "Drivers need the compatible CSP and Sol setup used by this profile." :
    profiles.length ? "Base-game clock runs from 08:00 to 18:00." :
    "Sol presets appear here after the owner imports one from Content Manager.";
}

function loadSetup(saved) {
  const data = {...defaults, ...saved};
  options($("track-select"), state.catalog.tracks, data.track);
  setLayouts(data.layout);
  setCars(data.cars || state.catalog.cars.slice(0, 1).map((car) => car.id));
  Object.entries(fields).forEach(([key, id]) => { $(id).value = data[key]; });
  Object.entries(toggles).forEach(([key, id]) => { $(id).checked = data[key]; });
  $("session-format").value = data.mode;
  $("weather-engine").value = data.engine;
  $("start-time").value = data.clock;
  setWeather(data.weather);
  updatePreview();
}

function selection() {
  return {
    ...Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, Number($(id).value)])),
    ...Object.fromEntries(Object.entries(toggles).map(([key, id]) => [key, $(id).checked])),
    track: $("track-select").value, layout: $("layout-select").value, cars: selectedCars(),
    clock: $("start-time").value, weather: $("conditions").value, engine: $("weather-engine").value,
    mode: $("session-format").value,
  };
}

function updatePreview() {
  if (!state.catalog) return;
  const config = selection();
  const track = state.catalog.tracks.find((item) => item.id === config.track);
  const layout = track?.layouts.find((item) => item.id === config.layout);
  $("brief-track").textContent = track?.name || "Install a track";
  $("car-count").textContent = `${config.cars.length} selected`;
  const preview = $("build-track-preview");
  preview.replaceChildren();
  if (track?.image) {
    const image = make("img");
    image.src = track.image;
    image.alt = "";
    preview.append(image);
  }
  $("brief-facts").replaceChildren(...[
    ["Layout", layout?.name || "—"], ["Grid", `${config.drivers} drivers`],
    ["Session", config.mode === "race" ? `${config.laps} laps` : `${config.practice} min`],
    ["Time", config.clock || "—"],
  ].map(([name,value]) => {
    const row = make("div");
    row.append(make("dt", name), make("dd", value));
    return row;
  }));
  all("[data-race-setting]").forEach((field) => { field.hidden = config.mode !== "race"; });
  all("[data-clock]").forEach((item) => { item.disabled = item.dataset.clock > "18:00" && config.engine === "base"; });
  const room = layout?.pitboxes;
  $("driver-slots").max = Math.min(room || 24, 24);
  const blocked = state.info?.clients ? "Wait until the lobby is empty." :
    !config.cars.length || !track ? "Choose at least one car and a track." :
    config.cars.length > config.drivers ? "Set at least one slot per car model." :
    room && config.drivers > room ? `This layout has ${room} pits.` :
    config.engine === "base" && (config.clock < "08:00" || config.clock > "18:00") ? "Choose a time from 08:00 to 18:00." :
    config.mode === "practice" && !config.practice ? "Set a practice duration." : "";
  $("build-decision").textContent = blocked;
  $("launch-session").disabled = !!blocked || state.busy;
}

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
  const rows = ["cars","tracks"].flatMap((kind) => state.catalog[kind].map((item) => ({...item, kind})))
    .filter((item) => (state.filter === "all" || state.filter === item.kind.slice(0,-1)) &&
        `${item.name} ${item.id}`.toLowerCase().includes(search));
  $("mod-rows").replaceChildren(...rows.map((item) => {
    const card = make("article", undefined, "mod-card");
    const media = make("div", undefined, "media-preview");
    if (item.image) {
      const image = make("img");
      image.loading = "lazy";
      image.src = item.image;
      image.alt = item.name + " preview";
      media.append(image);
    } else media.append(make("span", "Preview unavailable", "media-empty"));
    const content = make("div", undefined, "box");
    const facts = [item.kind === "cars" ? "Car" : "Track", item.upload ? bytes(item.upload.size) : "Bundled content"];
    if (item.upload) facts.push("Uploaded by " + item.upload.uploader);
    content.append(make("h3", item.name), make("p", facts.join(" · "), "help"));
    if (item.upload && state.me.role === "owner") {
      content.append(button("Remove mod", async () => {
        if (!confirm("Remove " + item.name + " from the server?")) return;
        const result = await api(`/mods/${item.kind}/${item.id}`, {method:"DELETE"});
        await awaitJob(result.job);
        await loadCatalog();
      }));
    }
    card.append(media, content);
    return card;
  }));
  if (!rows.length) $("mod-rows").append(make("p", "No matching cars or tracks.", "help"));
}

async function loadCatalog() {
  const previous = state.catalog ? selection() : null;
  state.catalog = await api("/catalog");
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

$("build").onclick = () => $("build-title").focus();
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
    renderStatus();
  }
});
$("build-form").addEventListener("submit", run(async (event) => {
  event.preventDefault();
  if (state.busy || $("launch-session").disabled) return;
  state.busy = true;
  renderStatus();
  try {
    const settings = selection();
    const {job} = await api("/sessions", {method:"POST",json:settings});
    await awaitJob(job);
    state.current = settings;
  } finally {
    state.busy = false;
    renderStatus();
  }
}));
$("build-form").addEventListener("input", (event) => {
  if (event.target.id === "track-select") setLayouts();
  if (event.target.id === "weather-engine") setWeather();
  updatePreview();
});
$("reset-draft").onclick = () => loadSetup(state.current);
$("save-preset").onclick = run(async () => {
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
const selectTab = (activeTab) => {
  for (const control of all("[data-build-tab]")) {
    const active = activeTab === control.dataset.buildTab;
    control.setAttribute("aria-selected", String(active));
    control.tabIndex = active ? 0 : -1;
    $("panel-" + control.dataset.buildTab).hidden = !active;
  }
};
const tabs = all("[data-build-tab]");
selectTab("grid");
tabs.forEach((tab, index) => {
  tab.onclick = () => selectTab(tab.dataset.buildTab);
  tab.onkeydown = (event) => {
    if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
    event.preventDefault();
    const offset = event.key === "ArrowRight" ? 1 : -1;
    const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 :
      (index + offset + tabs.length) % tabs.length;
    selectTab(tabs[next].dataset.buildTab);
    tabs[next].focus();
  };
});
all("[data-clock]").forEach((item) => { item.onclick = () => { $("start-time").value = item.dataset.clock; updatePreview(); }; });
all("[data-lineup]").forEach((item) => { item.onclick = () => {
  const set = {
    gt3: ["bmw_z4_gt3","mercedes_sls_gt3","mclaren_mp412c_gt3"],
    cup: ["ks_mazda_mx5_cup"], drift: ["bmw_m3_e30_drift","bmw_z4_drift"], clear: [],
  }[item.dataset.lineup];
  const chosen = state.catalog.cars.filter((car) => set.includes(car.id)).map((car) => car.id);
  if (!chosen.length && set.length) message("No cars from that lineup are installed.");
  else setCars(chosen);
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
