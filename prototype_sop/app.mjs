import {ATOMS,SUBJECTS,LIBRARY_VERSION,labelOf} from './library.mjs';
import {checksOf,targetsOf,validateRecipe,evaluateRun} from './engine.mjs';
import {simulate,adaptReference} from './adapters.mjs';

const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const statusNames={complete:'已完成',review:'待复核',partial:'部分完成',missing:'缺失',waiting:'未开始'};
const pill=status=>`<span class="pill ${status}">${statusNames[status]||esc(status)}</span>`;
const originals={};for(const id of ['oil-tank','cover'])originals[id]=await (await fetch(`recipes/${id}.json`)).json();
const state={draft:structuredClone(originals['oil-tank']),selected:'mark',mode:'editor',run:null,queue:[],cursor:0};
let drag=null;
const checkName=(recipe,id)=>{const card=recipe.cards.find(c=>c.checks.some(a=>a.id===id));return `${card?.title||id} / ${labelOf(checksOf(recipe).find(c=>c.id===id)?.atom)}`;};
function edit(change){change();state.draft.version++;render();}
function toast(message){$('notice').textContent=message;}
function addAtom(atom,cardId=null){
  edit(()=>{const id=`instance-${Date.now()}`;const check={id,atom,subject:ATOMS[atom].defaultSubject,targets:Object.keys(state.draft.bindings)[0],requirement:{type:ATOMS[atom].defaultMode,...(ATOMS[atom].defaultMode==='count'?{count:1}:{})},requires:[]};
    if(atom==='fastener.tighten')check.params={targetTorqueNm:10,torqueVerification:'manual_or_device'};
    const card=state.draft.cards.find(c=>c.id===cardId);
    if(card)card.checks.push(check);else{state.draft.cards.push({id:`card-${Date.now()}`,title:labelOf(atom),note:'新增实例：请配置对象、目标与前置条件。',checks:[check]});state.selected=state.draft.cards.at(-1).id;}});
}
function moveCard(id,before){if(id===before)return;edit(()=>{const cards=state.draft.cards;const index=cards.findIndex(c=>c.id===id);if(index<0)return;const [card]=cards.splice(index,1);const dest=cards.findIndex(c=>c.id===before);cards.splice(dest<0?cards.length:dest,0,card);});}
function setMode(mode){state.mode=mode;render();}
function render(){
  const recipe=state.draft,checks=checksOf(recipe),errors=validateRecipe(recipe);
  $('recipe-meta').textContent=`草稿 v${recipe.version} · ${recipe.cards.length}张卡片 · ${checks.length}个原子实例`;
  for(const mode of ['editor','replay','reuse'])$(mode).hidden=state.mode!==mode;
  document.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('active',b.dataset.mode===state.mode));
  $('notice').textContent=errors.join('；');
  $('recipe-title').textContent=recipe.title;$('recipe-subtitle').textContent=recipe.subtitle;
  $('atoms').innerHTML=Object.entries(ATOMS).map(([id,a])=>`<button class="atom-tile" draggable="true" data-atom="${id}"><strong>＋ ${a.name}</strong><small>${id}</small></button>`).join('');
  $('cards').innerHTML=recipe.cards.map((card,index)=>`<article class="step-card ${card.id===state.selected?'selected':''}" data-card="${esc(card.id)}" draggable="true"><div class="step-head"><span class="handle" aria-hidden="true">⠿</span><span class="step-name">${esc(card.title)}</span><div class="card-tools"><button data-up="${esc(card.id)}" aria-label="上移 ${esc(card.title)}" ${index===0?'disabled':''}>↑</button><button data-down="${esc(card.id)}" aria-label="下移 ${esc(card.title)}" ${index===recipe.cards.length-1?'disabled':''}>↓</button></div></div><p>${esc(card.note)}</p><div class="atom-tags">${card.checks.map(c=>`<span class="tag">${labelOf(c.atom)}</span><span class="tag blue">${c.requirement.type==='count'?`${c.requirement.count}${ATOMS[c.atom]?.unit||'次'}`:`${targetsOf(recipe,c).length}处`}</span>`).join('')}</div></article>`).join('');
  renderDetails();renderReplay();renderReuse();
  $('start-run').disabled=errors.length>0;
}
function renderDetails(){
  const recipe=state.draft,card=recipe.cards.find(c=>c.id===state.selected)||recipe.cards[0];state.selected=card.id;
  $('details').innerHTML=`<h2>卡片配置</h2><label class="field">卡片名称<input id="card-title" value="${esc(card.title)}"></label><p class="micro">卡片标识：${esc(card.id)} · 名称和工步编号不会变成模型标签</p>`+
    card.checks.map(c=>`<section class="check-editor" data-check="${esc(c.id)}"><div class="check-heading"><strong>${labelOf(c.atom)}</strong><button class="small-button" data-delete-check="${esc(c.id)}" ${card.checks.length===1?'disabled':''}>移除原子</button></div><p class="micro">${esc(c.atom)} · 独立实例 ${esc(c.id)}</p><label class="field">操作对象类型<input data-field="subject" value="${esc(c.subject)}"></label><label class="field">绑定目标组<select data-field="targets">${Object.keys(recipe.bindings).map(role=>`<option value="${esc(role)}" ${role===c.targets?'selected':''}>${esc(role)} · ${recipe.bindings[role].map(t=>recipe.targetNames[t]||t).map(esc).join('、')}</option>`).join('')}</select></label><div class="field-row"><label class="field">完成条件<select data-field="requirement-type"><option value="coverage" ${c.requirement.type==='coverage'?'selected':''}>不同位置全部覆盖</option><option value="count" ${c.requirement.type==='count'?'selected':''}>独立完成次数</option></select></label>${c.requirement.type==='count'?`<label class="field">要求数量<input data-field="count" type="number" min="1" value="${c.requirement.count}"></label>`:'<div class="field"><span>去重方式</span><span>同处重做只覆盖一处</span></div>'}</div>${c.params?.torqueVerification?`<label class="field">目标扭矩（N·m）<input data-field="torque" type="number" min="0" value="${c.params.targetTorqueNm}"></label><p class="micro">要求人工／设备确认，视频动作候选不提供扭矩值。</p>`:''}<h3>前置关系</h3>${(c.requires||[]).map((dep,i)=>`<div class="dep" data-dep="${i}"><label class="field">前置原子实例<select multiple data-field="dep-from" aria-label="前置原子实例">${checksOf(recipe).filter(a=>a.id!==c.id).map(a=>`<option value="${esc(a.id)}" ${dep.from.includes(a.id)?'selected':''}>${esc(checkName(recipe,a.id))}</option>`).join('')}</select></label><label class="field">关联方式<select data-field="dep-scope"><option value="all" ${dep.scope==='all'?'selected':''}>全部完成在前</option><option value="same_target" ${dep.scope==='same_target'?'selected':''}>对应位置完成在前</option></select></label><button class="small-button" data-delete-dep="${i}">移除关系</button></div>`).join('')}<button class="small-button" data-add-dep="${esc(c.id)}">＋ 添加前置关系</button></section>`).join('')+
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
function renderReplay(){
  const run=state.run;
  $('next-event').disabled=!run||state.cursor>=state.queue.length||run.closed;
  $('all-events').disabled=!run||state.cursor>=state.queue.length||run.closed;
  $('close-run').disabled=!run||run.closed;
  $('case-label').hidden=$('provider').value!=='simulation';
  if(!run){$('run-summary').innerHTML='<div class="run-summary"><strong>选择证据来源，启动一轮回放。</strong><p>合成演示检验编排逻辑；人工复核与LSTM候选检验真实资料适配。不同来源明确区分。</p></div>';$('run-cards').innerHTML='';$('event-log').innerHTML='<div class="empty">启动后逐条显示事件、目标与判定依据。</div>';return;}
  const recipe=run.recipe,result=evaluateRun(recipe,run);
  const sourceNames={simulation:'合成演示事件',manual_reference:'本轮人工复核',lstm_candidate:'本轮LSTM候选'};
  const completed=result.cards.filter(c=>c.status==='complete').length;
  const title=result.complete?(run.source==='simulation'?'演示事件满足本配置':'证据满足本配置'):run.closed?'本轮仍有缺失或待复核':'正在回放';
  const providerNote=run.source==='simulation'?'使用合成事件检验平台规则，不代表视觉模型识别效果。':'仅接入工步6片段；其他工步和之前紧固没有在本次输入中提供证据。';
  $('run-summary').innerHTML=`<div class="run-summary"><strong>${title}</strong><p>${sourceNames[run.source]} · 快照 v${recipe.version} · ${completed}/${recipe.cards.length}张卡片完成 · 回放 ${state.cursor}/${state.queue.length} 个事件</p><p>${providerNote}${state.draft.version!==recipe.version?' 当前草稿已改变，本轮仍按启动时的快照核对。':''}</p></div>`;
  $('run-cards').innerHTML=result.cards.map(r=>{const card=recipe.cards.find(c=>c.id===r.id);return `<article class="step-card"><div class="step-head"><strong>${esc(card.title)}</strong>${pill(r.status)}</div>${r.checks.map(c=>`<div class="check-result">${labelOf(c.atom)} · ${c.requirement.type==='count'?`${c.units}/${c.requirement.count}${ATOMS[c.atom].unit}`:`${c.covered.length}/${c.targets.length}处`} · ${statusNames[c.status]}${c.covered.length?`<br>已覆盖：${c.covered.map(t=>esc(recipe.targetNames[t]||t)).join('、')}`:''}${!c.completed&&c.review.length?`<br>${esc(c.review.at(-1))}`:''}</div>`).join('')}</article>`;}).join('');
  const decisions={accepted:'已采纳',pending:'待复核',duplicate:'重复证据',extra:'额外动作',ignored:'未匹配',rejected:'绑定异常'};
  $('event-log').innerHTML=result.logs.length?result.logs.map(e=>`<div class="log"><div class="log-top"><strong>${e.startS.toFixed(1)}～${e.endS.toFixed(1)}秒 · ${labelOf(e.action)}</strong><span class="pill ${e.decision==='accepted'?'complete':'review'}">${decisions[e.decision]}</span></div><p>${esc(e.target?recipe.targetNames[e.target]||e.target:'位置未确认')} · ${esc(e.provider)}${e.confidence!==undefined&&e.confidence!==null?` · 置信度 ${e.confidence.toFixed(3)}`:''}</p><p>${esc(e.message)}</p>${e.measurement?`<p>人工／设备扭矩确认：${e.measurement.valueNm} N·m</p>`:''}</div>`).join(''):'<div class="empty">本轮已启动，点击回放下一事件。</div>';
}
function renderReuse(){
  const recipe=state.draft,current=new Set(checksOf(recipe).map(c=>c.atom));
  const comparison=Object.values(originals).map(r=>({recipe:r,atoms:new Set(checksOf(r).map(c=>c.atom))}));
  $('reuse-content').innerHTML=`<div class="reuse-hero"><h2>工艺换了，公共判定模块继续使用。</h2><p>动作类型 ≠ 原子实例 ≠ 工序卡片。卡片可以组合多个原子，同一原子可以被多个卡片引用。</p><div class="architecture"><div><strong>工艺模板</strong><small>卡片与原子实例<br>独立标识、参数、前置关系</small></div><div><strong>工位绑定</strong><small>对象类型与物理位置<br>每个场景独立配置</small></div><div><strong>证据适配器</strong><small>人工复核 / 模型候选 / 设备<br>统一事件接口</small></div><div><strong>公共规则引擎</strong><small>覆盖、次数、前置、去重<br>同一模块服务两套工艺</small></div><div><strong>执行记录</strong><small>绑定本轮、工艺版本和证据<br>候选与确认分开</small></div></div></div>
  <div class="reuse-grid"><section class="reuse-panel"><h2>共享动作原子库</h2><div class="table-wrap"><table><thead><tr><th>动作原子</th>${comparison.map(c=>`<th>${esc(c.recipe.title)}</th>`).join('')}<th>当前草稿</th></tr></thead><tbody>${Object.entries(ATOMS).map(([id,a])=>`<tr><td>${a.name}<br><span class="micro">${id}</span></td>${comparison.map(c=>`<td>${c.atoms.has(id)?'引用同一原子':'—'}</td>`).join('')}<td>${current.has(id)?'已引用':'—'}</td></tr>`).join('')}</tbody></table></div><p class="micro">原子库版本 ${LIBRARY_VERSION}；端盖示例没有新增动作实现，仅修改工艺配置与物理绑定。</p></section>
  <section class="reuse-panel"><h2>识别能力与平台能力分开</h2><table><thead><tr><th>证据来源</th><th>当前能力</th></tr></thead><tbody><tr><td>合成演示</td><td>可模拟所选配置，用于验证规则</td></tr><tr><td>本轮人工复核</td><td>油箱工步6已确认的蘸漆、三个标记位置；没有前段紧固证据</td></tr><tr><td>现有LSTM</td><td>蘸漆与标记候选；位置、完成和次数仍未确认</td></tr><tr><td>端盖视觉识别</td><td>未训练、未接入；配置复用不等于识别模型自动适配</td></tr><tr><td>设备／人工扭矩确认</td><td>事件接口预留；实际设备尚未接入</td></tr></tbody></table><h3 style="margin-top:18px">当前配置可导出</h3><pre>${esc(JSON.stringify({schemaVersion:recipe.schemaVersion,id:recipe.id,version:recipe.version,bindingId:recipe.bindingId,example:recipe.cards.find(c=>c.id===state.selected)||recipe.cards[0]},null,2))}</pre></section></div>`;
}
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
    if(field==='torque')c.params.targetTorqueNm=Number(el.value);
    if(field.startsWith('dep-')){const d=c.requires[Number(el.closest('[data-dep]').dataset.dep)];if(field==='dep-from')d.from=Array.from(el.selectedOptions).map(o=>o.value);else d.scope=el.value;}});
};
$('details').addEventListener('click',e=>{const add=e.target.closest('[data-add-dep]'),del=e.target.closest('[data-delete-dep]'),remove=e.target.closest('[data-delete-check]');
  if(add){const c=checksOf(state.draft).find(c=>c.id===add.dataset.addDep);const other=checksOf(state.draft).find(a=>a.id!==c.id);if(other)edit(()=>c.requires.push({from:[other.id],scope:'all'}));}
  if(del){const c=checksOf(state.draft).find(c=>c.id===del.closest('[data-check]').dataset.check);edit(()=>c.requires.splice(Number(del.dataset.deleteDep),1));}
  if(remove){const id=remove.dataset.deleteCheck;edit(()=>{const card=state.draft.cards.find(c=>c.checks.some(a=>a.id===id));card.checks=card.checks.filter(c=>c.id!==id);for(const c of checksOf(state.draft))c.requires=(c.requires||[]).map(d=>({...d,from:d.from.filter(x=>x!==id)})).filter(d=>d.from.length);});}
});
document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>setMode(b.dataset.mode));
$('scene').onchange=()=>{state.draft=structuredClone(originals[$('scene').value]);state.selected=state.draft.cards.at(-1).id;state.run=null;state.queue=[];state.cursor=0;render();};
$('reset').onclick=()=>{const nextVersion=state.draft.version+1;state.draft=structuredClone(originals[$('scene').value]);state.draft.version=nextVersion;state.selected=state.draft.cards.at(-1).id;render();};
$('provider').onchange=renderReplay;
$('start-run').onclick=async()=>{const recipe=structuredClone(state.draft),provider=$('provider').value;
  if(validateRecipe(recipe).length)return;
  try {let run;if(provider==='simulation')run=simulate(recipe,$('case').value);else run=adaptReference(recipe,await (await fetch('/api/reference')).json(),provider);
    state.queue=run.events;state.cursor=0;state.run={...run,recipe,events:[]};renderReplay();
  }catch(error){toast(`启动失败：${error.message}`);}
};
$('next-event').onclick=()=>{if(!state.run||state.run.closed)return;state.run.events.push(state.queue[state.cursor++]);renderReplay();};
$('all-events').onclick=()=>{if(!state.run||state.run.closed)return;state.run.events.push(...state.queue.slice(state.cursor));state.cursor=state.queue.length;renderReplay();};
$('close-run').onclick=()=>{if(!state.run)return;state.run.closed=true;renderReplay();};
$('export').onclick=()=>{const blob=new Blob([JSON.stringify(state.draft,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download=`${state.draft.id}-v${state.draft.version}-demo.json`;link.click();URL.revokeObjectURL(url);};
$('import').onchange=async e=>{const file=e.target.files[0];if(!file)return;try{const recipe=JSON.parse(await file.text()),errors=validateRecipe(recipe);if(errors.length)throw new Error(errors.join('；'));state.draft=recipe;state.selected=recipe.cards[0].id;state.run=null;render();}catch(error){toast(`配置未导入：${error.message}`);}e.target.value='';};
render();
