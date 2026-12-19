'use strict';
const $ = id => document.getElementById(id);
let csrf = '', state = null, settings = null, stream = null, previewId = null;
let phaseDeadline = 0, lastSnapshotAt = 0, elapsedBase = 0, elapsedBaseAt = 0, phaseKey = '';
const selected = new Set();
let activityVersion = '';
const phases = {
  SCAN: ['Scanning', 'Discovering nearby networks on the external adapter.'],
  BEACON: ['Waiting for beacon', 'Listening for the selected access point to advertise.'],
  ASSOC: ['WPS association', 'Establishing a WPS session with the current target.'],
  PIXIE: ['WPS exchange / Pixie', 'Collecting WPS exchange data and checking Pixie Dust recovery.'],
  OSHOT: ['OneShot WPS', 'OneShot is running its Pixie Dust check on the external adapter.'],
  GETPSK: ['Password recovery', 'Requesting the WPA password using the recovered WPS PIN.'],
  HS: ['Handshake capture', 'airodump-ng is listening for a WPA handshake.'],
  PMKID: ['PMKID capture', 'hcxdumptool is collecting authentication data.']
};
const modeTitles = {pixie:'Pixie', wps:'WPS Pixie (reaver + bully)',
  pmkid:'PMKID', wpa:'WPA Handshake', scan:'Network scan', cameras:'Camera scan',
  camera:'Camera probe', crack:'Crack on-box', upload:'Upload capture'};
const countersLabels = {cracked:'Recovered', handshake:'Handshakes', pmkid:'PMKIDs',
  failed:'Failed attempts', skipped:'Skipped'};
