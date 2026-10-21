// Runs and replay: start a run on a registered recording, play it back with the kernel's node states, confirm by hand.
// Everything shown comes from the service (recognition_engine + sop_kernel); this module only displays and submits.
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(path,body){
  const response=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await response.json().catch(()=>({}));
  if(!response.ok)throw new Error(data.error||data.detail||response.statusText);
  return data;
}
const STATE={active:['进行中','blue'],done:['已完成','green'],candidate:['候选待确认','amber'],idle:['未检测到','gray'],
  manual:['需人工确认','amber'],review:['待复核','amber'],unsupported:['未配置识别','amber']};
const HINT={idle:'本轮尚未检测到该工步',active:'识别中…',manual:'视觉证据不足，由人工确认',unsupported:'工艺未配置识别方式，可人工确认',candidate:'候选证据，待确认'};
const RESULT={PASS:'证据满足本配置',FAIL:'发现流程异常',INDETERMINATE:'证据不足，需要复核'};
const STAGE={preview:'生成浏览器预览',facts:'提取画面信息',recognize:'识别',judge:'判定'};
const DECISION={accepted:'已采纳',extra:'额外动作',duplicate:'合并证据',rework:'返工',wrong_order:'顺序异常',review:'待复核',
  candidate:'候选',unmatched:'未匹配',unbound_target:'目标未绑定',observed:'已观测',rejected:'来源不符',outside:'不在本轮'};
const EVIDENCE={development:'开发信任 · 未验收',accepted:'已验收识别',manual:'人工确认',candidate:'候选 · 待确认'};
const fmt=t=>`${String(Math.floor(t/60)).padStart(2,'0')}:${(t%60).toFixed(1).padStart(4,'0')}`;
const remember={get(k){try{return localStorage.getItem(k)||'';}catch{return '';}},set(k,v){try{localStorage.setItem(k,v);}catch{}}};

const S={videos:[],catalog:null,runs:[],id:null,detail:null,overlays:[],node:null,poll:null,shown:'',frame:0,view:'cards',layout:null,atomNames:null};
// Read-only flow view uses the same canvas bundle as the editor; node colors come from the kernel snapshot.
let flowModule=null,flow=null,flowEl=null;
let built=false;

export async function open(){
  if(!built){build();built=true;}
  await refresh();
}

function build(){
  $('runs').innerHTML=`<div class="runs-layout">
  <aside class="runs-side">
    <section class="panel"><h2>新建运行</h2>
      <form id="run-form" class="run-form">
        <label>录像<select id="rf-video" required></select></label>
        <label>工艺<select id="rf-recipe"></select></label>
        <label>工位绑定<select id="rf-binding"></select></label>
        <div class="field-row"><label>开始（秒）<input id="rf-start" type="number" step="0.1" min="0" required></label>
          <label>结束（秒）<input id="rf-end" type="number" step="0.1" min="0" required></label></div>
        <label class="inline"><input id="rf-cycle" type="checkbox" checked> 本段从工序开始录起</label>
        <details class="fold" id="rf-trust-fold"><summary>开发信任<span class="fold-note" id="rf-trust-note">未选 · 未验收，仅开发演示</span></summary><div class="fold-body" id="rf-trust"></div></details>
        <button class="primary" type="submit">启动运行</button>
        <p id="rf-error" class="form-error" role="alert"></p>
      </form>
    </section>
    <section class="panel"><h2>运行记录</h2><div id="run-list"></div></section>
  </aside>
  <section id="run-view" class="run-view"><div class="empty">选择一条运行记录，或新建一轮。</div></section>
</div>`;
  $('rf-recipe').onchange=()=>{fillBindings();fillTrust();};
  window.addEventListener('resize',()=>update());
  $('run-form').onsubmit=async e=>{
    e.preventDefault();$('rf-error').textContent='';
    const [recipeId,recipeVersion]=$('rf-recipe').value.split('@'),[bindingId,bindingVersion]=$('rf-binding').value.split('@');
    try{
      const {id}=await api('/api/runs',{recipeId,recipeVersion:Number(recipeVersion),bindingId,bindingVersion:Number(bindingVersion),
        videoSha256:$('rf-video').value,start_s:Number($('rf-start').value),end_s:Number($('rf-end').value),
        cycleStartObserved:$('rf-cycle').checked,developmentTrust:[...$('rf-trust').querySelectorAll('input:checked')].map(i=>i.value)});
      S.id=id;await refresh();
    }catch(error){$('rf-error').textContent=`未能启动：${error.message}`;}
  };
}

