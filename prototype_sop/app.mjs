// Editor and replay only: validation, judgment and evidence adaptation run in the Python kernel.
import {applyBindingAction,applyBindingInput,applyRecognitionAction,applyRecognitionInput,bindingEditor,counts,fold,messagesFor,recognitionSection,recognitionSummary,tabs} from './config_editor.mjs';
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const statusNames={complete:'已完成',review:'待复核',partial:'部分完成',missing:'缺失',unknown:'无法观测',waiting:'未开始'};
const runNames={PASS:'证据满足本配置',FAIL:'发现流程异常',INDETERMINATE:'证据不足，需要复核',RUNNING:'正在回放'};
const pill=status=>`<span class="pill ${status}">${statusNames[status]||esc(status)}</span>`;
async function api(path,body,method){
  const response=await fetch(path,body===undefined&&!method?{}:{method:method||'POST',headers:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
  const data=await response.json().catch(()=>({}));if(!response.ok)throw new Error(data.error||data.detail||response.statusText);return data;
}
const {atoms:ATOMS,subjects:SUBJECTS,version:LIBRARY_VERSION}=await api('/api/library');
const labelOf=id=>ATOMS[id]?.name||id;
// Published versions come from the platform service (prototype_sop/recipes|bindings/<id>/v<n>.json).
const SCENES={'oil-tank':'oil-tank-station40-reference','cover':'cover-demo-station'};
const PRIMITIVES=await api('/api/recognition/primitives');
const originals={};
async function loadConfigs(scene){
  // Published latest plus the saved draft, if any (drafts live in platform_data, published versions in git).
  const catalog=await api('/api/configs');
  const draftOf=async(kind,id)=>catalog[kind].find(e=>e.id===id)?.hasDraft?api(`/api/configs/${kind}/${id}/draft`):null;
  const binding=SCENES[scene];
  originals[scene]={recipe:await api(`/api/configs/recipes/${scene}/latest`),binding:await api(`/api/configs/bindings/${binding}/latest`),
    recipeDraft:await draftOf('recipes',scene),bindingDraft:await draftOf('bindings',binding),
    layout:await api(`/api/layouts/${scene}`)};
}
for(const scene of Object.keys(SCENES))await loadConfigs(scene);
const state={draft:structuredClone(originals['oil-tank'].recipeDraft||originals['oil-tank'].recipe),binding:structuredClone(originals['oil-tank'].bindingDraft||originals['oil-tank'].binding),
  layout:structuredClone(originals['oil-tank'].layout),view:'flow',selectedCheck:null,folds:new Map(),bindingTab:'objects',
  selected:'mark',mode:'editor',run:null,queue:[],cursor:0,errors:[],result:null,messages:{errors:[],warnings:[]},classes:{},classesLoading:false,publishing:false,discarding:false};
const ctx=()=>({recipe:state.draft,binding:state.binding,primitives:PRIMITIVES,messages:state.messages,classes:state.classes,classesLoading:state.classesLoading,folds:state.folds,bindingTab:state.bindingTab});
// Open/closed state of collapsible sections, kept across re-renders (toggle does not bubble, so capture it).
document.addEventListener('toggle',e=>{const d=e.target;if(d.dataset?.fold)state.folds.set(d.dataset.fold,d.open);},true);
const scene=()=>$('scene').value;
const content=config=>{const {version,published,...rest}=config||{};return JSON.stringify(rest);};
let drag=null,validation=0,evaluation=0;
const checksOf=recipe=>recipe.cards.flatMap(card=>card.checks);
const targetsOf=check=>state.binding.roles[check.targets]||[];
const targetName=t=>state.binding.targetNames[t]||t;
const checkName=(recipe,id)=>{const card=recipe.cards.find(c=>c.checks.some(a=>a.id===id));return `${card?.title||id} / ${labelOf(checksOf(recipe).find(c=>c.id===id)?.atom)}`;};
// Action messages stay until the next edit; validation errors use the same line and take precedence.
let lastToast='';
function edit(change){lastToast='';change();state.draft.version++;render();}
function toast(message){lastToast=message;$('notice').textContent=message;}
function addAtom(atom,cardId=null){
  let created=null;
  edit(()=>{const id=`instance-${Date.now()}`;created=id;const check={id,title:labelOf(atom),atom,subject:ATOMS[atom].defaultSubject,targets:Object.keys(state.draft.roles)[0],requirement:{type:ATOMS[atom].defaultMode,...(ATOMS[atom].defaultMode==='count'?{count:1}:{})},requires:[]};
    if(atom==='fastener.tighten')check.measurement={quantity:'torque',value:10,unit:'N·m',requiredForCompletion:false};
    const card=state.draft.cards.find(c=>c.id===cardId);
    if(card)card.checks.push(check);else{state.draft.cards.push({id:`card-${Date.now()}`,title:labelOf(atom),note:'新增实例：请配置对象、目标与前置条件。',checks:[check]});state.selected=state.draft.cards.at(-1).id;}});
  return created;
}
function moveCard(id,before){if(id===before)return;edit(()=>{const cards=state.draft.cards;const index=cards.findIndex(c=>c.id===id);if(index<0)return;const [card]=cards.splice(index,1);const dest=cards.findIndex(c=>c.id===before);cards.splice(dest<0?cards.length:dest,0,card);});}
let runsModule=null;
async function setMode(mode){state.mode=mode;render();if(mode==='runs'){runsModule??=await import('./replay.mjs');runsModule.open();}if(mode==='objects')loadClasses();}
async function loadClasses(){
  // Class lists come from the published binding's model weights (models are not edited here).
  const published=originals[scene()].binding,models=Object.entries(published.models||{}).filter(([m,s])=>s.kind==='detector'&&!state.classes[m]);
  if(!models.length)return;
  state.classesLoading=true;renderObjects();
  for(const [m] of models){try{state.classes[m]=await api(`/api/models/${published.id}/${published.version}/${m}/classes`);}catch(error){toast(`未能读取模型 ${m} 的类别表：${error.message}`);}}
  state.classesLoading=false;renderObjects();
}
async function validate(){
  const ticket=++validation;
  let warnings=[];
  try{const result=await api('/api/validate',{recipe:state.draft,binding:state.binding});if(ticket!==validation)return;state.errors=result.errors;warnings=result.warnings||[];}
  catch(error){if(ticket!==validation)return;state.errors=[`校验失败：${error.message}`];}
  const changed=JSON.stringify([state.errors,warnings])!==JSON.stringify([state.messages.errors,state.messages.warnings]);
  state.messages={errors:state.errors,warnings};
  $('notice').textContent=state.errors.length?`${state.errors.length} 个错误（发布前需修正）：${state.errors.join('；')}`:lastToast;$('start-run').disabled=state.errors.length>0;
  if(changed){renderDetails();renderObjects();}
  renderDraftBar();
}
function render(){
  const recipe=state.draft,checks=checksOf(recipe);
  $('recipe-meta').textContent=`草稿 v${recipe.version} · ${recipe.cards.length}张卡片 · ${checks.length}个原子实例 · 绑定 ${state.binding.id} v${state.binding.version}`;
  for(const mode of ['editor','objects','replay','runs','reuse'])$(mode).hidden=state.mode!==mode;
  document.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('active',b.dataset.mode===state.mode));
  $('recipe-title').textContent=recipe.title;$('recipe-subtitle').textContent=recipe.subtitle;
  $('atoms').innerHTML=Object.entries(ATOMS).map(([id,a])=>`<button class="atom-tile" draggable="true" data-atom="${id}" title="${id}"><strong>＋ ${a.name}</strong><small>${id}</small></button>`).join('');
  $('cards').innerHTML=recipe.cards.map((card,index)=>`<article class="step-card ${card.id===state.selected?'selected':''}" data-card="${esc(card.id)}" draggable="true"><div class="step-head"><span class="handle" aria-hidden="true">⠿</span><span class="step-name">${esc(card.title)}</span><div class="card-tools"><button data-up="${esc(card.id)}" aria-label="上移 ${esc(card.title)}" ${index===0?'disabled':''}>↑</button><button data-down="${esc(card.id)}" aria-label="下移 ${esc(card.title)}" ${index===recipe.cards.length-1?'disabled':''}>↓</button></div></div><p>${esc(card.note)}</p><div class="atom-tags">${card.checks.map(c=>`<span class="tag">${labelOf(c.atom)}</span><span class="tag blue">${c.requirement.type==='count'?`${c.requirement.count}${ATOMS[c.atom]?.unit||'次'}`:`${targetsOf(c).length}处`}</span>`).join('')}</div></article>`).join('');
  renderDetails();renderObjects();renderReplay();renderReuse();renderDraftBar();renderFlow();validate();
}
// The flow canvas (canvas.bundle.js, React Flow) is loaded on first use; it receives copies and returns edits.
let flow=null,flowModule=null;
async function renderFlow(){
  const show=state.mode==='editor'&&state.view==='flow';
  $('flow').hidden=!show;$('cards').hidden=show;$('drop-zone').hidden=show;
  document.querySelectorAll('[data-view]').forEach(b=>b.classList.toggle('active',b.dataset.view===state.view));
  if(!show)return;
  flowModule??=await import('./canvas.bundle.js');
  const recipe=structuredClone(state.draft);
  const props={recipe,binding:structuredClone(state.binding),layout:structuredClone(state.layout),selectedCheck:state.selectedCheck,
    badges:Object.fromEntries(checksOf(recipe).map(c=>{const m=messagesFor(c.id,state.messages);return [c.id,{errors:m.errors.length,warnings:m.warnings.length}];})),
    atomNames:Object.fromEntries(Object.entries(ATOMS).map(([id,a])=>[id,a.name])),hints:flowModule.graph.graphHints(recipe),
    onChange:next=>edit(()=>{const version=state.draft.version;state.draft=next;state.draft.version=version;}),
    onLayout:layout=>{state.layout={...state.layout,nodes:layout.nodes};renderFlow();renderDraftBar();},
    onSelect:(cardId,checkId)=>{state.selected=cardId;state.selectedCheck=checkId;renderDetails();renderFlow();
      document.querySelector(`#details [data-check="${CSS.escape(checkId)}"]`)?.scrollIntoView({block:'nearest',behavior:'smooth'});},
    onMessage:toast,
    onAddAtom:(atom,cardId,position)=>{const id=addAtom(atom,cardId);if(id){state.layout={...state.layout,nodes:{...state.layout.nodes,[id]:position}};state.selectedCheck=id;renderFlow();renderDraftBar();}}};
  if(flow)flow.update(props);else flow=flowModule.mountCanvas($('flow'),props);
}
const layoutDirty=()=>JSON.stringify(state.layout?.nodes||{})!==JSON.stringify(originals[scene()].layout?.nodes||{});
const findCheckTitle=(recipe,id)=>{const c=checksOf(recipe).find(x=>x.id===id);return c?.title||id;};
function renderObjects(){if(state.mode==='objects')$('objects').innerHTML=bindingEditor(ctx());}
function draftStatus(){
  const o=originals[scene()];
  const recipeChanged=content(state.draft)!==content(o.recipe),bindingChanged=content(state.binding)!==content(o.binding);
  const unsaved=content(state.draft)!==content(o.recipeDraft||o.recipe)||content(state.binding)!==content(o.bindingDraft||o.binding);
  return {o,recipeChanged,bindingChanged,unsaved:unsaved||layoutDirty(),hasDraft:!!(o.recipeDraft||o.bindingDraft)};
}
function renderDraftBar(){
  const bar=$('draft-bar');bar.hidden=!['editor','objects'].includes(state.mode);if(bar.hidden)return;
  const {o,recipeChanged,bindingChanged,unsaved,hasDraft}=draftStatus();
  const changes=[recipeChanged&&'工艺',bindingChanged&&'工位绑定'].filter(Boolean);
  bar.innerHTML=`<div class="draft-state"><strong>已发布：工艺 v${o.recipe.version} · 工位绑定 ${esc(o.binding.id)} v${o.binding.version}</strong>
    <span>${changes.length?`执行关系／配置改动：${changes.join('、')}（需发布）`:'与已发布版本一致'}${layoutDirty()?' · 布局有改动（保存即可，不产生新版本）':''}${unsaved?' · <em>有未保存的修改</em>':hasDraft?' · 草稿已保存':''}</span></div>
    <div class="draft-actions"><button id="save-draft" ${unsaved?'':'disabled'}>保存草稿</button>
    <button id="discard-draft" ${changes.length||hasDraft?'':'disabled'}>${state.discarding?'确认放弃草稿？':'放弃草稿'}</button>
    <button id="open-publish" class="primary" ${changes.length&&!state.errors.length?'':'disabled'} title="${state.errors.length?'有错误，不能发布':''}">发布新版本…</button></div>
    ${state.publishing?`<form id="publish-form" class="publish-form"><label>发布人<input id="publish-by" required></label>
      <span class="micro">将写入只读的新版本文件：${changes.join('、')}；发布后请用 git 提交。${state.messages.warnings.length?`另有 ${state.messages.warnings.length} 条提示，可在检查项旁查看。`:''}</span>
      <button class="primary" type="submit">确认发布</button><button type="button" id="cancel-publish">取消</button></form>`:''}`;
  $('save-draft').onclick=saveDraft;
  $('discard-draft').onclick=discardDraft;
  $('open-publish').onclick=()=>{state.publishing=true;renderDraftBar();$('publish-by')?.focus();};
  if(state.publishing){$('cancel-publish').onclick=()=>{state.publishing=false;renderDraftBar();};$('publish-form').onsubmit=publishDrafts;}
}
async function saveDraft(){
  const {o,recipeChanged,bindingChanged}=draftStatus();
  try{
    if(recipeChanged){await api(`/api/configs/recipes/${o.recipe.id}/draft`,state.draft,'PUT');o.recipeDraft=structuredClone(state.draft);}
    else{await api(`/api/configs/recipes/${o.recipe.id}/draft`,undefined,'DELETE');o.recipeDraft=null;}
    if(bindingChanged){await api(`/api/configs/bindings/${o.binding.id}/draft`,state.binding,'PUT');o.bindingDraft=structuredClone(state.binding);}
    else{await api(`/api/configs/bindings/${o.binding.id}/draft`,undefined,'DELETE');o.bindingDraft=null;}
    if(layoutDirty()){o.layout=await api(`/api/layouts/${o.recipe.id}`,{nodes:state.layout.nodes},'PUT');state.layout=structuredClone(o.layout);}
    toast('草稿已保存（只在本机平台数据中，未发布）。');
  }catch(error){toast(`草稿未保存：${error.message}`);}
  renderDraftBar();
}
async function discardDraft(){
  if(!state.discarding){state.discarding=true;renderDraftBar();return;}
  const {o}=draftStatus();state.discarding=false;
  try{await api(`/api/configs/recipes/${o.recipe.id}/draft`,undefined,'DELETE');await api(`/api/configs/bindings/${o.binding.id}/draft`,undefined,'DELETE');
    o.recipeDraft=null;o.bindingDraft=null;loadScene(scene());render();toast('已放弃草稿，恢复为已发布版本。若节点位置与所属卡片不符，可在画布上点“自动排布”。');}
  catch(error){toast(`放弃失败：${error.message}`);renderDraftBar();}
}
async function publishDrafts(e){
  e.preventDefault();
  const {recipeChanged,bindingChanged}=draftStatus(),by=$('publish-by').value.trim();
  try{const result=await api('/api/configs/publish',{recipe:recipeChanged?state.draft:undefined,binding:bindingChanged?state.binding:undefined,by});
    state.publishing=false;await loadConfigs(scene());loadScene(scene());render();
    toast(`已发布：${result.written.map(w=>`${w.path}（v${w.version}）`).join('、')}。请用 git 提交这些文件。`);}
  catch(error){toast(`未发布：${error.message}`);}
}
function renderDetails(){
  const recipe=state.draft,card=recipe.cards.find(c=>c.id===state.selected)||recipe.cards[0];state.selected=card.id;
  // One check at a time (tabs), each split into collapsible sections with a one-line summary.
  const c=card.checks.find(x=>x.id===state.selectedCheck)||card.checks[0],folds=state.folds;
  const badge=x=>{const m=messagesFor(x.id,state.messages);return counts(m.errors.length,m.warnings.length);};
  const roles=state.binding.roles[c.targets]||[];
  const reqText=c.requirement.type==='count'?`至少 ${c.requirement.count}${ATOMS[c.atom]?.unit||'次'}`:`覆盖 ${roles.length} 处`;
  const basic=`<label class="field">操作对象类型<input data-field="subject" value="${esc(c.subject)}"></label><label class="field">目标角色（物理位置由工位绑定给出）<select data-field="targets">${Object.entries(recipe.roles).map(([role,name])=>`<option value="${esc(role)}" ${role===c.targets?'selected':''}>${esc(name)} · ${(state.binding.roles[role]||['未绑定']).map(targetName).map(esc).join('、')}</option>`).join('')}</select></label><div class="field-row"><label class="field">完成条件<select data-field="requirement-type"><option value="coverage" ${c.requirement.type==='coverage'?'selected':''}>不同位置全部覆盖</option><option value="count" ${c.requirement.type==='count'?'selected':''}>单次观察的累计次数</option></select></label>${c.requirement.type==='count'?`<label class="field">要求数量<input data-field="count" type="number" min="1" value="${c.requirement.count}"></label>`:'<div class="field"><span>去重方式</span><span>同处重做只覆盖一处</span></div>'}</div>${c.measurement?`<label class="field">目标扭矩（N·m）<input data-field="torque" type="number" min="0" value="${c.measurement.value}"></label><p class="micro">${c.measurement.requiredForCompletion?'需人工／设备确认扭矩才算完成。':'扭矩由人工另行确认，不作为本卡片完成条件。'}视频动作候选不提供扭矩值。</p>`:''}`;
  const deps=`${(c.requires||[]).map((dep,i)=>`<div class="dep" data-dep="${i}"><label class="field">前置原子实例<select multiple data-field="dep-from" aria-label="前置原子实例">${checksOf(recipe).filter(a=>a.id!==c.id).map(a=>`<option value="${esc(a.id)}" ${dep.from.includes(a.id)?'selected':''}>${esc(checkName(recipe,a.id))}</option>`).join('')}</select></label><label class="field">关联方式<select data-field="dep-scope"><option value="all" ${dep.scope==='all'?'selected':''}>全部完成在前</option><option value="same_target" ${dep.scope==='same_target'?'selected':''}>对应位置完成在前</option></select></label><button class="small-button" data-delete-dep="${i}">移除关系</button></div>`).join('')}<button class="small-button" data-add-dep="${esc(c.id)}">＋ 添加前置关系</button><p class="micro">也可以在流程画布上直接连线。</p>`;
  const depNames=(c.requires||[]).flatMap(g=>g.from.map(id=>findCheckTitle(recipe,id)+(g.scope==='same_target'?'（对应位置）':'')));
  const rs=recognitionSummary(c,ctx());
  const cardTools=`<label class="field">卡片名称<input id="card-title" value="${esc(card.title)}"></label><p class="micro">卡片标识：${esc(card.id)} · 名称和工步编号不会变成模型标签</p><div class="inspector-bottom"><select id="add-to-card" aria-label="选择组合卡片的动作">${Object.entries(ATOMS).map(([id,a])=>`<option value="${id}">${a.name}</option>`).join('')}</select><button id="compose">＋ 组合到此卡片</button><button id="duplicate">复制卡片</button><button id="delete-card">删除卡片</button></div>`;
  $('details').innerHTML=`<h2>卡片配置</h2>${fold(`card:${card.id}`,`<strong>${esc(card.title)}</strong><span class="fold-note">${card.checks.length} 个检查项 · 名称、组合、复制、删除</span>`,cardTools,folds,false,'card-fold')}`+
    (card.checks.length>1?tabs('check',card.checks.map(x=>[x.id,esc(x.title||labelOf(x.atom)),badge(x)]),c.id):'')+
    `<section class="check-editor" data-check="${esc(c.id)}"><div class="check-heading"><div><strong>${esc(c.title||labelOf(c.atom))}</strong><p class="micro">${labelOf(c.atom)} · ${esc(c.atom)} · 实例 ${esc(c.id)}</p></div><button class="small-button" data-delete-check="${esc(c.id)}" ${card.checks.length===1?'disabled':''}>移除原子</button></div>`+
    fold(`basic:${c.id}`,`基本设置<span class="fold-note">${esc(SUBJECTS[c.subject]||c.subject)} · ${esc(roles.map(targetName).join('、')||'未绑定')} · ${esc(reqText)}</span>`,basic,folds,true)+
    fold(`deps:${c.id}`,`前置关系<span class="fold-note">${depNames.length?esc(depNames.join('、')):'无，可最先进行'}</span>`,deps,folds,false)+
    fold(`rec:${c.id}`,`识别配置<span class="fold-note">${esc(rs.text)}</span>${counts(rs.errors,rs.warnings)}`,recognitionSection(c,ctx()),folds,rs.errors>0)+
    `</section>`;
  $('card-title').onchange=e=>edit(()=>card.title=e.target.value);
  $('compose').onclick=()=>addAtom($('add-to-card').value,card.id);
  $('duplicate').onclick=()=>edit(()=>{const copy=structuredClone(card),suffix=`-${Date.now()}`;copy.id+=suffix;copy.title+=' · 副本';const mapping=new Map(copy.checks.map(c=>[c.id,c.id+suffix]));for(const c of copy.checks){c.id=mapping.get(c.id);for(const d of c.requires||[])d.from=d.from.map(id=>mapping.get(id)||id);}recipe.cards.splice(recipe.cards.indexOf(card)+1,0,copy);state.selected=copy.id;});
  $('delete-card').onclick=()=>edit(()=>{const ids=new Set(card.checks.map(c=>c.id));recipe.cards=recipe.cards.filter(c=>c.id!==card.id);for(const c of checksOf(recipe))c.requires=(c.requires||[]).map(d=>({...d,from:d.from.filter(id=>!ids.has(id))})).filter(d=>d.from.length);state.selected=recipe.cards[0]?.id;});
  $('delete-card').disabled=recipe.cards.length===1;
  for(const input of $('details').querySelectorAll('input[data-field="subject"]')){
    const select=document.createElement('select');select.dataset.field='subject';
    const options={...SUBJECTS,...(!SUBJECTS[input.value]?{[input.value]:input.value}:{})};
    select.innerHTML=Object.entries(options).map(([id,name])=>`<option value="${esc(id)}" ${id===input.value?'selected':''}>${esc(name)}</option>`).join('');
    input.replaceWith(select);
  }
}
async function evaluateRun(){
  const run=state.run;if(!run){state.result=null;return;}
  const ticket=++evaluation;
  try{const result=await api('/api/evaluate',{recipe:run.recipe,binding:run.binding,run:{...run.window,closed:run.closed},observations:run.observations});
    if(ticket===evaluation)state.result=result;}
  catch(error){if(ticket===evaluation){state.result=null;toast(`核对失败：${error.message}`);}}
}
function renderReplay(){
  const run=state.run,result=state.result;
  $('next-event').disabled=!run||state.cursor>=state.queue.length||run.closed;
  $('all-events').disabled=!run||state.cursor>=state.queue.length||run.closed;
  $('close-run').disabled=!run||run.closed;
  $('case-label').hidden=$('provider').value!=='simulation';
  if(!run||!result){$('run-summary').innerHTML='<div class="run-summary"><strong>选择证据来源，启动一轮回放。</strong><p>合成演示检验编排逻辑；人工复核与LSTM候选检验真实资料适配。所有判定由同一个Python内核完成。</p></div>';$('run-cards').innerHTML='';$('event-log').innerHTML='<div class="empty">启动后逐条显示事件、目标与判定依据。</div>';return;}
  const recipe=run.recipe;
  const sourceNames={simulation:'合成演示事件',manual_reference:'本轮人工复核',lstm_candidate:'本轮LSTM候选'};
  const completed=result.cards.filter(c=>c.status==='complete').length;
  const providerNote=run.kind==='simulation'?'使用合成事件检验平台规则，不代表视觉模型识别效果。':`仅接入工步6区间（${run.window.start_s}～${run.fullEnd}秒）；此前工步不在窗口内，显示为无法观测。${run.adapter?.evidenceLevel==='candidate'?'该来源登记为候选等级，不能成为完成证据。':''}`;
  const extras=[...result.rework.map(r=>`返工：${esc(r.message)}`),...result.issues.filter(i=>i.type!=='missing_step').map(i=>esc(i.message))];
  $('run-summary').innerHTML=`<div class="run-summary"><strong>${runNames[result.status]||result.status}</strong><p>${sourceNames[run.kind]} · 工艺 v${result.snapshot.recipeVersion} · 绑定 ${esc(result.snapshot.bindingId)} v${result.snapshot.bindingVersion} · ${completed}/${recipe.cards.length}张卡片完成 · 回放 ${state.cursor}/${state.queue.length} 条证据</p><p>${providerNote}${state.draft.version!==recipe.version?' 当前草稿已改变，本轮仍按启动时的快照核对。':''}</p>${extras.length?`<p>${extras.join('<br>')}</p>`:''}</div>`;
  $('run-cards').innerHTML=result.cards.map(r=>{const card=recipe.cards.find(c=>c.id===r.id);return `<article class="step-card"><div class="step-head"><strong>${esc(card.title)}</strong>${pill(r.status)}</div>${r.checks.map(c=>`<div class="check-result">${labelOf(c.atom)} · ${c.requirement.type==='count'?`${c.units}/${c.requirement.count}${ATOMS[c.atom].unit}`:`${c.covered.length}/${c.targets.length}处`} · ${statusNames[c.status]}${c.covered.length?`<br>已覆盖：${c.covered.map(t=>esc(targetName(t))).join('、')}`:''}${c.status!=='complete'&&c.reasons.length?`<br>${esc(c.reasons.at(-1))}`:''}</div>`).join('')}</article>`;}).join('');
  const decisions={accepted:'已采纳',extra:'额外动作',duplicate:'合并证据',rework:'返工',wrong_order:'顺序异常',review:'待复核',candidate:'候选',observed:'已观测',unmatched:'未匹配',rejected:'来源不符',outside:'不在本轮'};
  const shown=result.log.filter(e=>e.action||e.decision==='candidate'||e.decision==='rejected');
  $('event-log').innerHTML=shown.length?shown.map(e=>`<div class="log"><div class="log-top"><strong>${e.start_s.toFixed(1)}～${e.end_s.toFixed(1)}秒 · ${e.action?labelOf(e.action):'未识别动作'}</strong><span class="pill ${e.decision==='accepted'?'complete':'review'}">${decisions[e.decision]||esc(e.decision)}</span></div><p>${esc(e.target?targetName(e.target):'位置未确认')} · ${esc(e.provider)}${e.confidence!==undefined&&e.confidence!==null?` · 置信度 ${e.confidence.toFixed(3)}`:''}</p><p>${esc(e.message)}</p></div>`).join(''):'<div class="empty">本轮已启动，点击回放下一条证据。</div>';
}
function renderReuse(){
  const recipe=state.draft,current=new Set(checksOf(recipe).map(c=>c.atom));
  const comparison=Object.values(originals).map(o=>({recipe:o.recipe,atoms:new Set(checksOf(o.recipe).map(c=>c.atom))}));
  $('reuse-content').innerHTML=`<div class="reuse-hero"><h2>工艺换了，公共判定模块继续使用。</h2><p>动作类型 ≠ 原子实例 ≠ 工序卡片。工艺只声明目标角色，物理位置由独立的工位绑定给出；判定只在后端内核实现一次。</p><div class="architecture"><div><strong>工艺模板</strong><small>卡片与原子实例<br>独立标识、参数、前置关系</small></div><div><strong>工位绑定</strong><small>角色 → 物理目标、证据来源<br>与工艺分开版本</small></div><div><strong>证据适配器</strong><small>模型标签只在适配配置中<br>登记证据等级</small></div><div><strong>Python判定内核</strong><small>覆盖、累计次数、前置、去重、返工<br>CLI报告与本页共用</small></div><div><strong>运行实例</strong><small>来源、时间窗与快照<br>证据不携带工艺版本</small></div></div></div>
  <div class="reuse-grid"><section class="reuse-panel"><h2>共享动作原子库</h2><div class="table-wrap"><table><thead><tr><th>动作原子</th>${comparison.map(c=>`<th>${esc(c.recipe.title)}</th>`).join('')}<th>当前草稿</th></tr></thead><tbody>${Object.entries(ATOMS).map(([id,a])=>`<tr><td>${a.name}<br><span class="micro">${id}</span></td>${comparison.map(c=>`<td>${c.atoms.has(id)?'引用同一原子':'—'}</td>`).join('')}<td>${current.has(id)?'已引用':'—'}</td></tr>`).join('')}</tbody></table></div><p class="micro">原子库 config/atoms/library.v1.json（v${LIBRARY_VERSION}）；端盖示例没有新增动作实现，仅修改工艺配置与工位绑定。</p></section>
  <section class="reuse-panel"><h2>识别能力与平台能力分开</h2><table><thead><tr><th>证据来源</th><th>当前能力</th></tr></thead><tbody><tr><td>合成演示</td><td>可模拟所选配置，用于验证规则</td></tr><tr><td>本轮人工复核</td><td>油箱工步6已确认的蘸漆、三个标记位置；窗口外的前段工步无法观测</td></tr><tr><td>现有LSTM</td><td>适配器登记为候选等级；位置、完成和次数仍未确认</td></tr><tr><td>端盖视觉识别</td><td>未训练、未接入；配置复用不等于识别模型自动适配</td></tr><tr><td>设备／人工扭矩确认</td><td>事件接口预留；实际设备尚未接入</td></tr></tbody></table><h3 style="margin-top:18px">当前配置可导出</h3><pre>${esc(JSON.stringify({schemaVersion:recipe.schemaVersion,id:recipe.id,version:recipe.version,binding:state.binding.id,example:recipe.cards.find(c=>c.id===state.selected)||recipe.cards[0]},null,2))}</pre></section></div>`;
}
async function refreshReplay(){await evaluateRun();renderReplay();}
$('atoms').onclick=e=>{const b=e.target.closest('[data-atom]');if(b)addAtom(b.dataset.atom);};
$('atoms').ondragstart=e=>{const b=e.target.closest('[data-atom]');if(b){drag={atom:b.dataset.atom};e.dataTransfer.setData('text/plain',JSON.stringify(drag));}};
$('cards').onclick=e=>{const up=e.target.closest('[data-up]'),down=e.target.closest('[data-down]');if(up){const i=state.draft.cards.findIndex(c=>c.id===up.dataset.up);if(i>0)moveCard(up.dataset.up,state.draft.cards[i-1].id);return;}if(down){const cards=state.draft.cards,i=cards.findIndex(c=>c.id===down.dataset.down);moveCard(down.dataset.down,cards[i+2]?.id||null);return;}const card=e.target.closest('[data-card]');if(card){state.selected=card.dataset.card;render();}};
$('cards').ondragstart=e=>{const card=e.target.closest('[data-card]');if(card){drag={card:card.dataset.card};e.dataTransfer.setData('text/plain',JSON.stringify(drag));}};
// Pointer handles also support hosts that do not synthesize HTML5 drag data.
$('cards').addEventListener('pointerdown',e=>{
  const handle=e.target.closest('.handle');if(!handle)return;
  e.preventDefault();const card=handle.closest('[data-card]'),origin=[e.clientX,e.clientY];
  handle.setPointerCapture(e.pointerId);
  const finish=up=>{
    handle.removeEventListener('pointerup',finish);
    if(Math.hypot(up.clientX-origin[0],up.clientY-origin[1])<6)return;
    const target=document.elementFromPoint(up.clientX,up.clientY)?.closest('[data-card]');
    if(target&&target.dataset.card!==card.dataset.card){moveCard(card.dataset.card,target.dataset.card);toast('卡片布局顺序已更新；前置关系保持原配置。');}
  };
  handle.addEventListener('pointerup',finish,{once:true});
});
for(const zone of [$('cards'),$('drop-zone')]){zone.ondragover=e=>e.preventDefault();zone.ondrop=e=>{e.preventDefault();if(!drag)return;const card=e.target.closest('[data-card]');if(drag.card)moveCard(drag.card,card?.dataset.card||null);else addAtom(drag.atom);drag=null;};}
$('details').onchange=e=>{
  if(e.target.dataset.rec){const el=e.target,c=checksOf(state.draft).find(c=>c.id===el.closest('[data-check]').dataset.check);edit(()=>applyRecognitionInput(c,el,ctx()));return;}
  const el=e.target,field=el.dataset.field;if(!field)return;const c=checksOf(state.draft).find(c=>c.id===el.closest('[data-check]').dataset.check);
  edit(()=>{if(['subject','targets'].includes(field))c[field]=el.value;
    if(field==='requirement-type')c.requirement={type:el.value,...(el.value==='count'?{count:1}:{})};
    if(field==='count')c.requirement.count=Number(el.value);
    if(field==='torque')c.measurement.value=Number(el.value);
    if(field.startsWith('dep-')){const d=c.requires[Number(el.closest('[data-dep]').dataset.dep)];if(field==='dep-from')d.from=Array.from(el.selectedOptions).map(o=>o.value);else d.scope=el.value;}});
};
$('details').addEventListener('click',e=>{const tab=e.target.closest('[data-tab="check"]');
  if(tab){state.selectedCheck=tab.dataset.tabId;renderDetails();renderFlow();return;}
  const rec=e.target.closest('[data-rec-action]');
  if(rec){const c=checksOf(state.draft).find(c=>c.id===rec.closest('[data-check]').dataset.check);edit(()=>applyRecognitionAction(c,rec.dataset.recAction,Number(rec.dataset.i),ctx()));return;}
  const add=e.target.closest('[data-add-dep]'),del=e.target.closest('[data-delete-dep]'),remove=e.target.closest('[data-delete-check]');
  if(add){const c=checksOf(state.draft).find(c=>c.id===add.dataset.addDep);const other=checksOf(state.draft).find(a=>a.id!==c.id);if(other)edit(()=>c.requires.push({from:[other.id],scope:'all'}));}
  if(del){const c=checksOf(state.draft).find(c=>c.id===del.closest('[data-check]').dataset.check);edit(()=>c.requires.splice(Number(del.dataset.deleteDep),1));}
  if(remove){const id=remove.dataset.deleteCheck;edit(()=>{const card=state.draft.cards.find(c=>c.checks.some(a=>a.id===id));card.checks=card.checks.filter(c=>c.id!==id);for(const c of checksOf(state.draft))c.requires=(c.requires||[]).map(d=>({...d,from:d.from.filter(x=>x!==id)})).filter(d=>d.from.length);});}
});
document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>setMode(b.dataset.mode));
function loadScene(id,{published=false}={}){const o=originals[id];state.draft=structuredClone(!published&&o.recipeDraft||o.recipe);state.binding=structuredClone(!published&&o.bindingDraft||o.binding);state.layout=structuredClone(o.layout);state.selectedCheck=null;state.selected=state.draft.cards.at(-1).id;state.publishing=false;state.discarding=false;}
$('scene').onchange=()=>{loadScene($('scene').value);state.classes={};state.run=null;state.result=null;state.queue=[];state.cursor=0;render();if(state.mode==='objects')loadClasses();};
$('reset').onclick=()=>{loadScene($('scene').value,{published:true});render();toast('已恢复为已发布版本（草稿仍保留，可放弃）。');};
document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>{state.view=b.dataset.view;renderFlow();});
$('objects').onchange=e=>{const el=e.target;if(el.dataset.bind)edit(()=>applyBindingInput(el,ctx()));};
$('objects').onclick=e=>{const t=e.target.closest('[data-tab="binding"]');if(t){state.bindingTab=t.dataset.tabId;renderObjects();return;}
  const b=e.target.closest('[data-bind-action]');if(!b)return;let message=null;edit(()=>{message=applyBindingAction(b.dataset.bindAction,b,ctx(),$('objects'));});if(message)toast(message);};
