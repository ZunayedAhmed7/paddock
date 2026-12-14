import {DEFAULT_SLOTS, MAX_MODELS, MAX_SLOTS, fitSlots, legacySlots, slotCapacity} from "./session-slots.mjs";

const $ = (id) => document.getElementById(id);
const all = (selector) => [...document.querySelectorAll(selector)];
const fields = {
  qualifying:"qualify-minutes", laps:"race-laps", grid_wait:"grid-wait", time_rate:"time-rate",
  air:"air-temperature", road:"road-temperature", wind:"wind-speed", grip:"track-grip",
  abs:"abs-mode", tc:"tc-mode", damage:"damage-rate", fuel:"fuel-rate", wear:"tyre-rate",
};
const toggles = {stability:"stability", clutch:"auto-clutch", blankets:"tyre-blankets"};
const defaults = {
  practice:180, qualifying:8, laps:5, grid_wait:45, time_rate:1, air:24, road:31,
  wind:5, grip:100, abs:1, tc:1, damage:50, fuel:100, wear:100,
  stability:false, clutch:true, blankets:true, mode:"practice", engine:"base", clock:"17:15", weather:"clear",
};

function make(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function options(field, entries, chosen, placeholder) {
  field.replaceChildren(...(placeholder ? [new Option(placeholder, "")] : []),
    ...entries.map(({id, name}) => new Option(name, id)));
  if (chosen !== undefined) field.value = chosen;
}
function action(text, label, callback) {
  const node = make("button", text, "button secondary compact");
  node.type = "button";
  node.setAttribute("aria-label", label);
  node.onclick = callback;
  return node;
}

export function contentImage(src, {contain = false, eager = false} = {}) {
  const frame = make("span", undefined, "content-image" + (contain ? " is-outline" : ""));
  const fallback = make("span", "Preview unavailable", "image-fallback");
  frame.append(fallback);
  if (src) {
    const image = make("img");
    image.src = src;
    image.alt = "";
    image.loading = eager ? "eager" : "lazy";
    image.decoding = "async";
    fallback.hidden = true;
    image.onerror = () => { image.hidden = true; fallback.hidden = false; };
    frame.append(image);
  }
  return frame;
}

function badge(src) {
  const image = make("img", undefined, "content-badge");
  image.src = src;
  image.alt = "";
  image.loading = "lazy";
  image.onerror = () => image.remove();
  return image;
}

export class SessionBuilder {
  constructor({onChange = () => {}, previewRenderer = null} = {}) {
    this.catalog = {cars:[], tracks:[], weather:[], weather_profiles:[]};
    this.cars = [];
    this.slots = {};
    this.mode = "practice";
    this.status = {busy:false, occupied:false, allowed:true};
    this.onChange = onChange;
    this.previewRenderer = previewRenderer;
    all("[data-session-mode]").forEach((control) => {
      control.onclick = () => { this.mode = control.dataset.sessionMode; this.update(); };
    });
    $("car-search").addEventListener("input", () => this.renderPicker());
    $("car-brand").addEventListener("change", () => this.renderPicker());
    $("car-search").addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
    $("open-car-picker").onclick = () => {
      this.renderPicker();
      $("car-picker-dialog").showModal();
      $("car-search").focus();
    };
    for (const id of ["close-car-picker", "car-picker-done"]) $(id).onclick = () => $("car-picker-dialog").close();
    $("car-picker-dialog").addEventListener("close", () => $("open-car-picker").focus());
    $("car-picker-dialog").addEventListener("keydown", (event) => {
      if (event.key === "Escape") { event.preventDefault(); $("car-picker-dialog").close(); }
    });
    $("build-form").addEventListener("input", (event) => {
      const field = event.target;
      if (field.dataset.slotCar) this.slots[field.dataset.slotCar] = field.valueAsNumber;
      if (field.id === "track-select") { this.setLayouts(); this.fit(); this.renderPicker(); }
      if (field.id === "layout-select") { this.fit(); this.renderPicker(); }
      if (field.id === "weather-engine") this.setWeather();
      this.update();
    });
    $("build-form").addEventListener("change", (event) => {
      if (event.target.dataset.slotCar) { this.fit(event.target.dataset.slotCar); this.update(); }
    });
    $("review-setup").onclick = () => this.validate(true);
    all("[data-clock]").forEach((control) => {
      control.onclick = () => { $("start-time").value = control.dataset.clock; this.update(); };
    });
  }

  setCatalog(catalog) {
    this.catalog = catalog;
    options($("track-select"), catalog.tracks, "", catalog.tracks.length ? "Choose a track" : "No tracks installed");
    const chosen = $("car-brand").value;
    const brands = new Map(catalog.cars.filter((car) => car.brand).map((car) => [car.brand.toLowerCase(), car.brand]));
    options($("car-brand"), [...brands].sort((a, b) => a[1].localeCompare(b[1])).map(([id, name]) => ({id, name})), chosen, "All brands");
    if (!$("car-brand").value) $("car-brand").value = "";
  }

  track() { return this.catalog.tracks.find(({id}) => id === $("track-select").value); }
  layout() { return this.track()?.layouts.find(({id}) => id === $("layout-select").value); }
  capacity() { return slotCapacity(this.layout()?.pitboxes); }
  carName(id) { return this.catalog.cars.find((car) => car.id === id)?.name || id + " (unavailable)"; }

  setLayouts(chosen) {
    const layouts = this.track()?.layouts || [];
    options($("layout-select"), layouts, chosen);
    if (chosen !== undefined && !layouts.some(({id}) => id === chosen)) {
      $("layout-select").append(new Option("Unavailable layout", chosen));
      $("layout-select").value = chosen;
    }
    $("layout-field").hidden = layouts.length < 2 && (chosen === undefined || layouts.some(({id}) => id === chosen));
  }

  setWeather(chosen) {
    const profiles = this.catalog.weather_profiles || [];
    $("weather-engine").options[0].disabled = profiles.length === 0;
    if ($("weather-engine").value === "sol" && !profiles.length) $("weather-engine").value = "base";
    const sol = $("weather-engine").value === "sol";
    options($("conditions"), sol ? profiles : this.catalog.weather, chosen);
    if (!$("conditions").value && $("conditions").options.length) $("conditions").selectedIndex = 0;
    $("start-time").min = sol ? "" : "08:00";
    $("start-time").max = sol ? "" : "18:00";
    $("weather-note").textContent = sol ? "Drivers need the compatible CSP and Sol setup used by this profile." :
      "Base-game time runs from 08:00 to 18:00. Sol presets are available after the owner imports one.";
    all("[data-clock]").forEach((control) => { control.disabled = !sol && control.dataset.clock > "18:00"; });
  }

  load(saved) {
    const data = {...defaults, ...saved};
    this.mode = data.mode;
    this.cars = [...(data.cars || [])];
    this.slots = data.car_slots ? {...data.car_slots} : legacySlots(this.cars, data.drivers ?? this.cars.length * DEFAULT_SLOTS);
    $("track-select").value = data.track || "";
    this.setLayouts(saved?.layout);
    Object.entries(fields).forEach(([key, id]) => {
      const field = $(id);
      if (field.tagName === "SELECT" && ![...field.options].some(({value}) => value === String(data[key]))) {
        field.append(new Option(String(data[key]), String(data[key])));
      }
      field.value = data[key];
    });
    Object.entries(toggles).forEach(([key, id]) => { $(id).checked = data[key]; });
    $("practice-minutes").value = this.mode === "practice" ? data.practice : defaults.practice;
    $("race-practice-minutes").value = this.mode === "race" ? data.practice : 30;
    $("weather-engine").value = data.engine;
    $("start-time").value = data.clock;
    this.setWeather(data.weather);
    this.fit();
    this.renderSelected();
    this.renderPicker();
    this.update();
  }

  selection() {
    return {
      ...Object.fromEntries(Object.entries(fields).map(([key, id]) => {
        const field = $(id);
        const inactiveInvalid = this.mode === "practice" && field.closest("#race-options") && !field.validity.valid;
        return [key, inactiveInvalid ? defaults[key] : Number(field.value)];
      })),
      ...Object.fromEntries(Object.entries(toggles).map(([key, id]) => [key, $(id).checked])),
      track:$("track-select").value, layout:$("layout-select").value, cars:[...this.cars], car_slots:{...this.slots},
      mode:this.mode, practice:Number($(this.mode === "practice" ? "practice-minutes" : "race-practice-minutes").value),
      engine:$("weather-engine").value, weather:$("conditions").value, clock:$("start-time").value,
    };
  }

  fit(edited = null) {
    try {
      const {slots, adjustments} = fitSlots(this.cars, this.slots, this.capacity(), edited);
      this.slots = slots;
      all("[data-slot-car]").forEach((field) => { field.value = slots[field.dataset.slotCar]; });
      $("slot-adjustments").hidden = adjustments.length === 0;
      $("slot-adjustments").textContent = "Adjusted to fit " + this.capacity() + " slots: " +
        adjustments.map(({car, before, after}) => `${this.carName(car)} ${before} → ${after}`).join("; ") + ".";
    } catch {
      // Keep incomplete edits and impossible lineups visible for validation.
      $("slot-adjustments").hidden = true;
    }
  }

  setCars(cars) {
    if (cars.length > Math.min(MAX_MODELS, this.capacity())) {
      $("car-picker-note").textContent = `Choose at most ${Math.min(MAX_MODELS, this.capacity())} car models for this layout.`;
      return;
    }
    this.slots = Object.fromEntries(cars.map((car) => [car, Object.hasOwn(this.slots, car) ? this.slots[car] : DEFAULT_SLOTS]));
    this.cars = [...cars];
    this.fit();
    this.renderSelected();
    this.renderPicker();
    this.update();
  }

  renderPicker() {
    const query = $("car-search").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const brand = $("car-brand").value;
    const focus = document.activeElement?.dataset.carChoice;
    const matches = this.catalog.cars.filter((car) => {
      const text = [car.name, car.id, car.brand, ...(car.tags || [])].join(" ").toLowerCase();
      return (!brand || car.brand?.toLowerCase() === brand) && query.every((part) => text.includes(part));
    });
    $("car-options").replaceChildren(...matches.map((car, index) => {
      const selected = this.cars.includes(car.id);
      const choice = action("", selected ? `Remove ${car.name} from lineup` : `Add ${car.name}`, () => {
        this.setCars(selected ? this.cars.filter((id) => id !== car.id) : [...this.cars, car.id]);
      });
      choice.className = "car-choice";
      choice.dataset.carChoice = car.id;
      choice.setAttribute("aria-pressed", String(selected));
      choice.disabled = !selected && (!this.track() || this.cars.length >= Math.min(MAX_MODELS, this.capacity()));
      const copy = make("span", undefined, "car-choice-copy");
      const brandLine = make("span", undefined, "car-brand-line");
      if (car.badge) brandLine.append(badge(car.badge));
      brandLine.append(make("span", car.brand || "Installed car"));
      copy.append(brandLine, make("span", car.name, "car-choice-name"),
        make("span", selected ? `✓ In lineup · ${this.slots[car.id]} slots` : "+ Add to lineup", "car-choice-state"));
      choice.append(contentImage(car.image, {eager:index < 9}), copy);
      return choice;
    }));
    if (focus) [...$("car-options").children].find((node) => node.dataset.carChoice === focus)?.focus({preventScroll:true});
    if (!matches.length) $("car-options").append(make("p", this.catalog.cars.length ? "No cars match your search or brand." : "No cars installed.", "help"));
    $("car-picker-results").textContent = `${matches.length} ${matches.length === 1 ? "car" : "cars"} · ${this.cars.length} in your lineup`;
    $("car-search").disabled = !this.track();
    all("[data-lineup]").forEach((control) => { control.disabled = !this.track() && control.dataset.lineup !== "clear"; });
    $("car-picker-note").textContent = !this.track() ? "Choose a track before adding cars." :
      this.cars.length >= Math.min(MAX_MODELS, this.capacity()) ? "Car model limit reached. Remove a car to add another." : "";
  }

  renderSelected() {
    $("selected-cars").replaceChildren(...this.cars.map((car) => {
      const name = this.carName(car);
      const model = this.catalog.cars.find(({id}) => id === car);
      const row = make("div", undefined, "selected-car");
      const copy = make("div", undefined, "car-copy");
      const label = make("label", name);
      label.htmlFor = "slot-" + car;
      const brand = make("span", undefined, "car-brand-line");
      if (model?.badge) brand.append(badge(model.badge));
      brand.append(make("span", [model?.brand, model?.category].filter(Boolean).join(" · ")));
      copy.append(label, brand);
      const count = make("input");
      Object.assign(count, {id:"slot-" + car, type:"number", min:"1", max:String(MAX_SLOTS), step:"1", required:true, value:this.slots[car]});
      count.dataset.slotCar = car;
      count.setAttribute("aria-label", `Slots for ${name}`);
      const step = (delta) => {
        this.slots[car] = Math.max(1, (Number.isSafeInteger(this.slots[car]) ? this.slots[car] : 1) + delta);
        this.fit(car);
        this.update();
      };
      const controls = make("div", undefined, "slot-controls");
      controls.append(action("−", `Remove a slot for ${name}`, () => step(-1)), count,
        action("+", `Add a slot for ${name}`, () => step(1)));
      const remove = action("Remove", `Remove ${name}`, () => {
        this.setCars(this.cars.filter((id) => id !== car));
        $("open-car-picker").focus();
      });
      remove.classList.add("car-remove");
      row.append(contentImage(model?.image), copy, controls, remove);
      return row;
    }));
    if (!this.cars.length) $("selected-cars").append(make("p", "Your lineup is empty. Choose Add cars to browse installed models.", "lineup-empty"));
  }

  firstIssue() {
    if (!this.track()) return {message:"Choose an installed track.", field:$("track-select")};
    if (!this.layout()) return {message:"Choose an available layout.", field:$("layout-select")};
    if (!this.cars.length) return {message:"Add at least one car.", field:$("car-search")};
    for (const car of this.cars) {
      if (!this.catalog.cars.some(({id}) => id === car)) return {message:`${car} is unavailable. Remove it or install it again.`, field:$("slot-" + car)};
      if (!Number.isSafeInteger(this.slots[car]) || this.slots[car] < 1) return {message:"Use a whole number of at least 1 for each car.", field:$("slot-" + car)};
    }
    if (this.cars.length > MAX_MODELS) return {message:`Choose at most ${MAX_MODELS} car models.`, field:$("car-search")};
    if (Object.values(this.slots).reduce((sum, count) => sum + count, 0) > this.capacity()) {
      return {message:`This lineup needs more than ${this.capacity()} slots. Remove a car or reduce its slots.`, field:$("selected-cars").querySelector("input")};
    }
    const invalid = all("#build-form input, #build-form select").find((field) => !field.disabled && !field.validity.valid);
    return invalid ? {message:`Check ${invalid.labels?.[0]?.textContent || invalid.getAttribute("aria-label") || "session settings"}.`, field:invalid} : null;
  }

  setStatus(status) { Object.assign(this.status, status); this.update(); }

  validate(focus = false) {
    this.update();
    const issue = this.firstIssue();
    if (issue && focus) {
      if (issue.field?.closest("#car-picker-dialog") && !$("car-picker-dialog").open) $("car-picker-dialog").showModal();
      for (let parent = issue.field?.parentElement; parent; parent = parent.parentElement) {
        if (parent.tagName === "DETAILS") parent.open = true;
      }
      issue.field?.focus();
      issue.field?.scrollIntoView({block:"center"});
    }
    return !$("launch-session").disabled;
  }

  update() {
    const race = this.mode === "race";
    $("race-options").hidden = !race;
    all("#race-options input").forEach((field) => { field.disabled = !race; });
    $("practice-options").hidden = race;
    $("practice-minutes").disabled = race;
    all("[data-session-mode]").forEach((control) => control.setAttribute("aria-pressed", String(control.dataset.sessionMode === this.mode)));
    const config = this.selection();
    const track = this.track();
    const layout = this.layout();
    const total = Object.values(this.slots).reduce((sum, count) => sum + count, 0);
    $("open-car-picker").disabled = !track || !this.catalog.cars.length;
    $("car-browser-capacity").textContent = `${this.cars.length} cars in lineup · ${Number.isFinite(total) ? total : "—"} of ${this.capacity()} slots`;
    $("car-picker-done").textContent = `Done · ${this.cars.length} ${this.cars.length === 1 ? "car" : "cars"}`;
    $("slot-total").textContent = `${Number.isFinite(total) ? total : "—"} of ${this.capacity()} slots used`;
    $("capacity-note").textContent = !track ? "Choose a track to see its capacity." :
      layout?.pitboxes ? `${layout.pitboxes} pits on this layout${layout.pitboxes > MAX_SLOTS ? " · 24-slot server limit" : ""}.` :
        "Track capacity unavailable · up to 24 slots.";
    $("car-count").textContent = `${this.cars.length} selected`;
    $("brief-track").textContent = track?.name || "Choose a track";
    const photo = layout && Object.hasOwn(layout, "image") ? layout.image : track?.image;
    const outline = layout && Object.hasOwn(layout, "outline") ? layout.outline : track?.outline;
    const previewKey = `${track?.id}/${layout?.id}/${photo}/${outline}/${track?.badge}`;
    if (this.previewKey !== previewKey) {
      this.previewKey = previewKey;
      const preview = $("build-track-preview");
      preview.replaceChildren();
      preview.hidden = !photo && !outline && !this.previewRenderer;
      if (outline || photo) preview.append(contentImage(outline || photo, {contain:!!outline}));
      else if (track && this.previewRenderer) this.previewRenderer(track, layout, preview);
      const scene = $("selected-track-art");
      scene.parentElement.classList.toggle("has-track-art", !!photo || !!outline);
      scene.hidden = !photo && !outline;
      scene.replaceChildren();
      if (photo || outline) scene.append(contentImage(photo || outline, {contain:!photo}));
      if (track?.badge) scene.append(badge(track.badge));
    }
    $("brief-facts").replaceChildren(...[
      ["Layout", layout?.name || "—"], ["Slots", Number.isFinite(total) ? `${total} total · ${this.cars.length} models` : "Check counts"],
      ["Session", race ? `Race · ${config.laps} laps` : `Open practice · repeats every ${config.practice} min`],
      ["Time", config.clock || "—"],
    ].map(([name, value]) => { const row = make("div"); row.append(make("dt", name), make("dd", value)); return row; }));
    const issue = this.firstIssue();
    const {busy, occupied, allowed} = this.status;
    $("launch-session").disabled = !!issue || busy || occupied || !allowed;
    $("launch-session").textContent = busy ? "Applying…" : "Launch session";
    $("build-decision").textContent = busy ? "Applying server changes…" : occupied ? "Wait until the lobby is empty." :
      !allowed ? "Sign in to launch a session." : issue?.message || (race ? "Ready to launch this race." : "Open practice repeats automatically.");
    $("build-decision").dataset.error = String(!!issue && !busy && !occupied);
    $("review-setup").hidden = !issue || busy || occupied || !allowed;
    this.onChange(config);
  }
}