async function refresh(){
  [S.videos,S.catalog,S.runs]=await Promise.all([api('/api/videos'),api('/api/configs'),api('/api/runs')]);
  fillForm();renderList();
  if(S.id)await loadDetail();
  clearInterval(S.poll);
  if(S.runs.some(r=>['queued','running'].includes(r.status)))S.poll=setInterval(pollRuns,1500);
}

async function pollRuns(){
  S.runs=await api('/api/runs');renderList();
  const mine=S.runs.find(r=>r.id===S.id);
  if(mine&&S.detail&&mine.status!==S.detail.run.status)await loadDetail();
  else if(mine&&['queued','running'].includes(mine.status))renderProgress(mine);
  if(!S.runs.some(r=>['queued','running'].includes(r.status)))clearInterval(S.poll);
}

function fillForm(){
  const keep=$('rf-video').value;
  $('rf-video').innerHTML=S.videos.map(v=>`<option value="${esc(v.sha256)}">${esc(v.path.split(/[\\/]/).pop())} · ${esc(v.source)}</option>`).join('');
  if(keep)$('rf-video').value=keep;
  if(!$('rf-recipe').options.length){
    $('rf-recipe').innerHTML=S.catalog.recipes.flatMap(r=>[...r.versions].reverse().map(v=>`<option value="${esc(r.id)}@${v}">${esc(r.title)} v${v}</option>`)).join('');
    fillBindings();fillTrust();
  }
}
function fillBindings(){
  const recipeId=$('rf-recipe').value.split('@')[0];
  $('rf-binding').innerHTML=S.catalog.bindings.filter(b=>b.recipeId===recipeId)
    .flatMap(b=>[...b.versions].reverse().map(v=>`<option value="${esc(b.id)}@${v}">${esc(b.title)} · ${esc(b.id)} v${v}</option>`)).join('');
}
async function fillTrust(){
  const [id,version]=$('rf-recipe').value.split('@');
  const recipe=await api(`/api/configs/recipes/${id}/${version}`);
  const checks=recipe.cards.flatMap(card=>card.checks.filter(c=>c.recognition).map(c=>({c,card})));
  $('rf-trust').onchange=()=>{const n=$('rf-trust').querySelectorAll('input:checked').length;$('rf-trust-note').textContent=`${n?`已选 ${n} 项`:'未选'} · 未验收，仅开发演示`;};
  $('rf-trust').innerHTML=checks.map(({c,card})=>
    `<label class="inline"><input type="checkbox" value="${esc(c.id)}"> ${esc(card.title.split(' · ')[0])} ${esc(c.title||c.id)}</label>`).join('');
}

function renderList(){
  $('run-list').innerHTML=S.runs.length?S.runs.map(r=>{
    const state=r.status==='done'?`${esc(RESULT[r.result?.status]||r.result?.status)} · ${r.result?.done}/${r.result?.nodes} 已完成`
      :r.status==='failed'?`失败：${esc(r.error)}`:r.status==='running'?`${esc(STAGE[r.stage]||'准备')} ${Math.round((r.progress||0)*100)}%`:'排队中';
    return `<article class="run-item ${r.id===S.id?'selected':''} ${esc(r.status)}" data-run="${esc(r.id)}" tabindex="0">
      <strong>${esc(r.recipe.title)} v${r.recipe.version}</strong>
      <small>${esc(r.video.path.split(/[\\/]/).pop())} · ${fmt(r.window.start_s)}～${fmt(r.window.end_s)}</small>
      <small>${state}</small>${r.trainingLineage?.length?'<span class="tag warn">训练回看</span>':''}
      ${r.status==='failed'?`<button class="small-button" data-retry="${esc(r.id)}">重试</button>`:''}</article>`;}).join('')
    :'<div class="empty">还没有运行记录。</div>';
  $('run-list').onclick=async e=>{
    const retry=e.target.closest('[data-retry]');
    if(retry){e.stopPropagation();await api(`/api/runs/${retry.dataset.retry}/retry`,{});await refresh();return;}
    const item=e.target.closest('[data-run]');if(item){S.id=item.dataset.run;S.node=null;renderList();await loadDetail();}
  };
  $('run-list').onkeydown=e=>{if(e.key==='Enter')e.target.closest('[data-run]')?.click();};
}

