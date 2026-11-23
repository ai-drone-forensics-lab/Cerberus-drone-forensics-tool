(() => {
  "use strict";
  const viewer = new URL("satellite-view.html", document.currentScript.src).href;
  let frame;
  function cleanup() {
    if (frame) frame.remove();
    frame = null;
  }
  function mount(host) {
    cleanup();
    frame = document.createElement("iframe");
    frame.title = "Google 위성지도 및 WGS84 궤적";
    frame.setAttribute("sandbox", "allow-scripts");
    frame.referrerPolicy = "strict-origin-when-cross-origin";
    frame.style.cssText = "display:block;width:100%;height:clamp(490px,65vh,720px);border:0;background:#f5f2e9";
    frame.src = viewer;
    host.replaceChildren(frame);
  }
  window.Satellite = { mount, cleanup };
})();
