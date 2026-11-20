// Editor and replay only: validation, judgment and evidence adaptation run in the Python kernel.
import {applyBindingAction,applyBindingInput,applyRecognitionAction,applyRecognitionInput,bindingEditor,counts,fold,messagesFor,recognitionSection,recognitionSummary,tabs} from './config_editor.mjs';
import {AUTOSAVE_MS,checkCounts,checkSummary,configChecks} from './config_checks.mjs';
import {openAtomForm,openStepWizard} from './step_wizard_page.mjs';
import {formFromCheck,sentence} from './step_wizard.mjs';
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const statusNames={complete:'已完成',review:'待复核',partial:'部分完成',missing:'缺失',unknown:'无法观测',waiting:'未开始'};
const runNames={PASS:'证据满足本配置',FAIL:'发现流程异常',INDETERMINATE:'证据不足，需要复核',RUNNING:'正在回放'};
const remember={get(k){try{return localStorage.getItem(k)||'';}catch{return '';}},set(k,v){try{localStorage.setItem(k,v);}catch{}}};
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
  selected:null,mode:'home',help:false,run:null,queue:[],cursor:0,errors:[],result:null,messages:{errors:[],warnings:[]},classes:{},classesLoading:false,publishing:false,discarding:false,
  checks:[],checksOpen:false};
const ctx=()=>({recipe:state.draft,binding:state.binding,primitives:PRIMITIVES,messages:state.messages,classes:state.classes,classesLoading:state.classesLoading,folds:state.folds,bindingTab:state.bindingTab});
// Open/closed state of collapsible sections, kept across re-renders (toggle does not bubble, so capture it).
document.addEventListener('toggle',e=>{const d=e.target;if(d.dataset?.fold)state.folds.set(d.dataset.fold,d.open);},true);
const MODES=['home','editor','objects','runs','replay','reuse','jobs','models','compare'];
// #runs/<run id>[/<seconds>] opens that run's replay at that time (the operations board links here).
const [hashMode,hashRun,hashT]=location.hash.slice(1).split('/');
if(MODES.includes(hashMode))state.mode=hashMode;
const scene=()=>$('scene').value;
const content=config=>{const {version,published,...rest}=config||{};return JSON.stringify(rest);};
let drag=null,validation=0,evaluation=0;
const checksOf=recipe=>recipe.cards.flatMap(card=>card.checks);
const targetsOf=check=>state.binding.roles[check.targets]||[];
const targetName=t=>state.binding.targetNames[t]||t;
const checkName=(recipe,id)=>{const card=recipe.cards.find(c=>c.checks.some(a=>a.id===id));return `${card?.title||id} / ${labelOf(checksOf(recipe).find(c=>c.id===id)?.atom)}`;};
// Action messages stay until the next edit; validation errors use the same line and take precedence.
let lastToast='';
// Undo/redo: every edit of the recipe or binding draft is a step back (node positions are not).
const undoStack={past:[],future:[]},HISTORY_MAX=60;
const snapshot=()=>JSON.stringify({draft:state.draft,binding:state.binding});
function remember_(){const now=snapshot();if(undoStack.past.at(-1)!==now){undoStack.past.push(now);if(undoStack.past.length>HISTORY_MAX)undoStack.past.shift();}undoStack.future=[];}
function restore(text){const s=JSON.parse(text);state.draft=s.draft;state.binding=s.binding;
  if(!state.draft.cards.some(c=>c.id===state.selected)){state.selected=null;state.selectedCheck=null;}render();}
function undo(){if(!undoStack.past.length)return;undoStack.future.push(snapshot());restore(undoStack.past.pop());toast('已撤销上一步修改（Ctrl+Y 重做）。');}
function redo(){if(!undoStack.future.length)return;undoStack.past.push(snapshot());restore(undoStack.future.pop());toast('已重做。');}
function clearHistory(){undoStack.past=[];undoStack.future=[];}
function edit(change){lastToast='';remember_();change();state.draft.version++;render();}
let noticeDismissed='',noticeTimer=0;
function showNotice(text,kind=''){
  const n=$('notice');$('notice-text').textContent=text||'';n.className=`toast ${kind}`;n.hidden=!text||text===noticeDismissed;
  clearTimeout(noticeTimer);if(text&&!kind)noticeTimer=setTimeout(()=>{noticeDismissed=text;n.hidden=true;},10000);
}
$('notice-close').onclick=()=>{noticeDismissed=$('notice-text').textContent;$('notice').hidden=true;};
function toast(message){lastToast=message;noticeDismissed='';showNotice(message);}
// Every way of adding a step (click, drag onto the canvas or list, “组合到此卡片”) opens the new-step guide.
function wizardContext(){return {recipe:()=>state.draft,binding:()=>state.binding,library:()=>({atoms:ATOMS,subjects:SUBJECTS}),
  apply:applyNewStep,newAtom:addLibraryAtom};}