async function loadDetail(){
  S.detail=await api(`/api/runs/${S.id}`);
  const run=S.detail.run;
  if(run.status!=='done'){renderProgress(run);return;}
  S.overlays=await api(`/api/runs/${S.id}/overlays`);
  S.layout=await api(`/api/layouts/${run.recipe.id}`);
  S.atomNames??=Object.fromEntries(Object.entries((await api('/api/library')).atoms).map(([id,a])=>[id,a.name]));
  S.obs=Object.fromEntries(S.detail.judgment.observations.map(o=>[o.id,o]));
  renderView();
}

function renderProgress(run){
  $('run-view').innerHTML=`<div class="panel progress-panel"><h2>${esc(run.recipe?.title||'')} · ${esc(run.id)}</h2>
    ${run.status==='failed'?`<p class="form-error">运行失败：${esc(run.error)}</p><button data-retry-one>重试</button>`
      :`<p>${esc(STAGE[run.stage]||'排队中')}</p><progress max="1" value="${run.progress||0}"></progress>
        <p class="secondary">离线批处理：首次生成预览与提取画面信息需要几分钟，之后同一录像和模型会复用缓存。</p>`}</div>`;
  const retry=$('run-view').querySelector('[data-retry-one]');
  if(retry)retry.onclick=async()=>{await api(`/api/runs/${run.id}/retry`,{});await refresh();};
}

function renderView(){
  const {run,judgment:J}=S.detail,w=run.window;
  const done=J.nodes.filter(n=>n.final.state==='done').length;
  $('run-view').innerHTML=`<header class="run-head">
      <div><h2>${esc(run.recipe.title)} v${run.recipe.version} · 工位绑定 ${esc(run.binding.id)} v${run.binding.version}</h2>
        <small>${esc(run.video.path.split(/[\\/]/).pop())} · ${fmt(w.start_s)}～${fmt(w.end_s)} · 运行 ${esc(run.id)}${run.developmentTrust.length?` · 开发信任：${run.developmentTrust.map(esc).join('、')}`:''}</small></div>
      <div class="result ${esc(J.status)}"><strong>${esc(RESULT[J.status]||J.status)}</strong><small>${done}/${J.nodes.length} 个节点已完成</small></div>
    </header>
    ${run.trainingLineage.length?`<p class="lineage">训练回看 · 仅开发诊断：模型 ${run.trainingLineage.map(esc).join('、')} 用这段录像训练过，结果不代表识别准确率。</p>`:''}
    <div class="replay-main">
      <div class="player"><div class="video-box" id="rv-box"><video id="rv-video" controls preload="metadata" src="/api/runs/${esc(run.id)}/video"></video>
        <canvas id="rv-canvas"></canvas><div id="rv-banner" class="banner"></div></div></div>
      <div class="replay-side"><div class="view-toggle" role="group" aria-label="节点视图"><button data-rview="cards">节点卡片</button><button data-rview="flow">流程图</button></div>
        <div class="node-grid" id="rv-nodes"></div><div id="rv-flow" class="flow-host rv-flow" hidden></div><div id="rv-detail" class="node-detail" hidden></div></div>
    </div>
    <div class="lanes" id="rv-lanes"></div>`;
  const video=$('rv-video');
  video.addEventListener('loadedmetadata',()=>{if(video.currentTime<w.start_s)video.currentTime=w.start_s;update();},{once:true});
  video.addEventListener('timeupdate',update);video.addEventListener('seeked',update);
  video.addEventListener('play',()=>{const tick=()=>{update();if(!video.paused)S.frame=requestAnimationFrame(tick);};tick();});
  document.querySelectorAll('[data-rview]').forEach(b=>b.onclick=()=>{S.view=b.dataset.rview;S.shown='';update(true);});
  if(flow&&flowEl&&!document.body.contains(flowEl)){flow.destroy();flow=null;flowEl=null;}
  $('rv-nodes').onclick=e=>{const card=e.target.closest('[data-node]');if(card){S.node=Number(card.dataset.node);S.detailTab='evidence';S.prefill=null;renderDetail();update(true);}};
  renderLanes();S.shown='';update(true);if(S.node!==null)renderDetail();
}

