"use strict";

// The track of a trip on a map, with a handle to drag along it. app.js has the player.

const TILES = "https://wmts.nlsc.gov.tw/wmts/EMAP/default/GoogleMapsCompatible/{z}/{y}/{x}";
const GAP_SEC = 5;           // there is a position every second, except in a tunnel
const GAP_METERS = 50;
// in pixels
const TAP_DISTANCE = 28;
const SAME_DISTANCE = 10;    // parts of the track that can't be told apart
const SWITCH_DISTANCE = 45;  // before the handle leaves the part that it's on for another one
const NEARBY = 150;          // along the track
const EVENT_LABELS = {hard_brake: "煞", takeover: "接", mark: "標"};

function createTrackMap({onDrag, onDrop, onPick}) {
  // on a phone, one finger scrolls the page and two fingers move the map
  const touch = matchMedia("(pointer: coarse)").matches;
  const map = L.map("map", {
    dragging: !touch, scrollWheelZoom: false, doubleClickZoom: false, boxZoom: false, keyboard: false, zoomControl: false,
    minZoom: 7, maxZoom: 19, zoomSnap: 0.25, renderer: L.svg({padding: 1}),
  });
  map.attributionControl.setPrefix(false);
  const layers = L.layerGroup().addTo(map);
  const handle = L.marker([0, 0], {
    icon: L.divIcon({className: "map-handle", iconSize: [56, 56]}),
    draggable: true, autoPan: true, autoPanPadding: [36, 36], keyboard: false, zIndexOffset: 1000,
  });

  let points = [];           // time, latitude, longitude
  let pixels = null;         // the same points at this zoom level, and how far each is along the track
  let time = 0;
  let clip = [0, 0];         // the times of the part that is chosen
  let clipLine = null;
  let distance = 0;          // of the handle along the track, while dragging
  let direction = 0;
  let dragging = false;
  let used = false;
  let hint = null;

  // ---- places and times ----

  function placeAt(t) {
    let low = 0, high = points.length - 1;
    if (t <= points[low][0]) return points[low].slice(1);
    if (t >= points[high][0]) return points[high].slice(1);
    while (high - low > 1) {
      const middle = (low + high) >> 1;
      if (points[middle][0] <= t) low = middle;
      else high = middle;
    }
    const [t1, lat1, lon1] = points[low], [t2, lat2, lon2] = points[high];
    const part = (t - t1) / (t2 - t1);
    return [lat1 + part * (lat2 - lat1), lon1 + part * (lon2 - lon1)];
  }

  function project() {
    if (pixels?.zoom === map.getZoom()) return pixels.list;
    let along = 0;
    const list = points.map(([, lat, lon]) => map.project([lat, lon]));
    list.forEach((p, i) => { p.along = along += i ? p.distanceTo(list[i - 1]) : 0; });
    pixels = {zoom: map.getZoom(), list};
    return list;
  }

  function distanceAt(t) {
    const list = project(), next = points.findIndex((point) => point[0] > t);
    if (next <= 0) return next < 0 ? list.at(-1).along : 0;
    const part = (t - points[next - 1][0]) / (points[next][0] - points[next - 1][0]);
    return list[next - 1].along + part * (list[next].along - list[next - 1].along);
  }

  // the closest place on every line between two points
  function* lines(latlng) {
    const list = project(), target = map.project(latlng);
    for (let i = Math.min(1, list.length - 1); i < list.length; i++) {
      const a = list[Math.max(0, i - 1)], b = list[i];
      const dx = b.x - a.x, dy = b.y - a.y, length = Math.hypot(dx, dy);
      const part = length ? Math.min(1, Math.max(0, ((target.x - a.x) * dx + (target.y - a.y) * dy) / length ** 2)) : 0;
      const start = points[Math.max(0, i - 1)][0];
      yield {
        off: Math.hypot(a.x + part * dx - target.x, a.y + part * dy - target.y),
        along: a.along + part * length,
        time: start + part * (points[i][0] - start),
      };
    }
  }

  // The track can pass the same place more than once, so the handle rather stays on the part that it's on,
  // and keeps going the same way where the car turned around.
  function follow(latlng) {
    let best = null;
    for (const line of lines(latlng)) {
      const moved = line.along - distance;
      line.cost = line.off + SWITCH_DISTANCE * (1 - Math.exp(-Math.abs(moved) / NEARBY)) + (moved * direction < 0 ? 3 : 0);
      if (!best || line.cost < best.cost) best = line;
    }
    if (Math.abs(best.along - distance) > 1) direction = Math.sign(best.along - distance);
    distance = best.along;
    return best.time;
  }

  // every time that the car was here
  function findPasses(latlng) {
    const passes = [];
    let inside = false;
    for (const line of lines(latlng)) {
      if (line.off <= TAP_DISTANCE) {
        if (!inside) passes.push({...line, from: line.time});
        else if (line.off < passes.at(-1).off) Object.assign(passes.at(-1), line);
        passes.at(-1).to = line.time;
      }
      inside = line.off <= TAP_DISTANCE;
    }
    const closest = Math.min(...passes.map((p) => p.off));
    return passes.filter((p) => p.off <= closest + SAME_DISTANCE);
  }

  // ---- view ----

  function showHint(text) {  // for a few seconds
    $("map-hint").textContent = text;
    hint = $("map-hint").animate([{opacity: 1}, {opacity: 1, offset: 0.9}, {opacity: 0}], 7000);
  }

  function isVisible() {
    const p = map.latLngToContainerPoint(handle.getLatLng()), size = map.getSize();
    return p.x > 20 && p.y > 20 && p.x < size.x - 20 && p.y < size.y - 20;
  }

  const getBounds = () => L.latLngBounds(points.map(([, lat, lon]) => [lat, lon]));

  function showAll() {
    map.fitBounds(getBounds(), {paddingTopLeft: [30, 30], paddingBottomRight: [70, 40], maxZoom: 17, animate: false});  // the buttons are on the right
  }

  function renderButtons() {
    if (!points.length) return;
    $("map-all").hidden = map.getBounds().contains(getBounds());
    $("map-back").hidden = dragging || isVisible();
    $("map-in").disabled = map.getZoom() >= map.getMaxZoom();
    $("map-out").disabled = map.getZoom() <= map.getMinZoom();
  }

  function zoom(change) {
    if (!points.length) return;
    map.setZoomAround(isVisible() ? handle.getLatLng() : map.getCenter(), Math.round(map.getZoom()) + change);
  }

  function renderClip() {
    const [start, end] = clip;
    clipLine.setLatLngs([placeAt(start), ...points.filter(([t]) => start < t && t < end).map(([, lat, lon]) => [lat, lon]), placeAt(end)]);
  }

  function renderTrack(events) {
    const parts = [[]], gaps = [];
    points.forEach(([t, lat, lon], i) => {
      const before = points[i - 1];
      if (before && t - before[0] > GAP_SEC && map.distance([lat, lon], before.slice(1)) > GAP_METERS) {
        gaps.push([before.slice(1), [lat, lon]]);
        parts.push([]);
      }
      parts.at(-1).push([lat, lon]);
    });
    const line = (coordinates, className) => L.polyline(coordinates, {className, interactive: false}).addTo(layers);
    clipLine = line([], "map-clip");
    renderClip();
    line([...parts, ...gaps], "map-outline");
    line(gaps, "map-gap");
    line(parts, "map-track");

    const marker = (place, className, text, title) => L.marker(place, {
      icon: L.divIcon({className, html: `<i>${text}</i>`, iconSize: [36, 36]}), interactive: Boolean(title), title, keyboard: false,
    }).addTo(layers);
    marker(points.at(-1).slice(1), "map-end", "終");
    marker(points[0].slice(1), "map-end", "起");
    for (const event of events) {
      marker(placeAt(event.t), `map-event ${event.type}`, EVENT_LABELS[event.type], EVENTS[event.type]).on("click", () => onPick(event));
    }
    handle.addTo(layers);
  }

  // ---- actions ----

  handle.on("dragstart", () => {
    dragging = used = true;
    distance = distanceAt(time);
    direction = 0;
    hint?.cancel();
  });
  handle.on("drag", (event) => {
    time = follow(event.latlng);
    handle.setLatLng(placeAt(time));
    onDrag(time);
  });
  handle.on("dragend", () => {
    dragging = false;
    renderButtons();
    onDrop(time);
  });

  map.on("click", (event) => {
    const passes = findPasses(event.latlng);
    if (!passes.length) return;
    // tapping the same place again goes on to the next time
    const current = passes.findIndex((p) => p.from - 1 <= time && time <= p.to + 1);
    const next = passes.length > 1 && current >= 0 ? (current + 1) % passes.length : 0;
    used = true;
    hint?.cancel();
    if (passes.length > 1) showHint(`這裡經過 ${passes.length} 次，這是第 ${next + 1} 次。再點一下看另一次。`);
    onDrop(passes[next].time);
  });
  map.on("moveend", renderButtons);
  // like other maps in a page: only pinching on a trackpad, or together with ctrl
  $("map").addEventListener("wheel", (event) => {
    map.scrollWheelZoom[event.ctrlKey || event.metaKey ? "enable" : "disable"]();
  }, {capture: true, passive: true});
  $("map-in").addEventListener("click", () => zoom(1));
  $("map-out").addEventListener("click", () => zoom(-1));
  $("map-all").addEventListener("click", showAll);
  $("map-back").addEventListener("click", () => map.panTo(handle.getLatLng()));
  new ResizeObserver(() => map.invalidateSize()).observe($("map"));

  let hasTiles = false;
  const tiles = L.tileLayer(TILES, {maxZoom: 19, attribution: "底圖：內政部國土測繪中心", referrerPolicy: "no-referrer"})
    .on("tileload", () => { hasTiles = true; $("map-offline").hidden = true; })
    .on("tileerror", () => { $("map-offline").hidden = hasTiles; })
    .addTo(map);
  addEventListener("online", () => {
    if (points.length) tiles.remove().addTo(map);  // redraw() doesn't work between two zoom levels
  });

  return {
    // keepView when it's the same trip with more points
    setTrack(newPoints, events, keepView) {
      points = newPoints;
      pixels = null;
      layers.clearLayers();
      if (!points.length) return;
      map.invalidateSize();
      if (!keepView) {
        hint?.cancel();
        showAll();
        if (!used) showHint(`拖曳圓點或點軌跡找畫面${touch ? "，兩指移動地圖" : ""}`);
      }
      handle.setLatLng(placeAt(time));
      renderTrack(events);
      renderButtons();
    },

    setClip(start, end) {
      clip = [start, end];
      if (points.length) renderClip();
    },

    // While playing, the map only follows as long as the user doesn't look at another part of it.
    setTime(t, jump) {
      time = t;
      if (dragging || !points.length) return;
      const wasVisible = isVisible();
      handle.setLatLng(placeAt(t));
      if (!isVisible() && (wasVisible || jump)) map.panTo(handle.getLatLng());
      $("map-back").hidden = isVisible() || wasVisible || Boolean(jump);
    },
  };
}
