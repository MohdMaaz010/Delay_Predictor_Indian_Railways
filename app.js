(() => {
  const $ = id => document.getElementById(id);

  const state = {
    meta: null,
    activeTab: "spot",
    currentTrain: null,
    liveData: null,
    liveLoading: false,
    liveError: null,
    liveStartDay: "auto",
    autoRefresh: false,
    autoRefreshTimer: null,
    liveFetchSeq: 0,
    onlyCorridorStops: false,
    currentStation: null,
    noticeDismissed: false,
  };

  // ---------------- Utilities ----------------
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function fmtDelay(min) {
    if (min === null || min === undefined || Number.isNaN(min)) return "N/A";
    const r = Math.round(Math.abs(min));
    if (r === 0) return "On time (0m)";
    const hrs = Math.floor(r / 60);
    const rem = r % 60;
    const t = hrs > 0 ? `${hrs}h ${rem}m` : `${r} min`;
    return min < 0 ? `${t} early` : `${t} late`;
  }

  function delaySeverity(min) {
    if (min === null || min === undefined) return "";
    if (min < 5) return "good";
    if (min <= 15) return "warn";
    return "bad";
  }

  function debounce(fn, ms = 160) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), ms);
    };
  }

  async function fetchJson(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok) {
      const err = new Error(data.error || `Request failed (${res.status})`);
      err.payload = data;
      throw err;
    }
    return data;
  }

  // ---------------- Tabs & Meta ----------------
  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".nav-tab").forEach(btn => {
      const isAct = btn.dataset.tab === tabName;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", String(isAct));
    });
    ["spot", "station", "between"].forEach(name => {
      $(`tab-${name}`).hidden = name !== tabName;
    });
  }

  async function loadMeta() {
    const meta = await fetchJson("/api/meta");
    state.meta = meta;

    const pills = $("meta-pills");
    pills.replaceChildren(
      el("span", "pill", `${meta.trains.toLocaleString()} Trains`),
      el("span", "pill", `${meta.stations.toLocaleString()} Stations`),
      el("span", "pill", `${meta.zones} Zones`)
    );

    const dot = $("delay-dot");
    const pillText = $("delay-pill-text");
    const clearBtn = $("btn-clear-delays");
    const footerNote = $("footer-delay-note");
    if (meta.delayLoaded && meta.delayMeta) {
      dot.classList.add("active");
      pillText.textContent = `Past Delays Loaded (${meta.delayMeta.period})`;
      clearBtn.hidden = false;
      $("delay-notice").hidden = true;
      footerNote.textContent = `Historical baseline: ${meta.delayMeta.period} (${meta.delayMeta.rows.toLocaleString()} records)`;
    } else {
      dot.classList.remove("active");
      pillText.textContent = "Load Historical CSV";
      clearBtn.hidden = true;
      $("delay-notice").hidden = state.noticeDismissed;
      footerNote.textContent = "No historical delay CSV loaded";
    }
  }

  // ---------------- Autocomplete Helpers ----------------
  function attachTrainAutocomplete() {
    const input = $("train-input");
    const dd = $("train-dropdown");
    const clearBtn = $("clear-train");

    const search = debounce(async () => {
      const q = input.value.trim();
      clearBtn.hidden = !q;
      if (!q) {
        dd.hidden = true;
        return;
      }
      try {
        const items = await fetchJson(`/api/trains/search?q=${encodeURIComponent(q)}&limit=14`);
        dd.replaceChildren();
        if (!items.length) {
          dd.hidden = true;
          return;
        }
        items.forEach(item => {
          const row = el("div", "ac-item");
          const left = el("div");
          left.append(el("div", "ac-main", `${item.trainNumber} · ${item.trainName}`));
          left.append(el("div", "ac-sub", `${item.originName} (${item.originCode}) → ${item.destName} (${item.destCode}) · ${item.totalDistance} km`));
          row.append(left);
          const badgeText = item.avgDelay !== null ? `Past avg: ${fmtDelay(item.avgDelay)}` : `${item.nStops} stops`;
          row.append(el("span", "ac-badge", badgeText));
          row.addEventListener("mousedown", e => {
            e.preventDefault();
            dd.hidden = true;
            selectTrain(item.trainNumber);
          });
          dd.append(row);
        });
        dd.hidden = false;
      } catch {
        dd.hidden = true;
      }
    }, 150);

    input.addEventListener("input", () => {
      search();
      const val = input.value.trim();
      if (/^\d{5}$/.test(val)) {
        selectTrain(val, { keepDropdown: true });
      }
    });

    input.addEventListener("keydown", e => {
      if (e.key === "Enter") {
        e.preventDefault();
        dd.hidden = true;
        const val = input.value.trim().split(/\s+/)[0];
        if (val) selectTrain(val);
      } else if (e.key === "Escape") {
        dd.hidden = true;
      }
    });

    input.addEventListener("blur", () => setTimeout(() => { dd.hidden = true; }, 160));

    clearBtn.addEventListener("click", () => {
      input.value = "";
      clearBtn.hidden = true;
      dd.hidden = true;
      resetTrainSelection();
    });
  }

  function attachStationAutocomplete(inputEl, ddEl, onPick, hiddenCodeEl = null) {
    const search = debounce(async () => {
      const q = inputEl.value.trim();
      if (hiddenCodeEl) hiddenCodeEl.value = "";
      if (!q) {
        ddEl.hidden = true;
        return;
      }
      try {
        const items = await fetchJson(`/api/stations/search?q=${encodeURIComponent(q)}&limit=14`);
        ddEl.replaceChildren();
        if (!items.length) {
          ddEl.hidden = true;
          return;
        }
        items.forEach(st => {
          const row = el("div", "ac-item");
          const left = el("div");
          left.append(el("div", "ac-main", `${st.station_name} (${st.station_code})`));
          left.append(el("div", "ac-sub", `Zone: ${st.zone} · ${st.nTrains} trains`));
          row.append(left);
          row.append(el("span", "ac-badge", st.zone));
          row.addEventListener("mousedown", e => {
            e.preventDefault();
            ddEl.hidden = true;
            inputEl.value = `${st.station_name} (${st.station_code})`;
            if (hiddenCodeEl) hiddenCodeEl.value = st.station_code;
            onPick(st);
          });
          ddEl.append(row);
        });
        ddEl.hidden = false;
      } catch {
        ddEl.hidden = true;
      }
    }, 150);

    inputEl.addEventListener("input", search);
    inputEl.addEventListener("keydown", e => {
      if (e.key === "Enter") {
        e.preventDefault();
        ddEl.hidden = true;
        const raw = inputEl.value.trim();
        const codeMatch = raw.match(/\(([A-Z0-9]+)\)$/i);
        const q = codeMatch ? codeMatch[1] : raw;
        if (q) onPick({ station_code: q.toUpperCase(), station_name: raw });
      } else if (e.key === "Escape") {
        ddEl.hidden = true;
      }
    });
    inputEl.addEventListener("blur", () => setTimeout(() => { ddEl.hidden = true; }, 160));
  }

  // ---------------- Live Status Fetching ----------------
  function stopAutoRefresh() {
    if (state.autoRefreshTimer) {
      clearInterval(state.autoRefreshTimer);
      state.autoRefreshTimer = null;
    }
  }

  function syncAutoRefreshTimer() {
    stopAutoRefresh();
    if (state.autoRefresh && state.currentTrain) {
      state.autoRefreshTimer = setInterval(() => {
        if (state.currentTrain) {
          loadLiveTrainStatus(state.currentTrain.trainNumber, { forceRefresh: true, silent: true });
        }
      }, 60000);
    }
  }

  async function loadLiveTrainStatus(trainNo, opts = {}) {
    const seq = ++state.liveFetchSeq;
    if (!opts.silent) {
      state.liveLoading = true;
      state.liveError = null;
      if (state.currentTrain && state.currentTrain.trainNumber === trainNo) {
        renderSpotResult(state.currentTrain);
      }
    }
    const qs = new URLSearchParams({
      start_day: state.liveStartDay,
      refresh: opts.forceRefresh ? "1" : "0",
    });
    try {
      const live = await fetchJson(`/api/train/${encodeURIComponent(trainNo)}/live?${qs}`);
      if (seq !== state.liveFetchSeq) return;
      state.liveData = live;
      state.liveLoading = false;
      state.liveError = null;
      if (state.currentTrain && state.currentTrain.trainNumber === trainNo) {
        renderSpotResult(state.currentTrain);
      }
    } catch (err) {
      if (seq !== state.liveFetchSeq) return;
      state.liveLoading = false;
      state.liveError = err.message || "Could not fetch live running status.";
      if (state.currentTrain && state.currentTrain.trainNumber === trainNo) {
        renderSpotResult(state.currentTrain);
      }
    }
  }

  // ---------------- Tab 1: Spot Your Train ----------------
  function resetTrainSelection() {
    stopAutoRefresh();
    state.currentTrain = null;
    state.liveData = null;
    state.liveLoading = false;
    state.liveError = null;
    const f = $("spot-from"), t = $("spot-to");
    f.replaceChildren(new Option("Select a train first...", ""));
    t.replaceChildren(new Option("Select a train first...", ""));
    f.disabled = true;
    t.disabled = true;
    $("swap-spot").disabled = true;
    const box = el("div", "empty-state");
    box.append(el("h2", "", "Enter a Train Number to Check Live & Past Delays"));
    box.append(el("p", "", "Only the stations that the selected train passes through will appear in the Source and Destination dropdowns, showing distance, live running delay, and historical average delay."));
    $("spot-result").replaceChildren(box);
  }

  async function selectTrain(trainNo, opts = {}) {
    const tn = String(trainNo).trim();
    if (!tn) return;
    $("train-input").value = tn;
    $("clear-train").hidden = false;
    if (!opts.keepDropdown) $("train-dropdown").hidden = true;

    const fromCode = opts.from || "";
    const toCode = opts.to || "";
    const qs = new URLSearchParams();
    if (fromCode) qs.set("from", fromCode);
    if (toCode) qs.set("to", toCode);

    const isNewTrain = !state.currentTrain || state.currentTrain.trainNumber !== tn;
    if (isNewTrain) {
      state.liveData = null;
      state.liveError = null;
      state.liveStartDay = "auto";
    }

    try {
      const data = await fetchJson(`/api/train/${encodeURIComponent(tn)}${qs.toString() ? "?" + qs : ""}`);
      state.currentTrain = data;
      populateTrainDropdowns(data.stops, fromCode, toCode);
      state.onlyCorridorStops = Boolean(fromCode && toCode);
      renderSpotResult(data);
      if (isNewTrain) {
        syncAutoRefreshTimer();
        loadLiveTrainStatus(tn);
      }
    } catch (err) {
      renderTrainError(tn, err);
    }
  }

  function populateTrainDropdowns(stops, selectedFrom = "", selectedTo = "") {
    const f = $("spot-from"), t = $("spot-to");
    f.replaceChildren(new Option(`All stops — Origin (${stops[0].station_name})`, ""));
    t.replaceChildren(new Option(`All stops — Terminus (${stops[stops.length - 1].station_name})`, ""));
    stops.forEach(s => {
      const label = `${s.seq}. ${s.station_name} (${s.station_code}) · ${s.zone} · ${s.distance} km`;
      f.add(new Option(label, s.station_code));
      t.add(new Option(label, s.station_code));
    });
    f.disabled = false;
    t.disabled = false;
    $("swap-spot").disabled = false;
    f.value = selectedFrom;
    t.value = selectedTo;
  }

  async function refreshTrainSegment() {
    if (!state.currentTrain) return;
    const tn = state.currentTrain.trainNumber;
    const fromCode = $("spot-from").value;
    const toCode = $("spot-to").value;
    const qs = new URLSearchParams();
    if (fromCode) qs.set("from", fromCode);
    if (toCode) qs.set("to", toCode);
    const data = await fetchJson(`/api/train/${encodeURIComponent(tn)}${qs.toString() ? "?" + qs : ""}`);
    state.currentTrain = data;
    if (fromCode && toCode) state.onlyCorridorStops = true;
    renderSpotResult(data);
  }

  function renderTrainError(tn, err) {
    const out = $("spot-result");
    out.replaceChildren();
    const panel = el("div", "panel");
    panel.append(el("p", "", err.message || `Train ${tn} not found.`));
    const sug = err.payload && err.payload.suggestions;
    if (sug && sug.length) {
      panel.append(el("p", "kpi-s", "Matching trains:"));
      const bar = el("div", "quick-bar");
      bar.style.borderTop = "none";
      bar.style.marginTop = "4px";
      sug.forEach(s => {
        const b = el("button", "chip", `${s.trainNumber} · ${s.trainName}`);
        b.type = "button";
        b.onclick = () => selectTrain(s.trainNumber);
        bar.append(b);
      });
      panel.append(bar);
    }
    out.append(panel);
  }

  function kpiCard(title, value, sub, cls = "", highlight = false) {
    const c = el("div", "kpi-card" + (highlight ? " highlight" : ""));
    c.append(el("div", "kpi-k", title));
    c.append(el("div", "kpi-v" + (cls ? " " + cls : ""), value));
    if (sub) c.append(el("div", "kpi-s", sub));
    return c;
  }

  function renderLivePanel(trainNumber) {
    const live = state.liveData;
    const panelClass = state.liveLoading ? "panel live-panel loading" : (state.liveError ? "panel live-panel error" : "panel live-panel");
    const panel = el("div", panelClass);

    const head = el("div", "live-head");
    const title = el("div", "live-title");
    title.append(el("span", "live-pulse"));
    title.append(document.createTextNode("Live Running Status"));
    if (live && live.trainStartDate) {
      title.append(el("span", "zone-pill", `Run: ${live.trainStartDate}`));
    }
    if (live && live.runDays) {
      title.append(el("span", "kpi-s", `Runs: ${live.runDays}`));
    }
    head.append(title);

    const controls = el("div", "live-controls");
    const daySel = document.createElement("select");
    [
      ["auto", "Latest Run (Auto)"],
      ["0", "Started Today"],
      ["1", "Started Yesterday"],
      ["2", "2 Days Ago"],
    ].forEach(([val, lbl]) => daySel.add(new Option(lbl, val)));
    daySel.value = state.liveStartDay;
    daySel.onchange = () => {
      state.liveStartDay = daySel.value;
      loadLiveTrainStatus(trainNumber, { forceRefresh: true });
    };

    const autoLbl = el("label", "toggle-label");
    const autoChk = document.createElement("input");
    autoChk.type = "checkbox";
    autoChk.checked = state.autoRefresh;
    autoChk.onchange = () => {
      state.autoRefresh = autoChk.checked;
      syncAutoRefreshTimer();
    };
    autoLbl.append(autoChk, "Auto-refresh (60s)");

    const refBtn = el("button", "chip", state.liveLoading ? "Refreshing..." : "Refresh Live");
    refBtn.type = "button";
    refBtn.disabled = state.liveLoading;
    refBtn.onclick = () => loadLiveTrainStatus(trainNumber, { forceRefresh: true });

    controls.append(daySel, autoLbl, refBtn);
    head.append(controls);
    panel.append(head);

    if (state.liveLoading && !live) {
      panel.append(el("p", "kpi-s", "Fetching live running status and current delay..."));
      return panel;
    }

    if (state.liveError && !live) {
      panel.append(el("p", "kpi-s", `Live feed unavailable right now (${state.liveError}). Past average delay data is still shown below.`));
      return panel;
    }

    if (!live) return panel;

    const grid = el("div", "live-grid");

    // 1. Live Delay
    const dItem = el("div", "live-item");
    dItem.append(el("div", "k", "Live Delay Now"));
    if (live.liveDelay !== null && live.liveDelay !== undefined) {
      dItem.append(el("div", "v " + delaySeverity(live.liveDelay), fmtDelay(live.liveDelay)));
      dItem.append(el("div", "s", live.statusAsOf || `Fetched ${live.fetchedAt}`));
    } else {
      dItem.append(el("div", "v", live.title || "Scheduled"));
      dItem.append(el("div", "s", live.message || "Waiting for departure"));
    }
    grid.append(dItem);

    // 2. Current Position
    const pItem = el("div", "live-item");
    pItem.append(el("div", "k", "Current Station / Position"));
    if (live.currentStationCode) {
      pItem.append(el("div", "v", `${live.currentStationName || live.currentStationCode} (${live.currentStationCode})`));
      const parts = [];
      if (live.aheadDistanceText) parts.push(live.aheadDistanceText);
      if (live.platform) parts.push(`PF ${live.platform}`);
      if (live.eta) parts.push(`Time: ${live.eta}`);
      pItem.append(el("div", "s", parts.join(" · ") || live.message || "Active run"));
    } else {
      pItem.append(el("div", "v", live.title || "Not started"));
      pItem.append(el("div", "s", live.message || ""));
    }
    grid.append(pItem);

    // 3. Next Stop / Progress
    const nItem = el("div", "live-item");
    nItem.append(el("div", "k", live.atDstn ? "Journey Status" : "Next Halt & Progress"));
    if (live.nextStop && live.nextStop.name) {
      nItem.append(el("div", "v", live.nextStop.name));
      nItem.append(el("div", "s", `${live.nextStop.timeDiff}${live.distanceFromSource ? ` · ${live.distanceFromSource} km covered` : ""}`));
    } else if (live.atDstn) {
      nItem.append(el("div", "v good", "Reached Destination"));
      nItem.append(el("div", "s", live.message || `${live.distanceFromSource || ""} km covered`));
    } else {
      nItem.append(el("div", "v", live.distanceFromSource ? `${live.distanceFromSource} km covered` : "Pre-departure"));
      nItem.append(el("div", "s", live.locationSummary && live.locationSummary[0] ? live.locationSummary[0] : (live.message || "")));
    }
    grid.append(nItem);

    // 4. Live Feed Meta
    const sItem = el("div", "live-item");
    sItem.append(el("div", "k", "Live Update Status"));
    sItem.append(el("div", "v", live.statusAsOf || `Updated ${live.fetchedAt}`));
    sItem.append(el("div", "s", `Live feed checked at ${live.fetchedAt}${live.cached ? " (cached)" : ""}`));
    grid.append(sItem);

    panel.append(grid);
    return panel;
  }

  function renderSpotResult(data) {
    const out = $("spot-result");
    out.replaceChildren();

    const live = state.liveData;
    const liveStnMap = (live && live.stations) ? live.stations : {};

    // 1. Train Header Banner (Simultaneous Live + Past Avg Delay badges)
    const banner = el("div", "panel train-banner");
    const left = el("div");
    const titleRow = el("div", "train-title");
    titleRow.append(el("span", "train-no-badge", data.trainNumber));
    titleRow.append(el("h2", "train-name", data.trainName));
    left.append(titleRow);
    left.append(el(
      "p",
      "route-sub",
      `${data.originName} (${data.originCode}) → ${data.destName} (${data.destCode}) · ${data.totalDistance} km · ${data.totalDurationFormatted} · ${data.nStops} stations`
    ));
    banner.append(left);

    const badgesWrap = el("div", "banner-badges");

    const liveBadge = el("div", "delay-badge-lg");
    liveBadge.append(el("div", "lbl", "Live Delay Now"));
    if (state.liveLoading && !live) {
      liveBadge.append(el("div", "val", "Checking..."));
    } else if (live && live.liveDelay !== null && live.liveDelay !== undefined) {
      liveBadge.append(el("div", "val " + delaySeverity(live.liveDelay), fmtDelay(live.liveDelay)));
    } else if (live && live.title) {
      liveBadge.append(el("div", "val", live.title));
    } else {
      liveBadge.append(el("div", "val", state.liveError ? "Unavailable" : "—"));
    }
    badgesWrap.append(liveBadge);

    const pastBadge = el("div", "delay-badge-lg");
    pastBadge.append(el("div", "lbl", "Past Avg Delay"));
    if (data.delayLoaded && data.overallAvgDelay !== null) {
      pastBadge.append(el("div", "val " + delaySeverity(data.overallAvgDelay), fmtDelay(data.overallAvgDelay)));
    } else if (data.delayLoaded) {
      pastBadge.append(el("div", "val", "No records"));
    } else {
      pastBadge.append(el("div", "val", "Not loaded"));
    }
    badgesWrap.append(pastBadge);

    banner.append(badgesWrap);
    out.append(banner);

    // 2. Live Running Status Panel
    out.append(renderLivePanel(data.trainNumber));

    // 3. Order error check
    if (data.orderError) {
      const fCode = $("spot-from").value;
      const tCode = $("spot-to").value;
      const alert = el("div", "alert-box");
      alert.append(el("span", "", `${fCode} does not precede ${tCode} on Train ${data.trainNumber}'s route.`));
      const swapBtn = el("button", "btn-primary", "Swap Source & Destination");
      swapBtn.type = "button";
      swapBtn.onclick = () => {
        $("spot-from").value = tCode;
        $("spot-to").value = fCode;
        refreshTrainSegment();
      };
      alert.append(swapBtn);
      out.append(alert);
      return;
    }

    // 4. Segment summary (when both Source & Destination are selected)
    const seg = data.segment;
    if (seg) {
      const strip = el("div", "corridor-strip");
      const n1 = el("div", "strip-node");
      n1.append(el("div", "code", `${seg.from.station_name} (${seg.from.station_code})`));
      n1.append(el("div", "name", `Dep: ${seg.from.departureTime || seg.from.arrivalTime} · Day ${seg.from.day}`));
      n1.append(el("div", "meta", `Zone ${seg.from.zone} · km ${seg.from.distance}`));

      const mid = el("div", "strip-line");
      mid.append(el("span", "strip-pill", `${seg.routeDistance} km · ${seg.durationFormatted} · ${seg.intermediateStops} intermediate stops`));
      mid.append(el("div", "strip-track"));
      mid.append(el("div", "kpi-s", `${seg.legsCount} route segments · Zones: ${seg.zonesTraversed.join(" → ")}`));

      const n2 = el("div", "strip-node");
      n2.style.textAlign = "right";
      n2.append(el("div", "code", `${seg.to.station_name} (${seg.to.station_code})`));
      n2.append(el("div", "name", `Arr: ${seg.to.arrivalTime || seg.to.departureTime} · Day ${seg.to.day}`));
      n2.append(el("div", "meta", `Zone ${seg.to.zone} · km ${seg.to.distance}`));

      strip.append(n1, mid, n2);
      out.append(strip);

      const grid = el("div", "kpi-grid");
      grid.append(kpiCard(
        "Distance (Source → Dest)",
        `${seg.routeDistance} km`,
        seg.networkShortestDistance !== null && seg.networkShortestDistance !== seg.routeDistance
          ? `Shortest rail path: ${seg.networkShortestDistance} km`
          : `${seg.durationFormatted}${seg.avgSpeedKmph ? ` · Avg ${seg.avgSpeedKmph} km/h` : ""}`,
        "",
        true
      ));

      // Live Delay at Destination / Live Run
      const liveDst = liveStnMap[seg.to.station_code];
      const liveSrc = liveStnMap[seg.from.station_code];
      if (liveDst && liveDst.arrivalDelay !== null && liveDst.arrivalDelay !== undefined) {
        const subParts = [];
        if (liveDst.eta) subParts.push(`Live ETA ${liveDst.eta}`);
        if (liveSrc && liveSrc.arrivalDelay !== null && liveSrc.arrivalDelay !== undefined) {
          subParts.push(`${seg.from.station_code}: ${fmtDelay(liveSrc.arrivalDelay)}`);
        }
        if (liveDst.platform) subParts.push(`PF ${liveDst.platform}`);
        grid.append(kpiCard(
          `Live Delay at ${seg.to.station_code}`,
          fmtDelay(liveDst.arrivalDelay),
          subParts.join(" · ") || (live ? live.statusAsOf : ""),
          delaySeverity(liveDst.arrivalDelay),
          true
        ));
      } else if (live && live.liveDelay !== null && live.liveDelay !== undefined) {
        grid.append(kpiCard(
          "Live Delay (Current Run)",
          fmtDelay(live.liveDelay),
          live.currentStationName ? `At ${live.currentStationName} (${live.statusAsOf || "live"})` : live.statusAsOf,
          delaySeverity(live.liveDelay),
          true
        ));
      } else {
        grid.append(kpiCard(
          `Live Delay at ${seg.to.station_code}`,
          state.liveLoading ? "Checking..." : (live && live.title ? live.title : "Not active"),
          live && live.message ? live.message : "Live feed checked",
          "",
          false
        ));
      }

      // Past (Historical) Avg Delay
      if (seg.delaySummary && seg.delaySummary.destination) {
        const ds = seg.delaySummary;
        const dst = ds.destination;
        grid.append(kpiCard(
          `Past Avg Delay at ${seg.to.station_code}`,
          fmtDelay(dst.mean),
          `Median ${fmtDelay(dst.median)} · P90 ${fmtDelay(dst.p90)} (${dst.runs} runs)`,
          delaySeverity(dst.mean),
          true
        ));
        if (ds.delayDelta !== null) {
          const deltaTxt = Math.abs(ds.delayDelta) < 0.5
            ? "No change (0m)"
            : ds.delayDelta > 0
              ? `+${ds.delayDelta} min gained`
              : `${Math.abs(ds.delayDelta)} min recovered`;
          grid.append(kpiCard(
            "Past Delay Between Stations",
            deltaTxt,
            `${seg.from.station_code}: ${fmtDelay(ds.source.mean)} → ${seg.to.station_code}: ${fmtDelay(dst.mean)}`,
            ds.delayDelta > 5 ? "bad" : (ds.delayDelta < 0 ? "good" : "warn")
          ));
        }
        if (ds.corridorMean !== null) {
          grid.append(kpiCard(
            "Past Corridor Mean Delay",
            fmtDelay(ds.corridorMean),
            `Late >15m at dest: ${dst.latePct}% · ${ds.corridorRuns} records`,
            delaySeverity(ds.corridorMean)
          ));
        }
      } else {
        const delayCard = kpiCard(
          "Past Delay Between Stations",
          data.delayLoaded ? "No past records" : "Load Historical CSV",
          data.delayLoaded
            ? "Historical CSV has no runs for this stop."
            : "Click 'Historical Delay Data' above to load past averages.",
          "warn"
        );
        if (!data.delayLoaded) {
          delayCard.style.cursor = "pointer";
          delayCard.onclick = openDelayModal;
        }
        grid.append(delayCard);
      }
      out.append(grid);
    }

    // 5. Route Stops Table (Simultaneous Live + Past Avg Delay columns)
    const tablePanel = el("div", "panel");
    const head = el("div", "panel-head");
    const title = seg
      ? `Route Schedule (${seg.from.station_name} → ${seg.to.station_name})`
      : `Full Train Route (${data.nStops} stations)`;
    head.append(el("h3", "", title));

    if (seg) {
      const lbl = el("label", "toggle-label");
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.checked = state.onlyCorridorStops;
      chk.onchange = () => {
        state.onlyCorridorStops = chk.checked;
        renderSpotResult(data);
      };
      lbl.append(chk, "Show only selected Source → Destination stops");
      head.append(lbl);
    }
    tablePanel.append(head);

    const stopsToShow = (seg && state.onlyCorridorStops)
      ? data.stops.slice(seg.fromIndex, seg.toIndex + 1)
      : data.stops;

    const wrap = el("div", "table-wrap");
    const tbl = el("table");
    const thead = el("thead");
    const hr = el("tr");
    ["#", "Station", "Zone", "Sch. Arr / Dep", "Halt", "Dist (km)", "Segment Dist.", "Past Avg Delay", "Live Status / Delay"]
      .forEach((h, i) => {
        const th = el("th", (i === 0 || i === 4 || i === 5) ? "num" : "", h);
        hr.append(th);
      });
    thead.append(hr);
    tbl.append(thead);

    const tbody = el("tbody");
    stopsToShow.forEach(s => {
      const tr = el("tr");
      const liveStop = liveStnMap[s.station_code];
      const isLiveCur = live && live.currentStationCode === s.station_code;

      if (isLiveCur) {
        tr.className = "live-current";
      } else if (seg) {
        const idx0 = seg.from.seq, idx1 = seg.to.seq;
        if (s.seq === idx0 || s.seq === idx1) tr.className = "hl-endpoint";
        else if (s.seq > idx0 && s.seq < idx1) tr.className = "in-corridor";
      }

      tr.append(el("td", "num", s.seq));

      const stCell = el("td");
      const stBtn = el("button", "stn-link", `${s.station_name} (${s.station_code})`);
      stBtn.type = "button";
      stBtn.onclick = () => jumpToStation(s.station_code);
      stCell.append(stBtn);
      if (isLiveCur) stCell.append(el("span", "live-tag", "LIVE"));
      tr.append(stCell);

      const zCell = el("td");
      zCell.append(el("span", "zone-pill", s.zone));
      tr.append(zCell);

      const tmCell = el("td");
      const arrT = s.seq === 1 ? "Origin" : (s.arrivalTime || "—");
      const depT = s.seq === data.nStops ? "Terminus" : (s.departureTime || "—");
      tmCell.append(document.createTextNode(`${arrT} / ${depT} `));
      tmCell.append(el("small", "kpi-s", `D${s.day}`));
      tr.append(tmCell);

      tr.append(el("td", "num", s.haltMinutes !== null ? `${s.haltMinutes}m` : "—"));
      tr.append(el("td", "num", s.distance));

      const eCell = el("td");
      if (s.edgeDistance === null) {
        eCell.append(el("span", "edge-tag", "Start"));
      } else {
        eCell.append(el("span", "edge-tag", `+${s.edgeDistance} km`));
      }
      tr.append(eCell);

      // Past (Historical) Avg Delay
      const dCell = el("td");
      if (s.delay) {
        const badge = el("span", `delay-pill ${delaySeverity(s.delay.mean)}`, fmtDelay(s.delay.mean));
        badge.title = `Past runs: ${s.delay.runs}, Median: ${fmtDelay(s.delay.median)}, P90: ${fmtDelay(s.delay.p90)}`;
        dCell.append(badge);
      } else {
        dCell.append(el("span", "kpi-s", data.delayLoaded ? "No data" : "—"));
      }
      tr.append(dCell);

      // Live Status / Delay
      const lCell = el("td");
      if (liveStop) {
        if (liveStop.arrivalDelay !== null && liveStop.arrivalDelay !== undefined) {
          lCell.append(el("span", `delay-pill ${delaySeverity(liveStop.arrivalDelay)}`, fmtDelay(liveStop.arrivalDelay)));
        }
        const metaParts = [];
        if (liveStop.eta) metaParts.push(liveStop.eta);
        if (liveStop.platform) metaParts.push(`PF ${liveStop.platform}`);
        if (metaParts.length) {
          lCell.append(el("span", "kpi-s", ` ${metaParts.join(" · ")}`));
        }
      } else if (state.liveLoading && !live) {
        lCell.append(el("span", "kpi-s", "..."));
      } else {
        lCell.append(el("span", "kpi-s", "—"));
      }
      tr.append(lCell);

      tbody.append(tr);
    });

    tbl.append(tbody);
    wrap.append(tbl);
    tablePanel.append(wrap);
    out.append(tablePanel);
  }

  // ---------------- Tab 2: Station Board & Connections ----------------
  async function jumpToStation(code) {
    switchTab("station");
    await loadStationBoard(code);
  }

  async function loadStationBoard(codeOrName) {
    const out = $("station-result");
    try {
      const st = await fetchJson(`/api/station/${encodeURIComponent(codeOrName)}`);
      state.currentStation = st;
      $("station-input").value = `${st.station_name} (${st.station_code})`;
      $("clear-station").hidden = false;
      renderStationBoard(st);
    } catch (err) {
      out.replaceChildren(el("div", "panel", err.message || "Station not found."));
    }
  }

  function renderStationBoard(st) {
    const out = $("station-result");
    out.replaceChildren();

    const banner = el("div", "panel train-banner");
    const left = el("div");
    const title = el("div", "train-title");
    title.append(el("span", "train-no-badge", st.station_code));
    title.append(el("h2", "train-name", st.station_name));
    title.append(el("span", "zone-pill", `Zone: ${st.zone}`));
    left.append(title);
    left.append(el("p", "route-sub", `${st.nTrains} scheduled trains stopping here`));
    banner.append(left);

    const right = el("div", "delay-badge-lg");
    right.append(el("div", "lbl", "Station Past Avg Delay"));
    if (st.delay) {
      right.append(el("div", "val " + delaySeverity(st.delay.mean), fmtDelay(st.delay.mean)));
    } else {
      right.append(el("div", "val", st.delayLoaded ? "No records" : "CSV not loaded"));
    }
    banner.append(right);
    out.append(banner);

    const split = el("div", "split-2");

    // Left: Trains stopping here
    const trainsPanel = el("div", "panel");
    const tHeadWrap = el("div", "panel-head");
    tHeadWrap.append(el("h3", "", `Trains Passing Through ${st.station_name} (${st.trains.length})`));
    trainsPanel.append(tHeadWrap);

    const tw = el("div", "table-wrap");
    const tt = el("table");
    const th = el("tr");
    ["Train", "Route", "Arr / Dep", "Past Avg Delay"].forEach(h => th.append(el("th", "", h)));
    const tHead = el("thead");
    tHead.append(th);
    tt.append(tHead);
    const tb = el("tbody");
    st.trains.forEach(trItem => {
      const row = el("tr");
      const c1 = el("td");
      const btn = el("button", "stn-link", `${trItem.trainNumber} · ${trItem.trainName}`);
      btn.type = "button";
      btn.onclick = () => {
        switchTab("spot");
        selectTrain(trItem.trainNumber, { from: st.station_code });
      };
      c1.append(btn);
      row.append(c1);
      row.append(el("td", "", `${trItem.originName} → ${trItem.destName}`));
      row.append(el("td", "", `${trItem.arrivalTime || "—"} / ${trItem.departureTime || "—"}`));
      const c4 = el("td");
      if (trItem.delay) {
        c4.append(el("span", `delay-pill ${delaySeverity(trItem.delay.mean)}`, fmtDelay(trItem.delay.mean)));
      } else {
        c4.append(el("span", "kpi-s", "—"));
      }
      row.append(c4);
      tb.append(row);
    });
    tt.append(tb);
    tw.append(tt);
    trainsPanel.append(tw);

    // Right: Connected Stations
    const edgesPanel = el("div", "panel");
    const eHeadWrap = el("div", "panel-head");
    eHeadWrap.append(el("h3", "", `Connected Stations (${st.edges.length})`));
    edgesPanel.append(eHeadWrap);

    const ew = el("div", "table-wrap");
    const et = el("table");
    const eh = el("tr");
    ["Station", "Zone", "Distance", "Trains"].forEach((h, i) => eh.append(el("th", i >= 2 ? "num" : "", h)));
    const eHead = el("thead");
    eHead.append(eh);
    et.append(eHead);
    const eb = el("tbody");
    st.edges.forEach(edge => {
      const row = el("tr");
      const c1 = el("td");
      const btn = el("button", "stn-link", `${edge.toName} (${edge.toCode})`);
      btn.type = "button";
      btn.onclick = () => loadStationBoard(edge.toCode);
      c1.append(btn);
      row.append(c1);
      const c2 = el("td");
      c2.append(el("span", "zone-pill", edge.toZone));
      row.append(c2);
      row.append(el("td", "num", `${edge.distance} km`));
      row.append(el("td", "num", edge.ntrains));
      eb.append(row);
    });
    et.append(eb);
    ew.append(et);
    edgesPanel.append(ew);

    split.append(trainsPanel, edgesPanel);
    out.append(split);
  }

  // ---------------- Tab 3: Between Two Stations ----------------
  async function findBetweenStations() {
    let src = $("between-from-code").value.trim();
    let dst = $("between-to-code").value.trim();
    if (!src) {
      const m = $("between-from-input").value.trim().match(/\(([A-Z0-9]+)\)$/i);
      src = m ? m[1].toUpperCase() : $("between-from-input").value.trim().toUpperCase();
    }
    if (!dst) {
      const m = $("between-to-input").value.trim().match(/\(([A-Z0-9]+)\)$/i);
      dst = m ? m[1].toUpperCase() : $("between-to-input").value.trim().toUpperCase();
    }
    const out = $("between-result");
    if (!src || !dst) {
      out.replaceChildren(el("div", "panel", "Please select both From and To stations."));
      return;
    }

    try {
      const data = await fetchJson(`/api/between?from=${encodeURIComponent(src)}&to=${encodeURIComponent(dst)}`);
      renderBetweenResult(data);
    } catch (err) {
      out.replaceChildren(el("div", "panel", err.message || "Could not look up stations."));
    }
  }

  function renderBetweenResult(data) {
    const out = $("between-result");
    out.replaceChildren();

    // Shortest rail path summary
    const sp = data.shortestNetworkPath;
    const netPanel = el("div", "panel");
    const nh = el("div", "panel-head");
    nh.append(el("h3", "", `Shortest Rail Path: ${data.from.station_name} (${data.from.station_code}) → ${data.to.station_name} (${data.to.station_code})`));
    if (sp) {
      nh.append(el("span", "strip-pill", `${sp.distance} km · ${sp.hops} hops`));
    }
    netPanel.append(nh);

    if (sp && sp.path.length) {
      const chain = el("div", "path-chain");
      sp.path.forEach((node, idx) => {
        if (idx > 0) {
          chain.append(el("span", "path-arrow", `— ${node.legDistance} km →`));
        }
        const stop = el("div", "path-stop");
        stop.append(el("strong", "", `${node.station_name} (${node.station_code})`));
        stop.append(document.createTextNode(` · ${node.zone} · ${node.cumDistance} km`));
        chain.append(stop);
      });
      netPanel.append(chain);
    } else {
      netPanel.append(el("p", "kpi-s", "No connected rail path found between these stations."));
    }
    out.append(netPanel);

    // Direct trains
    const dtPanel = el("div", "panel");
    const dh = el("div", "panel-head");
    dh.append(el("h3", "", `Direct Trains (${data.directTrains.length})`));
    dtPanel.append(dh);

    if (!data.directTrains.length) {
      dtPanel.append(el("p", "kpi-s", "No direct trains found running between these two stations."));
    } else {
      const wrap = el("div", "table-wrap");
      const tbl = el("table");
      const thr = el("tr");
      ["Train", "Departs Src", "Arrives Dst", "Distance", "Duration", "Stops", "Past Avg Delay (Dst)", "Action"]
        .forEach((h, i) => thr.append(el("th", (i === 3 || i === 5) ? "num" : "", h)));
      const tblHead = el("thead");
      tblHead.append(thr);
      tbl.append(tblHead);
      const tb = el("tbody");
      data.directTrains.forEach(trItem => {
        const row = el("tr");
        row.append(el("td", "", `${trItem.trainNumber} · ${trItem.trainName}`));
        row.append(el("td", "", trItem.departureFromSrc || "—"));
        row.append(el("td", "", trItem.arrivalAtDst || "—"));
        row.append(el("td", "num", `${trItem.distance} km`));
        row.append(el("td", "", trItem.durationFormatted));
        row.append(el("td", "num", trItem.intermediateStops));

        const dCell = el("td");
        if (trItem.dstDelayMean !== null) {
          dCell.append(el("span", `delay-pill ${delaySeverity(trItem.dstDelayMean)}`, fmtDelay(trItem.dstDelayMean)));
        } else {
          dCell.append(el("span", "kpi-s", "—"));
        }
        row.append(dCell);

        const aCell = el("td");
        const btn = el("button", "chip", "Spot Live & Past");
        btn.type = "button";
        btn.onclick = () => {
          switchTab("spot");
          selectTrain(trItem.trainNumber, {
            from: data.from.station_code,
            to: data.to.station_code,
          });
        };
        aCell.append(btn);
        row.append(aCell);
        tb.append(row);
      });
      tbl.append(tb);
      wrap.append(tbl);
      dtPanel.append(wrap);
    }
    out.append(dtPanel);
  }

  // ---------------- Delay Modal ----------------
  function openDelayModal() {
    $("delay-modal-status").hidden = true;
    $("delay-modal").hidden = false;
  }

  function closeDelayModal() {
    $("delay-modal").hidden = true;
  }

  function wireDelayModal() {
    $("open-delay-modal").onclick = openDelayModal;
    $("notice-upload-btn").onclick = openDelayModal;
    $("close-delay-modal").onclick = closeDelayModal;
    $("dismiss-notice").onclick = () => {
      state.noticeDismissed = true;
      $("delay-notice").hidden = true;
    };
    $("delay-modal").addEventListener("click", e => {
      if (e.target === $("delay-modal")) closeDelayModal();
    });

    $("delay-upload-form").addEventListener("submit", async e => {
      e.preventDefault();
      const fileInput = $("delay-file-input");
      if (!fileInput.files.length) return;
      const status = $("delay-modal-status");
      status.className = "modal-status";
      status.textContent = "Processing delay CSV...";
      status.hidden = false;

      const fd = new FormData();
      fd.append("file", fileInput.files[0]);
      try {
        const res = await fetchJson("/api/upload-delays", { method: "POST", body: fd });
        status.className = "modal-status ok";
        status.textContent = `Loaded ${res.delayMeta.rows.toLocaleString()} records across ${res.delayMeta.trainsWithDelay.toLocaleString()} trains (${res.delayMeta.period}).`;
        await loadMeta();
        if (state.currentTrain) await refreshTrainSegment();
        if (state.currentStation) await loadStationBoard(state.currentStation.station_code);
      } catch (err) {
        status.className = "modal-status err";
        status.textContent = err.message;
      }
    });

    $("btn-clear-delays").addEventListener("click", async () => {
      await fetchJson("/api/clear-delays", { method: "POST" });
      await loadMeta();
      if (state.currentTrain) await refreshTrainSegment();
      if (state.currentStation) await loadStationBoard(state.currentStation.station_code);
      closeDelayModal();
    });
  }

  // ---------------- Init ----------------
  async function loadQuickTrains() {
    const bar = $("quick-trains");
    try {
      const list = await fetchJson("/api/trains/search?limit=5");
      list.forEach(t => {
        const b = el("button", "chip", `${t.trainNumber} · ${t.trainName}`);
        b.type = "button";
        b.onclick = () => selectTrain(t.trainNumber);
        bar.append(b);
      });
    } catch {
      bar.hidden = true;
    }
  }

  async function init() {
    document.querySelectorAll(".nav-tab").forEach(btn => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    attachTrainAutocomplete();
    $("spot-from").addEventListener("change", refreshTrainSegment);
    $("spot-to").addEventListener("change", refreshTrainSegment);
    $("swap-spot").addEventListener("click", () => {
      const f = $("spot-from").value, t = $("spot-to").value;
      $("spot-from").value = t;
      $("spot-to").value = f;
      refreshTrainSegment();
    });

    attachStationAutocomplete($("station-input"), $("station-dropdown"), st => loadStationBoard(st.station_code));
    $("clear-station").addEventListener("click", () => {
      $("station-input").value = "";
      $("clear-station").hidden = true;
      $("station-dropdown").hidden = true;
    });

    attachStationAutocomplete(
      $("between-from-input"),
      $("between-from-dropdown"),
      () => {},
      $("between-from-code")
    );
    attachStationAutocomplete(
      $("between-to-input"),
      $("between-to-dropdown"),
      () => {},
      $("between-to-code")
    );
    $("swap-between").addEventListener("click", () => {
      const fi = $("between-from-input").value, fc = $("between-from-code").value;
      $("between-from-input").value = $("between-to-input").value;
      $("between-from-code").value = $("between-to-code").value;
      $("between-to-input").value = fi;
      $("between-to-code").value = fc;
    });
    $("btn-find-between").addEventListener("click", findBetweenStations);

    wireDelayModal();
    await Promise.all([loadMeta(), loadQuickTrains()]);
  }

  init();
})();