const now=()=>{const v=$('rv-video');return v?v.currentTime:0;};
function snapshotAt(t){let s=S.detail.judgment.timeline[0];for(const x of S.detail.judgment.timeline){if(x.t<=t+1e-6)s=x;else break;}return s;}
function nodeState(i,t,snap){
  const node=S.detail.judgment.nodes[i];
  return node.observations.some(id=>S.obs[id].start_s<=t&&t<S.obs[id].end_s)?'active':snap.states[i];
}
function thumbOf(i,t){
  const node=S.detail.judgment.nodes[i];
  const finished=node.observations.map(id=>S.obs[id]).filter(o=>o.keyframe&&o.end_s<=t+1e-6);
  finished.sort((a,b)=>(b.end_s-b.start_s)-(a.end_s-a.start_s)||a.start_s-b.start_s);
  return finished[0];
}
function segmentAt(t){return S.detail.judgment.segments.find(s=>s.start_s<=t&&t<s.end_s);}

function update(force){
  if(!$('rv-video'))return;
  const t=now(),J=S.detail.judgment,snap=snapshotAt(t);
  const states=J.nodes.map((_,i)=>nodeState(i,t,snap));
  const thumbs=J.nodes.map((_,i)=>thumbOf(i,t)?.id||'');
  const signature=JSON.stringify([states,thumbs,S.node]);
  if(force===true||signature!==S.shown){S.shown=signature;renderNodes(states,thumbs,snap);}
  const segment=segmentAt(t);
  $('rv-banner').innerHTML=segment?`<strong>${esc(segment.text)}</strong><span class="badge ${esc(segment.evidence)}">${esc(EVIDENCE[segment.evidence]||segment.evidence)}</span>`:`<strong class="idle">—</strong>`;
  drawOverlay(t,segment);
  const head=$('rv-playhead');
  if(head)head.style.left=`${Math.min(Math.max((t-J.window.start_s)/(J.window.end_s-J.window.start_s),0),1)*100}%`;
}

function renderNodes(states,thumbs,snap){
  const {judgment:J}=S.detail;
  document.querySelectorAll('[data-rview]').forEach(b=>b.classList.toggle('active',b.dataset.rview===S.view));
  $('rv-nodes').hidden=S.view!=='cards';$('rv-flow').hidden=S.view!=='flow';
  if(S.view==='flow'){renderFlowView(states);return;}
  $('rv-nodes').innerHTML=J.nodes.map((n,i)=>{
    const [label,tone]=STATE[states[i]]||[states[i],'gray'];
    const thumb=thumbs[i]&&['done','candidate','manual','review'].includes(states[i]);
    const reason=states[i]==='review'&&snap.reasons[i].length?snap.reasons[i].at(-1).split('：').at(-1):HINT[states[i]]||'';
    return `<article class="node-card ${tone} ${S.node===i?'selected':''}" data-node="${i}" tabindex="0">
      <div class="node-top"><span class="node-index">${i+1}</span><strong>${esc(n.name)}</strong><span class="state ${tone}">${esc(label)}</span></div>
      ${thumb?`<div class="node-thumb"><img alt="${esc(n.name)} 关键帧" src="/api/runs/${esc(S.id)}/keyframes/${esc(thumbs[i])}.jpg"><span>${fmt(S.obs[thumbs[i]].start_s)}</span></div>`
        :`<div class="node-thumb empty-thumb">${esc(reason)}</div>`}</article>`;}).join('');
}

