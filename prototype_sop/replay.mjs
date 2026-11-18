// Runs and replay: start a run on a registered recording, play it back with the kernel's node states, confirm by hand.
// Everything shown comes from the service (recognition_engine + sop_kernel); this module only displays and submits.
import {SHORTCUTS,SPEEDS,alertsBetween,boundaries,findings,jumpTarget,keyAction,rulerTicks,snapPoints,snapTime,stepSpeed,summarize} from './replay_model.mjs';
import {RESERVED,TRUTH_KEYS,completeHere,createEditor,dragEdge,fillGaps,finishDrag,followView,isDirty,laneOf,laneScore,missingNodes,moveEdge,nextNode,orderIssues,panView,payload as truthRows,problem,progress,redo as redoTruth,removeRow,replaceAll,restorable,rowAfter,setFields,setLabel,startHere,truthKey,undo as undoTruth,viewOf,zoomView} from './truth_model.mjs';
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
const remember={get(k){try{return localStorage.getItem(k)||'';}catch{return '';}},set(k,v){try{localStorage.setItem(k,v);}catch{}},del(k){try{localStorage.removeItem(k);}catch{}}};

const S={videos:[],catalog:null,runs:[],id:null,recipe:null,onlyRecipe:true,detail:null,overlays:[],node:null,poll:null,shown:'',frame:0,view:'cards',layout:null,atomNames:null,
  findings:[],edges:[],lastT:null,alertTimer:0,speed:1,lmode:'recognized',truth:null,ed:null,savedRows:[],lane:null,truthError:'',scrub:null,
  zoom:null,tview:remember.get('sop-truth-view')==='list'?'list':'lanes',loop:false,nextPick:null,restored:null,baseRows:[]};
// Read-only flow view uses the same canvas bundle as the editor; node colors come from the kernel snapshot.
let flowModule=null,flow=null,flowEl=null;
let built=false;

// options.recipe: the recipe chosen in the top bar; options.action: 'new' opens the form, 'latest' the newest finished run;
// options.run: open that run (e.g. from a regression comparison).
export async function open(options={}){
  if(!built){build();built=true;}
  const switched=options.recipe&&options.recipe!==S.recipe;
  if(options.recipe)S.recipe=options.recipe;
  await refresh();
  const mineDone=S.runs.filter(r=>r.status==='done'&&r.recipe.id===S.recipe);
  const current=S.runs.find(r=>r.id===S.id);
  if(options.action==='latest'||!S.id||(switched&&current?.recipe.id!==S.recipe)){
    S.id=mineDone[0]?.id||null;S.node=null;renderList();
    if(S.id)await loadDetail();else renderEmpty();
  }
  if(options.run&&S.runs.some(r=>r.id===options.run)&&options.run!==S.id&&confirmDiscard()){S.id=options.run;S.node=null;renderList();await loadDetail();}
  if(options.action==='new')openForm();
}

function build(){
  $('runs').innerHTML=`<div class="runs-layout">
  <aside class="runs-side panel">
    <div class="side-head"><h2>运行记录</h2><button class="primary" id="rf-open">＋ 新建运行</button></div>
    <label class="inline micro"><input type="checkbox" id="rl-mine" checked> 只看当前工艺</label>
    <div id="run-list"></div>
  </aside>
  <section id="run-view" class="run-view"></section>
</div>
<dialog id="run-dialog" class="dialog">
  <form id="run-form" class="run-form"><h2>新建运行</h2>
    <p class="secondary">选择一段已登记的录像，按指定版本的工艺和工位绑定自动识别并判定。处理在后台进行，可以关掉本窗口。</p>
    <label>录像<select id="rf-video" required></select></label>
    <div class="field-row"><label>工艺版本<select id="rf-recipe"></select></label><label>工位绑定<select id="rf-binding"></select></label></div>
    <div class="field-row"><label>开始（秒）<input id="rf-start" type="number" step="0.1" min="0" required></label>
      <label>结束（秒）<input id="rf-end" type="number" step="0.1" min="0" required></label></div>
    <p class="micro" id="rf-hint"></p>
    <label class="inline"><input id="rf-cycle" type="checkbox" checked> 本段从工序开始录起</label>
    <details class="fold" id="rf-trust-fold"><summary>开发信任<span class="fold-note" id="rf-trust-note">未选 · 未验收，仅开发演示</span></summary><div class="fold-body" id="rf-trust"></div></details>
    <p id="rf-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" id="rf-cancel">取消</button><button class="primary" type="submit">启动运行</button></div>
  </form>
</dialog>`;
  $('rf-recipe').onchange=()=>{fillBindings();fillTrust();prefillWindow();};
  $('rf-video').onchange=prefillWindow;
  $('rf-open').onclick=openForm;
  $('rf-cancel').onclick=()=>$('run-dialog').close();
  $('rl-mine').onchange=e=>{S.onlyRecipe=e.target.checked;renderList();};
  window.addEventListener('resize',()=>{fitPlayer();update();});
  document.addEventListener('keydown',onKey);
  $('run-form').onsubmit=async e=>{
    e.preventDefault();$('rf-error').textContent='';
    const [recipeId,recipeVersion]=$('rf-recipe').value.split('@'),[bindingId,bindingVersion]=$('rf-binding').value.split('@');
    try{
      const {id}=await api('/api/runs',{recipeId,recipeVersion:Number(recipeVersion),bindingId,bindingVersion:Number(bindingVersion),
        videoSha256:$('rf-video').value,start_s:Number($('rf-start').value),end_s:Number($('rf-end').value),
        cycleStartObserved:$('rf-cycle').checked,developmentTrust:[...$('rf-trust').querySelectorAll('input:checked')].map(i=>i.value)});
      $('run-dialog').close();S.id=id;S.node=null;await refresh();
    }catch(error){$('rf-error').textContent=`未能启动：${error.message}`;}
  };
}

function renderEmpty(){
  $('run-view').innerHTML=`<div class="empty"><strong>${S.runs.some(r=>r.recipe.id===S.recipe)?'从左侧选一条运行记录查看回放':'当前工艺还没有运行记录'}</strong>
    <span>运行＝用一段录像按工艺自动识别并判定。处理完成后可以回放视频、查看每个工步的证据，并人工确认。</span>
    <button class="primary" data-new-run>＋ 新建运行</button></div>`;
  $('run-view').querySelector('[data-new-run]').onclick=openForm;
}

function openForm(){
  // Default to the newest published version of the recipe chosen in the top bar.
  const entry=S.catalog.recipes.find(r=>r.id===S.recipe);
  if(entry)$('rf-recipe').value=`${entry.id}@${Math.max(...entry.versions)}`;
  fillBindings();fillTrust();prefillWindow();
  $('rf-error').textContent='';$('run-dialog').showModal();
}
function prefillWindow(){
  // Reuse the time window of the latest run on the same recording and recipe, if any.
  const recipeId=$('rf-recipe').value.split('@')[0],video=$('rf-video').value;
  const last=S.runs.find(r=>r.recipe.id===recipeId&&r.video.sha256===video);
  if(last){$('rf-start').value=last.window.start_s;$('rf-end').value=last.window.end_s;}
  $('rf-hint').textContent=last?`已沿用上次对这段录像的时间段（运行 ${last.id}），可修改。`:'填写要核对的时间段（秒）。不确定时，可先用播放器查看工序开始和结束的时间。';
}

