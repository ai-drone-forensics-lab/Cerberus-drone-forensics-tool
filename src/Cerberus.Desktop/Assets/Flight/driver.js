'use strict';
FlightMap.registerPreviewSessions(FlightCards.filter(c=>c.id!=='flight-evidence-01'));
Analysis.showEvent=id=>post({type:'record',id});
window.renderFlight=()=>FlightMap.render(document.querySelector('#content'));
window.openFlight=(id,demo=true)=>{FlightMap.cleanup();App.state.mode=demo?'demo':'local';const url=new URL(location.href);url.searchParams.set('flight',id);history.replaceState(null,'',url);renderFlight();};
window.pauseFlight=()=>FlightMap.cleanup();
renderFlight();
window.addEventListener('beforeunload',()=>FlightMap.cleanup());
window.openEngineFlight=(cards,id,events,caseKey="",pointOrigins={})=>{window.enginePointOrigins=pointOrigins;FlightMap.cleanup();App.state.mode='engine';FlightMap.registerEngineSessions(cards,events,caseKey);const url=new URL(location.href);url.searchParams.set('flight',id);history.replaceState(null,'',url);renderFlight();};