async function renderFlowView(states){
  const {judgment:J,run}=S.detail;
  flowModule??=await import('./canvas.bundle.js');
  const props={recipe:run.recipe,binding:run.binding,layout:S.layout,readOnly:true,atomNames:S.atomNames,
    states:Object.fromEntries(J.nodes.map((n,i)=>[n.check,states[i]])),selectedCheck:S.node!==null?J.nodes[S.node].check:null,
    onSelect:(cardId,checkId)=>{S.node=J.nodes.findIndex(n=>n.check===checkId);S.detailTab='evidence';S.prefill=null;renderDetail();update(true);}};
  if(flow&&flowEl===$('rv-flow'))flow.update(props);
  else{flow?.destroy();flowEl=$('rv-flow');flow=flowModule.mountCanvas(flowEl,props);}
}

function drawOverlay(t,segment){
  const video=$('rv-video'),canvas=$('rv-canvas'),box=$('rv-box');
  if(!video||!video.videoWidth)return;
  const W=box.clientWidth,H=box.clientHeight;
  if(canvas.width!==W||canvas.height!==H){canvas.width=W;canvas.height=H;}
  const ctx=canvas.getContext('2d');ctx.clearRect(0,0,W,H);
  if(!segment)return;
  const scale=Math.min(video.clientWidth/video.videoWidth,video.clientHeight/video.videoHeight);
  const ox=(video.clientWidth-video.videoWidth*scale)/2,oy=(video.clientHeight-video.videoHeight*scale)/2;
  let lo=0,hi=S.overlays.length-1,found=null;
  while(lo<=hi){const mid=(lo+hi)>>1;if(S.overlays[mid].t<=t+1e-6){found=S.overlays[mid];lo=mid+1;}else hi=mid-1;}
  if(!found||t-found.t>0.15)return;
  ctx.lineWidth=2;ctx.font='13px "Microsoft YaHei",sans-serif';
  for(const b of found.nodes[String(segment.node)]||[]){
    const [x0,y0,x1,y1]=b.box.map((v,k)=>v*scale+(k%2?oy:ox));
    ctx.strokeStyle='#ffd600';ctx.strokeRect(x0,y0,x1-x0,y1-y0);
    const label=b.label,tw=ctx.measureText(label).width+10;
    ctx.fillStyle='rgba(255,214,0,.9)';ctx.fillRect(x0,Math.max(0,y0-20),tw,19);
    ctx.fillStyle='#1b1b1b';ctx.fillText(label,x0+5,Math.max(14,y0-6));
  }
  const pen=found.nodes[`${segment.node}:pen`];
  if(pen){ctx.strokeStyle=pen.hidden?'#e63232':'#3cd26e';ctx.lineWidth=3;ctx.beginPath();
    ctx.arc(pen.tip[0]*scale+ox,pen.tip[1]*scale+oy,8,0,Math.PI*2);ctx.stroke();}
}

function renderLanes(){
  const {judgment:J}=S.detail,w=J.window,span=w.end_s-w.start_s;
  const color=o=>o.status==='manual'?'manual':o.trusted?'trusted':'candidate';
  $('rv-lanes').innerHTML=`<div class="lanes-head"><h3>时间轴</h3><small>绿：可信（含开发信任） · 橙：候选 · 蓝：人工确认 · 点击色块跳转</small></div>
    <div class="lanes-body"><div id="rv-playhead" class="playhead"></div>${J.nodes.map((n,i)=>`<div class="lane"><span class="lane-name">${esc(n.name)}</span><div class="lane-track">${
      n.observations.map(id=>S.obs[id]).map(o=>`<button class="bar ${color(o)}" data-seek="${o.start_s}" title="${esc(fmt(o.start_s))}～${esc(fmt(o.end_s))} · ${esc(DECISION[o.decision]||o.decision||'')}"
        style="left:${(o.start_s-w.start_s)/span*100}%;width:${Math.max((o.end_s-o.start_s)/span*100,.4)}%"></button>`).join('')}</div></div>`).join('')}</div>`;
  $('rv-lanes').onclick=e=>{const bar=e.target.closest('[data-seek]');if(bar)seek(Number(bar.dataset.seek));};
}
function seek(t){const v=$('rv-video');if(v){v.currentTime=t;update(true);}}