async function refresh(){
  [S.videos,S.catalog,S.runs]=await Promise.all([api('/api/videos'),api('/api/configs'),api('/api/runs')]);
  fillForm();renderList();
  if(S.id)await loadDetail();else renderEmpty();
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
  const runs=S.onlyRecipe?S.runs.filter(r=>r.recipe.id===S.recipe):S.runs;
  $('run-list').innerHTML=runs.length?runs.map(r=>{
    const state=r.status==='done'?`${esc(RESULT[r.result?.status]||r.result?.status)} · ${r.result?.done}/${r.result?.nodes} 已完成`
      :r.status==='failed'?`失败：${esc(r.error)}`:r.status==='running'?`${esc(STAGE[r.stage]||'准备')} ${Math.round((r.progress||0)*100)}%`:'排队中';
    return `<article class="run-item ${r.id===S.id?'selected':''} ${esc(r.status)}" data-run="${esc(r.id)}" tabindex="0">
      <span class="dotline"><span class="run-dot ${esc(r.status==='done'?r.result?.status:r.status)}"></span><strong>${esc(r.recipe.title)} v${r.recipe.version}</strong></span>
      <small>${esc(r.video.path.split(/[\\/]/).pop())} · ${fmt(r.window.start_s)}～${fmt(r.window.end_s)}</small>
      <small>${state}</small>${r.trainingLineage?.length?'<span class="tag warn">训练回看</span>':''}${r.shadow?`<span class="tag" title="${esc(r.shadow.label)}">影子运行 · 仅对比</span>`:''}
      ${r.status==='failed'?`<button class="small-button" data-retry="${esc(r.id)}">重试</button>`:''}</article>`;}).join('')
    :`<div class="empty">${S.runs.length?'当前工艺还没有运行记录。':'还没有运行记录。'}<br>点上方“＋ 新建运行”开始。</div>`;
  $('run-list').onclick=async e=>{
    const retry=e.target.closest('[data-retry]');
    if(retry){e.stopPropagation();await api(`/api/runs/${retry.dataset.retry}/retry`,{});await refresh();return;}
    const item=e.target.closest('[data-run]');if(item&&item.dataset.run!==S.id&&confirmDiscard()){S.id=item.dataset.run;S.node=null;renderList();await loadDetail();}
  };
  $('run-list').onkeydown=e=>{if(e.key==='Enter')e.target.closest('[data-run]')?.click();};
}

async function loadDetail(){
  const other=S.detail?.run.id!==S.id;
  S.detail=await api(`/api/runs/${S.id}`);
  if(other){S.lmode='recognized';S.ed=null;S.truth=null;S.lane=null;S.truthError='';S.zoom=null;S.loop=false;}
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
  S.findings=findings(J);S.edges=boundaries(J.observations,J.window);S.lastT=null;
  $('run-view').innerHTML=`<header class="run-head">
      <div><h2>${esc(run.recipe.title)} v${run.recipe.version} · 工位绑定 ${esc(run.binding.id)} v${run.binding.version}</h2>
        <small title="${esc(run.video.path)}">${esc(run.video.path.split(/[\\/]/).pop())} · ${fmt(w.start_s)}～${fmt(w.end_s)} · 运行 ${esc(run.id)}${run.developmentTrust.length?` · 开发信任 ${run.developmentTrust.length} 项`:''}</small></div>
      ${run.shadow?`<p class="lineage" title="${esc(run.shadow.label)}">影子运行 · 只用于版本对比<br><small>${esc(run.shadow.label)}；不能人工确认</small></p>`:''}
      ${run.trainingLineage.length?`<p class="lineage" title="模型 ${run.trainingLineage.map(esc).join('、')} 用这段录像训练过">训练回看 · 仅开发诊断<br><small>结果不代表识别准确率</small></p>`:''}
      <div class="result ${esc(J.status)}"><strong>${esc(RESULT[J.status]||J.status)}</strong><small>${done}/${J.nodes.length} 个工步已完成</small></div>
    </header>
    <details class="findings" id="rv-findings"${remember.get('sop-findings-open')==='1'?' open':''}></details>
    <div class="replay-main">
      <div class="player"><div class="video-box" id="rv-box"><video id="rv-video" controls preload="metadata" src="/api/runs/${esc(run.id)}/video"></video>
        <canvas id="rv-canvas"></canvas><div id="rv-banner" class="banner"></div><div id="rv-alert" class="video-alert" role="status" hidden></div></div>
        <div class="player-bar" id="rv-bar">
          <button type="button" data-act="prev" title="上一个证据边界（[）">⏮</button>
          <button type="button" data-act="toggle" id="rv-toggle" title="播放／暂停（空格）">▶</button>
          <button type="button" data-act="next" title="下一个证据边界（]）">⏭</button>
          <span class="clock" id="rv-clock"></span>
          <select id="rv-speed" class="speed" title="播放速度（- / +）" aria-label="播放速度">${SPEEDS.map(s=>`<option value="${s}">${s}×</option>`).join('')}</select>
          <span class="keys" tabindex="0" aria-label="快捷键" title="快捷键&#10;${esc(SHORTCUTS.map(([k,v])=>`${k}：${v}`).join('\n'))}">⌨</span>
        </div></div>
      <div class="replay-right">
        <div class="replay-side"><div class="side-bar" id="rv-sidebar"><div class="view-toggle" role="group" aria-label="工步视图"><button data-rview="cards">节点卡片</button><button data-rview="flow">流程图</button></div><small>点工步查看证据、人工确认</small></div>
          <div class="node-grid" id="rv-nodes"></div><div id="rv-flow" class="flow-host rv-flow" hidden></div><div id="rv-detail" class="node-detail" hidden></div></div>
        <div class="lanes" id="rv-lanes"></div></div>
    </div>`;
  const video=$('rv-video');
  video.addEventListener('loadedmetadata',()=>{if(video.currentTime<w.start_s)video.currentTime=w.start_s;video.playbackRate=S.speed;fitPlayer();update();},{once:true});
  video.addEventListener('timeupdate',update);video.addEventListener('seeking',()=>{S.lastT=null;});video.addEventListener('seeked',()=>{S.lastT=null;update();});
  video.addEventListener('play',()=>{const tick=()=>{update();if(!video.paused)S.frame=requestAnimationFrame(tick);};tick();});
  video.addEventListener('play',renderBar);video.addEventListener('pause',renderBar);video.addEventListener('ratechange',renderBar);
  $('rv-bar').onclick=e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.dataset.act==='toggle')toggle();
    else jump(b.dataset.act==='next'?1:-1);
  };
  $('rv-speed').onchange=e=>{setSpeed(Number(e.target.value));e.target.blur();};
  renderFindings();renderBar();
  document.querySelectorAll('[data-rview]').forEach(b=>b.onclick=()=>{S.view=b.dataset.rview;S.shown='';update(true);});
  if(flow&&flowEl&&!document.body.contains(flowEl)){flow.destroy();flow=null;flowEl=null;}
  $('rv-nodes').onclick=e=>{const card=e.target.closest('[data-node]');if(card){S.node=Number(card.dataset.node);S.detailTab='evidence';S.prefill=null;renderDetail();update(true);}};
  $('rv-lanes').addEventListener('wheel',onLanesWheel,{passive:false});
  renderLanes();S.shown='';update(true);if(S.node!==null)renderDetail();
}