$('provider').onchange=renderReplay;
$('start-run').onclick=async()=>{
  if(state.errors.length)return;
  const recipe=structuredClone(state.draft),binding=structuredClone(state.binding),provider=$('provider').value;
  try{const stream=provider==='simulation'?await api('/api/simulate',{recipe,binding,case:$('case').value}):await api('/api/reference',{binding,mode:provider});
    state.queue=stream.observations;state.cursor=0;
    state.run={recipe,binding,kind:stream.run.kind,adapter:stream.adapter,closed:false,observations:[],
      window:{source:stream.run.source,start_s:stream.run.start_s,end_s:null,cycleStartObserved:stream.run.cycleStartObserved??true},fullEnd:stream.run.end_s};
    await refreshReplay();
  }catch(error){toast(`启动失败：${error.message}`);}
};
$('next-event').onclick=async()=>{if(!state.run||state.run.closed)return;state.run.observations.push(state.queue[state.cursor++]);await refreshReplay();};
$('all-events').onclick=async()=>{if(!state.run||state.run.closed)return;state.run.observations.push(...state.queue.slice(state.cursor));state.cursor=state.queue.length;await refreshReplay();};
$('close-run').onclick=async()=>{if(!state.run)return;state.run.closed=true;state.run.window.end_s=state.run.fullEnd;await refreshReplay();};
$('export').onclick=()=>{const blob=new Blob([JSON.stringify(state.draft,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download=`${state.draft.id}-v${state.draft.version}-demo.json`;link.click();URL.revokeObjectURL(url);};
$('import').onchange=async e=>{const file=e.target.files[0];if(!file)return;try{const recipe=JSON.parse(await file.text()),{errors}=await api('/api/validate',{recipe,binding:state.binding});if(errors.length)throw new Error(errors.join('；'));state.draft=recipe;state.selected=recipe.cards[0].id;state.run=null;state.result=null;render();}catch(error){toast(`配置未导入：${error.message}`);}e.target.value='';};
render();
