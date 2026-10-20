// Editor and replay only: validation, judgment and evidence adaptation run in the Python kernel.
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const statusNames={complete:'已完成',review:'待复核',partial:'部分完成',missing:'缺失',unknown:'无法观测',waiting:'未开始'};
const runNames={PASS:'证据满足本配置',FAIL:'发现流程异常',INDETERMINATE:'证据不足，需要复核',RUNNING:'正在回放'};
const pill=status=>`<span class="pill ${status}">${statusNames[status]||esc(status)}</span>`;
async function api(path,body){
  const response=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await response.json();if(!response.ok)throw new Error(data.error||response.statusText);return data;
}
const {atoms:ATOMS,subjects:SUBJECTS,version:LIBRARY_VERSION}=await api('/api/library');
const labelOf=id=>ATOMS[id]?.name||id;
// Published versions come from the platform service (prototype_sop/recipes|bindings/<id>/v<n>.json).
const SCENES={'oil-tank':'oil-tank-station40-reference','cover':'cover-demo-station'};
const originals={};
for(const [id,binding] of Object.entries(SCENES))originals[id]={recipe:await api(`/api/configs/recipes/${id}/latest`),binding:await api(`/api/configs/bindings/${binding}/latest`)};
const state={draft:structuredClone(originals['oil-tank'].recipe),binding:structuredClone(originals['oil-tank'].binding),
  selected:'mark',mode:'editor',run:null,queue:[],cursor:0,errors:[],result:null};