function renderDetail(){
  const {judgment:J,run}=S.detail,i=S.node,node=J.nodes[i],t=now(),w=J.window;
  const final=node.final,[label,tone]=STATE[final.state]||[final.state,'gray'];
  const names=J.targetNames||{},tname=x=>names[x]||x;
  const confirms=J.confirmations.filter(c=>c.type==='confirm'&&c.check===node.check);
  const revoked=new Set(J.confirmations.filter(c=>c.type==='revoke').map(c=>c.revokes));
  const req=node.requirement.type==='count'?`至少 ${node.requirement.count} 次`:`覆盖 ${node.targets.map(tname).join('、')}`;
  // A prefill (from “确认此段”) wins over the default window around the playback time.
  const pre=S.prefill?.node===i?S.prefill:null;
  const start=pre?pre.start:Math.max(w.start_s,t-2),end=pre?pre.end:Math.min(w.end_s,t+2);
  const tab=S.detailTab||'evidence';
  const tabBtn=(id,text)=>`<button type="button" role="tab" aria-selected="${id===tab}" class="tab ${id===tab?'active':''}" data-dtab="${id}">${text}</button>`;
  const panes={
    evidence:`<div class="evidence">${node.observations.map(id=>S.obs[id]).map(o=>`<div class="evidence-row">
      <button class="small-button" data-seek="${o.start_s}">${fmt(o.start_s)}～${fmt(o.end_s)}</button>
      <span>${esc(EVIDENCE[o.status]||o.status)} · ${esc(DECISION[o.decision]||o.decision||'—')}</span>
      <span>${esc(o.target?tname(o.target):o.targetOptions?.length?`${o.targetOptions.map(tname).join('／')}之一`:'—')}</span>
      ${o.status!=='manual'?`<button class="small-button" data-prefill="${esc(o.id)}">确认此段</button>`:''}</div>`).join('')||'<p class="secondary">本轮没有该工步的证据，可在“人工确认”中录入。</p>'}</div>`,
    confirm:`<form id="cf-form" class="confirm-form">
      <div class="field-row"><label>开始（秒）<input id="cf-start" type="number" step="0.1" value="${(+start).toFixed(1)}" required></label>
        <label>结束（秒）<input id="cf-end" type="number" step="0.1" value="${(+end).toFixed(1)}" required></label></div>
      ${node.targets.length>1?`<label>目标<select id="cf-target" required><option value="">请选择</option>${node.targets.map(x=>`<option value="${esc(x)}" ${(pre?.target||node.target)===x?'selected':''}>${esc(tname(x))}</option>`).join('')}</select></label>`
        :`<p class="secondary">目标：${esc(tname(node.targets[0]))}</p>`}
      <div class="radios"><label class="inline"><input type="radio" name="cf-done" value="yes" checked> 已完成</label><label class="inline"><input type="radio" name="cf-done" value="no"> 确认未做</label></div>
      <div class="field-row"><label>确认人<input id="cf-by" value="${esc(remember.get('sop-confirm-by'))}" required></label>
        <label>备注<input id="cf-note"></label></div>
      <button class="primary" type="submit">提交确认</button><small>暂无账号，确认人为自填姓名；确认只追加，撤销另记一条。默认时间段为当前播放时间前后 2 秒。</small>
      <p id="cf-error" class="form-error" role="alert"></p></form>`,
    records:confirms.length?`<div class="field-row"><label>撤销人<input id="rv-by" value="${esc(remember.get('sop-confirm-by'))}"></label><label>撤销原因<input id="rv-reason"></label></div>
      ${confirms.map(c=>`<div class="confirm-row ${revoked.has(c.n)?'revoked':''}">
      <span>#${c.n} ${fmt(c.start_s)}～${fmt(c.end_s)} · ${c.completed?'已完成':'确认未做'}${c.target?` · ${esc(tname(c.target))}`:''} · ${esc(c.by)} · ${esc(c.at)}${c.note?` · ${esc(c.note)}`:''}</span>
      ${revoked.has(c.n)?`<em>已撤销（${esc(J.confirmations.find(r=>r.type==='revoke'&&r.revokes===c.n).by)}）</em>`:`<button class="small-button" data-revoke="${c.n}">撤销</button>`}</div>`).join('')}
      <p id="rv-error" class="form-error" role="alert"></p>`:'<p class="secondary">该工步还没有人工确认记录。</p>'};
  const el=$('rv-detail');el.hidden=false;
  el.innerHTML=`<div class="detail-head"><h3>${esc(node.name)}</h3><span class="state ${tone}">${esc(label)}（整轮结论）</span><button class="small-button" data-close>关闭</button></div>
    <p class="secondary">完成条件：${esc(req)}${node.evidenceSources.includes('manual')?' · 只认人工确认':''}</p>
    ${final.kernelStatus.reasons.length?`<ul class="reasons">${final.kernelStatus.reasons.map(r=>`<li>${esc(r)}</li>`).join('')}</ul>`:''}
    <div class="tabs" role="tablist">${tabBtn('evidence',`证据 <span class="tab-n">${node.observations.length}</span>`)}${tabBtn('confirm','人工确认')}${tabBtn('records',`确认记录 <span class="tab-n">${confirms.length}</span>`)}</div>
    <div class="tab-pane">${panes[tab]}</div>`;
  el.querySelector('[data-close]').onclick=()=>{S.node=null;S.prefill=null;el.hidden=true;update(true);};
  el.onclick=async e=>{
    const d=e.target.closest('[data-dtab]');if(d){S.detailTab=d.dataset.dtab;renderDetail();return;}
    const s=e.target.closest('[data-seek]');if(s){seek(Number(s.dataset.seek));return;}
    const p=e.target.closest('[data-prefill]');
    if(p){const o=S.obs[p.dataset.prefill];S.prefill={node:i,start:o.start_s,end:o.end_s,target:o.target};S.detailTab='confirm';renderDetail();$('cf-by')?.focus();return;}
    const r=e.target.closest('[data-revoke]');
    if(r){const by=$('rv-by').value.trim();
      if(!by){$('rv-error').textContent='请填写撤销人姓名';return;}
      remember.set('sop-confirm-by',by);
      try{const result=await api(`/api/runs/${run.id}/confirmations/${r.dataset.revoke}/revoke`,{by,reason:$('rv-reason').value});applyJudgment(result.judgment);}
      catch(error){$('rv-error').textContent=error.message;}}
  };
  if(tab==='confirm')$('cf-form').onsubmit=async e=>{
    e.preventDefault();
    const by=$('cf-by').value.trim();remember.set('sop-confirm-by',by);
    try{const result=await api(`/api/runs/${run.id}/confirmations`,{check:node.check,target:$('cf-target')?.value||null,
        start_s:Number($('cf-start').value),end_s:Number($('cf-end').value),completed:el.querySelector('[name=cf-done]:checked').value==='yes',
        by,note:$('cf-note').value});
      S.prefill=null;S.detailTab='records';applyJudgment(result.judgment);}
    catch(error){$('cf-error').textContent=error.message;}
  };
}

async function applyJudgment(judgment){
  const t=now();
  S.detail.judgment=judgment;S.obs=Object.fromEntries(judgment.observations.map(o=>[o.id,o]));
  S.runs=await api('/api/runs');renderList();
  const status=document.querySelector('.run-head .result');
  if(status){const done=judgment.nodes.filter(n=>n.final.state==='done').length;
    status.className=`result ${judgment.status}`;status.innerHTML=`<strong>${esc(RESULT[judgment.status]||judgment.status)}</strong><small>${done}/${judgment.nodes.length} 个节点已完成</small>`;}
  renderLanes();renderDetail();seek(t);
}