function duration(seconds) { const n=Math.max(0,Math.floor(Number(seconds)||0)); return `${Math.floor(n/60).toString().padStart(2,'0')}:${(n%60).toString().padStart(2,'0')}`; }
function activityText(entry) {
  const name=entry.essid || entry.bssid, phase=phases[entry.phase]?.[0] || entry.phase;
  let text;
  switch(entry.type) {
    case 'attack': text=`Target ${entry.current || '?'} / ${entry.total || '?'}: ${name || 'Unknown'}`; break;
    case 'phase': text=phase || 'Working'; if(entry.detail) text+=`: ${entry.detail}`; if(entry.clients != null) text+=` · ${entry.clients} clients`; break;
    case 'scan': text=`Scan: ${entry.targets || 0} networks found`; break;
    case 'deauth': text=`Deauth sent${entry.current != null ? ` · ${entry.current} packets per burst` : ''}`; break;
    case 'cracked': text=entry.detail || 'Result saved'; break;
    case 'handshake': text='WPA handshake captured'; break;
    case 'pmkid': text='PMKID captured'; break;
    case 'failed': text=`Attempt failed${entry.detail ? `: ${entry.detail}` : ''}`; break;
    case 'skipped': text=`Skipped${entry.detail ? `: ${entry.detail}` : ''}`; break;
    default: text=entry.text || entry.detail || entry.type || 'Update';
  }
  return entry.type !== 'attack' && name ? `${text} · ${name}` : text;
}
function isActiveStatus(job){ return !!job && ['running','stopping'].includes(job.status); }
function jobElapsed(job){
  if(!job) return 0;
  if(!isActiveStatus(job)) return Math.max(0, Number(job.elapsed)||0);
  return Math.max(0, Number(elapsedBase)||0) + Math.max(0, Math.floor((Date.now()-elapsedBaseAt)/1000));
}
function phaseLeft(p){
  if(!p || p.countdown == null) return null;
  if(!state || !isActiveStatus(state.job) || !phaseDeadline) return Number(p.countdown);
  return Math.max(0, Math.ceil((phaseDeadline-Date.now())/1000));
}
function renderActivity(job) {
  $('job-elapsed').textContent=`${duration(jobElapsed(job))} elapsed`;
  const entries=job.activity || [], version=`${job.id}:${entries.length}:${entries.at(-1)?.id}`;
  $('activity-count').textContent=`${entries.length} events${entries.length === 100 ? ' · latest 100' : ''}`;
  if(version === activityVersion) return;
  activityVersion=version;
  const root=$('activity-list'), box=$('activity-log'), top=box.scrollTop;
  const follow=box.scrollHeight-box.clientHeight-top < 24;
  root.replaceChildren(...entries.map(entry=>{ const row=element('li'); row.dataset.type=entry.type; row.append(element('time',duration(entry.elapsed)),element('span',activityText(entry))); return row; }));
  $('activity-empty').hidden=!!entries.length;
  if(follow) box.scrollTop=box.scrollHeight; else box.scrollTop=top;
}
const fields = [ ['scan_seconds','Scan (seconds)',3,100], ['wps_seconds','WPS (seconds)',10,360], ['wpa_seconds','Capture (seconds)',10,900], ['deauth_seconds','Deauth every (s)',0,30], ['deauth_count','Deauth count',0,20] ];
function element(tag, text, className) { const node = document.createElement(tag); if(text !== undefined) node.textContent = text; if(className) node.className = className; return node; }
function message(text) { $('message').textContent = text; $('message').hidden = !text; }
async function api(path, body) {
  const options = {credentials:'same-origin', cache:'no-store'};
  if(body !== undefined) Object.assign(options, {method:'POST', headers:{'Content-Type':'application/json','X-Wifibox-Request':'1','X-CSRF-Token':csrf},body:JSON.stringify(body)});
  const response = await fetch('/api/' + path, options);
  const data = await response.json();
  if(!response.ok) { if(response.status === 401 && path !== 'login') signedOut(); throw new Error(data.error || 'Request failed'); }
  return data;
}
function action(fn) { return async event => { event?.preventDefault(); message(''); try { await fn(event); } catch(error) { message(error.message || 'Connection lost. Reconnect to the Pi Wi-Fi and retry.'); } }; }
let currentTab = 'networks', lastSyscheckAt = 0;
function tab(id) {
  currentTab = id;
  document.querySelectorAll('[data-page]').forEach(p => p.hidden = p.id !== id);
  document.querySelectorAll('[data-tab]').forEach(b => { if(b.dataset.tab === id) b.setAttribute('aria-current','page'); else b.removeAttribute('aria-current'); });
  if(id === 'results') action(loadResults)();
  if(id === 'cameras') action(loadCameras)();
  if(id === 'system') action(loadSyscheck)();
  if(id === 'run') $('activity-log').scrollTop=$('activity-log').scrollHeight;
}
document.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => tab(b.dataset.tab));
function signedOut() { csrf = ''; stream?.close(); stream = null; $('controller').hidden = true; $('login').hidden = false; $('connection').textContent = 'Sign in'; }
async function connected() {
  $('login').hidden = true; $('controller').hidden = false;
  settings = await api('settings'); renderSettings();
  renderState(await api('state')); subscribe();
}
function subscribe() {
  stream?.close(); stream = new EventSource('/api/events');
  stream.addEventListener('state', event => { $('connection').textContent = 'Connected'; renderState(JSON.parse(event.data)); });
  stream.onerror = () => { $('connection').textContent = 'Reconnecting…'; };
}
$('login-form').onsubmit = action(async () => {
  const data = await api('login',{username:$('username').value,password:$('password').value});
  csrf = data.csrf; $('password').value = ''; await connected();
});
$('logout').onclick = action(async () => { await api('logout',{}); signedOut(); });
function activeJob() { return state && ['running','stopping'].includes(state.job.status); }
function visibleNetworks() { return (state?.networks || []).filter(n => { const band = ($('band').value || 'Both').trim(), min = $('signal').value, channel = Number(n.channel); const bandOk = (band !== '2.4' && band !== '5') ? true : (band === '2.4' ? channel > 0 && channel <= 14 : channel > 14); return bandOk && (min === 'Off' || (n.signal != null && n.signal >= Number(min))); }); }
function renderNetworks() {
  const root = $('network-list'); root.replaceChildren(); const rows = visibleNetworks();
  const existing = new Set(rows.filter(n => !n.excluded).map(n => n.bssid.toUpperCase()));
  for(const bssid of selected) if(!existing.has(bssid)) selected.delete(bssid);
  if(!rows.length) root.append(element('p',state?.networks.length ? 'No networks match these filters.' : 'Scan to find nearby networks.','muted'));
  rows.forEach(n => {
    const row = element('label',undefined,'network'), input = element('input');
    input.type='checkbox'; input.disabled=!!n.excluded || activeJob(); input.checked=selected.has(n.bssid.toUpperCase());
    input.onchange=() => { const id=n.bssid.toUpperCase(); input.checked ? selected.add(id) : selected.delete(id); invalidatePreview(); updateSelection(); };
    const text=element('span',undefined,'network-copy'), heading=element('span',undefined,'network-heading');
    heading.append(element('span',n.essid || 'Hidden network','network-name'),element('span',n.excluded ? 'Excluded' : n.wps ? 'WPS' : n.enc || 'Unknown','network-security'));
    const detail=element('small');
    detail.append(element('span',n.bssid),element('span',`CH ${n.channel || '?'}`),element('span',`${n.signal ?? '?'} dBm`));
    text.append(heading,detail); row.append(input,text); root.append(row);
  });
  updateSelection();
}
function updateSelection() {
  $('selection-count').textContent=`${selected.size} selected`;
  const busy=!state || activeJob();
  $('to-run').disabled=!selected.size || busy; $('review').disabled=!selected.size || busy;
  $('auto').disabled=busy; $('scan').disabled=busy;
}
function invalidatePreview() { previewId=null; $('preview').hidden=true; }
function renderModeSummary() {
  const mode=$('mode').value;
  const notes={
    pixie:'reaver pixie-dust on every eligible WPS network.',
    wps:'reaver pixie-dust with bully fallback.',
    pmkid:'clientless PMKID capture (no deauth).',
    wpa:'WPA handshake capture with deauth bursts.'
  };
  $('mode-summary').textContent=`Auto attacks all eligible networks using current Settings filters and timing — ${notes[mode] || ''}`;
}
function renderState(value) {
  const previous=state, changed=JSON.stringify(previous?.networks)!==JSON.stringify(value.networks), wasActive=activeJob(); state=value;
  lastSnapshotAt=Date.now();
  if(changed || wasActive!==activeJob()) { if(changed) invalidatePreview(); renderNetworks(); }
  const job=state.job, p=job.progress || {}, busy=activeJob();
  const prevJob=previous?.job;
  if(!busy){
    phaseDeadline=0; phaseKey='';
    elapsedBase=Math.max(0, Number(job.elapsed)||0); elapsedBaseAt=Date.now();
  }else{
    const serverElapsed=Math.max(0, Number(job.elapsed)||0);
    const sameJob=!!prevJob && prevJob.id===job.id && isActiveStatus(prevJob);
    const shown=sameJob ? jobElapsed(job) : serverElapsed;
    if(!sameJob || serverElapsed > shown || serverElapsed < shown-2){
      elapsedBase=serverElapsed; elapsedBaseAt=Date.now();
    }
    if(p.countdown != null){
      const candidate=Date.now()+Number(p.countdown)*1000;
      const key=`${job.id}:${p.essid||''}:${p.bssid||''}:${p.current||''}:${p.phase||''}:${p.cd_max||''}`;
      if(!phaseDeadline || key!==phaseKey || Math.abs(candidate-phaseDeadline)>1500){
        phaseDeadline=candidate; phaseKey=key;
      }
    }else{ phaseDeadline=0; phaseKey=''; }
  }
  $('run-setup').hidden=busy;
  $('start').disabled=busy; $('mode').disabled=busy;
  $('job-title').textContent=job.kind ? (modeTitles[job.kind] || job.kind) : 'No active job';
  $('job-status').textContent=job.status;
  let target = p.essid ? `${p.essid} · ${p.current || '?'} / ${p.total || '?'}` :
    job.kind === 'scan' ? `${p.targets || 0} networks found` :
    (p.text && !p.essid ? p.text : (busy ? 'Working…' : 'Choose a mode and start.'));
  $('job-target').textContent=target;
  const phase=phases[p.phase];
  $('job-phase').textContent=phase?.[0] || p.phase || (busy ? 'Preparing job' : '');
  $('job-detail').textContent=p.detail || phase?.[1] || '';
  const facts=[];
  if(p.bssid) facts.push(p.bssid);
  if(p.signal != null) facts.push(`${p.signal} dBm`);
  if(p.clients != null) facts.push(`${p.clients} clients`);
  $('job-facts').replaceChildren(...facts.map(text=>element('span',text)));
  const gauge=$('phase-progress');
  const left=busy ? phaseLeft(p) : null;
  gauge.hidden=!(busy && left != null && p.cd_max > 0);
  if(!gauge.hidden) { gauge.max=p.cd_max; gauge.value=Math.max(0,p.cd_max-left); }
  renderActivity(job);
  $('countdown').textContent=busy && left != null ? left : '—';
  $('counters').textContent=Object.entries(job.counters || {}).map(([k,v]) => `${countersLabels[k] || k}: ${v}`).join(' · ');
  $('job-error').textContent=job.error || '';
  const attackKinds=['pixie','wps','pmkid','wpa'];
  $('job-actions').hidden=!busy;
  $('skip').hidden=!(busy && attackKinds.includes(job.kind));
  $('skip').disabled=job.status!=='running';
  $('stop').disabled=job.status==='stopping'; $('stop').textContent=job.status==='stopping' ? 'Stopping…' : 'Stop';
  const device=state.device || {}, battery=device.battery;
  const adapterRow=element('p',undefined,'device-row'), batteryRow=element('p',undefined,'device-row');
  adapterRow.append(element('span','Adapter'),element('span',device.adapter ? device.adapter.join(' / ') : 'Unavailable — replug adapter or reboot Pi'));
  batteryRow.append(element('span','Battery'),element('span',battery?.available ? `${Math.round(battery.percent || 0)}% · ${battery.voltage}${battery.charging ? ' · Charging' : ''}` : 'Sensor unavailable'));
  $('device').replaceChildren(element('h3','Device'),adapterRow,batteryRow);
  renderModeSummary();
  updateSelection();
}
$('scan').onclick=action(async()=>{ await api('scan',{}); renderState(await api('state')); });
$('clear').onclick=()=>{ selected.clear(); invalidatePreview(); renderNetworks(); };
$('to-run').onclick=()=>{ tab('run'); renderModeSummary(); };
async function saveFilters() { const next={...settings,band:$('band').value,min_signal:$('signal').value}; settings=await api('settings',next); invalidatePreview(); renderNetworks(); }
for(const id of ['band','signal']) $(id).onchange=action(async()=>{ try { await saveFilters(); } catch(error) { $('band').value=settings.band; $('signal').value=settings.min_signal; throw error; } });
$('mode').onchange=()=>{ invalidatePreview(); renderModeSummary(); };
$('review').onclick=action(async()=>{ const data=await api('preview',{mode:$('mode').value,bssids:[...selected]}); previewId=data.preview_id; $('preview-targets').replaceChildren(...data.targets.map(n=>element('p',`${n.essid || n.bssid} · ${n.bssid}`))); $('preview-plan').textContent=data.lines.join('\n'); $('preview').hidden=false; });
$('auto').onclick=action(async()=>{ await api('auto',{mode:$('mode').value}); invalidatePreview(); renderState(await api('state')); });
$('start').onclick=action(async()=>{ if(!previewId) throw new Error('Review this run before starting.'); await api('run',{preview_id:previewId}); invalidatePreview(); renderState(await api('state')); });
$('skip').onclick=action(async()=>{ renderState(await api('skip',{job_id:state.job.id})); });
$('stop').onclick=action(async()=>{ renderState(await api('stop',{job_id:state.job.id})); });
function renderSettings() {
  $('band').value=(settings.band === '2.4' || settings.band === '5') ? settings.band : 'Both'; $('signal').value=settings.min_signal;
  $('settings-fields').replaceChildren();
  fields.forEach(([key,title,min,max])=>{ const label=element('label',title), input=element('input'); input.id=key; input.type='number'; input.inputMode='numeric'; input.required=true; input.min=min; input.max=max; input.value=settings[key]; label.append(input); $('settings-fields').append(label); });
  $('ignore-cracked').checked=settings.ignore_cracked;
  $('max-targets').value=settings.max_targets ?? 0;
  $('excluded-essids').value=settings.excluded_essids.join('\n'); $('excluded-bssids').value=settings.excluded_bssids.join('\n');
}
$('settings-form').onsubmit=action(async()=>{ const next={...settings,ignore_cracked:$('ignore-cracked').checked,max_targets:Number($('max-targets').value)}; fields.forEach(([key])=>next[key]=Number($(key).value)); next.excluded_essids=$('excluded-essids').value.split('\n').map(s=>s.trim()).filter(Boolean); next.excluded_bssids=$('excluded-bssids').value.split('\n').map(s=>s.trim()).filter(Boolean); settings=await api('settings',next); invalidatePreview(); renderSettings(); message('Settings saved.'); });
async function loadResults() {
  const data=await api('results'); $('credentials').replaceChildren(); $('captures').replaceChildren();
  if(!data.credentials.length) $('credentials').append(element('p','Saved passwords, WPS PINs and capture records will appear here.','muted'));
  data.credentials.forEach(row=>{ const card=element('div',undefined,'result'); card.append(element('strong',row.essid || row.bssid || 'Unknown network'),element('small',row.bssid || ''),element('span',row.status,'status')); if(row.psk) card.append(element('code',`Password: ${row.psk}`)); if(row.pin) card.append(element('code',`WPS PIN: ${row.pin}`)); if(row.status==='PIN only') card.append(element('p','A WPS PIN alone cannot connect. Recover the password with Crack or a WPS run.','muted')); $('credentials').append(card); });
  if(!data.captures.length) $('captures').append(element('p','No capture files yet.','muted'));
  data.captures.forEach(row=>{
    const card=element('div',undefined,'result');
    const link=element('a',`${row.name} · ${Math.ceil(row.size/1024)} KB`,'download'); link.href='/api/download/'+encodeURIComponent(row.name); link.download=row.name;
    const actions=element('div',undefined,'row-actions');
    const onbox=element('button','Crack on-box','quiet'); onbox.disabled=!state || activeJob();
    const server=element('button','Upload to server','quiet'); server.disabled=!state || activeJob();
    onbox.onclick=action(async()=>{ await api('crack',{name:row.name,method:'onbox'}); message('Crack started — see the Run tab.'); });
    server.onclick=action(async()=>{ await api('crack',{name:row.name,method:'server'}); message('Upload started — see the Run tab.'); });
    actions.append(onbox,server); card.append(link,actions); $('captures').append(card);
  });
}
$('refresh-results').onclick=action(loadResults);
async function loadCameras() {
  const data=await api('cameras'); const list=$('camera-list'), saved=$('saved-cameras');
  list.replaceChildren(); saved.replaceChildren();
  if(!data.scanned.length) list.append(element('p','Scan the local subnet to discover cameras.','muted'));
  data.scanned.forEach(cam=>{
    const card=element('div',undefined,'result');
    card.append(element('strong',cam.ip),element('small',[cam.brand,cam.model].filter(Boolean).join(' · ') || 'Camera'));
    const btn=element('button','Probe access','quiet'); btn.disabled=!state || activeJob();
    btn.onclick=action(async()=>{ await api('cameras/attack',{ip:cam.ip}); message('Camera probe started — see the Run tab.'); });
    card.append(btn); list.append(card);
  });
  if(!data.saved.length) saved.append(element('p','No saved cameras yet.','muted'));
  data.saved.forEach(cam=>{
    const card=element('div',undefined,'result');
    card.append(element('strong',cam.ip),element('small',[cam.brand,cam.model].filter(Boolean).join(' · ') || 'Camera'));
    if(cam.user || cam.pw) card.append(element('code',`Credentials: ${cam.user || ''} / ${cam.pw || ''}`));
    if(cam.access_kind) card.append(element('code',`Access: ${cam.access_kind}`));
    if(cam.stream_uri) card.append(element('code',`Stream: ${cam.stream_uri}`));
    saved.append(card);
  });
}
$('scan-cameras').onclick=action(async()=>{ await api('cameras/scan',{}); message('Camera scan started — see the Run tab.'); });
async function loadSyscheck() {
  const data=await api('syscheck'); const root=$('syscheck'); root.replaceChildren(); lastSyscheckAt=Date.now();
  const add=(label,value)=>{ const row=element('p',undefined,'device-row'); row.append(element('span',label),element('span',String(value))); root.append(row); };
  add('Hostname',data.hostname); add('AP address',data.ap_address); add('AP SSID',data.ap_ssid);
  add('Login configured',data.login_configured ? 'yes' : 'no');
  add('Adapter',data.adapter ? data.adapter.join(' / ') : 'unavailable');
  add('Interfaces',(data.interfaces || []).map(i=>`${i.name} (${i.driver})`).join(', ') || 'none');
  add('Tailscale',data.tailscale);
  const battery=data.battery;
  add('Battery',battery?.available ? `${Math.round(battery.percent || 0)}% · ${battery.voltage}` : 'sensor unavailable');
  const tools=Object.entries(data.tools || {}).map(([k,v])=>`${k}: ${v ? 'ok' : 'missing'}`);
  root.append(element('pre',tools.join('\n')));
}
$('refresh-syscheck').onclick=action(loadSyscheck);
$('reboot-pi').onclick=action(async()=>{
  if(!window.confirm('Reboot the Pi now? Wi-Fi and the controller will disconnect for about 30 seconds. Any running job will be stopped.')) return;
  await api('reboot',{confirm:true});
  message('Reboot scheduled — the Pi will restart in a few seconds. Reconnect to Wi-Fi and reopen this page after about 30 seconds.');
});
$('refresh-adapter').onclick=action(async()=>{
  const button=$('refresh-adapter'); button.disabled=true; button.textContent='Refreshing…';
  try {
    const data=await api('adapter/refresh',{});
    if(state){ state.device=data.device; renderState(state); }
    message(data.ok ? `Adapter refreshed: ${data.device.adapter.join(' / ')}` : 'Adapter still unavailable — replug it or reboot the Pi.');
    if(currentTab==='system') await loadSyscheck();
  } finally { button.disabled=false; button.textContent='Refresh adapter'; }
});
setInterval(()=>{ if(currentTab==='system' && !document.hidden && csrf && Date.now()-lastSyscheckAt>5000) loadSyscheck().catch(()=>{}); }, 5000);
setInterval(()=>{
  if(!state) return;
  const job=state.job, busy=activeJob(), p=job.progress || {};
  $('job-elapsed').textContent=`${duration(jobElapsed(job))} elapsed`;
  if(busy){
    const left=phaseLeft(p);
    if(left != null){
      $('countdown').textContent=String(left);
      const gauge=$('phase-progress');
      if(!gauge.hidden && p.cd_max > 0) gauge.value=Math.max(0, Math.min(p.cd_max, p.cd_max-left));
    }
    if(lastSnapshotAt && Date.now()-lastSnapshotAt > 3500) $('connection').textContent='Connection slow — still running on Pi';
  }
}, 250);
document.addEventListener('visibilitychange',()=>{ if(!document.hidden && csrf) action(async()=>{ renderState(await api('state')); subscribe(); })(); });
action(async()=>{ const session=await api('session'); csrf=session.csrf; await connected(); })();