function addAtom(atom,cardId=null,position=null){openStepWizard(wizardContext(),{atom,card:cardId,after:cardId?null:state.selected,position});return null;}
// Quick actions on a selected canvas node. A step added next to a hand-arranged flow is placed beside its source;
// a flow without saved positions is simply re-laid out.
function nearNode(checkId,dx,dy){
  if(!Object.keys(state.layout?.nodes||{}).length||!flowModule)return null;
  const p=flowModule.graph.positions(state.draft,state.layout)[checkId];
  return p&&{x:p.x+dx,y:p.y+dy};
}
function nodeAction(action,checkId){
  const recipe=state.draft,card=recipe.cards.find(c=>c.checks.some(x=>x.id===checkId)),check=card?.checks.find(x=>x.id===checkId);
  if(!check)return;
  const {NODE_W,NODE_H}=flowModule.graph;
  if(action==='add-after')openStepWizard(wizardContext(),{after:card.id,requires:[checkId],position:nearNode(checkId,NODE_W+110,0)});
  else if(action==='copy')openStepWizard(wizardContext(),{form:formFromCheck({recipe,atoms:ATOMS},checkId),position:nearNode(checkId,0,NODE_H+40)});
  else if(action==='delete'){
    if(recipe.cards.length===1&&card.checks.length===1){toast('工艺至少保留一个工步，不能删除最后一个。');return;}
    const whole=card.checks.length===1,name=check.title||labelOf(check.atom);
    edit(()=>{
      const ids=new Set(whole?card.checks.map(c=>c.id):[checkId]);
      if(whole)state.draft.cards=state.draft.cards.filter(c=>c.id!==card.id);
      else{const own=state.draft.cards.find(c=>c.id===card.id);own.checks=own.checks.filter(c=>c.id!==checkId);}
      for(const c of checksOf(state.draft))c.requires=(c.requires||[]).map(d=>({...d,from:d.from.filter(id=>!ids.has(id))})).filter(d=>d.from.length);
      state.selected=null;state.selectedCheck=null;
    });
    toast(`已删除「${name}」${whole?'（连同它所在的卡片）':''}，以它为前置的关系也一并去掉；按 Ctrl+Z 可撤销。`);
  }
}
function applyNewStep(out,position){
  edit(()=>{state.draft=out.recipe;state.binding=out.binding;});
  if(position)state.layout={...state.layout,nodes:{...state.layout.nodes,[out.checkId]:position}};
  state.selected=out.cardId;state.selectedCheck=out.checkId;state.mode==='editor'||setMode('editor');render();scheduleAutosave();
  const title=out.recipe.cards.find(c=>c.id===out.cardId).checks.find(c=>c.id===out.checkId).title;
  toast(`已添加「${title}」，已选中并在右侧打开；不对可以按 Ctrl+Z 撤销。`);
}
async function addLibraryAtom(form){
  const result=await api('/api/library/atoms',form);
  Object.assign(ATOMS,result.library.atoms);Object.assign(SUBJECTS,result.library.subjects);render();
  return result;
}
function moveCard(id,before){if(id===before)return;edit(()=>{const cards=state.draft.cards;const index=cards.findIndex(c=>c.id===id);if(index<0)return;const [card]=cards.splice(index,1);const dest=cards.findIndex(c=>c.id===before);cards.splice(dest<0?cards.length:dest,0,card);});}
let runsModule=null,jobsModule=null,modelsModule=null,compareModule=null;
const classWeights={};
async function setMode(mode,options={}){
  state.mode=mode;$('more-menu').open=false;history.replaceState(null,'',`#${mode}`);
  render();renderHelp();
  if(mode==='runs'){runsModule??=await import('./replay.mjs');await runsModule.open({recipe:scene(),...options});}
  if(mode==='jobs'){jobsModule??=await import('./jobs_page.mjs');await jobsModule.open();}
  if(mode==='compare'){compareModule??=await import('./compare_page.mjs');await compareModule.open({recipe:()=>scene(),flush:flushDraft,openRun:run=>setMode('runs',{run})});}
  if(mode==='models'){modelsModule??=await import('./models_page.mjs');await modelsModule.open({binding:()=>state.binding,published:()=>originals[scene()].binding,apply:applyModel,goto:m=>setMode(m)});}
  if(mode==='objects')loadClasses();
}
// A model from the registry page takes a slot of the binding draft; its class list comes with it.
function applyModel(slot,spec,names){if(spec.kind==='detector'){state.classes[slot]=names;classWeights[slot]=spec.weights;}edit(()=>{state.binding.models[slot]=spec;});}
async function loadClasses(){
  // Class lists come from the weights each detector slot of the draft names (a slot may hold a model put in from the registry page).
  const published=originals[scene()].binding,models=Object.entries(state.binding.models||{}).filter(([m,s])=>s.kind==='detector'&&classWeights[m]!==s.weights);
  if(!models.length)return;
  state.classesLoading=true;renderObjects();
  for(const [m,s] of models){
    const url=published.models?.[m]?.weights===s.weights?`/api/models/${published.id}/${published.version}/${m}/classes`:`/api/models/classes?path=${encodeURIComponent(s.weights)}`;
    try{state.classes[m]=await api(url);classWeights[m]=s.weights;}catch(error){toast(`未能读取模型 ${m} 的类别表：${error.message}`);}}
  state.classesLoading=false;renderObjects();
}
async function validate(){
  const ticket=++validation;
  let warnings=[];
  try{const result=await api('/api/validate',{recipe:state.draft,binding:state.binding});if(ticket!==validation)return;state.errors=result.errors;warnings=result.warnings||[];}
  catch(error){if(ticket!==validation)return;state.errors=[`校验失败：${error.message}`];}
  const changed=JSON.stringify([state.errors,warnings])!==JSON.stringify([state.messages.errors,state.messages.warnings]);
  state.messages={errors:state.errors,warnings};
  state.checks=configChecks(state.draft,state.binding,state.messages);
  if(state.mode==='editor'&&!state.selected)renderDetails();
  if(state.errors.length&&['editor','objects'].includes(state.mode))showNotice(errorText(),'error');else showNotice(lastToast);
  $('start-run').disabled=state.errors.length>0;
  if(changed){renderDetails();renderObjects();}
  renderDraftBar();
}
const errorText=()=>`${state.errors.length} 个错误（发布前需修正）：${state.errors.join('；')}`;
function render(){
  const recipe=state.draft,checks=checksOf(recipe);
  for(const mode of MODES)$(mode).hidden=state.mode!==mode;
  const [title,intro]=INTRO[state.mode];$('view-intro').innerHTML=`<strong>${title}</strong>${intro}`;
  if(state.mode==='home')renderHome();
  document.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('active',b.dataset.mode===state.mode));
  $('recipe-title').textContent=recipe.title;$('recipe-subtitle').textContent=recipe.subtitle;
  $('atoms').innerHTML=Object.entries(ATOMS).map(([id,a])=>`<button class="atom-tile" draggable="true" data-atom="${id}" title="${esc(a.description)}"><strong>＋ ${esc(a.name)}</strong><small>${esc(a.description)}</small></button>`).join('');
  $('cards').innerHTML=recipe.cards.map((card,index)=>`<article class="step-card ${card.id===state.selected?'selected':''}" data-card="${esc(card.id)}" draggable="true"><div class="step-head"><span class="handle" aria-hidden="true">⠿</span><span class="step-name">${esc(card.title)}</span><div class="card-tools"><button data-up="${esc(card.id)}" aria-label="上移 ${esc(card.title)}" ${index===0?'disabled':''}>↑</button><button data-down="${esc(card.id)}" aria-label="下移 ${esc(card.title)}" ${index===recipe.cards.length-1?'disabled':''}>↓</button></div></div><p>${esc(card.note)}</p><div class="atom-tags">${card.checks.map(c=>`<span class="tag">${labelOf(c.atom)}</span><span class="tag blue">${c.requirement.type==='count'?`${c.requirement.count}${ATOMS[c.atom]?.unit||'次'}`:`${targetsOf(c).length}处`}</span>`).join('')}</div></article>`).join('');
  renderDetails();renderObjects();renderReplay();renderReuse();renderDraftBar();renderFlow();validate();scheduleAutosave();
}
// One-line purpose of each page, shown under the top bar.
const INTRO={home:['开始','第一次使用？按“看懂工艺 → 运行录像 → 回放并确认”三步走一遍。'],
  editor:['工序编排','浅色框是工序卡片，框里的节点是要核对的动作，连线从左往右表示先后。点节点，在右侧修改。'],
  objects:['对象与工位','把工艺里提到的物体（扳手、接头……）对应到检测模型的类别，并设定 A／B 等身份规则。'],
  runs:['运行与回放','用一段录像按工艺自动识别并判定；回放时查看每个工步的证据，证据不足时人工确认。'],
  jobs:['后台任务','在本机后台训练模型、测模型推理速度；看进度、日志和输出，可以取消。'],
  compare:['回归对比','发布前，用已发布版本和草稿（或另一组版本）在固定回归集上各跑一遍，逐项看结论、识别片段和每帧条件的变化。'],
  models:['模型','训练出的每个模型：用什么数据训练、指标如何、用在哪里；在一帧画面上试跑对比，并放进工位绑定草稿。'],
  replay:['规则试算','用合成事件检验工艺规则（前置、计次、返工），不涉及视频识别。'],
  reuse:['平台架构与复用','工艺、工位绑定、识别与判定如何分层，以及换工艺时哪些部分可以复用。']};