// The player is as wide as the video at full height (the reference recording is portrait), within 22–60% of the row.
function fitPlayer(){
  const v=$('rv-video'),main=document.querySelector('.replay-main');
  if(!v||!v.videoWidth||!main)return;
  main.style.setProperty('--video-w',`${Math.round(main.clientHeight*v.videoWidth/v.videoHeight)}px`);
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
  const signature=JSON.stringify([states,thumbs,S.node,snap.next]);
  if(force===true||signature!==S.shown){S.shown=signature;renderNodes(states,thumbs,snap);}
  const segment=segmentAt(t);
  $('rv-banner').innerHTML=segment?`<strong>${esc(segment.text)}</strong><span class="badge ${esc(segment.evidence)}">${esc(EVIDENCE[segment.evidence]||segment.evidence)}</span>`:`<strong class="idle">—</strong>`;
  drawOverlay(t,segment);
  // Seeks clear lastT, so only time that played through can raise a pop-up.
  if(S.lastT!==null)showAlerts(alertsBetween(J.observations,S.lastT,t));
  S.lastT=t;
  $('rv-clock').textContent=fmt(t);
  const video=$('rv-video');
  // Zoomed in: the view moves along with playback.
  if(S.zoom&&!video.paused&&!S.scrub){const v=followView(S.zoom,J.window,t);if(v!==S.zoom){S.zoom=v;renderLanes();return;}}
  const loop=loopSpan();if(loop&&!video.paused&&!S.scrub&&t>loop.b){video.currentTime=loop.a;S.lastT=null;}
  const pick=$('tb-next');
  if(pick&&S.nextPick==null&&document.activeElement!==pick){const k=nextNode(S.ed.rows,J.nodes,t),v=k==null?'':String(k);if(pick.value!==v)pick.value=v;}
  placePlayhead(S.scrub?S.scrub.t:t);
}

