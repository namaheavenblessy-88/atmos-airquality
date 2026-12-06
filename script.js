'use strict';
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pollutants=['CO','NO2','NOx','Benzene'];
const assessmentKey='atmos-ngo-history';
const query = options => new URLSearchParams(options);
const jsonReq = (method,payload) => ({method,headers:{'Content-Type':'application/json'},...(payload===undefined?{}:{body:JSON.stringify(payload)})});
async function api(url,payload,method){
  const opts=method?jsonReq(method,payload):(payload===undefined?{cache:'no-store'}:jsonReq('POST',payload));
  const r=await fetch(url,opts);
  const data=await r.json();
  if(!r.ok) throw new Error(typeof data.detail==='string'?data.detail:'Check the submitted inputs.');
  return data;
}
function records(key){try{const data=JSON.parse(localStorage.getItem(key)||'[]');return Array.isArray(data)?data.filter(r=>r&&typeof r==='object'):[];}catch{return [];}}
function save(key,item){localStorage.setItem(key,JSON.stringify([item,...records(key)].slice(0,500)));}
function download(blob,name){const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function table(headers,rows){return `<div class="scroll"><table><thead><tr>${headers.map(x=>`<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(x=>`<td>${esc(x??'—')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;}
function cards(items){return `<div class="grid">${items.map(i=>`<div class="tile">${esc(i.label)}<strong>${i.value==null?'No data':`${esc(i.value)} ${esc(i.unit)}`}</strong><small>${esc(i.time??(i.samples==null?'':`${i.samples} records · ${i.basis}`))}</small></div>`).join('')}</div>`;}
function navigate(){const id=location.hash.slice(1);const active=document.querySelectorAll('main>section');const selected=[...active].find(s=>s.id===id)||$('overview');for(const s of active)s.hidden=s!==selected;for(const a of document.querySelectorAll('nav a[href^="#"]')){if(a.hash===`#${selected.id}`)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');}}
window.addEventListener('hashchange',navigate);
for(const s of document.querySelectorAll('.pollutants'))s.replaceChildren(...pollutants.map(p=>new Option(p,p)));
const pad=n=>String(n).padStart(2,'0');
function today(){const d=new Date();return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`;}
function timestamp(){const d=new Date();const [date,time]=($('stamp').value||`${today()}T${pad(d.getHours())}:${pad(d.getMinutes())}`).split('T');return `${date.split('-').reverse().join('-')} ${time.slice(0,5)}`;}

// Health & Auth state
let currentUser = null;
async function checkHealth(){
  try{
    const h=await api('/health');
    $('db-pill').textContent=h.mysql_ready?'MySQL: Connected':(h.mysql_configured?'MySQL: Error':'MySQL: Offline');
    $('db-pill').className='status-pill '+(h.mysql_ready?'ok':'warn');
  }catch{$('db-pill').textContent='DB: Unknown';}
}
function renderUser(){
  if(currentUser){
    $('user-pill').textContent=`${currentUser.username} (${currentUser.role})`;
    $('user-pill').className='status-pill ok';
    $('auth-open').textContent='Switch Role';
    $('auth-logout').hidden=false;
  }else{
    $('user-pill').textContent='Guest (Not signed in)';
    $('user-pill').className='status-pill warn';
    $('auth-open').textContent='Sign in / Role';
    $('auth-logout').hidden=true;
  }
}
async function loadMe(){
  try{const d=await api('/api/auth/me');currentUser=d.user||null;}catch{currentUser=null;}
  renderUser();
}
function showAuthTab(mode){
  const isLogin=mode==='login';
  $('login-form').hidden=!isLogin;
  $('register-form').hidden=isLogin;
  $('tab-login').className=isLogin?'':'secondary';
  $('tab-register').className=isLogin?'secondary':'';
  $('auth-msg').textContent='';
}
$('auth-open').onclick=()=>{showAuthTab('login');$('auth-dialog').showModal();};
$('auth-close').onclick=()=>$('auth-dialog').close();
$('tab-login').onclick=()=>showAuthTab('login');
$('tab-register').onclick=()=>showAuthTab('register');
$('login-form').onsubmit=async e=>{
  e.preventDefault();$('auth-msg').textContent='Signing in…';
  try{
    const d=await api('/api/auth/login',{identifier:$('login-id').value.trim(),password:$('login-pw').value});
    currentUser=d.user;renderUser();$('auth-dialog').close();loadNotes();
  }catch(err){$('auth-msg').textContent=err.message;}
};
$('register-form').onsubmit=async e=>{
  e.preventDefault();$('auth-msg').textContent='Creating account…';
  try{
    const d=await api('/api/auth/register',{username:$('reg-name').value.trim(),email:$('reg-email').value.trim(),password:$('reg-pw').value,role:$('reg-role').value});
    currentUser=d.user;renderUser();$('auth-dialog').close();loadNotes();
  }catch(err){$('auth-msg').textContent=err.message;}
};
$('auth-logout').onclick=async()=>{
  try{await api('/api/auth/logout',{});}catch{}
  currentUser=null;renderUser();loadNotes();
};
const demoCreds={admin:['admin@atmos.org','AtmosAdmin#2026'],operator:['officer@atmos.org','AtmosOfficer#2026'],viewer:['viewer@atmos.org','AtmosViewer#2026']};
document.querySelectorAll('[data-demo]').forEach(btn=>{
  btn.onclick=()=>{const [id,pw]=demoCreds[btn.dataset.demo];showAuthTab('login');$('login-id').value=id;$('login-pw').value=pw;$('login-form').requestSubmit();};
});

// Monitoring sites (MySQL)
async function loadSites(){
  const selects=[$('assessment-site'),$('batch-site'),$('note-site')];
  try{
    const d=await api('/api/sites');
    for(const sel of selects){
      const prev=sel.value;
      sel.replaceChildren(new Option('No specific site',''),...d.items.map(s=>new Option(`${s.site_name} (${s.city})`,String(s.id))));
      if(prev)sel.value=prev;
    }
  }catch{}
}
$('toggle-site-form').onclick=()=>{$('site-create-box').hidden=!$('site-create-box').hidden;$('site-msg').textContent='';};
$('save-site-btn').onclick=async()=>{
  const site_name=$('new-site-name').value.trim(), city=$('new-site-city').value.trim();
  if(!site_name||!city){$('site-msg').textContent='Enter both site name and city.';return;}
  try{
    const created=await api('/api/sites',{site_name,city});
    $('new-site-name').value='';$('new-site-city').value='';$('site-create-box').hidden=true;
    await loadSites();$('assessment-site').value=String(created.id);
    $('site-msg').textContent=`Site "${created.site_name}" saved to MySQL.`;
  }catch(err){$('site-msg').textContent=err.message;}
};

// Assessment & Explainability / What-If simulator
let model, featureSeq=0;
function syncMode(){const profile=$('mode').value==='profile';$('sensors').hidden=$('sensors').disabled=profile;$('pollutant-label').hidden=profile;$('run').disabled=!profile&&!model;}
const sensorLabels={T:'Temperature (°C)',RH:'Relative humidity (%)',AH:'Absolute humidity (AH)'};
async function loadFeatures(){
  const seq=++featureSeq;
  model=null; syncMode();
  const fields=$('sensor-fields');
  fields.textContent='Loading inputs…';
  $('model-error').textContent=''; $('model-note').hidden=true; $('model-note').textContent='';
  try{
    const d=await api('/features?'+query({pollutant:$('assessment-pollutant').value}));
    if(seq!==featureSeq)return;
    model=d;
    const input=n=>{
      const required=n===d.required_sensor;
      const limits=n==='RH'?'min="0" max="100"':n==='AH'?'min="0"':'';
      return `<label>${esc(sensorLabels[n]||n)}${required?' <span class="required-tag">Required</span>':''}<input type="number" step="any" data-index="${d.sensor_inputs.indexOf(n)}" ${limits} ${required?'required':''} placeholder="${esc(d.examples[n]==null?'Enter reading':`e.g. ${d.examples[n]}`)}"></label>`;
    };
    fields.innerHTML=`<div class="primary-sensor">${input(d.required_sensor)}</div><div class="optional-sensors"><h4>Optional readings</h4><p class="assessment-hint">Leave unknown readings blank. The model fills missing optional values.</p><div class="grid">${d.sensor_inputs.filter(n=>n!==d.required_sensor).map(input).join('')}</div></div>`;
    $('model-error').textContent=d.test_mae==null?'':`Typical error of this model: ±${Number(d.test_mae).toFixed(3)} ${d.unit} (test MAE).`;
    if(d.note){$('model-note').textContent=d.note;$('model-note').hidden=false;}
  }catch(e){if(seq===featureSeq)fields.textContent=e.message;}
  finally{if(seq===featureSeq)syncMode();}
}
function updateTimeHint(){ $('time-hint').textContent=$('stamp').value?'Using the selected local date and time.':'Using this device’s current local time.'; }
$('stamp').oninput=updateTimeHint;
$('mode').onchange=()=>{syncMode();$('assessment-result').textContent='No assessment yet.';};
$('assessment-pollutant').onchange=()=>{$('assessment-result').textContent='No assessment yet.';loadFeatures();};
$('now').onclick=()=>{$('stamp').value='';updateTimeHint();};
$('assessment-form').onkeydown=e=>{if(e.key!=='Enter'||!e.target.matches('[data-index]'))return;e.preventDefault();if(!e.target.reportValidity())return;const fields=[...$('sensor-fields').querySelectorAll('input')];(fields[fields.indexOf(e.target)+1]||$('run')).focus();};
function ngoActions(result){
  let steps;
  if(!result){
    steps=['Use the historical pattern to choose a time for on-site monitoring.', 'Collect a local reference reading and log the site, date, time, and instrument in Field Notes.', 'Do not use the historical profile to issue a public alert.'];
  }else if(result.pollutant==='CO' && result.status==='Above reference'){
    steps=['Prioritize an on-site CO measurement with a calibrated reference instrument.', 'Record the site, time, sensor condition, and any nearby sources. Repeat the reading to check whether it persists.', 'If reference measurements confirm elevated CO, follow your organization’s escalation protocol and notify the relevant local authority. Do not alert the public from this estimate alone.'];
  }else if(result.pollutant==='CO' && result.status==='Near reference'){
    steps=['Take an on-site CO measurement with a calibrated reference instrument. The estimate is within the model error of the reference, so it cannot settle whether CO is above or below it.', 'Record the site, time, sensor condition, and any nearby sources. Repeat the reading to check whether it persists.', 'Escalate only if reference measurements confirm elevated CO. Do not alert the public from this estimate alone.'];
  }else if(result.pollutant==='CO'){
    steps=['Continue routine monitoring and record the location and time.', 'Recheck if readings rise or conditions change. Use a reference instrument before making a safety decision.'];
  }else{
    steps=[`Verify ${result.pollutant} with a calibrated reference instrument. The dashboard does not assign an exceedance status for this pollutant.`, 'Record the site, time, and instrument, then compare verified readings against the applicable local standard and averaging period before escalating.'];
  }
  return `<aside class="ngo-actions"><h4>Recommended NGO actions</h4><ol>${steps.map(step=>`<li>${esc(step)}</li>`).join('')}</ol><a href="#notes">Record a follow-up in Field Notes</a></aside>`;
}
function renderDrivers(drivers){
  if(!Array.isArray(drivers)||!drivers.length)return '';
  return `<div class="whatif-box"><strong>Top model drivers</strong><div class="driver-list">${drivers.map(dr=>`<div class="driver-row"><span>${esc(dr.feature)}</span><div class="driver-track"><div class="driver-fill" style="width:${Math.min(100,dr.importance_pct)}%"></div></div><span>${esc(dr.importance_pct)}%</span></div>`).join('')}</div></div>`;
}
$('assessment-form').onsubmit=async e=>{
  e.preventDefault();const out=$('assessment-result');const pollutant=$('assessment-pollutant').value;const stamp=timestamp();const sensor=$('mode').value==='sensor';const activeModel=model;
  $('run').disabled=$('mode').disabled=$('assessment-pollutant').disabled=true;out.textContent='Preparing assessment…';
  try{
    if(!sensor){const d=await api('/monitoring/profile',{timestamp:stamp});out.innerHTML=`<h3>Historical profile</h3><p>${esc(d.timestamp)} · Historical medians, not current readings.</p>${cards(d.pollutants)}${ngoActions(null)}`;return;}
    if(!activeModel)throw new Error('Selected model unavailable.');
    const features={};for(const i of $('sensor-fields').querySelectorAll('input'))if(i.value!=='')features[activeModel.sensor_inputs[Number(i.dataset.index)]]=Number(i.value);
    const siteVal=$('assessment-site').value;const site_id=siteVal?Number(siteVal):null;
    const d=await api('/predict',{features,timestamp:stamp,pollutant,site_id});
    const band=d.error_band?`<p>Model error band: ±${esc(d.error_band)} mg/m³ around the ${esc(d.reference_mg_m3)} mg/m³ reference.</p>`:'';
    const stored=d.saved?`MySQL record #${esc(d.assessment_id)}`:`Not saved to MySQL: ${esc(d.save_error)}`;
    const primaryKey=activeModel.required_sensor;
    const whatIfHtml=`<div class="whatif-box"><label>What-If simulator (${esc(primaryKey)} ±25%) <input id="whatif-slider" type="range" min="-25" max="25" value="0" step="5"></label><small id="whatif-out" class="assessment-hint" style="margin:4px 0 0;display:block">Drag slider to test sensor sensitivity without saving extra DB rows.</small></div>`;
    out.innerHTML=`<h3>Provisional ${esc(d.pollutant)} estimate: ${esc(d.value)} ${esc(d.unit)}</h3><p>${esc(d.timestamp)} · ${esc(d.model)} · ${esc(d.status)}${d.reference_mg_m3==null?'':` · CO reference ${esc(d.reference_mg_m3)} mg/m³`}</p>${band}<p>${esc(d.ngo_recommendation)}</p>${d.note?`<p class="warn">${esc(d.note)}</p>`:''}${renderDrivers(d.top_drivers)}${whatIfHtml}${ngoActions(d)}<p>${stored}${d.missing_optional_inputs.length?` · Imputed: ${esc(d.missing_optional_inputs.join(', '))}`:''}</p><button id="pdf">Download PDF</button> <a href="/saved-assessments">Open saved records</a><p id="result-note"></p>`;
    try{save(assessmentKey,{...d,features});showAlerts();}catch{$('result-note').textContent='Browser storage unavailable.';}
    $('pdf').onclick=async()=>{try{const r=await fetch('/reports/assessment.pdf',jsonReq('POST',{features,timestamp:d.timestamp,pollutant}));if(!r.ok)throw new Error('Could not generate PDF.');download(await r.blob(),`atmos-${pollutant}-assessment.pdf`);}catch(err){$('result-note').textContent=err.message;}};
    const slider=$('whatif-slider');
    if(slider){
      slider.onchange=async()=>{
        const pct=Number(slider.value);
        const simFeatures={...features,[primaryKey]:Math.round(features[primaryKey]*(1+pct/100)*100)/100};
        $('whatif-out').textContent='Simulating…';
        try{
          const sim=await api('/predict',{features:simFeatures,timestamp:stamp,pollutant,dry_run:true});
          $('whatif-out').textContent=`At ${pct>=0?'+':''}${pct}% (${primaryKey}=${simFeatures[primaryKey]}): ${sim.value} ${sim.unit} (${sim.status})`;
        }catch(err){$('whatif-out').textContent=err.message;}
      };
    }
  }catch(err){out.textContent=err.message;}finally{$('mode').disabled=$('assessment-pollutant').disabled=false;syncMode();}
};

// Batch CSV Screening
$('batch-sample').onclick=()=>{
  const sample='timestamp,PT08.S1(CO),PT08.S2(NMHC),PT08.S3(NOx),PT08.S4(NO2),PT08.S5(O3),T,RH,AH\n06-12-2026 09:00,1730,1150,630,1350,1350,24,48,1.2\n06-12-2026 10:00,2100,1380,520,1520,1610,27,42,1.3\n06-12-2026 11:00,1200,880,820,1080,950,22,55,1.1\n';
  download(new Blob([sample],{type:'text/csv;charset=utf-8'}),'atmos-batch-sample.csv');
};
$('batch-run').onclick=async()=>{
  const file=$('batch-file').files?.[0];
  const out=$('batch-result');
  if(!file){out.textContent='Choose a CSV file first (or click "Download sample CSV").';return;}
  out.textContent='Running batch predictions…';
  try{
    const csv_text=await file.text();
    const siteVal=$('batch-site').value;
    const d=await api('/predict/batch',{pollutant:$('batch-pollutant').value,csv_text,save_to_db:$('batch-save').checked,site_id:siteVal?Number(siteVal):null});
    out.innerHTML=`<p><strong>${esc(d.valid_rows)}/${esc(d.total_rows)} rows valid</strong> · Saved to MySQL: ${esc(d.saved_count)} · Above reference: ${esc(d.above_reference_count)} · Avg: ${esc(d.avg_value??'—')} ${esc(d.unit)} · Max: ${esc(d.max_value??'—')} ${esc(d.unit)}</p>${table(['Row','Timestamp',`Estimate (${d.unit})`,'Status','MySQL ID','Error'],d.rows.map(r=>[r.row,r.timestamp,r.value,r.status,r.assessment_id,r.error]))}`;
  }catch(err){out.textContent=err.message;}
};

function chart(d){
  const ps=d.points;const max=Math.max(1,...ps.map(p=>p.value??0))*1.08;const x=i=>58+665*i/Math.max(1,ps.length-1);const y=v=>183-160*v/max;let path='',dots='',connected=false;
  ps.forEach((p,i)=>{if(!Number.isFinite(p.value)){connected=false;return;}path+=`${connected?'L':'M'}${x(i)} ${y(p.value)} `;connected=true;dots+=`<circle cx="${x(i)}" cy="${y(p.value)}" r="4"><title>${esc(p.time)}: ${esc(p.value)} ${esc(d.unit)}</title></circle>`;});
  const grid=[0,max/2,max].map(v=>`<line x1="58" x2="723" y1="${y(v)}" y2="${y(v)}"/><text x="53" y="${y(v)+4}" text-anchor="end">${v.toFixed(1)}</text>`).join('');
  return `${dots?`<div class="scroll"><svg viewBox="0 0 760 220" role="img" aria-label="${esc(d.pollutant)} in ${esc(d.unit)}">${grid}<path d="${path}"/>${dots}<text x="58" y="207">${esc(ps[0].time.replace('T',' '))}</text><text x="723" y="207" text-anchor="end">${esc(ps.at(-1).time.replace('T',' '))}</text></svg></div>`:'<p>No values in this range.</p>'}<details><summary>View chart values</summary>${table(['Time',d.unit],ps.map(p=>[p.time.replace('T',' '),p.value]))}</details>`;
}
let trendSeq=0;
async function trend(){const seq=++trendSeq;const saved=$('source').value==='saved';const profile=$('source').value==='profile';const options={pollutant:$('trend-pollutant').value,resolution:$('resolution').value};const day=$('trend-day').value||((saved||profile)?today():'');if(day)options.day=day;const out=$('trend-result');out.textContent='Loading…';try{const d=await api((profile?'/monitoring/historical-estimate':saved?'/monitoring/saved-co-trends':'/monitoring/trends')+'?'+query(options));if(seq!==trendSeq)return;if(saved&&!d.saved_count){out.textContent=`No saved ${options.pollutant} estimates in this date range.`;return;}out.innerHTML=`<h3>${esc(d.pollutant)} · ${esc(d.unit)}</h3>${saved?`<p>${esc(d.saved_count)} saved assessments.</p>`:''}${profile?`<p><strong>Historical estimate, not a current measurement.</strong> ${esc(d.method)}</p>`:''}${chart(d)}`;}catch(e){if(seq===trendSeq)out.textContent=e.message;}}
function sourceNote(){ $('resolution').disabled=$('source').value==='profile'; if($('resolution').disabled){$('resolution').value='hourly';$('trend-note').textContent='Blank date uses today. Shows a 24-hour historical estimate; no sensor or MySQL row required.';return;} $('trend-note').textContent=$('source').value==='saved'?'Blank date uses today. Points are averages of saved estimates, not live measurements.':'Blank date uses the latest archived day for the selected pollutant.'; }
$('source').onchange=()=>{$('trend-day').value='';$('resolution').value=$('source').value==='saved'?'hourly':'daily';sourceNote();trend();};
$('trend-form').onsubmit=e=>{e.preventDefault();trend();};
let forecastSeq=0;
async function forecast(){const seq=++forecastSeq;const out=$('forecast-result');out.textContent='Loading…';try{const d=await api('/monitoring/forecast?'+query({pollutant:$('forecast-pollutant').value}));if(seq!==forecastSeq)return;out.innerHTML=`<p>Archive cutoff: ${esc(d.cutoff)} · Backtest MAE: ${esc(d.backtest_mae??'Unavailable')} ${esc(d.unit)} (${esc(d.backtest_scored)} hours).</p><p>${esc(d.method)}</p>${chart(d)}`;}catch(e){if(seq===forecastSeq)out.textContent=e.message;}}
$('forecast-form').onsubmit=e=>{e.preventDefault();forecast();};
async function summary(){try{const d=await api('/monitoring/summary');$('summary').innerHTML=`<p>${esc(d.first)} to ${esc(d.last)} · Archive time</p>${cards(d.pollutants)}<p>Latest historical CO: ${esc(d.co_status)} · Reference ${esc(d.co_reference)} mg/m³</p>`;$('archived-alerts').innerHTML=`<p>${esc(d.co_above_count)} archived hours above reference.</p>${table(['Time','CO (mg/m³)'],d.recent_high_co.map(r=>[r.time,r.value]))}`;}catch(e){$('summary').textContent=$('archived-alerts').textContent=e.message;}}
function showAlerts(){const r=records(assessmentKey).filter(x=>(x.pollutant??'CO')==='CO'&&(x.status==='Above reference'||x.status==='Near reference')).slice(0,12);$('local-alerts').innerHTML=r.length?table(['Time','CO (mg/m³)','Status','Follow-up'],r.map(x=>[x.timestamp??x.date,x.value,x.status,x.ngo_recommendation])):'<p>No flagged estimates in this browser.</p>';}

// MySQL-backed Field Notes CRUD
function syncCustomAction(){
  const custom=$('action').value==='custom';
  $('custom-action-label').hidden=!custom;
  $('custom-action').disabled=!custom;
  $('custom-action').required=custom;
}
$('action').onchange=syncCustomAction;
$('note-filter').onchange=loadNotes;
if(location.hash==='#field-notes')location.replace('#notes');
async function loadNotes(){
  const filter=$('note-filter').value;
  $('notes-list').textContent='Loading MySQL field notes…';
  try{
    const d=await api('/api/field-notes'+(filter?'?'+query({status:filter}):''));
    const items=d.items||[];
    $('notes-count').textContent=`(${items.length})`;
    $('notes-list').innerHTML=items.length?`<div class="note-grid">${items.map(x=>{
      const canModify=currentUser&&(currentUser.role==='admin'||(currentUser.role==='operator'&&x.user_id===currentUser.id));
      return `<article class="note-card"><div class="note-head"><h4>${esc(x.monitoring_area)}</h4><span class="note-status">${esc(x.status)}</span></div><p><strong>Planned action:</strong> ${esc(x.planned_action)}</p>${x.details?`<p class="assessment-hint">${esc(x.details)}</p>`:''}<small class="assessment-hint">By ${esc(x.author||'System')}${x.site_name?` · ${esc(x.site_name)}`:''}</small>${canModify?`<div class="note-actions"><select data-note-status="${esc(x.id)}" aria-label="Status">${['Pending','Verified','Closed'].map(s=>`<option ${s===x.status?'selected':''}>${s}</option>`).join('')}</select><button type="button" class="secondary" data-update-note="${esc(x.id)}">Update</button><button type="button" class="danger" data-delete-note="${esc(x.id)}">Delete</button></div>`:''}</article>`;
    }).join('')}</div>`:'<p>No field notes found in MySQL. Sign in as Operator or Admin to add one above.</p>';
  }catch(err){$('notes-list').textContent=err.message;}
}
$('notes-list').onclick=async e=>{
  const upd=e.target.closest('[data-update-note]');
  if(upd){
    const id=upd.dataset.updateNote;
    const status=$(`notes-list`).querySelector(`[data-note-status="${id}"]`).value;
    try{await api(`/api/field-notes/${id}`,{status},'PATCH');$('notes-message').textContent=`Note #${id} updated to ${status}.`;loadNotes();}
    catch(err){$('notes-message').textContent=err.message;}
    return;
  }
  const del=e.target.closest('[data-delete-note]');
  if(!del)return;
  const id=del.dataset.deleteNote;
  if(!window.confirm(`Delete field note #${id} from MySQL?`))return;
  try{await api(`/api/field-notes/${id}`,undefined,'DELETE');$('notes-message').textContent=`Note #${id} deleted.`;loadNotes();}
  catch(err){$('notes-message').textContent=err.message;}
};
$('clear-notes').onclick=loadNotes;
$('notes-form').onsubmit=async e=>{
  e.preventDefault();
  if(!currentUser||currentUser.role==='viewer'){$('notes-message').textContent='Sign in as Operator or Admin to save field notes to MySQL.';$('auth-open').click();return;}
  const monitoring_area=$('area').value.trim(), planned_action=$('action').value==='custom'?$('custom-action').value.trim():$('action').value;
  if(!monitoring_area||!planned_action){$('notes-message').textContent='Enter a monitoring area and a planned action.';return;}
  const siteVal=$('note-site').value;
  try{
    await api('/api/field-notes',{monitoring_area,planned_action,status:$('note-status').value,details:$('note-detail').value.trim()||null,site_id:siteVal?Number(siteVal):null});
    e.target.reset();syncCustomAction();$('note-filter').value='';$('notes-message').textContent='Field note saved to MySQL.';loadNotes();
  }catch(err){$('notes-message').textContent=err.message;}
};

$('export').onclick=()=>{const cell=v=>{let s=String(v??'');if(/^\s*[=+\-@]/.test(s)||/^[\t\r\n]/.test(s))s="'"+s;return `"${s.replace(/"/g,'""')}"`;};const rows=[['Time','Pollutant','Estimate','Unit','Model','Status','Saved in MySQL'],...records(assessmentKey).map(x=>[x.timestamp??x.date,x.pollutant??'CO',x.value,x.unit??'mg/m³',x.model,x.status,x.saved==null?'Unknown':x.saved?'Yes':'No'])];download(new Blob([rows.map(r=>r.map(cell).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}),'atmos-assessments.csv');};
async function metrics(){
  const out=$('metrics-result');
  out.textContent='Loading model metrics…';
  const units={CO:'mg/m³',NO2:'µg/m³',NOx:'ppb',Benzene:'µg/m³'};
  const n=v=>v==null?null:Number(v).toFixed(3);
  const sections=await Promise.all(pollutants.map(async p=>{
    const heading=`<h4>${esc(p)} · ${esc(units[p])}</h4>`;
    try{
      const d=await api('/metrics?'+query({pollutant:p}));
      const rows=(d.models||[]).map(r=>[r.name+(r.name===d.selected?' · selected':''),n(r.validation_mae),n(r.mae),n(r.mse),n(r.rmse),n(r.r2)]);
      const single=d.single_sensor_r2==null?'':`<p>Primary sensor alone: R² = ${Number(d.single_sensor_r2).toFixed(2)} on the test block (1.00 means the target is a deterministic function of that sensor).</p>`;
      return `<section>${heading}<p>${esc(d.evaluation_note||d.message||'')}</p>${single}${d.note?`<p class="warn">${esc(d.note)}</p>`:''}${rows.length?table(['Model','CV MAE','Test MAE','Test MSE','Test RMSE','Test R²'],rows):'<p>No metrics available.</p>'}</section>`;
    }catch(e){return `<section>${heading}<p>${esc(e.message)}</p></section>`;}
  }));
  out.innerHTML=sections.join('');
}
navigate();checkHealth();loadMe();loadSites();sourceNote();loadFeatures();summary();trend();forecast();metrics();showAlerts();loadNotes();
