(() => {
  "use strict";
  const viewer = new URL("satellite-view.html", document.currentScript.src).href;
  let frame;
  let receiver;
  let ready = false;
  function cleanup() {
    if (receiver) window.removeEventListener('message', receiver);
    receiver = null;
    ready = false;
    if (frame) frame.remove();
    frame = null;
  }
  function mount(host, onReady = () => {}) {
    cleanup();
    frame = document.createElement("iframe");
    frame.title = "Google 위성지도 및 WGS84 궤적";
    frame.setAttribute("sandbox", "allow-scripts");
    frame.referrerPolicy = "strict-origin-when-cross-origin";
    frame.style.cssText = "display:block;width:100%;height:100%;border:0;background:#f3f5f4";
    receiver = event => {
      if (event.source !== frame?.contentWindow || event.origin !== 'null' || event.data?.type !== 'cerberus-map-ready') return;
      ready = event.data.ready === true;
      onReady(ready);
    };
    window.addEventListener('message', receiver);
    frame.src = viewer;
    host.replaceChildren(frame);
  }
  function control(action) {
    if (ready && ['in','out','fit'].includes(action)) frame.contentWindow.postMessage({type:'cerberus-map-control',action}, '*');
  }
  window.Satellite = { mount, cleanup, control };
})();