function renderNodes(states,thumbs,snap){
  const {judgment:J}=S.detail;
  document.querySelectorAll('[data-rview]').forEach(b=>b.classList.toggle('active',b.dataset.rview===S.view));
  const detail=S.node!==null;
  $('rv-sidebar').hidden=detail;$('rv-nodes').hidden=detail||S.view!=='cards';$('rv-flow').hidden=detail||S.view!=='flow';$('rv-detail').hidden=!detail;
  if(detail)return;
  if(S.view==='flow'){renderFlowView(states);return;}
  $('rv-nodes').innerHTML=J.nodes.map((n,i)=>{
    const [label,tone]=STATE[states[i]]||[states[i],'gray'];
    const thumb=thumbs[i]&&['done','candidate','manual','review'].includes(states[i]);
    const reason=states[i]==='review'&&snap.reasons[i].length?snap.reasons[i].at(-1).split('：').at(-1):HINT[states[i]]||'';
    // Kernel's next steps: prerequisites done, not yet complete (only on nodes not already showing progress).
    const next=['idle','unsupported','manual'].includes(states[i])&&(snap.next||[]).find(x=>x.check===n.check&&(!n.target||!x.targets.length||x.targets.includes(n.target)));
    return `<article class="node-card ${tone} ${S.node===i?'selected':''}" data-node="${i}" tabindex="0">
      <div class="node-top"><span class="node-index">${i+1}</span><strong>${esc(n.name)}</strong><span class="state ${tone}">${esc(label)}</span>${next?'<span class="tag next" title="前置已完成，可以做了">可做</span>':''}</div>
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

const LANE_HEAD=mode=>`<div class="lanes-head"><h3>时间轴</h3><div class="view-toggle" role="group" aria-label="时间轴内容">
    <button type="button" data-lmode="recognized" class="${mode==='recognized'?'active':''}">识别结果</button>
    <button type="button" data-lmode="truth" class="${mode==='truth'?'active':''}" title="人工核对每个工步实际发生的时间段，作为评测识别的真值">真值修正</button></div>
    <button type="button" class="snap-toggle ${snapOn()?'on':''}" data-snap aria-pressed="${snapOn()}" title="拖动红色播放头时，靠近片段边界自动吸附（拖动时按住 Alt 临时不吸附）">吸附${snapOn()?'：开':'：关'}</button>
    <span class="zoom-tools" role="group" aria-label="时间轴缩放"><button type="button" data-zoom="out" title="缩小（Ctrl + 滚轮）" ${S.zoom?'':'disabled'}>－</button><button type="button" data-zoom="in" title="以播放位置为中心放大（Ctrl + 滚轮以鼠标处为中心）">＋</button><button type="button" data-zoom="all" ${S.zoom?'':'disabled'} title="显示整段">全部</button>${S.zoom?`<small>${fmt(S.zoom.start_s)}～${fmt(S.zoom.end_s)} · Shift + 滚轮左右移动</small>`:''}</span>`;
// Above the lanes: a time ruler with the red playhead's grip; drag it (or anywhere on the ruler) to scrub.
const RULER=`<div class="ruler" id="rv-ruler" title="拖动红色播放头或在刻度上拖动来定位；靠近片段边界会吸附，按住 Alt 不吸附"><div class="ruler-ticks" id="rv-ticks"></div>
    <div class="playhead-grip" id="rv-grip"><span class="grip-label" id="rv-grip-label"></span></div></div>`;
const snapOn=()=>remember.get('sop-timeline-snap')!=='off';
// Header actions shared by both timeline modes; true when the click was one of them.
function laneHeadAction(e){
  const mode=e.target.closest('[data-lmode]');if(mode){setLaneMode(mode.dataset.lmode);return true;}
  if(e.target.closest('[data-snap]')){remember.set('sop-timeline-snap',snapOn()?'off':'on');renderLanes();return true;}
  const zoom=e.target.closest('[data-zoom]');
  if(zoom){const w=S.detail.judgment.window,v=viewW();
    S.zoom=zoom.dataset.zoom==='all'?null:zoomView(S.zoom,w,zoom.dataset.zoom==='in'?2:0.5,zoom.dataset.zoom==='in'?now():(v.start_s+v.end_s)/2);
    renderLanes();return true;}
  return false;
}
// The part of the window on screen (zoomed in, or all of it) and a span's place in it.
const viewW=()=>viewOf(S.zoom,S.detail.judgment.window);
function placeAt(a,b,min){const v=viewW(),span=v.end_s-v.start_s;return `left:${(a-v.start_s)/span*100}%;width:${Math.max((b-a)/span*100,min)}%`;}
// Ctrl + wheel zooms around the pointer; Shift + wheel pans while zoomed in.
function onLanesWheel(e){
  if(!e.ctrlKey&&!(e.shiftKey&&S.zoom))return;
  const ruler=$('rv-ruler');if(!ruler||!S.detail)return;
  e.preventDefault();
  const w=S.detail.judgment.window,v=viewW(),span=v.end_s-v.start_s,box=ruler.getBoundingClientRect();
  const at=v.start_s+Math.min(Math.max((e.clientX-box.left)/box.width,0),1)*span,d=e.deltaY||e.deltaX;
  if(!d)return;
  S.zoom=e.ctrlKey?zoomView(S.zoom,w,d<0?1.5:1/1.5,at):panView(S.zoom,w,Math.sign(d)*span*0.15);
  renderLanes();
}

function renderLanes(){
  $('rv-lanes').classList.toggle('truth-mode',S.lmode==='truth');
  if(S.lmode==='truth'&&S.ed)return renderTruthLanes();
  const {judgment:J}=S.detail,w=J.window,span=w.end_s-w.start_s;
  const color=o=>o.status==='manual'?'manual':o.trusted?'trusted':'candidate';
  const flag=o=>({wrong_order:' flag-error',review:' flag-warn',unbound_target:' flag-warn',rework:' flag-info'})[o.decision]||'';
  const place=(a,b)=>placeAt(a,b,.4);
  const gaps=(J.uncertain||[]).filter(u=>u.reason==='未覆盖的时间段');
  const root=$('rv-lanes');
  root.innerHTML=`${LANE_HEAD('recognized')}<small>绿＝可信（含开发信任） · 橙＝候选 · 蓝＝人工确认 · 红框＝顺序异常 · 灰斜纹＝无证据时段 · 点色块跳转、点工步名查看</small></div>
    <div class="lanes-body">${RULER}<div id="rv-playhead" class="playhead"></div>
    ${gaps.length?`<div class="lane gap-lane"><span class="lane-name">无证据时段</span><div class="lane-track">${gaps.map(u=>
      `<button class="bar gap" data-seek="${u.start_s}" title="${esc(fmt(u.start_s))}～${esc(fmt(u.end_s))} · 没有任何证据" style="${place(u.start_s,u.end_s)}"></button>`).join('')}</div></div>`:''}
    ${J.nodes.map((n,i)=>`<div class="lane"><button type="button" class="lane-name" data-lane="${i}" title="查看 ${esc(n.name)} 的证据">${esc(n.name)}</button><div class="lane-track">${
      n.observations.map(id=>S.obs[id]).map(o=>`<button class="bar ${color(o)}${flag(o)}" data-seek="${o.start_s}" title="${esc(fmt(o.start_s))}～${esc(fmt(o.end_s))} · ${esc(DECISION[o.decision]||o.decision||'')}${o.message?` · ${esc(o.message)}`:''}"
        style="${place(o.start_s,o.end_s)}"></button>`).join('')}</div></div>`).join('')}</div>`;
  root.onclick=e=>{
    if(laneHeadAction(e))return;
    const lane=e.target.closest('[data-lane]');
    if(lane){S.node=Number(lane.dataset.lane);S.detailTab='evidence';S.prefill=null;renderDetail();update(true);return;}
    const bar=e.target.closest('[data-seek]');if(bar)seek(Number(bar.dataset.seek));
  };
  root.onpointerdown=null;root.onchange=null;root.ondblclick=null;
  bindRuler();
  if($('rv-video'))update(true);
}

// ── Truth: one contiguous timeline, each step from the previous completion to its own (drafted from this run) ──
const truthDirty=()=>Boolean(S.ed)&&isDirty(S.ed,S.savedRows);
// Edited since opened (an untouched draft is not); such edits are also kept in this browser until saved.
const truthEdited=()=>Boolean(S.ed)&&isDirty(S.ed,S.baseRows);
function confirmDiscard(){return !truthEdited()||window.confirm('真值有未保存的修改（已暂存在本浏览器里，再打开真值修正可恢复），确定离开吗？');}
window.addEventListener('beforeunload',e=>{if(truthEdited()){e.preventDefault();e.returnValue='';}});

async function setLaneMode(mode){
  if(mode===S.lmode)return;
  if(mode==='recognized'){if(!confirmDiscard())return;S.lmode=mode;S.ed=null;S.truthError='';renderLanes();return;}
  try{loadTruth(await api(`/api/runs/${S.id}/truth`));S.lmode='truth';S.truthError='';}
  catch(error){window.alert(`未能载入真值：${error.message}`);return;}
  renderLanes();
}
// fresh: ignore a copy of unsaved edits kept in this browser (after saving, or when it is discarded).
function loadTruth(view,{fresh=false}={}){
  const w=S.detail.judgment.window;
  // This run's window is edited here (stretches never reviewed are filled from the draft); the rest stays in the file.
  const saved=view.truth?view.truth.rows.filter(r=>r.end_s>w.start_s&&r.start_s<w.end_s)
    .map(r=>({...r,start_s:Math.max(r.start_s,w.start_s),end_s:Math.min(r.end_s,w.end_s)})):[];
  S.truth=view;
  S.savedRows=saved;
  S.ed=createEditor(view.truth?fillGaps(saved,view.draft,w):view.draft,w);
  S.sameAsDraft=Boolean(view.truth)&&!isDirty(createEditor(view.draft,w),saved);
  S.lane=null;S.nextPick=null;S.restored=null;S.baseRows=truthRows(S.ed);
  if(fresh)return;
  let stored=null;try{stored=JSON.parse(remember.get(unsavedKey())||'null');}catch{}
  const copy=restorable(stored,view.versions);
  if(copy&&isDirty(createEditor(copy.rows,w),S.baseRows)){S.ed=createEditor(copy.rows,w);S.restored=copy.at;}
}
// Unsaved edits are kept in this browser until saved or discarded, so a reload does not lose them.
const unsavedKey=()=>`sop-truth-unsaved:${S.id}`;
function persistUnsaved(){
  if(!S.ed||!S.truth)return;
  if(isDirty(S.ed,S.baseRows))remember.set(unsavedKey(),JSON.stringify({basedOn:S.truth.versions.at(-1)??null,rows:truthRows(S.ed),at:new Date().toISOString()}));
  else remember.del(unsavedKey());
}
const LANES=['idle','off_sop'];
function laneLabel(key){
  if(RESERVED[key])return {check:key,target:null};
  const n=S.detail.judgment.nodes[key];return n?{check:n.check,target:n.target??null}:null;
}
function labelName(check,target){
  const J=S.detail.judgment;
  if(RESERVED[check])return RESERVED[check];
  const node=J.nodes[laneOf(J.nodes,{check,target})];
  return (node?.name||S.truth.checks[check]?.title||check)+(target&&!node?.target?` · ${J.targetNames?.[target]||target}`:'');
}

const hue=i=>`hsl(${Math.round(i*137.5)%360} 52% 50%)`;
// Loop review: the selected segment's completion from 2 s before to 1 s after, played over and over.
function loopSpan(){
  if(!S.loop||S.lmode!=='truth'||!S.ed)return null;
  const r=S.ed.rows.find(x=>x.uid===S.ed.selected),w=S.detail.judgment.window;
  return r?{a:Math.max(w.start_s,r.end_s-2),b:Math.min(w.end_s,r.end_s+1)}:null;
}
function selectRow(uid,seekEnd){
  S.ed={...S.ed,selected:uid};S.lane=null;
  const r=S.ed.rows.find(x=>x.uid===uid),loop=loopSpan();
  if(loop){seek(loop.a);$('rv-video')?.play();}else if(seekEnd&&r)seek(r.end_s);
  renderLanes();
  $('rv-lanes').querySelector(`tr[data-uid="${uid}"]`)?.scrollIntoView({block:'nearest'});
}
const DRAFTS=[['recognized','按识别结果（已合并重复）'],['sequence','工艺骨架（每个工步一段）'],['blank','空白（边看边按 Enter 标）']];

function renderTruthLanes(){
  persistUnsaved();
  const {judgment:J,run}=S.detail,w=J.window,T=S.truth,ed=S.ed;
  const place=(a,b)=>placeAt(a,b,.25);
  const color=o=>o.status==='manual'?'manual':o.trusted?'trusted':'candidate';
  const tname=x=>J.targetNames?.[x]||x;
  const sel=ed.rows.findIndex(r=>r.uid===ed.selected),selected=ed.rows[sel];
  const activeLane=selected?laneOf(J.nodes,selected):S.lane;
  const lanes=new Map([...LANES.map(k=>[k,[]]),...J.nodes.map((_,i)=>[i,[]])]);
  for(const r of ed.rows)lanes.get(laneOf(J.nodes,r))?.push(r);
  const dirty=truthDirty(),next=(T.versions.at(-1)||0)+1,issue=problem(ed.rows,w),done=progress(ed.rows);
  const status=`${T.truth?`真值 v${T.truth.version} · ${esc(T.truth.by)} · ${esc(T.truth.at.replace('T',' '))}`:'草稿，需逐段核对'} · 已核对 ${done.checked}/${done.total} 段`;
  const totals=T.compare?.totals,pct=x=>x==null?'—':`${Math.round(x*100)}%`,sec=x=>x==null?'—':`${x.toFixed(1)} 秒`;
  const compare=totals?`对照本轮识别（含候选，按已保存的 v${T.truth.version}）：真值完成 ${totals.truth} 次${totals.truth>totals.truthVisible?`（看不清 ${totals.truth-totals.truthVisible}）`:''} · 识别 ${totals.detected} 次 · 命中 ${totals.matched} · 召回 ${pct(totals.recall)} · 精确 ${pct(totals.precision)} · 完成时刻误差中位 ${sec(totals.medianError_s)}、最大 ${sec(totals.maxError_s)}${totals.reviewRate!=null?` · 命中中需复核 ${pct(totals.reviewRate)}`:''}${totals.unavailableRate!=null?` · 无识别配置 ${pct(totals.unavailableRate)}`:''}${totals.falseAlarms!=null?` · 误报 ${totals.falseAlarms}`:''}${T.trainingLineage.length?' · <span class="warn-text">训练回看录像，仅开发诊断</span>':''}${S.sameAsDraft?' · <span class="warn-text">真值与本轮识别起草的结果完全相同，还未修正，对照没有意义</span>':''}`
    :'保存后显示与本轮识别的对照：识别出的完成时刻落在真值这一段内（或晚不超过 1 秒）算命中。';
  const checkOptions=current=>[...LANES.map(k=>[k,RESERVED[k]]),...Object.entries(T.checks).map(([id,v])=>[id,v.title])]
    .map(([id,title])=>`<option value="${esc(id)}" ${id===current?'selected':''}>${esc(title)}</option>`).join('');
  const targetSelect=r=>{const c=T.checks[r.check];return c?.targets.length?`<select data-f="target"><option value="">未知</option>${c.targets.map(x=>`<option value="${esc(x)}" ${r.target===x?'selected':''}>${esc(tname(x))}</option>`).join('')}</select>`:'';};
  let editor;
  if(selected){
    const last=sel===ed.rows.length-1,target=targetSelect(selected);
    editor=`<strong>第 ${sel+1} 段</strong>
      <label>工步<select data-f="check">${checkOptions(selected.check)}</select></label>
      ${target?`<label>目标${target}</label>`:''}
      <label title="上一段的完成时刻">开始<input type="number" step="0.1" data-f="start_s" value="${selected.start_s}" ${sel===0?'disabled':''}></label>
      <label title="本段工步的完成时刻">完成<input type="number" step="0.1" data-f="end_s" value="${selected.end_s}" ${last?'disabled':''}></label>
      ${RESERVED[selected.check]?'':`<label class="inline" title="确实做了，但画面看不到完成"><input type="checkbox" data-f="occluded" ${selected.occluded?'checked':''}> 看不清</label>`}
      <label class="inline"><input type="checkbox" data-f="checked" ${selected.checked?'checked':''}> 已核对</label>
      <input data-f="note" class="note" placeholder="备注" value="${esc(selected.note||'')}">
      <button type="button" class="small-button" data-tact="end-here" ${last?'disabled':''} title="E；按 , . 微调 0.1 秒">完成＝播放位置（E）</button>
      <button type="button" class="small-button" data-tact="check-next" title="C">核对并下一段（C）</button>
      <button type="button" class="small-button" data-tact="go-end">跳到完成</button><button type="button" class="small-button" data-tact="delete" ${ed.rows.length>1?'':'disabled'}>删除</button>`;
  }else{
    const lane=activeLane!=null&&activeLane!==-1?activeLane:null;
    const k=S.nextPick??nextNode(ed.rows,J.nodes,now());
    editor=`<span class="hint">在播放位置：</span>
      <label class="next-pick" title="按工艺顺序自动给出；重复或返工时可先改">下一步<select id="tb-next">${J.nodes.map((n,i)=>`<option value="${i}" ${i===k?'selected':''}>${i+1} ${esc(n.name)}</option>`).join('')}<option value="" disabled ${k==null?'selected':''}>（已到最后）</option></select></label>
      <button type="button" class="small-button primary-lite" data-tact="complete-next" title="Enter">完成（Enter）</button>
      <button type="button" class="small-button" data-tact="start" ${lane===null||RESERVED[lane]?'disabled':''} title="I">${lane===null||RESERVED[lane]?'选中的工步':esc(J.nodes[lane].name)}开始（I）</button>
      <button type="button" class="small-button" data-tact="idle" title="N">空闲（N）</button><button type="button" class="small-button" data-tact="off_sop" title="X">非SOP动作（X）</button>
      <span class="hint">点色条选中一段可改工步、拖两端、按 E 定完成时刻</span>`;
  }
  const missing=missingNodes(ed.rows,J.nodes),order=orderIssues(ed.rows,run.recipe);
  const hints=[missing.length?`还没标：${missing.map(i=>esc(`${i+1} ${J.nodes[i].name}`)).join('、')}`:'',
    order.length?`顺序提示 ${order.length} 处：${order.slice(0,4).map(o=>`<button type="button" class="link" data-pick="${o.uid}">第 ${o.index+1} 段 ${esc(labelName(o.check,null))} 早于 ${o.missing.map(c=>esc(T.checks[c]?.title||c)).join('、')}</button>`).join(' ')}${order.length>4?' …':''}`:''].filter(Boolean);
  const handles=r=>r.uid===ed.selected?'<span class="h" data-edge="start"></span><span class="h end" data-edge="end"></span>':'';
  const rowTitle=r=>`${labelName(r.check,r.target)} ${fmt(r.start_s)}～${fmt(r.end_s)}${RESERVED[r.check]?'':` · ${fmt(r.end_s)} 完成`}${r.occluded?' · 看不清':''}${r.checked?' · 已核对':''}${r.note?` · ${r.note}`:''}`;
  const allStyle=r=>{const k=laneOf(J.nodes,r);return place(r.start_s,r.end_s)+(!RESERVED[r.check]&&k>=0?`;background:${hue(k)}`:'');};
  // All segments on one track, in order, coloured by step and numbered like the node cards.
  const total=`<div class="lane lane-all"><span class="lane-name" title="全部真值段，按先后首尾相接；数字是工步序号">全部真值</span><div class="lane-track">${ed.rows.map(r=>{
    const k=laneOf(J.nodes,r),step=!RESERVED[r.check]&&k>=0;
    return `<div class="tbar all ${RESERVED[r.check]?`r-${r.check}`:'step'} ${r.uid===ed.selected?'sel':''} ${r.checked?'checked':''}" data-row="${r.uid}" title="${esc(rowTitle(r))}" style="${allStyle(r)}"><span class="lbl">${step?k+1:r.check==='idle'?'空':'非'}</span>${handles(r)}</div>`;}).join('')}</div></div>`;
  const laneRow=(key,name,title,score,ghosts)=>`<div class="lane ${activeLane===key?'lane-on':''} ${RESERVED[key]?`lane-${key}`:''}">
      <button type="button" class="lane-name" data-tlane="${key}" title="${esc(title)}">${RESERVED[key]?'':`<i class="dot" style="background:${hue(key)}"></i>`}${esc(name)}${score?` <em title="命中/真值；漏 ${score.missed}，看不清 ${score.occluded}，多出 ${score.extra}${score.median!=null?`；完成时刻误差中位 ${score.median.toFixed(1)} 秒`:''}">${score.matched}/${score.truth}</em>`:''}</button>
      <div class="lane-track">${ghosts}
        ${lanes.get(key).map(r=>`<div class="tbar ${RESERVED[r.check]?`r-${r.check}`:'step'} ${r.uid===ed.selected?'sel':''} ${r.occluded?'occluded':''} ${r.checked?'checked':''}" data-row="${r.uid}"
          title="${esc(rowTitle(r))}" style="${place(r.start_s,r.end_s)}">${handles(r)}</div>`).join('')}</div></div>`;
  const list=`<table class="truth-table"><thead><tr><th>#</th><th>工步</th><th>目标</th><th title="本段工步的完成时刻（秒）">完成</th><th>时长</th><th>看不清</th><th>已核对</th><th>备注</th></tr></thead><tbody>${ed.rows.map((r,i)=>{
    const k=laneOf(J.nodes,r);
    return `<tr data-uid="${r.uid}" class="${r.uid===ed.selected?'sel':''} ${r.checked?'checked':''}" title="点一行选中并跳到完成时刻">
      <td><i class="dot" style="background:${RESERVED[r.check]||k<0?'#b9c1cd':hue(k)}"></i>${i+1}</td>
      <td><select data-f="check">${checkOptions(r.check)}</select></td><td>${targetSelect(r)||'—'}</td>
      <td><input type="number" step="0.1" data-f="end_s" value="${r.end_s}" ${i===ed.rows.length-1?'disabled':''}> <small>${fmt(r.end_s)}</small></td>
      <td>${(r.end_s-r.start_s).toFixed(1)} 秒</td>
      <td>${RESERVED[r.check]?'':`<input type="checkbox" data-f="occluded" ${r.occluded?'checked':''}>`}</td>
      <td><input type="checkbox" data-f="checked" ${r.checked?'checked':''}></td>
      <td><input data-f="note" class="note" value="${esc(r.note||'')}"></td></tr>`;}).join('')}</tbody></table>`;
  const root=$('rv-lanes');
  root.innerHTML=`${LANE_HEAD('truth')}<small>色条＝真值，每段的右端是完成时刻 · 斜纹＝看不清 · 绿底线＝已核对 · 细条＝本轮识别 · 快捷键见 ⌨</small></div>
    <div class="truth-bar">
      <span class="truth-status ${T.truth?'':'draft'}">${status}${dirty?' · <b>有未保存的修改</b>':''}${issue?` · <b>${esc(issue)}</b>`:''}</span>
      <span class="truth-tools">
        <label title="换一种起草方式会替换整条时间线，可撤销">起草<select id="tb-draft"><option value="">换一种…</option>${DRAFTS.map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label>
        <span class="view-toggle" role="group" aria-label="真值显示方式"><button type="button" data-tview="lanes" class="${S.tview==='lanes'?'active':''}">按工步分行</button><button type="button" data-tview="list" class="${S.tview==='list'?'active':''}">段列表</button></span>
        <button type="button" class="small-button ${S.loop?'on':''}" data-tact="loop" aria-pressed="${S.loop}" title="R：反复播放选中段完成时刻前 2 秒到后 1 秒">循环核对（R）${S.loop?'：开':''}</button></span>
      <span class="truth-edit">${editor}</span>
      <span class="truth-save"><button type="button" class="small-button" data-tact="undo" ${ed.undo.length?'':'disabled'} title="Ctrl+Z">撤销</button>
        <span class="keys" tabindex="0" aria-label="真值快捷键" title="${esc(TRUTH_KEYS.map(([k,v])=>`${k}：${v}`).join('\n'))}">⌨</span>
        <input id="tb-by" placeholder="保存人" value="${esc(remember.get('sop-confirm-by'))}">
        <button type="button" class="primary small-button" data-tact="save" ${dirty&&!issue?'':'disabled'}>保存为 v${next}</button></span>
    </div>
    <p class="truth-compare" title="${esc(compare.replace(/<[^>]+>/g,''))}">${compare}</p>
    ${hints.length?`<p class="truth-hints" title="${esc(hints.join(' · ').replace(/<[^>]+>/g,''))}">${hints.join(' · ')}</p>`:''}
    ${S.restored?`<p class="truth-restored">已恢复 ${esc(new Date(S.restored).toLocaleString())} 未保存的修改（存在本浏览器里） <button type="button" class="link" data-tact="discard-restored">丢弃，回到${T.truth?`已保存的 v${T.truth.version}`:'草稿'}</button></p>`:''}
    ${S.truthError?`<p class="form-error" role="alert">${esc(S.truthError)}</p>`:''}
    <div class="lanes-body">${RULER}<div id="rv-playhead" class="playhead"></div>${total}
    ${S.tview==='list'?'':`${LANES.map(k=>laneRow(k,RESERVED[k],`选中“${RESERVED[k]}”`,null,'')).join('')}
    ${J.nodes.map((n,i)=>laneRow(i,`${i+1} ${n.name}`,`选中 ${n.name}，按 I 让它从播放位置开始`,laneScore(T.compare,n),
      n.observations.map(id=>S.obs[id]).map(o=>`<button class="ghost ${color(o)}" data-seek="${o.end_s}" title="识别 ${esc(fmt(o.start_s))}～${esc(fmt(o.end_s))}，点击跳到其结束" style="${place(o.start_s,o.end_s)}"></button>`).join(''))).join('')}`}</div>
    ${S.tview==='list'?list:''}`;
  root.onclick=async e=>{
    if(laneHeadAction(e))return;
    const view=e.target.closest('[data-tview]');
    if(view){S.tview=view.dataset.tview;remember.set('sop-truth-view',S.tview);renderLanes();return;}
    const pick=e.target.closest('[data-pick]');if(pick){selectRow(pick.dataset.pick,true);return;}
    const lane=e.target.closest('[data-tlane]');
    if(lane){const k=lane.dataset.tlane;S.lane=RESERVED[k]?k:Number(k);S.ed={...S.ed,selected:null};renderLanes();return;}
    const act=e.target.closest('[data-tact]');if(act){await truthAction(act.dataset.tact);return;}
    const bar=e.target.closest('[data-seek]');if(bar){seek(Number(bar.dataset.seek));return;}
    const tr=e.target.closest('tr[data-uid]');if(tr&&!e.target.closest('input,select'))selectRow(tr.dataset.uid,true);
  };
  root.ondblclick=e=>{const row=e.target.closest('[data-row]');const r=row&&S.ed.rows.find(x=>x.uid===row.dataset.row);if(r)seek(r.end_s);};
  root.onchange=e=>{
    if(e.target.id==='tb-next'){S.nextPick=e.target.value===''?null:Number(e.target.value);e.target.blur();return;}
    if(e.target.id==='tb-draft'){const mode=e.target.value,rows=T.drafts?.[mode]||(mode==='recognized'?T.draft:null);
      if(rows){S.ed=replaceAll(S.ed,rows,w);S.restored=null;S.nextPick=null;S.truthError='';}else S.truthError='服务端版本较旧，请重启平台服务后再换起草方式';
      renderLanes();return;}
    const f=e.target.dataset.f,uid=e.target.closest('[data-uid]')?.dataset.uid||selected?.uid;if(!f||!uid)return;
    const v=e.target.type==='checkbox'?e.target.checked:e.target.value;
    if(f==='check')S.ed=setLabel(S.ed,uid,{check:v,target:null},w);
    else if(f==='start_s'||f==='end_s'){if(Number.isFinite(Number(v))&&v!=='')S.ed=moveEdge(S.ed,uid,f==='start_s'?'start':'end',Number(v));}
    else S.ed=setFields(S.ed,uid,{[f]:f==='target'?(v||null):v});
    renderLanes();
  };
  root.onpointerdown=e=>{
    const bar=e.target.closest('[data-row]');if(!bar||e.button!==0)return;
    const uid=bar.dataset.row,edge=e.target.dataset.edge;
    if(S.ed.selected!==uid){selectRow(uid,false);return;}
    if(!edge)return;
    e.preventDefault();
    const track=bar.closest('.lane-track').getBoundingClientRect(),before=S.ed.rows,v=viewW();
    const at=x=>v.start_s+Math.min(Math.max((x-track.left)/track.width,0),1)*(v.end_s-v.start_s);
    const move=ev=>{
      S.ed=dragEdge(S.ed,uid,edge,at(ev.clientX));
      // The neighbour shares the moved completion: restyle both (on every track) without re-rendering under the pointer.
      for(const r of S.ed.rows)for(const el of root.querySelectorAll(`[data-row="${r.uid}"]`))
        el.style.cssText=el.classList.contains('all')?allStyle(r):place(r.start_s,r.end_s);
    };
    const up=()=>{window.removeEventListener('pointermove',move);window.removeEventListener('pointerup',up);S.ed=finishDrag(S.ed,before);renderLanes();};
    window.addEventListener('pointermove',move);window.addEventListener('pointerup',up);
  };
  bindRuler();
  if($('rv-video'))update(true);
}

// ── Timeline ruler and red playhead: drag to scrub, snapping to segment edges like an editing timeline ──
const SNAP_PX=8;
function placePlayhead(t){
  const v=viewW(),f=(t-v.start_s)/(v.end_s-v.start_s),hidden=f<-0.001||f>1.001;
  for(const id of ['rv-playhead','rv-grip']){const el=$(id);if(el){el.style.left=`${Math.min(Math.max(f,0),1)*100}%`;el.style.visibility=hidden?'hidden':'';}}
}
function drawRuler(){
  const ruler=$('rv-ruler'),ticks=$('rv-ticks');if(!ruler||!ticks||!S.detail)return;
  const w=viewW(),span=w.end_s-w.start_s;
  ticks.innerHTML=rulerTicks(w,ruler.clientWidth).map(k=>`<span class="tick ${k.major?'major':''}" style="left:${(k.t-w.start_s)/span*100}%">${k.major?`<b>${fmt(k.t).replace(/\.0$/,'')}</b>`:''}</span>`).join('');
}
// What the playhead can snap to: recognized segments, and in truth mode the truth segments first.
function scrubPoints(){
  const J=S.detail.judgment;
  const recognized=J.nodes.flatMap(n=>n.observations.map(id=>({start_s:S.obs[id].start_s,end_s:S.obs[id].end_s,name:n.name})));
  const truth=S.lmode==='truth'&&S.ed?S.ed.rows.map(r=>({start_s:r.start_s,end_s:r.end_s,kind:'真值',
    name:RESERVED[r.check]||J.nodes[laneOf(J.nodes,r)]?.name||r.check})):[];
  return snapPoints([...truth,...recognized],J.window);
}
let rulerSize=null;
function bindRuler(){
  drawRuler();
  const ruler=$('rv-ruler');if(!ruler)return;
  // Ticks depend on the ruler's width, which changes with the window and the panels around the timeline.
  rulerSize?.disconnect();rulerSize=new ResizeObserver(drawRuler);rulerSize.observe(ruler);
  ruler.onpointerdown=e=>{
    if(e.button!==0)return;
    e.preventDefault();
    const video=$('rv-video'),w=viewW(),span=w.end_s-w.start_s,points=scrubPoints();
    const resume=video&&!video.paused;video?.pause();
    try{ruler.setPointerCapture(e.pointerId);}catch{}
    let frame=0;
    const move=ev=>{
      const box=ruler.getBoundingClientRect(),raw=w.start_s+Math.min(Math.max((ev.clientX-box.left)/box.width,0),1)*span;
      S.scrub=snapOn()&&!ev.altKey?snapTime(raw,points,SNAP_PX/box.width*span):{t:raw,point:null};
      placePlayhead(S.scrub.t);
      $('rv-grip').classList.toggle('flip',(S.scrub.t-w.start_s)/span>0.65);
      $('rv-grip-label').textContent=`${fmt(S.scrub.t)}${S.scrub.point?` · ${S.scrub.point.label}`:''}`;
      for(const id of ['rv-grip','rv-playhead'])$(id).classList.toggle('snapped',!!S.scrub.point);
      // At most one seek per frame, so the video keeps up with the pointer.
      if(!frame)frame=requestAnimationFrame(()=>{frame=0;if(video&&S.scrub)video.currentTime=S.scrub.t;});
    };
    const up=()=>{
      ruler.removeEventListener('pointermove',move);ruler.removeEventListener('pointerup',up);ruler.removeEventListener('pointercancel',up);
      cancelAnimationFrame(frame);
      const t=S.scrub?.t;S.scrub=null;
      $('rv-grip').classList.remove('dragging','snapped');$('rv-playhead').classList.remove('dragging','snapped');
      if(t!=null)seek(t);
      if(resume)video.play();
    };
    $('rv-grip').classList.add('dragging');$('rv-playhead').classList.add('dragging');
    ruler.addEventListener('pointermove',move);ruler.addEventListener('pointerup',up);ruler.addEventListener('pointercancel',up);
    move(e);
  };
}

async function truthAction(action){
  const J=S.detail.judgment,w=J.window,t=now(),ed=S.ed;
  const selected=ed.rows.find(r=>r.uid===ed.selected);
  const need=key=>{if(selected)return false;S.truthError=`先点一段色条（或段列表的一行）选中，再按 ${key}`;renderLanes();return true;};
  if(action==='start'){
    const label=S.lane!=null&&!RESERVED[S.lane]?laneLabel(S.lane):selected&&!RESERVED[selected.check]?{check:selected.check,target:selected.target}:null;
    if(!label){S.truthError='先点左侧工步名选中一行，再按 I';renderLanes();return;}
    S.truthError='';S.ed=startHere(ed,label,t,w);S.lane=null;
  }
  else if(action==='complete-next'){
    const k=S.nextPick??nextNode(ed.rows,J.nodes,t);
    if(k==null){S.truthError='已经标到最后一个工步；重复或返工时先在“下一步”里选工步，再按 Enter';renderLanes();return;}
    const after=completeHere(ed,laneLabel(k),t,w);
    if(after===ed){S.truthError='播放位置就在一段的开头，往后播一点再按 Enter';renderLanes();return;}
    S.truthError='';S.ed=after;S.nextPick=null;S.lane=null;
  }
  else if(action==='end-here'){if(need('E'))return;S.truthError='';S.ed=moveEdge(ed,selected.uid,'end',t);}
  else if(action.startsWith('nudge')){
    if(need(', 或 .'))return;
    const by={'nudge-back':-0.1,'nudge-on':0.1,'nudge-back-1':-1,'nudge-on-1':1}[action];
    S.truthError='';S.ed=moveEdge(ed,selected.uid,'end',selected.end_s+by);
    const moved=S.ed.rows.find(r=>r.uid===selected.uid);if(moved&&$('rv-video')?.paused&&!S.loop)seek(moved.end_s);
  }
  else if(action==='check-next'){
    if(need('C'))return;
    S.truthError='';S.ed=setFields(ed,selected.uid,{checked:true});
    const following=rowAfter(S.ed.rows,selected.uid);
    if(following){selectRow(following.uid,true);return;}
    S.ed={...S.ed,selected:null};
  }
  else if(action==='loop'){S.loop=!S.loop;const loop=loopSpan();if(loop){seek(loop.a);$('rv-video')?.play();}}
  else if(action==='discard-restored'){remember.del(unsavedKey());loadTruth(S.truth,{fresh:true});}
  else if(action==='idle'||action==='off_sop'){S.truthError='';S.ed=startHere(ed,{check:action},t,w);S.lane=null;}
  else if(action==='delete'){if(selected)S.ed=removeRow(ed,selected.uid,w);}
  else if(action==='escape')S.ed={...ed,selected:null};
  else if(action==='undo')S.ed=undoTruth(ed);
  else if(action==='redo')S.ed=redoTruth(ed);
  else if(action==='go-end'){if(selected)seek(selected.end_s);return;}
  else if(action==='save'){
    const issue=problem(ed.rows,w);if(issue){S.truthError=issue;renderLanes();return;}
    const by=$('tb-by').value.trim();
    if(!by){S.truthError='请填写保存人姓名';renderLanes();$('tb-by')?.focus();return;}
    remember.set('sop-confirm-by',by);
    try{const view=await api(`/api/runs/${S.id}/truth`,{rows:truthRows(ed),by,basedOn:S.truth.versions.at(-1)??null});
      S.truthError='';remember.del(unsavedKey());loadTruth(view,{fresh:true});}
    catch(error){S.truthError=`未能保存：${error.message}`;}
  }
  renderLanes();
}

function seek(t){const v=$('rv-video');if(!v)return;const w=S.detail.judgment.window;v.currentTime=Math.min(Math.max(t,w.start_s),w.end_s);S.lastT=null;update(true);}

// Why the run got its verdict: kernel issues, reviews, rework and unobserved time; a line opens the node at its evidence.
function renderFindings(){
  const el=$('rv-findings');if(!el)return;
  const list=S.findings,J=S.detail.judgment;
  const icon={error:'✖',warn:'!',info:'i'};
  el.hidden=!list.length&&J.status==='PASS';
  el.innerHTML=`<summary><strong>结论原因</strong><span>${esc(list.length?summarize(list):'没有发现问题')}</span><small>${el.open?'收起':'展开查看，点一条跳到对应工步'}</small></summary>
    <ol class="finding-list">${list.map((f,k)=>`<li><button type="button" class="finding ${esc(f.severity)}" data-finding="${k}">
      <span class="sev" aria-hidden="true">${icon[f.severity]}</span><span class="tag">${esc(f.tag)}</span><strong>${esc(f.title)}</strong>
      <span class="why">${esc(f.text)}</span><span class="when">${f.t!=null?fmt(f.t):'—'}</span></button></li>`).join('')}</ol>`;
  el.ontoggle=()=>{remember.set('sop-findings-open',el.open?'1':'0');el.querySelector('summary small').textContent=el.open?'收起':'展开查看，点一条跳到对应工步';};
  el.onclick=e=>{
    const b=e.target.closest('[data-finding]');if(!b)return;
    const f=list[Number(b.dataset.finding)];
    if(f.node!==null){S.node=f.node;S.detailTab='evidence';S.prefill=null;}
    if(f.t!=null)seek(f.t);
    if(f.node!==null){renderDetail();update(true);}
  };
}

function renderBar(){
  const v=$('rv-video');if(!v||!$('rv-bar'))return;
  $('rv-toggle').textContent=v.paused?'▶':'⏸';
  const speed=$('rv-speed');if(speed&&Number(speed.value)!==v.playbackRate&&SPEEDS.includes(v.playbackRate))speed.value=String(v.playbackRate);
}
function toggle(){const v=$('rv-video');if(v)v.paused?v.play():v.pause();}
function setSpeed(rate){S.speed=rate;const v=$('rv-video');if(v)v.playbackRate=rate;renderBar();}
function jump(direction){const t=jumpTarget(S.edges,now(),direction);if(t!==null)seek(t);}

function onKey(e){
  if($('runs')?.hidden||!$('rv-video')||document.querySelector('dialog[open]')||e.target.closest?.('#run-list'))return;
  if(S.lmode==='truth'&&S.ed){
    const t=truthKey(e);
    if(t){e.preventDefault();truthAction(t);return;}
  }
  const action=keyAction(e);if(!action)return;
  e.preventDefault();
  if(action.type==='toggle')toggle();
  else if(action.type==='seek')seek(now()+action.by);
  else if(action.type==='jump')jump(action.direction);
  else if(action.type==='speed')setSpeed(stepSpeed($('rv-video').playbackRate,action.direction));
}

// A short pop-up when playback runs into evidence the kernel flagged (wrong order, review, rework).
function showAlerts(alerts){
  const el=$('rv-alert');if(!el||!alerts.length)return;
  const worst=alerts.find(a=>a.severity==='error')||alerts.find(a=>a.severity==='warn')||alerts[0];
  el.className=`video-alert ${worst.severity}`;
  const nodeName=id=>S.detail.judgment.nodes.find(n=>n.observations.includes(id))?.name;
  el.innerHTML=alerts.map(a=>`<div><strong>${esc(a.tag)}</strong>${nodeName(a.id)?` · ${esc(nodeName(a.id))}`:''}：${esc(a.text)}</div>`).join('');
  el.hidden=false;clearTimeout(S.alertTimer);S.alertTimer=setTimeout(()=>{el.hidden=true;},4000);
}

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
      ${J.causes?`<label>为什么需要人工确认<select id="cf-cause"><option value="">不说明</option>${Object.entries(J.causes).map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join('')}</select></label>`:''}
      <div class="field-row"><label>确认人<input id="cf-by" value="${esc(remember.get('sop-confirm-by'))}" required></label>
        <label>备注<input id="cf-note"></label></div>
      <button class="primary" type="submit">提交确认</button><small>暂无账号，确认人为自填姓名；确认只追加，撤销另记一条。默认时间段为当前播放时间前后 2 秒。</small>
      <p id="cf-error" class="form-error" role="alert"></p></form>`,
    records:confirms.length?`<div class="field-row"><label>撤销人<input id="rv-by" value="${esc(remember.get('sop-confirm-by'))}"></label><label>撤销原因<input id="rv-reason"></label></div>
      ${confirms.map(c=>`<div class="confirm-row ${revoked.has(c.n)?'revoked':''}">
      <span>#${c.n} ${fmt(c.start_s)}～${fmt(c.end_s)} · ${c.completed?'已完成':'确认未做'}${c.target?` · ${esc(tname(c.target))}`:''}${c.cause?` · 原因：${esc(J.causes?.[c.cause]||c.cause)}`:''} · ${esc(c.by)} · ${esc(c.at)}${c.note?` · ${esc(c.note)}`:''}</span>
      ${revoked.has(c.n)?`<em>已撤销（${esc(J.confirmations.find(r=>r.type==='revoke'&&r.revokes===c.n).by)}）</em>`:`<button class="small-button" data-revoke="${c.n}">撤销</button>`}</div>`).join('')}
      <p id="rv-error" class="form-error" role="alert"></p>`:'<p class="secondary">该工步还没有人工确认记录。</p>'};
  const el=$('rv-detail');el.hidden=false;
  el.innerHTML=`<div class="detail-head"><button class="small-button" data-close>← 全部工步</button><h3>${esc(node.name)}</h3><span class="state ${tone}" title="整轮结论">${esc(label)}</span></div>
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
        by,note:$('cf-note').value,cause:$('cf-cause')?.value||null});
      S.prefill=null;S.detailTab='records';applyJudgment(result.judgment);}
    catch(error){$('cf-error').textContent=error.message;}
  };
}

async function applyJudgment(judgment){
  const t=now();
  S.detail.judgment=judgment;S.obs=Object.fromEntries(judgment.observations.map(o=>[o.id,o]));
  S.findings=findings(judgment);S.edges=boundaries(judgment.observations,judgment.window);renderFindings();
  S.runs=await api('/api/runs');renderList();
  const status=document.querySelector('.run-head .result');
  if(status){const done=judgment.nodes.filter(n=>n.final.state==='done').length;
    status.className=`result ${judgment.status}`;status.innerHTML=`<strong>${esc(RESULT[judgment.status]||judgment.status)}</strong><small>${done}/${judgment.nodes.length} 个工步已完成</small>`;}
  renderLanes();renderDetail();seek(t);
}