// Step-by-step help for the current page (the “怎么用” drawer).
const HELP={
  home:{title:'快速上手',steps:['在顶部“当前工艺”选择要看的工艺（示例：油箱组件装配、端盖组件装配）。',
      '打开“工序编排”，看看这道工艺要核对哪些动作，哪些必须先做。',
      '打开“运行与回放”，点“＋ 新建运行”，选择录像和时间段后启动。首次处理一段录像需要几分钟。',
      '点开运行记录回放：右侧每个工步节点随播放变色；证据不足的工步可以人工确认。'],
    tips:['配置的修改先存为草稿，发布新版本后才会被新的运行使用。','标有“训练回看”的录像曾用于训练模型，结果只作开发诊断，不代表识别准确率。']},
  editor:{title:'工序编排怎么用',steps:['中间是流程画布：浅色框是工序卡片，框里的方块是要核对的动作（检查项），左侧色条表示怎么判断完成（绿：画面识别，橙：只认人工确认，灰：未配置识别）。',
      '点一个节点，右侧显示它的设置：基本设置（对象、目标位置、完成条件）、前置关系、识别配置。',
      '从节点右侧的圆点拖线到另一个节点左侧，表示“先完成前者”。点选连线可切换“全部完成在前／对应位置完成在前”，或删除。',
      '漏了工步时点左上角“＋ 新增工步”：向导按顺序问做什么、在哪里、怎样算完成、在谁之后、怎么判断，右侧实时预览加进去的样子和一句话说明，有问题时不能添加。点动作库里的动作或把它拖进卡片框，也会带着这个动作打开向导。',
      '动作库里没有合适的动作：点“新建动作…”。动作库是所有工艺共用的，添加后立即生效，不能在页面上删除；输入名称时会提示库里相近的动作，避免重复。',
      '改错了按 Ctrl+Z 撤销、Ctrl+Y 重做（顶部也有按钮）；“恢复已发布版本”之后也能用 Ctrl+Z 找回草稿。',
      '拖动节点只改变摆放位置，不改变执行顺序；“自动排布”按先后关系从左往右一键整理。两侧栏可用 «／» 收起，让画布更宽。',
      '修改会自动存为草稿（停下约 1.5 秒后保存，顶部显示“草稿已自动保存”）；没有错误时点“发布新版本…”。',
      '顶部“配置检查”列出还缺什么：错误（须修正才能发布）、待补（可以发布，但相应检查项识别不了或结果需复核）和说明。点一条会打开要改的地方；未选节点时右侧也会列出。',
      '参数旁的“?”说明这个参数做什么、调大调小会怎样。'],
    tips:['红色数字是错误，修正后才能发布；橙色是提示，不影响发布。','“恢复已发布版本”会清除草稿（草稿会自动保存，不能再单独保留），需要确认。','节点位置单独保存，不产生新的工艺版本。','切换工艺前会先保存当前工艺的草稿；保存失败时会先询问。']},
  objects:{title:'对象与工位怎么用',steps:['“工艺对象”：识别配置里引用的逻辑物体，如扭力扳手、接头。可以改名称，删除未被引用的对象。',
      '“对象 → 检测类别”：为每个对象选择检测模型和类别。未映射的对象会让引用它的识别配置报错。',
      '“身份规则”：同类物体有多个时（如接头 A／B）怎样区分，例如“离参照物近的为 A”。',
      '“默认参数与模型”：识别的默认参数，以及本工位使用的模型文件（这里只读；替换在“更多 → 模型”）。'],
    tips:['换相机或换模型时只改这里，工艺本身不用动。','这里的改动同样要保存草稿、发布新版本。']},
  compare:{title:'回归对比怎么用',steps:['改了配置（工序编排、对象与工位，或在“模型”页换了模型）后，点顶部“回归对比”或“更多 → 回归对比”。',
      '在左侧填发起人，点“＋ 对比当前草稿”。平台把草稿以“影子运行”在回归集每个用例上跑一遍；已发布版本已经跑过同样设置的，直接复用。',
      '完成后看每个用例：整体结论、各检查项的状态和完成时刻、识别片段哪些只有一边有、每帧识别条件的一致率，以及问题清单的变化。',
      '“对比已发布版本…”可以拿以前的版本和现在比较。'],
    tips:['回归对比只说明改动带来了什么变化，不说明哪边对；要知道对不对，看工步时间段真值的对照。','影子运行不算正式结果，也不能人工确认。','回归集在 data/regression_set.json，用例的录像用途是训练或调参时，结果只是开发诊断。','换了模型时要重新提取画面信息，需要几分钟；只改识别配置时几秒钟就能出结果。']},
  models:{title:'模型页怎么用',steps:['左侧列出所有模型：上面是工位绑定在用的，下面是其他训练输出（含后台任务训练出的）。',
      '点一个模型，看它用哪个数据集训练、训练了几轮、最好一轮的 mAP 和精确率／召回率，以及被哪些工位绑定版本使用。',
      '“试跑”：选录像、时刻和置信度阈值，在这一帧上画出模型找到的框和关键点；“对比”可选另一个同类模型并排看，下方表格列出两者各类别数量的差别。',
      '“放进工位绑定草稿”：选要替换的模型位置，勾选训练画面来自哪些录像，点按钮。只改当前工艺的工位绑定草稿，到顶部“发布新版本…”后新的运行才会使用。'],
    tips:['类别不全的模型不能替换：工位绑定在用的类别，新模型必须都有；关键点模型的类别须与原来一致。','换模型后，用到它的检查项原来的验收记录不再适用，配置检查里会显示为未验收，需用新录像重新验收。','勾选的训练录像以后只能做训练回看，不会被当成验收录像。','试跑只看一帧；要看整段效果，发布后新建运行并在回放里核对。测推理速度用“后台任务 → 模型测速”。']},
  jobs:{title:'后台任务怎么用',steps:['点“＋ 新建任务”，选任务种类：训练框检测模型、训练关键点模型或模型测速。',
      '按提示选数据集、轮数、输入尺寸（测速则选模型和录像），填发起人后“加入队列”。任务一个接一个在后台执行，可以关掉页面。',
      '左侧点任务看详情：进度条、每轮的 mAP 和损失曲线、测速结果、参数、输出文件和日志。排队中或进行中的任务可以取消。'],
    tips:['只能选列表里的数据集、模型和录像，不能输入命令。','训练只会生成新权重，不会改动已发布的工位绑定；要用新模型，到“更多 → 模型”放进工位绑定草稿并发布。','数据集来自同一段录像时，训练指标只是开发诊断，不代表准确率。','本机只有 CPU：训练和录像运行同时进行会互相拖慢。服务重启时正在执行的任务记为失败。']},
  runs:{title:'运行与回放怎么用',steps:['点左上“＋ 新建运行”，选择录像、工艺版本、工位绑定和时间段，点“启动运行”。',
      '列表显示处理进度。首次处理一段录像要生成预览、提取画面信息，需要几分钟；之后复用缓存。',
      '完成后点运行记录：左边是视频和时间轴，右边是各工步节点。播放时节点变色：蓝＝进行中，绿＝已完成，橙＝需确认。',
      '点节点看详情：“证据”列出识别到的片段，点时间可跳转；“确认此段”会把该段带入人工确认。',
      '“人工确认”填写时间段和确认人后提交。确认只追加不修改，撤销会另记一条。',
      '标题下的“结论原因”说明为什么是这个结论：哪些工步未完成及原因、顺序异常、待复核、返工和无证据时段。点一条会打开对应工步并跳到它的证据。',
      '视频下方是播放条：上一个／下一个证据、倍速。快捷键：空格播放暂停，←→ 0.1 秒，Shift+←→ 1 秒，J／L 5 秒，[ ] 上一个／下一个证据，-／+ 调速。',
      '时间轴切到“真值修正”，只标关心的工步：每段从这一步开始到完成，中间的过渡动作、空闲不用标，留空即可。播放视频，一步开始时按 Enter，完成时再按一次；“下一步”按工艺顺序自动给出，重复或返工时先在下拉里改，Esc 取消正在标的一步。',
      '修改：点色条或表格的一行选中，按 S／E 把开始／完成设为播放位置，按 , . 微调完成 0.1 秒（加 Shift 为 1 秒），或拖色条两端、直接改表格里的秒数；Delete 删除；Ctrl+Z 撤销。⟳ 循环播放选中段完成前后几秒，便于核对完成时刻。Ctrl+滚轮放大时间轴，放大后 Shift+滚轮左右移动。',
      '“⋯”里可以按本轮识别结果或工艺骨架起草、清空重标，并有全部快捷键。未保存的修改暂存在本浏览器里，刷新后可恢复。填保存人后保存为新版本，保存后状态行显示与识别的对照。'],
    tips:['真值只用于评测识别，不影响本轮结论；按录像和工艺保存，同一段录像的不同运行看到的是同一份真值。','“看不清”表示确实做了但画面拍不到完成，评测时不算识别漏检。','识别出的完成时刻落在真值这一段内、或晚不超过 1 秒，算命中；没标的时段里识别报出的完成算误报。','播放经过顺序异常、待复核或返工的证据时，视频底部会弹出提示；拖动进度条跳过的不会弹出。','时间轴最上面一行灰斜纹是没有任何证据的时段，这些时间里发生的操作无法判断。','结论只代表按所选配置版本的判定。','“开发信任”把未验收的识别当作可信证据，只用于开发演示。','标有“训练回看”的录像训练过模型，结果不代表识别准确率。']},
  replay:{title:'规则试算怎么用',steps:['选择证据来源；合成演示事件可以选不同情况（正常、缺少前置、提前标记、返工……）。',
      '点“启动本轮”，再逐条或全部回放事件。','点“结束本轮并核对”，查看每张卡片的状态和每条事件的判定依据。'],
    tips:['这里只检验规则逻辑，不看视频，也不代表识别效果。']},
  reuse:{title:'平台架构与复用',steps:['本页是说明，不需要操作：展示工艺模板、工位绑定、证据适配、判定内核与运行实例如何分开，以及两个示例工艺共用了哪些动作。'],tips:[]}};
