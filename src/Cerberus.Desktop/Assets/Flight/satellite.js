(() => {
  "use strict";
  // Google Maps JavaScript API view of a WGS84 track. The desktop host supplies the API key;
  // without one the view only shows how to configure it and makes no network request.
  const text = value => window.daftTranslate?.(value) ?? value;
  const routeColor = "#ffd84a";
  let loading = null;
  let state = null;

  function load(key) {
    if (window.google?.maps?.importLibrary) return Promise.resolve();
    if (!loading) loading = new Promise((resolve, reject) => {
      const callback = "__daftGoogleMapsReady";
      const script = document.createElement("script");
      const finish = () => { clearTimeout(timer); delete window[callback]; };
      const fail = reason => { finish(); script.remove(); loading = null; reject(new Error(reason)); };
      const timer = setTimeout(() => fail("timeout"), 20000);
      window[callback] = () => { finish(); resolve(); };
      script.src = "https://maps.googleapis.com/maps/api/js?" + new URLSearchParams({
        key, v: "weekly", loading: "async", callback,
        language: document.documentElement.lang === "en" ? "en" : "ko", auth_referrer_policy: "origin"
      });
      script.onerror = () => fail("network");
      document.head.append(script);
    });
    return loading;
  }

  function cleanup() {
    if (!state) return;
    state.disposed = true;
    state.overlays.forEach(overlay => overlay.setMap(null));
    state.host.replaceChildren();
    state = null;
  }

  function fit(current) {
    if (!current.map || !current.bounds) return;
    current.map.fitBounds(current.bounds, current.padding());
    // Satellite imagery stops at a location-dependent zoom; stay within it.
    new google.maps.MaxZoomService().getMaxZoomAtLatLng(current.bounds.getCenter()).then(result => {
      if (!current.disposed && result?.zoom && current.map.getZoom() > result.zoom) current.map.setZoom(result.zoom);
    }).catch(() => {});
  }

  function mount(host, onReady = () => {}, route = {}) {
    cleanup();
    const canvas = document.createElement("div"), status = document.createElement("div");
    canvas.className = "fm-google-map";
    status.className = "fm-google-status";
    status.setAttribute("role", "status");
    host.replaceChildren(canvas, status);
    const current = state = {host, map: null, cursor: null, pending: null, overlays: [], bounds: null, disposed: false,
      padding: route.padding || (() => 60)};
    // The page translator localizes this text node.
    const show = message => { status.textContent = message; status.hidden = !message; };
    const stop = message => { if (current.disposed) return; canvas.hidden = true; show(message); onReady(false); };
    const key = window.daftGoogleMapsKey;
    if (!key) { stop("Google Maps API 키가 설정되지 않았습니다. DAFT_GOOGLE_MAPS_API_KEY 환경 변수를 등록한 뒤 프로그램을 다시 실행하세요."); return; }
    show("Google 위성지도를 불러오는 중입니다.");
    window.gm_authFailure = () => stop("Google Maps가 API 키를 거부했습니다. 키의 결제 연결, Maps JavaScript API 사용 설정, 웹사이트 제한을 확인하세요.");
    load(key).then(() => Promise.all([google.maps.importLibrary("maps"), google.maps.importLibrary("marker")])).then(([{Map, Polyline}, {Marker}]) => {
      if (current.disposed) return;
      const segments = (route.segments || []).map(segment => segment.map(([lng, lat]) => ({lat, lng}))).filter(segment => segment.length);
      const points = segments.flat();
      current.map = new Map(canvas, {
        center: points[0] || {lat: 37.5, lng: 127}, zoom: 16, mapTypeId: "hybrid", tilt: 0,
        // Raster tiles leave hairline gaps at fractional display scales; a dark backdrop keeps them from showing.
        backgroundColor: "#2b3138",
        mapTypeControl: true, mapTypeControlOptions: {mapTypeIds: ["hybrid", "roadmap"]},
        zoomControl: false, streetViewControl: false, fullscreenControl: false, rotateControl: false, cameraControl: false,
        clickableIcons: false, keyboardShortcuts: false, gestureHandling: "greedy"
      });
      // labelY places the caption above (negative) or below the dot, in units of the dot radius.
      const dot = (fill, scale, labelY = -3.2) => ({path: google.maps.SymbolPath.CIRCLE, scale, fillColor: fill, fillOpacity: 1, strokeColor: "#1d2733", strokeWeight: 1.5, labelOrigin: new google.maps.Point(0, labelY)});
      // A missing interval has no inferred connecting line.
      for (const path of segments) {
        if (path.length > 1) current.overlays.push(new Polyline({map: current.map, path, strokeColor: routeColor, strokeOpacity: 1, strokeWeight: 2.5, clickable: false}));
      }
      if (points.length) {
        current.bounds = points.reduce((bounds, point) => bounds.extend(point), new google.maps.LatLngBounds());
        const label = value => ({text: text(value), color: "#ffffff", fontSize: "11px", fontWeight: "600"});
        // The end caption sits below its dot so the two stay readable on a track a few metres long.
        const ends = [[points[0], route.startLabel || "첫 관측", -3.2]];
        if (points.length > 1) ends.push([points.at(-1), route.endLabel || "마지막 관측", 3.4]);
        for (const [position, name, labelY] of ends) current.overlays.push(new Marker({map: current.map, position, icon: dot("#ffffff", 4.5, labelY), label: label(name), clickable: false, zIndex: 2}));
        current.cursor = new Marker({map: current.map, position: points[0], icon: dot(routeColor, 6.5), clickable: false, zIndex: 3, visible: false});
        current.overlays.push(current.cursor);
        fit(current);
      }
      if (current.pending !== null) cursor(current.pending);
      google.maps.event.addListenerOnce(current.map, "tilesloaded", () => { if (!current.disposed) { show(""); onReady(true); } });
    }).catch(error => stop(error.message === "timeout"
      ? "Google 위성지도 응답 시간이 초과되었습니다. 네트워크 연결과 API 키 제한을 확인하세요."
      : "Google 위성지도를 불러오지 못했습니다. 네트워크 연결을 확인하세요."));
  }

  function control(action) {
    if (!state?.map) return;
    if (action === "fit") fit(state);
    else if (action === "in" || action === "out") state.map.setZoom(state.map.getZoom() + (action === "in" ? 1 : -1));
  }

  // coordinate: [longitude, latitude] of the selected sample, or a falsy value when none exists.
  function cursor(coordinate) {
    if (!state) return;
    state.pending = coordinate || false;
    if (!state.cursor) return;
    if (coordinate) state.cursor.setPosition({lat: coordinate[1], lng: coordinate[0]});
    state.cursor.setVisible(Boolean(coordinate));
  }

  window.Satellite = {mount, cleanup, control, cursor};
})();