let drag=null,validation=0,evaluation=0;
const checksOf=recipe=>recipe.cards.flatMap(card=>card.checks);
const targetsOf=check=>state.binding.roles[check.targets]||[];
const targetName=t=>state.binding.targetNames[t]||t;
const checkName=(recipe,id)=>{const card=recipe.cards.find(c=>c.checks.some(a=>a.id===id));return `${card?.title||id} / ${labelOf(checksOf(recipe).find(c=>c.id===id)?.atom)}`;};
function edit(change){change();state.draft.version++;render();}
function toast(message){$('notice').textContent=message;}
function addAtom(atom,cardId=null){
  edit(()=>{const id=`instance-${Date.now()}`;const check={id,atom,subject:ATOMS[atom].defaultSubject,targets:Object.keys(state.draft.roles)[0],requirement:{type:ATOMS[atom].defaultMode,...(ATOMS[atom].defaultMode==='count'?{count:1}:{})},requires:[]};
    if(atom==='fastener.tighten')check.measurement={quantity:'torque',value:10,unit:'N·m',requiredForCompletion:false};
    const card=state.draft.cards.find(c=>c.id===cardId);
    if(card)card.checks.push(check);else{state.draft.cards.push({id:`card-${Date.now()}`,title:labelOf(atom),note:'新增实例：请配置对象、目标与前置条件。',checks:[check]});state.selected=state.draft.cards.at(-1).id;}});
}
function moveCard(id,before){if(id===before)return;edit(()=>{const cards=state.draft.cards;const index=cards.findIndex(c=>c.id===id);if(index<0)return;const [card]=cards.splice(index,1);const dest=cards.findIndex(c=>c.id===before);cards.splice(dest<0?cards.length:dest,0,card);});}
let runsModule=null;
async function setMode(mode){state.mode=mode;render();if(mode==='runs'){runsModule??=await import('./replay.mjs');runsModule.open();}}
async function validate(){
  const ticket=++validation;
  try{const {errors}=await api('/api/validate',{recipe:state.draft,binding:state.binding});if(ticket!==validation)return;state.errors=errors;}
  catch(error){if(ticket!==validation)return;state.errors=[`校验失败：${error.message}`];}
  $('notice').textContent=state.errors.join('；');$('start-run').disabled=state.errors.length>0;
}
function render(){
  const recipe=state.draft,checks=checksOf(recipe);
  $('recipe-meta').textContent=`草稿 v${recipe.version} · ${recipe.cards.length}张卡片 · ${checks.length}个原子实例 · 绑定 ${state.binding.id} v${state.binding.version}`;
  for(const mode of ['editor','replay','runs','reuse'])$(mode).hidden=state.mode!==mode;
  document.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('active',b.dataset.mode===state.mode));
  $('recipe-title').textContent=recipe.title;$('recipe-subtitle').textContent=recipe.subtitle;
  $('atoms').innerHTML=Object.entries(ATOMS).map(([id,a])=>`<button class="atom-tile" draggable="true" data-atom="${id}"><strong>＋ ${a.name}</strong><small>${id}</small></button>`).join('');
  $('cards').innerHTML=recipe.cards.map((card,index)=>`<article class="step-card ${card.id===state.selected?'selected':''}" data-card="${esc(card.id)}" draggable="true"><div class="step-head"><span class="handle" aria-hidden="true">⠿</span><span class="step-name">${esc(card.title)}</span><div class="card-tools"><button data-up="${esc(card.id)}" aria-label="上移 ${esc(card.title)}" ${index===0?'disabled':''}>↑</button><button data-down="${esc(card.id)}" aria-label="下移 ${esc(card.title)}" ${index===recipe.cards.length-1?'disabled':''}>↓</button></div></div><p>${esc(card.note)}</p><div class="atom-tags">${card.checks.map(c=>`<span class="tag">${labelOf(c.atom)}</span><span class="tag blue">${c.requirement.type==='count'?`${c.requirement.count}${ATOMS[c.atom]?.unit||'次'}`:`${targetsOf(c).length}处`}</span>`).join('')}</div></article>`).join('');
  renderDetails();renderReplay();renderReuse();validate();
}
function renderDetails(){
  const recipe=state.draft,card=recipe.cards.find(c=>c.id===state.selected)||recipe.cards[0];state.selected=card.id;
  $('details').innerHTML=`<h2>卡片配置</h2><label class="field">卡片名称<input id="card-title" value="${esc(card.title)}"></label><p class="micro">卡片标识：${esc(card.id)} · 名称和工步编号不会变成模型标签</p>`+
    card.checks.map(c=>`<section class="check-editor" data-check="${esc(c.id)}"><div class="check-heading"><strong>${labelOf(c.atom)}</strong><button class="small-button" data-delete-check="${esc(c.id)}" ${card.checks.length===1?'disabled':''}>移除原子</button></div><p class="micro">${esc(c.atom)} · 独立实例 ${esc(c.id)}</p><label class="field">操作对象类型<input data-field="subject" value="${esc(c.subject)}"></label><label class="field">目标角色（物理位置由工位绑定给出）<select data-field="targets">${Object.entries(recipe.roles).map(([role,name])=>`<option value="${esc(role)}" ${role===c.targets?'selected':''}>${esc(name)} · ${(state.binding.roles[role]||['未绑定']).map(targetName).map(esc).join('、')}</option>`).join('')}</select></label><div class="field-row"><label class="field">完成条件<select data-field="requirement-type"><option value="coverage" ${c.requirement.type==='coverage'?'selected':''}>不同位置全部覆盖</option><option value="count" ${c.requirement.type==='count'?'selected':''}>单次观察的累计次数</option></select></label>${c.requirement.type==='count'?`<label class="field">要求数量<input data-field="count" type="number" min="1" value="${c.requirement.count}"></label>`:'<div class="field"><span>去重方式</span><span>同处重做只覆盖一处</span></div>'}</div>${c.measurement?`<label class="field">目标扭矩（N·m）<input data-field="torque" type="number" min="0" value="${c.measurement.value}"></label><p class="micro">${c.measurement.requiredForCompletion?'需人工／设备确认扭矩才算完成。':'扭矩由人工另行确认，不作为本卡片完成条件。'}视频动作候选不提供扭矩值。</p>`:''}<h3>前置关系</h3>${(c.requires||[]).map((dep,i)=>`<div class="dep" data-dep="${i}"><label class="field">前置原子实例<select multiple data-field="dep-from" aria-label="前置原子实例">${checksOf(recipe).filter(a=>a.id!==c.id).map(a=>`<option value="${esc(a.id)}" ${dep.from.includes(a.id)?'selected':''}>${esc(checkName(recipe,a.id))}</option>`).join('')}</select></label><label class="field">关联方式<select data-field="dep-scope"><option value="all" ${dep.scope==='all'?'selected':''}>全部完成在前</option><option value="same_target" ${dep.scope==='same_target'?'selected':''}>对应位置完成在前</option></select></label><button class="small-button" data-delete-dep="${i}">移除关系</button></div>`).join('')}<button class="small-button" data-add-dep="${esc(c.id)}">＋ 添加前置关系</button></section>`).join('')+
    `<div class="inspector-bottom"><select id="add-to-card" aria-label="选择组合卡片的动作">${Object.entries(ATOMS).map(([id,a])=>`<option value="${id}">${a.name}</option>`).join('')}</select><button id="compose">＋ 组合到此卡片</button><button id="duplicate">复制卡片</button><button id="delete-card">删除卡片</button></div>`;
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
  const el=e.target,field=el.dataset.field;if(!field)return;const c=checksOf(state.draft).find(c=>c.id===el.closest('[data-check]').dataset.check);
  edit(()=>{if(['subject','targets'].includes(field))c[field]=el.value;
    if(field==='requirement-type')c.requirement={type:el.value,...(el.value==='count'?{count:1}:{})};
    if(field==='count')c.requirement.count=Number(el.value);
    if(field==='torque')c.measurement.value=Number(el.value);
    if(field.startsWith('dep-')){const d=c.requires[Number(el.closest('[data-dep]').dataset.dep)];if(field==='dep-from')d.from=Array.from(el.selectedOptions).map(o=>o.value);else d.scope=el.value;}});
};
$('details').addEventListener('click',e=>{const add=e.target.closest('[data-add-dep]'),del=e.target.closest('[data-delete-dep]'),remove=e.target.closest('[data-delete-check]');
  if(add){const c=checksOf(state.draft).find(c=>c.id===add.dataset.addDep);const other=checksOf(state.draft).find(a=>a.id!==c.id);if(other)edit(()=>c.requires.push({from:[other.id],scope:'all'}));}
  if(del){const c=checksOf(state.draft).find(c=>c.id===del.closest('[data-check]').dataset.check);edit(()=>c.requires.splice(Number(del.dataset.deleteDep),1));}
  if(remove){const id=remove.dataset.deleteCheck;edit(()=>{const card=state.draft.cards.find(c=>c.checks.some(a=>a.id===id));card.checks=card.checks.filter(c=>c.id!==id);for(const c of checksOf(state.draft))c.requires=(c.requires||[]).map(d=>({...d,from:d.from.filter(x=>x!==id)})).filter(d=>d.from.length);});}
});
document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>setMode(b.dataset.mode));
function loadScene(id,version){state.draft=structuredClone(originals[id].recipe);state.binding=structuredClone(originals[id].binding);if(version)state.draft.version=version;state.selected=state.draft.cards.at(-1).id;}
$('scene').onchange=()=>{loadScene($('scene').value);state.run=null;state.result=null;state.queue=[];state.cursor=0;render();};
$('reset').onclick=()=>{loadScene($('scene').value,state.draft.version+1);render();};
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