const RESULT_NAMES={PASS:['证据满足本配置','good'],FAIL:['发现流程异常','bad'],INDETERMINATE:['证据不足，需复核','warn']};
const GLOSSARY=[['工艺','一道装配工序要核对的全部内容，按版本发布。'],['工序卡片','工艺里的一个工步，如“紧固接头”，只用于分组。'],
  ['检查项（节点）','一个要核对的动作，例如“扭力扳手紧固接头 A、B”，带目标位置和完成条件。'],
  ['前置关系（连线）','后一个检查项开始前，前一个须已完成；“对应位置”只要求同一位置先完成。'],
  ['识别配置','从画面判断动作发生的条件，例如“手握扳手且扳头接触接头”。'],
  ['工位绑定','把工艺里的位置和物体对应到具体工位、相机和检测模型。'],
  ['运行','用某个工艺版本处理一段录像，得到一次判定结果。'],
  ['证据等级','已验收识别可直接算完成；候选需要确认；开发信任只用于演示。'],
  ['人工确认','由人登记某段时间某工步已完成或未做；只追加，可撤销。'],
  ['草稿与发布','修改先存为草稿；发布后成为只读的新版本，运行才能选用。']];
function renderHelp(){
  const panel=$('help');panel.hidden=!state.help;$('help-toggle').setAttribute('aria-expanded',String(state.help));
  if(!state.help)return;
  const h=HELP[state.mode];
  panel.innerHTML=`<div class="help-head"><h2>${h.title}</h2><button id="help-close">关闭</button></div>
    <h3>步骤</h3><ol>${h.steps.map(x=>`<li>${x}</li>`).join('')}</ol>${h.tips.length?`<h3>注意</h3><ul>${h.tips.map(x=>`<li>${x}</li>`).join('')}</ul>`:''}
    <h3>名词</h3><dl class="help-terms">${GLOSSARY.map(([t,d])=>`<dt>${t}</dt><dd>${d}</dd>`).join('')}</dl>`;
  $('help-close').onclick=()=>{state.help=false;renderHelp();};
}
let homeTicket=0;
async function renderHome(){
  const ticket=++homeTicket,o=originals[scene()],{recipeChanged,bindingChanged,hasDraft}=draftStatus();
  let runs=null;
  try{runs=(await api('/api/runs')).filter(r=>r.recipe.id===o.recipe.id);}catch{}
  if(ticket!==homeTicket||state.mode!=='home')return;
  const last=runs?.find(r=>r.status==='done'),busy=runs?.filter(r=>['queued','running'].includes(r.status)).length||0;
  const [resultName,tone]=RESULT_NAMES[last?.result?.status]||[last?.result?.status||'—',''];
  const changed=recipeChanged||bindingChanged;
  $('home').innerHTML=`<div class="home-main">
    <section class="welcome"><h1>用录像核对装配是否按工艺完成</h1>
      <p>平台按“工艺”逐项核对录像里的动作：哪些做了、先后对不对、哪里需要人来确认。第一次使用，按下面三步走一遍即可；每页右上角的“怎么用”有详细说明。</p></section>
    <div class="steps">
      <article class="step"><span class="step-no">1</span><h3>看懂工艺</h3><p>在流程画布上查看「${esc(o.recipe.title)}」要核对的 ${checksOf(o.recipe).length} 个动作，以及哪些必须先做。</p>
        <div class="step-actions"><button class="primary" data-go="editor">打开工序编排</button></div></article>
      <article class="step"><span class="step-no">2</span><h3>运行一段录像</h3><p>选择录像和时间段，平台自动识别动作，并按工艺逐项判定。首次处理一段录像需要几分钟。</p>
        <div class="step-actions"><button class="primary" data-go="runs" data-action="new">新建运行</button></div></article>
      <article class="step"><span class="step-no">3</span><h3>回放结果并确认</h3><p>边看视频边看每个工步的状态；视觉证据不足的工步，由人工确认补齐。</p>
        <div class="step-actions"><button class="primary" data-go="runs" data-action="latest" ${last?'':'disabled title="还没有完成的运行"'}>查看最近一次运行</button></div></article>
    </div>
    <div class="status-row">
      <div class="status"><span>已发布版本</span><strong>工艺 v${o.recipe.version}</strong><small>工位绑定 ${esc(o.binding.id)} v${o.binding.version}</small></div>
      <div class="status ${changed?'warn':''}"><span>草稿</span><strong>${changed?'有未发布的改动':hasDraft?'已保存，与发布版一致':'无'}</strong><small>${changed?'发布后，新的运行才会用到':'修改先存草稿，再发布'}</small></div>
      <div class="status"><span>本工艺的运行</span><strong>${runs?`${runs.length} 条`:'—'}</strong><small>${busy?`${busy} 条正在处理`:runs?'在“运行与回放”中查看':'未能读取运行记录'}</small></div>
      <div class="status ${tone}"><span>最近一次结果</span><strong>${esc(resultName)}</strong><small>${last?`${last.result.done}/${last.result.nodes} 个工步已完成 · ${esc(last.id)}`:'还没有完成的运行'}</small></div>
    </div>
    <div class="advanced">进阶：<button data-go="objects">对象与工位绑定</button><button data-go="replay">规则试算（合成事件）</button><button data-go="reuse">平台架构与复用</button></div>
  </div>
  <aside class="glossary"><h2>名词速查</h2><dl>${GLOSSARY.map(([t,d])=>`<dt>${t}</dt><dd>${d}</dd>`).join('')}</dl></aside>`;
}
function inspectorGuide(recipe){
  const n=state.errors.length,w=state.messages.warnings.length;
  return `<div class="guide"><h2>怎么修改工艺</h2>
    <ol><li><b>漏了一步？</b>点左上角<b>“＋ 新增工步”</b>，按顺序回答做什么、在哪里、怎样算完成、在谁之后、怎么判断；右边实时预览，有问题时不让添加。动作库里没有的动作可以在向导里新建。</li>
      <li>在画布上<b>点一个节点</b>，这里会显示它的设置；最上面一句话说明按当前设置这一步要求什么。</li>
      <li>从节点右侧圆点<b>拖线</b>到另一个节点，表示“先完成前者”；点选连线可改关联方式或删除。</li>
      <li>改动会自动保存为草稿；<b>改错了按 Ctrl+Z 撤销</b>（顶部也有“撤销／重做”）。没有错误时<b>发布新版本</b>。</li></ol>
    <div class="legend"><strong>图例</strong><span><i class="frame"></i>工序卡片（只分组，不影响判定）</span><span><i></i>全部完成在前</span><span><i class="dash"></i>对应位置完成在前</span>
      <span><i class="stripe ok"></i>画面识别：能从视频自动判断</span><span><i class="stripe manual"></i>只认人工确认：由人确认完成</span><span><i class="stripe none"></i>未配置识别：暂时只能人工确认</span></div>
    <p class="micro">「${esc(recipe.title)}」：${recipe.cards.length} 张卡片、${checksOf(recipe).length} 个检查项${n?`，<span class="rec-error">${n} 个错误</span>`:''}${w?`，${w} 条提示`:''}。</p>
    ${checkList(state.checks.filter(i=>i.severity!=='note'),6,'还缺什么')}</div>`;
}
// The configuration checklist: each line says what is missing and opens the place to fix it.
const SEVERITY={error:['错误','✖'],gap:['待补','!'],note:['说明','i']};
function checkList(items,limit,heading){
  const shown=limit?items.slice(0,limit):items;
  return `<div class="checklist"><div class="checklist-head"><strong>${heading}</strong><span class="micro">${esc(checkSummary(state.checks))}</span>
      ${limit&&state.checks.length>shown.length?'<button type="button" class="link" data-open-checks>查看全部</button>':''}</div>
    ${shown.length?`<ol>${shown.map(i=>`<li><button type="button" class="check-item ${i.severity}" data-goto="${state.checks.indexOf(i)}" ${i.goto?'':'disabled'}>
      <span class="sev" aria-hidden="true">${SEVERITY[i.severity][1]}</span><span class="tag">${SEVERITY[i.severity][0]}</span><span>${esc(i.text)}</span></button></li>`).join('')}</ol>`
      :'<p class="micro">没有错误或待补项。</p>'}</div>`;
}
function gotoItem(g){
  state.checksOpen=false;
  if(!g){renderDraftBar();return;}
  if(g.check){
    state.selected=g.card;state.selectedCheck=g.check;state.folds.set(`rec:${g.check}`,true);
    if(state.mode!=='editor')setMode('editor');else{renderDetails();renderFlow();renderDraftBar();}
    requestAnimationFrame(()=>document.querySelector(`#details [data-check="${CSS.escape(g.check)}"]`)?.scrollIntoView({block:'nearest'}));
    return;
  }
  state.bindingTab=g.bindingTab;if(g.object)state.folds.set(`map:${g.object}`,true);
  if(state.mode!=='objects')setMode('objects');else{renderObjects();renderDraftBar();}
}
document.addEventListener('click',e=>{
  const go=e.target.closest('[data-goto]');if(go){gotoItem(state.checks[Number(go.dataset.goto)]?.goto);return;}
  if(e.target.closest('[data-open-checks]')){state.checksOpen=true;renderDraftBar();return;}
  // A click that re-rendered the bar leaves its target detached: that click was inside.
  if(state.checksOpen&&e.target.isConnected&&!e.target.closest('#draft-bar')){state.checksOpen=false;renderDraftBar();}
});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&state.checksOpen){state.checksOpen=false;renderDraftBar();}
  // Ctrl+Z / Ctrl+Y (or Ctrl+Shift+Z) on the editing pages, unless typing in a field or a dialog is open.
  const typing=e.target.closest?.('input,textarea,select,[contenteditable="true"]')||document.querySelector('dialog[open]');
  if(!['editor','objects'].includes(state.mode)||typing||!(e.ctrlKey||e.metaKey))return;
  const key=e.key.toLowerCase();
  if(key==='z'&&!e.shiftKey){e.preventDefault();undo();}else if(key==='y'||key==='z'&&e.shiftKey){e.preventDefault();redo();}
});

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
    onLayout:layout=>{state.layout={...state.layout,nodes:layout.nodes};renderFlow();renderDraftBar();scheduleAutosave();},
    onSelect:(cardId,checkId)=>{state.selected=cardId;state.selectedCheck=checkId;setPanel('inspector',true);renderDetails();renderFlow();
      document.querySelector(`#details [data-check="${CSS.escape(checkId)}"]`)?.scrollIntoView({block:'nearest',behavior:'smooth'});},
    onDeselect:()=>{if(!state.selectedCheck&&!state.selected)return;state.selected=null;state.selectedCheck=null;renderDetails();renderFlow();},
    onNodeAction:nodeAction,
    onMessage:toast,
    onAddAtom:(atom,cardId,position)=>addAtom(atom,cardId,position)};
  if(flow)flow.update(props);else flow=flowModule.mountCanvas($('flow'),props);
}
// The scene whose recipe and binding are in `state` (the top-bar select may already show the next one).
let loadedScene='oil-tank';
const layoutDirty=()=>JSON.stringify(state.layout?.nodes||{})!==JSON.stringify(originals[loadedScene].layout?.nodes||{});
const findCheckTitle=(recipe,id)=>{const c=checksOf(recipe).find(x=>x.id===id);return c?.title||id;};
function renderObjects(){if(state.mode==='objects')$('objects').innerHTML=bindingEditor(ctx());}
function draftStatus(){
  const o=originals[loadedScene];
  const recipeChanged=content(state.draft)!==content(o.recipe),bindingChanged=content(state.binding)!==content(o.binding);
  const unsaved=content(state.draft)!==content(o.recipeDraft||o.recipe)||content(state.binding)!==content(o.bindingDraft||o.binding);
  return {o,recipeChanged,bindingChanged,unsaved:unsaved||layoutDirty(),hasDraft:!!(o.recipeDraft||o.bindingDraft)};
}
function renderDraftBar(){
  const bar=$('draft-bar');bar.hidden=!['editor','objects'].includes(state.mode);if(bar.hidden)return;
  const {o,recipeChanged,bindingChanged,unsaved,hasDraft}=draftStatus();
  const changes=[recipeChanged&&'工艺',bindingChanged&&'工位绑定'].filter(Boolean);
  const saving=autosave.saving?'保存中…':autosave.error?`<em>自动保存失败：${esc(autosave.error)}</em>`
    :unsaved?'<em>有改动，稍后自动保存</em>':autosave.at?`草稿已自动保存 ${autosave.at}`:hasDraft&&'草稿已保存';
  const parts=[`已发布 <b>工艺 v${o.recipe.version}</b> · 绑定 v${o.binding.version}`,
    changes.length?`<em>${changes.join('、')}有改动，发布后生效</em>`:'与已发布一致',saving].filter(Boolean);
  const {errors,gaps}=checkCounts(state.checks);
  bar.innerHTML=`<button type="button" class="link checks-link ${errors?'err':gaps?'warn':''}" id="show-checks" aria-expanded="${state.checksOpen}">配置检查：${esc(checkSummary(state.checks))}</button>
    <span class="draft-state">${parts.join(' · ')}</span>
    <div class="draft-actions"><button id="undo" ${undoStack.past.length?'':'disabled'} title="撤销上一步修改（Ctrl+Z）">↶ 撤销</button><button id="redo" ${undoStack.future.length?'':'disabled'} title="重做（Ctrl+Y）">↷ 重做</button>
    <button id="save-draft" ${unsaved&&!autosave.saving?'':'disabled'} title="编辑停下 ${AUTOSAVE_MS/1000} 秒后会自动保存">立即保存</button>
    <button id="discard-draft" ${changes.length||hasDraft?'':'disabled'}>${state.discarding?'确认放弃？':'放弃草稿'}</button>
    <button id="open-compare" ${changes.length&&!state.errors.length?'':'disabled'} title="发布前，先在回归集上对比草稿和已发布版本">回归对比</button>
    <button id="open-publish" class="primary" ${changes.length&&!state.errors.length?'':'disabled'} title="${state.errors.length?'有错误，不能发布':changes.length?'':'没有需要发布的改动'}">发布新版本…</button></div>
    ${state.checksOpen?`<div class="checks-panel" role="dialog" aria-label="配置检查">${checkList(state.checks,0,'配置检查')}</div>`:''}`;
  $('save-draft').onclick=()=>runAutosave(true);
  $('discard-draft').onclick=discardDraft;
  $('open-publish').onclick=()=>openPublish(changes);
  $('open-compare').onclick=()=>setMode('compare');
  $('undo').onclick=undo;$('redo').onclick=redo;
  $('show-checks').onclick=()=>{state.checksOpen=!state.checksOpen;renderDraftBar();};
}
// Drafts save themselves once edits pause, always for the scene being edited.
const autosave={timer:0,saving:false,at:'',error:''};
function scheduleAutosave(){clearTimeout(autosave.timer);if(draftStatus().unsaved)autosave.timer=setTimeout(runAutosave,AUTOSAVE_MS);}
// Saves pending edits now; the comparison page runs what the server has as the draft.
async function flushDraft(){await runAutosave();if(autosave.error)throw new Error(`草稿未能保存：${autosave.error}`);}
async function runAutosave(manual=false){
  clearTimeout(autosave.timer);
  if(autosave.saving){autosave.timer=setTimeout(runAutosave,AUTOSAVE_MS);return;}
  if(!draftStatus().unsaved)return;
  autosave.saving=true;autosave.error='';renderDraftBar();
  try{await saveDraft();autosave.at=new Date().toLocaleTimeString('zh-CN',{hour12:false});if(manual)toast('草稿已保存（只在本机平台数据中，未发布）。');}
  catch(error){autosave.error=error.message;}
  autosave.saving=false;renderDraftBar();
  if(!autosave.error)scheduleAutosave();
}
window.addEventListener('beforeunload',e=>{if(autosave.saving||draftStatus().unsaved){e.preventDefault();e.returnValue='';}});
function openPublish(changes){
  const d=$('publish-dialog'),gaps=state.checks.filter(i=>i.severity==='gap');
  d.innerHTML=`<form id="publish-form" class="publish-form"><h2>发布新版本</h2>
    <p class="secondary">把${changes.join('、')}的改动写成只读的新版本文件。发布后，新建运行时就能选用；文件需要再用 git 提交。</p>
    ${gaps.length?`<details class="fold publish-gaps"><summary>还有 ${gaps.length} 项待补（不影响发布）</summary><div class="fold-body"><ul>${gaps.map(i=>`<li>${esc(i.text)}</li>`).join('')}</ul></div></details>`:''}
    <label>发布人<input id="publish-by" required value="${esc(remember.get('sop-confirm-by'))}"></label>
    <p id="publish-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" id="cancel-publish">取消</button><button class="primary" type="submit">确认发布</button></div></form>`;
  $('cancel-publish').onclick=()=>d.close();$('publish-form').onsubmit=publishDrafts;
  d.showModal();$('publish-by').focus();
}
async function saveDraft(){
  // Snapshot first: edits made while the requests run stay unsaved and trigger the next autosave.
  const {o,recipeChanged,bindingChanged}=draftStatus();
  const recipe=structuredClone(state.draft),binding=structuredClone(state.binding),nodes=structuredClone(state.layout.nodes),layout=layoutDirty();
  if(recipeChanged){await api(`/api/configs/recipes/${o.recipe.id}/draft`,recipe,'PUT');o.recipeDraft=recipe;}
  else if(o.recipeDraft){await api(`/api/configs/recipes/${o.recipe.id}/draft`,undefined,'DELETE');o.recipeDraft=null;}
  if(bindingChanged){await api(`/api/configs/bindings/${o.binding.id}/draft`,binding,'PUT');o.bindingDraft=binding;}
  else if(o.bindingDraft){await api(`/api/configs/bindings/${o.binding.id}/draft`,undefined,'DELETE');o.bindingDraft=null;}
  if(layout){o.layout=await api(`/api/layouts/${o.recipe.id}`,{nodes},'PUT');if(o.recipe.id===state.draft.id)state.layout={...state.layout,...structuredClone(o.layout),nodes:state.layout.nodes};}
}
async function discardDraft(confirmed=false){
  if(!state.discarding&&!confirmed){state.discarding=true;renderDraftBar();return;}
  clearTimeout(autosave.timer);
  const {o}=draftStatus();state.discarding=false;
  try{await api(`/api/configs/recipes/${o.recipe.id}/draft`,undefined,'DELETE');await api(`/api/configs/bindings/${o.binding.id}/draft`,undefined,'DELETE');
    remember_();o.recipeDraft=null;o.bindingDraft=null;loadScene(scene());render();toast('已放弃草稿，恢复为已发布版本；按 Ctrl+Z 可以找回刚才的草稿。若节点位置与所属卡片不符，可在画布上点“自动排布”。');}
  catch(error){toast(`放弃失败：${error.message}`);renderDraftBar();}
}
async function publishDrafts(e){
  e.preventDefault();
  const {recipeChanged,bindingChanged}=draftStatus(),by=$('publish-by').value.trim();remember.set('sop-confirm-by',by);
  clearTimeout(autosave.timer);
  try{const result=await api('/api/configs/publish',{recipe:recipeChanged?state.draft:undefined,binding:bindingChanged?state.binding:undefined,by});
    $('publish-dialog').close();await loadConfigs(scene());loadScene(scene());render();
    toast(`已发布：${result.written.map(w=>`${w.path}（v${w.version}）`).join('、')}。请用 git 提交这些文件。`);}
  catch(error){$('publish-error').textContent=`未发布：${error.message}`;}
}
function renderDetails(){
  const recipe=state.draft,card=recipe.cards.find(c=>c.id===state.selected);
  if(!card){state.selected=null;$('details').innerHTML=inspectorGuide(recipe);return;}
  // One check at a time (tabs), each split into collapsible sections with a one-line summary.
  const c=card.checks.find(x=>x.id===state.selectedCheck)||card.checks[0],folds=state.folds;
  const badge=x=>{const m=messagesFor(x.id,state.messages);return counts(m.errors.length,m.warnings.length);};
  const roles=state.binding.roles[c.targets]||[];
  const reqText=c.requirement.type==='count'?`至少 ${c.requirement.count}${ATOMS[c.atom]?.unit||'次'}`:`覆盖 ${roles.length} 处`;
  const basic=`<label class="field">操作对象类型<input data-field="subject" value="${esc(c.subject)}"></label><label class="field">目标角色（物理位置由工位绑定给出）<select data-field="targets">${Object.entries(recipe.roles).map(([role,name])=>`<option value="${esc(role)}" ${role===c.targets?'selected':''}>${esc(name)} · ${(state.binding.roles[role]||['未绑定']).map(targetName).map(esc).join('、')}</option>`).join('')}</select></label><div class="field-row"><label class="field">完成条件<select data-field="requirement-type"><option value="coverage" ${c.requirement.type==='coverage'?'selected':''}>不同位置全部覆盖</option><option value="count" ${c.requirement.type==='count'?'selected':''}>单次观察的累计次数</option></select></label>${c.requirement.type==='count'?`<label class="field">要求数量<input data-field="count" type="number" min="1" value="${c.requirement.count}"></label>`:'<div class="field"><span>去重方式</span><span>同处重做只覆盖一处</span></div>'}</div>${c.measurement?`<label class="field">目标扭矩（N·m）<input data-field="torque" type="number" min="0" value="${c.measurement.value}"></label><p class="micro">${c.measurement.requiredForCompletion?'需人工／设备确认扭矩才算完成。':'扭矩由人工另行确认，不作为本卡片完成条件。'}视频动作候选不提供扭矩值。</p>`:''}<label class="field">标准耗时（秒，选填）<input data-field="standard" type="number" min="0" step="0.1" value="${c.standardS??''}" placeholder="未设"></label><p class="micro">只用于运营看板的节拍分析（标准线、超标次数），不影响判定。</p>`;
  const deps=`${(c.requires||[]).map((dep,i)=>`<div class="dep" data-dep="${i}"><label class="field">前置原子实例<select multiple data-field="dep-from" aria-label="前置原子实例">${checksOf(recipe).filter(a=>a.id!==c.id).map(a=>`<option value="${esc(a.id)}" ${dep.from.includes(a.id)?'selected':''}>${esc(checkName(recipe,a.id))}</option>`).join('')}</select></label><label class="field">关联方式<select data-field="dep-scope"><option value="all" ${dep.scope==='all'?'selected':''}>全部完成在前</option><option value="same_target" ${dep.scope==='same_target'?'selected':''}>对应位置完成在前</option></select></label><button class="small-button" data-delete-dep="${i}">移除关系</button></div>`).join('')}<button class="small-button" data-add-dep="${esc(c.id)}">＋ 添加前置关系</button><p class="micro">也可以在流程画布上直接连线。</p>`;
  const depNames=(c.requires||[]).flatMap(g=>g.from.map(id=>findCheckTitle(recipe,id)+(g.scope==='same_target'?'（对应位置）':'')));
  const rs=recognitionSummary(c,ctx());
  const cardTools=`<label class="field">卡片名称<input id="card-title" value="${esc(card.title)}"></label><p class="micro">卡片标识：${esc(card.id)} · 名称和工步编号不会变成模型标签</p><div class="inspector-bottom"><select id="add-to-card" aria-label="选择组合卡片的动作">${Object.entries(ATOMS).map(([id,a])=>`<option value="${id}">${a.name}</option>`).join('')}</select><button id="compose">＋ 组合到此卡片</button><button id="duplicate">复制卡片</button><button id="delete-card">删除卡片</button></div>`;
  $('details').innerHTML=`<div class="inspector-head"><h2>卡片配置</h2><button class="small-button" id="close-details" title="回到使用说明">关闭</button></div>${fold(`card:${card.id}`,`<strong>${esc(card.title)}</strong><span class="fold-note">${card.checks.length} 个检查项 · 名称、组合、复制、删除</span>`,cardTools,folds,false,'card-fold')}`+
    (card.checks.length>1?tabs('check',card.checks.map(x=>[x.id,esc(x.title||labelOf(x.atom)),badge(x)]),c.id):'')+
    `<section class="check-editor" data-check="${esc(c.id)}"><div class="check-heading"><div><strong>${esc(c.title||labelOf(c.atom))}</strong><p class="micro">${labelOf(c.atom)} · ${esc(c.atom)} · 实例 ${esc(c.id)}</p></div><button class="small-button" data-delete-check="${esc(c.id)}" ${card.checks.length===1?'disabled':''}>移除原子</button></div>`+
    `<p class="check-sentence" title="按当前设置，判定时这一步的要求">${esc(sentence(c,{recipe,binding:state.binding,atoms:ATOMS,subjects:SUBJECTS}))}</p>`+
    fold(`basic:${c.id}`,`基本设置<span class="fold-note">${esc(SUBJECTS[c.subject]||c.subject)} · ${esc(roles.map(targetName).join('、')||'未绑定')} · ${esc(reqText)}</span>`,basic,folds,true)+
    fold(`deps:${c.id}`,`前置关系<span class="fold-note">${depNames.length?esc(depNames.join('、')):'无，可最先进行'}</span>`,deps,folds,false)+
    fold(`rec:${c.id}`,`识别配置<span class="fold-note">${esc(rs.text)}</span>${counts(rs.errors,rs.warnings)}`,recognitionSection(c,ctx()),folds,rs.errors>0)+
    `</section>`;
  $('close-details').onclick=()=>{state.selected=null;state.selectedCheck=null;renderDetails();renderFlow();};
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
$('add-step').onclick=$('rail-add-step').onclick=()=>addAtom(null);
// The library and the inspector fold to a narrow rail so the canvas can take the width; remembered per browser.
const PANELS=['library','inspector'];
function setPanel(name,open){$('editor').classList.toggle(`${name}-collapsed`,!open);remember.set(`sop.panel.${name}`,open?'':'collapsed');}
for(const name of PANELS)setPanel(name,remember.get(`sop.panel.${name}`)!=='collapsed');
document.querySelectorAll('[data-panel-toggle]').forEach(b=>b.onclick=()=>setPanel(b.dataset.panelToggle,$('editor').classList.contains(`${b.dataset.panelToggle}-collapsed`)));
$('new-atom').onclick=()=>openAtomForm(wizardContext(),'',atomId=>addAtom(atomId));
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
    if(field==='standard'){if(el.value.trim()==='')delete c.standardS;else c.standardS=Number(el.value);}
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
document.addEventListener('click',e=>{if(!e.target.closest('#more-menu'))$('more-menu').open=false;});
$('home').onclick=e=>{const go=e.target.closest('[data-go]');if(go)setMode(go.dataset.go,go.dataset.action?{action:go.dataset.action}:{});};
$('help-toggle').onclick=()=>{state.help=!state.help;renderHelp();};
function loadScene(id,{published=false}={}){loadedScene=id;autosave.at='';autosave.error='';const o=originals[id];state.draft=structuredClone(!published&&o.recipeDraft||o.recipe);state.binding=structuredClone(!published&&o.bindingDraft||o.binding);state.layout=structuredClone(o.layout);state.selectedCheck=null;state.selected=null;state.discarding=false;}
$('scene').onchange=async()=>{
  // Finish saving the scene being left before loading the next one.
  if(draftStatus().unsaved||autosave.saving){while(autosave.saving)await new Promise(r=>setTimeout(r,100));await runAutosave();}
  if(autosave.error&&!window.confirm(`当前工艺的草稿未能保存（${autosave.error}），切换会丢失这些改动，确定吗？`)){$('scene').value=loadedScene;return;}
  loadScene($('scene').value);clearHistory();state.classes={};for(const k in classWeights)delete classWeights[k];state.run=null;state.result=null;state.queue=[];state.cursor=0;render();
  if(state.mode==='objects')loadClasses();if(state.mode==='runs')runsModule?.open({recipe:scene()});};
$('reset').onclick=()=>{if(window.confirm('恢复为已发布版本会清除当前草稿，确定吗？（之后可以按 Ctrl+Z 找回）'))discardDraft(true);};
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
$('export').onclick=()=>{$('more-menu').open=false;const blob=new Blob([JSON.stringify(state.draft,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download=`${state.draft.id}-v${state.draft.version}-demo.json`;link.click();URL.revokeObjectURL(url);};
$('import').onchange=async e=>{const file=e.target.files[0];if(!file)return;try{const recipe=JSON.parse(await file.text()),{errors}=await api('/api/validate',{recipe,binding:state.binding});if(errors.length)throw new Error(errors.join('；'));state.draft=recipe;state.selected=recipe.cards[0].id;state.run=null;state.result=null;render();}catch(error){toast(`配置未导入：${error.message}`);}e.target.value='';};
setMode(state.mode,hashMode==='runs'&&hashRun?{run:decodeURIComponent(hashRun),...(hashT&&Number.isFinite(Number(hashT))?{t:Number(hashT)}:{})}:{});
