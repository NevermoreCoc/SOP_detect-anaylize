// Recognition configuration form (per recipe check) and the objects / station-binding editor.
// Renders HTML from plain config objects and applies form changes to them; validation stays on the server.
import {pending, selectable} from '../models/models_model.mjs';

const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const KIND_NAMES={held:'手拿着',notHeld:'手没拿着',contact:'碰到',inRegion:'进入区域',pickedUp:'刚拿起',putDown:'刚放下',handMotion:'手在物体旁动',seen:'看得到',notSeen:'看不到'};
const VALUE_NAMES={box:'检测框',tip:'笔头点',hiddenTip:'笔头没入',unknown:'记为未知',notTouching:'记为未接触',
  upperHalf:'上半部',role:'只知是目标角色之一',contact:'由被碰到的对象解析',largestContact:'接触面积大者成立',
  single:'单个（取最可信的框）',multiple:'多个（使用全部框）',nearer_to:'离参照物近者',candidate:'候选',accepted:'已验收',
  end:'一段结束时',start:'结果出现时'};
const named=v=>VALUE_NAMES[v]||v;
// What each parameter does and which way to turn it, shown as a "?" next to the field.
const HELP={
  point:'检测框：用整个物体框判断；笔头点：用关键点模型给出的笔头位置；笔头没入：笔头被遮住（如没入罐中）时也按关键点模型推断的位置判断。',
  absentTarget:'被碰的目标在这一帧没检测到时怎么算。记为未知：不下结论（目标常被手挡住时更稳妥）；记为未接触：当作没碰到。',
  regionPart:'整个框：对象的整个检测框；上半部：只用框的上半部分（如罐口）。',
  rimMargin:'把区域上边再往上扩，扩多少按对象整体高度的比例算（0～0.5）。笔头停在罐口边缘时调大一点；调太大会把罐外的动作也算进来。',
  debounceFrames:'连续这么多帧成立才算进入，连续这么多帧不成立才算离开。调大更稳、不易来回跳，但起止时刻会滞后，太短的动作可能被漏掉。留空用工位默认值。',
  exitDebounceFrames:'离开需要连续多少帧不成立，不填就和去抖帧数一样。例如“进入快、离开慢”：手短暂离开零件又回来，仍算同一次动作。',
  voteFrames:'把最近这么多帧里看得清的帧拿来多数表决，再做去抖，单帧的闪断不会打断一次动作。只用过去的帧，起止时刻会晚约半个窗口。填奇数（如 5、9），不填为不投票。',
  holdOccludedFrames:'某帧判断不出（未知），但有一只手正处在该物体上次出现的位置，就当作被手挡住，沿用上一次的判断，最多保持这么多帧。什么都没看到时仍算未知。不填为不保持。',
  maxUnknownFrames:'进入后如果连续这么多帧都看不清（未知），就在最后一次看清的地方结束这一段，并记为“没看到离开”。留空表示不限。',
  target:'只知是目标角色之一：只能确定是这类位置中的某一个，具体哪个需人工补；由被碰到的对象解析：按碰到的对象和身份规则确定是哪个位置（如接头A／B）。',
  exclusiveGroup:'同组的检查项在同一帧最多只能成立一个，用来区分画面上相似、容易混淆的动作。',
  claimsCompletion:'看到完整的“进入→离开”才报告该次动作完成；不勾选时只报告动作发生，不声称完成。',
  countUnits:'每一次完整的进出算一次，用于“至少 N 次”的要求，例如蘸漆次数。',
  completionAt:'一段结束时：离开时才算完成（拿起—放下这类动作）；结果出现时：一段开始就算完成，不需要看到离开，用于装好后一直保持的结果，如零件已在油箱上、O 型圈已离开台面。',
  mergeGapS:'同一检查项相邻两段间隔不超过这么多秒就并成一段，避免一次动作被闪断切成好几次。不填不合并。',
  minRunS:'合并后仍短于这么多秒的段直接丢弃，不报告。一两帧的抖动不再算一次动作。不填不限。',
  standardSequence:'这道工艺正常情况下各检查项完成的先后顺序，可重复（如蘸漆—标记三轮）。设了以后，序列里检查项的识别结果按这个顺序整体对齐：对得上的送判定，对不上的只作提示。不在序列里的检查项不受影响。',
  instances:'单个：每帧只取最可信的一个框；多个：工位上同类物体不止一个（如两个接头）时使用全部框。',
  maxGripDistanceRatio:'手的握持点到物体框的距离不超过“框对角线 × 这个比例”就算拿着。调大更容易判为拿着，但手边相邻的物体也可能被误判。',
  defaultDebounce:'识别配置没有单独设置去抖帧数时使用这个值。',
  minCurl:'手指弯曲的程度，0 为张开、1 为握拳。只有弯到这个程度的手才算拿着，用来区分“手碰着”和“握住”。参考录像上，手的弯曲度中位约 0.01，九成在 0.27 以下。不填则不看。',
  withinFrames:'往回看多少帧。“刚拿起”：现在拿着、这些帧里看到过它没被拿着；“刚放下”：现在没拿着、这些帧里它被拿着过；“手在物体旁动”：在这些帧里统计手的移动。',
  minSpeed:'物体旁的手相对物体，平均每帧移动至少多少个物体对角线才算在动。物体跟着手一起移动或转动不算。',
  minBackAndForth:'走过的路程 ÷ 起点到终点的直线距离。1 表示单向一划，越大越像来回擦拭。不填则不看。',
  reach:'手离物体框不超过多少个物体对角线，就算在物体旁边。',
  handPoseFilter:'丢弃形状不像手的手部检测（借鉴 VisionInspectionSystem 的人脸误检过滤）。参考录像上 2840 次手部检测有 6 次被判为不像手，抽查都是真手（握拳、手背），没有一次是人脸，所以默认不开。',
  factsClock:'以哪个检测模型的采样时刻作为逐帧判断的时间轴（其他模型的结果对齐到这些时刻）。',
};
const q=key=>`<span class="q" tabindex="0" title="${esc(HELP[key])}" aria-label="${esc(HELP[key])}">?</span>`;

// Messages from the server start with the check id ("dip 的…" / "dip：…").
export function messagesFor(id,messages){
  const mine=list=>(list||[]).filter(m=>m.replace(/^\[[^\]]*\]\s*/,'').startsWith(`${id} `)||m.replace(/^\[[^\]]*\]\s*/,'').startsWith(`${id}：`));
  return {errors:mine(messages.errors),warnings:mine(messages.warnings)};
}

// Collapsible section whose open state survives re-rendering (the host records toggles in `folds`).
export function fold(key,summary,body,folds,defaultOpen=false,extraClass=''){
  const open=folds?.has(key)?folds.get(key):defaultOpen;
  return `<details class="fold ${extraClass}" data-fold="${esc(key)}" ${open?'open':''}><summary>${summary}</summary><div class="fold-body">${body}</div></details>`;
}
// Tab strip; items: [id, label, badgeHtml]. The host handles clicks on [data-tab].
export function tabs(name,items,active){
  return `<div class="tabs" role="tablist">${items.map(([id,label,badge=''])=>`<button type="button" role="tab" aria-selected="${id===active}" class="tab ${id===active?'active':''}" data-tab="${name}" data-tab-id="${esc(id)}">${label}${badge}</button>`).join('')}</div>`;
}
export const counts=(errors,warnings)=>`${errors?`<span class="dot err" title="${errors} 个错误">${errors}</span>`:''}${warnings?`<span class="dot warn" title="${warnings} 条提示">${warnings}</span>`:''}`;

function objectPicks(ctx,i,param,selected){
  const objects=Object.entries(ctx.recipe.objects||{});
  if(!objects.length)return '<p class="micro">工艺还没有对象，请先在“更多 → 对象与工位”中添加。</p>';
  return `<div class="picks">${objects.map(([id,name])=>`<label class="pick ${selected.includes(id)?'on':''}"><input type="checkbox" data-rec="pick" data-i="${i}" data-param="${param}" value="${esc(id)}" ${selected.includes(id)?'checked':''}>${esc(name)}</label>`).join('')}</div>`;
}
function objectSelect(ctx,i,attr,param,value){
  return `<select data-rec="${attr}" data-i="${i}" data-param="${param}">${Object.entries(ctx.recipe.objects||{}).map(([id,name])=>`<option value="${esc(id)}" ${id===value?'selected':''}>${esc(name)}</option>`).join('')}</select>`;
}
function enumSelect(ctx,i,attr,param,kind,value){
  const values=ctx.primitives.frame[kind].params[param].values;
  return `<select data-rec="${attr}" data-i="${i}" data-param="${param}">${values.map(v=>`<option value="${v}" ${v===value?'selected':''}>${esc(named(v))}</option>`).join('')}</select>`;
}

function conditionEditor(ctx,cond,i,count){
  const [kind,p]=Object.entries(cond)[0];
  let body='';
  const num=(param,label,attrs,placeholder)=>`<label class="field"><span>${label}${q(param)}</span><input type="number" ${attrs} data-rec="num" data-i="${i}" data-param="${param}" value="${p[param]??''}" placeholder="${placeholder}"></label>`;
  if(kind==='held'){
    const mode='allOf' in p?'allOf':'anyOf';
    body=`<label class="field">方式<select data-rec="held-mode" data-i="${i}"><option value="anyOf" ${mode==='anyOf'?'selected':''}>拿着其中任一</option><option value="allOf" ${mode==='allOf'?'selected':''}>逐个都拿着</option></select></label>${objectPicks(ctx,i,mode,p[mode]||[])}
      <div class="field-row">${num('minCurl','握紧程度至少','step="0.05" min="0" max="1"','不看')}</div>`;
  }else if(kind==='pickedUp'||kind==='putDown'){
    body=`${objectPicks(ctx,i,'objects',p.objects||[])}<div class="field-row">${num('withinFrames','往回看帧数','step="1" min="1" max="100"','10')}</div>`;
  }else if(kind==='handMotion'){
    body=`<span class="micro">参照物体</span>${objectPicks(ctx,i,'near',p.near||[])}
      <div class="field-row">${num('withinFrames','统计帧数','step="1" min="1" max="100"','10')}${num('minSpeed','每帧至少移动','step="0.01" min="0" max="1"','0.02')}</div>
      <div class="field-row">${num('minBackAndForth','来回程度至少','step="0.5" min="1" max="20"','不看')}${num('reach','离物体多远算旁边','step="0.1" min="0" max="3"','0.5')}</div>`;
  }else if(kind==='notHeld'||kind==='seen'||kind==='notSeen'){
    body=objectPicks(ctx,i,'objects',p.objects||[]);
  }else if(kind==='contact'){
    body=`<span class="micro">从</span>${objectPicks(ctx,i,'from',p.from||[])}<span class="micro">碰到其中任一</span>${objectPicks(ctx,i,'to',p.to||[])}
      <div class="field-row"><label class="field"><span>判断用${q('point')}</span>${enumSelect(ctx,i,'param','point','contact',p.point||'box')}</label>
      <label class="field"><span>目标都没检测到时${q('absentTarget')}</span>${enumSelect(ctx,i,'param','absentTarget','contact',p.absentTarget||'unknown')}</label></div>`;
  }else{
    const r=p.region||{};
    body=`<div class="field-row"><label class="field">对象${objectSelect(ctx,i,'param','subject',p.subject)}</label>
      <label class="field"><span>判断用${q('point')}</span>${enumSelect(ctx,i,'param','point','inRegion',p.point||'box')}</label></div>
      <div class="field-row"><label class="field">区域所在对象${objectSelect(ctx,i,'region','of',r.of)}</label>
      <label class="field"><span>区域${q('regionPart')}</span><select data-rec="region" data-i="${i}" data-param="part"><option value="box" ${r.part!=='upperHalf'?'selected':''}>整个框</option><option value="upperHalf" ${r.part==='upperHalf'?'selected':''}>上半部</option></select></label></div>
      <label class="field"><span>上沿放宽（占对象高度，0～0.5）${q('rimMargin')}</span><input type="number" step="0.01" min="0" max="0.5" data-rec="region" data-i="${i}" data-param="rimMargin" value="${r.rimMargin??0}"></label>`;
  }
  return `<li class="cond"><div class="cond-head"><span class="cond-no">${i+1}</span><select data-rec="kind" data-i="${i}" aria-label="条件类型">${Object.keys(ctx.primitives.frame).map(k=>`<option value="${k}" ${k===kind?'selected':''}>${esc(KIND_NAMES[k]||k)}</option>`).join('')}</select>
    <button type="button" class="small-button" data-rec-action="up" data-i="${i}" ${i===0?'disabled':''} aria-label="上移条件">↑</button><button type="button" class="small-button" data-rec-action="down" data-i="${i}" ${i===count-1?'disabled':''} aria-label="下移条件">↓</button><button type="button" class="small-button" data-rec-action="remove" data-i="${i}">删除</button></div>${body}</li>`;
}

export function recognitionSummary(check,ctx){
  const r=check.recognition,{errors,warnings}=messagesFor(check.id,ctx.messages);
  const text=r?`${(r.frame||[]).length} 个条件 · ${named(r.evidenceLevel||'candidate')}${r.exclusiveGroup?` · 互斥组 ${esc(r.exclusiveGroup)}`:''}`:'未配置（只能人工确认）';
  return {text,errors:errors.length,warnings:warnings.length};
}

// Body of the recognition form; the host puts it in a collapsible section titled with recognitionSummary().
export function recognitionSection(check,ctx){
  const r=check.recognition,{errors,warnings}=messagesFor(check.id,ctx.messages);
  const notes=`${errors.map(m=>`<p class="rec-error">${esc(m)}</p>`).join('')}${warnings.map(m=>`<p class="rec-warning">${esc(m)}</p>`).join('')}`;
  if(!r)return `<div class="rec">${notes}<p class="micro">未配置：该检查项只能人工确认。</p><button type="button" class="small-button" data-rec-action="enable">＋ 添加识别配置</button></div>`;
  const defaults=ctx.binding.recognitionDefaults||{},groups=Object.keys(ctx.recipe.recognitionGroups||{});
  return `<div class="rec">${notes}
    <p class="micro">证据等级：${esc(named(r.evidenceLevel||'candidate'))}${r.evidenceLevel==='accepted'?'（附验收记录，改动后需重新验收）':'（升级需验收，不在此修改）'}。逐帧条件按顺序判断：第一个不成立或未知的条件决定该帧结果。</p>
    <ol class="conds">${(r.frame||[]).map((cond,i)=>conditionEditor(ctx,cond,i,r.frame.length)).join('')}</ol>
    <button type="button" class="small-button" data-rec-action="add">＋ 添加条件</button>
    ${fold(`rec-timing:${check.id}`,'时序与目标',`
    <div class="field-row"><label class="field"><span>去抖帧数${q('debounceFrames')}</span><input type="number" min="1" step="1" data-rec="opt" data-param="debounceFrames" value="${r.debounceFrames??''}" placeholder="默认 ${esc(defaults.debounceFrames??'')}"></label>
      <label class="field"><span>最多容忍连续未知帧${q('maxUnknownFrames')}</span><input type="number" min="0" step="1" data-rec="opt" data-param="maxUnknownFrames" value="${r.maxUnknownFrames??''}" placeholder="不限"></label></div>
    <div class="field-row"><label class="field"><span>离开帧数${q('exitDebounceFrames')}</span><input type="number" min="1" step="1" data-rec="opt" data-param="exitDebounceFrames" value="${r.exitDebounceFrames??''}" placeholder="同去抖帧数"></label>
      <label class="field"><span>投票帧数${q('voteFrames')}</span><input type="number" min="3" step="2" data-rec="opt" data-param="voteFrames" value="${r.voteFrames??''}" placeholder="不投票"></label>
      <label class="field"><span>被挡时保持帧数${q('holdOccludedFrames')}</span><input type="number" min="0" step="1" data-rec="opt" data-param="holdOccludedFrames" value="${r.holdOccludedFrames??''}" placeholder="不保持"></label></div>
    <div class="field-row"><label class="field"><span>目标${q('target')}</span><select data-rec="enum" data-param="target">${['role','contact'].map(v=>`<option value="${v}" ${(r.target||'role')===v?'selected':''}>${esc(named(v))}</option>`).join('')}</select></label>
      <label class="field"><span>互斥组${q('exclusiveGroup')}</span><select data-rec="enum" data-param="exclusiveGroup"><option value="">无</option>${groups.map(g=>`<option value="${esc(g)}" ${r.exclusiveGroup===g?'selected':''}>${esc(g)}</option>`).join('')}</select></label></div>
    <div class="field-row"><label class="field"><span>何时算完成${q('completionAt')}</span><select data-rec="enum" data-param="completionAt">${['end','start'].map(v=>`<option value="${v}" ${(r.completionAt||'end')===v?'selected':''}>${esc(named(v))}</option>`).join('')}</select></label>
      <label class="field"><span>合并间隔（秒）${q('mergeGapS')}</span><input type="number" min="0" max="60" step="0.1" data-rec="opt" data-param="mergeGapS" value="${r.mergeGapS??''}" placeholder="不合并"></label>
      <label class="field"><span>最短持续（秒）${q('minRunS')}</span><input type="number" min="0" max="60" step="0.1" data-rec="opt" data-param="minRunS" value="${r.minRunS??''}" placeholder="不限"></label></div>
    <label class="inline"><input type="checkbox" data-rec="flag" data-param="claimsCompletion" ${r.claimsCompletion!==false?'checked':''}> 完整进出的一段报告完成${q('claimsCompletion')}</label>
    <label class="inline"><input type="checkbox" data-rec="flag" data-param="countUnits" ${r.countUnits?'checked':''}> 按完整操作累计计数${q('countUnits')}</label>`,ctx.folds,false,'fold-inner')}
    <button type="button" class="small-button" data-rec-action="disable">移除识别配置</button></div>`;
}

function defaultCondition(kind,ctx){
  const first=Object.keys(ctx.recipe.objects||{})[0];
  return {held:{held:{anyOf:[]}},notHeld:{notHeld:{objects:[]}},contact:{contact:{from:[],to:[]}},
    inRegion:{inRegion:{subject:first,region:{of:first,part:'box'}}},pickedUp:{pickedUp:{objects:[]}},putDown:{putDown:{objects:[]}},
    handMotion:{handMotion:{near:[]}},seen:{seen:{objects:[]}},notSeen:{notSeen:{objects:[]}}}[kind];
}

export function applyRecognitionInput(check,el,ctx){
  const r=check.recognition,i=Number(el.dataset.i),param=el.dataset.param;
  const p=r?.frame?.[i]?Object.values(r.frame[i])[0]:undefined;
  switch(el.dataset.rec){
    case 'kind':r.frame[i]=defaultCondition(el.value,ctx);break;
    case 'held-mode':{const values=p.anyOf||p.allOf||[];delete p.anyOf;delete p.allOf;p[el.value]=values;break;}
    case 'pick':{const list=new Set(p[param]||[]);el.checked?list.add(el.value):list.delete(el.value);
      p[param]=Object.keys(ctx.recipe.objects).filter(o=>list.has(o));break;}
    case 'param':if(param==='point'&&el.value==='box'||param==='absentTarget'&&el.value==='unknown')delete p[param];else p[param]=el.value;break;
    case 'region':{p.region??={};if(param==='rimMargin'){const v=Number(el.value);if(v)p.region.rimMargin=v;else delete p.region.rimMargin;}
      else if(param==='part'&&el.value==='box')delete p.region.part;else p.region[param]=el.value;break;}
    case 'opt':if(el.value==='')delete r[param];else r[param]=Number(el.value);break;
    case 'num':if(el.value==='')delete p[param];else p[param]=Number(el.value);break;
    case 'enum':if(!el.value||param==='target'&&el.value==='role'||param==='completionAt'&&el.value==='end')delete r[param];else r[param]=el.value;break;
    case 'flag':{const fallback=param==='claimsCompletion';if(el.checked===fallback)delete r[param];else r[param]=el.checked;break;}
    default:return false;
  }
  return true;
}

export function applyRecognitionAction(check,action,i,ctx){
  const r=check.recognition;
  if(action==='enable')check.recognition={frame:[defaultCondition('held',ctx)],evidenceLevel:'candidate'};
  else if(action==='disable')delete check.recognition;
  else if(action==='add')r.frame.push(defaultCondition('held',ctx));
  else if(action==='remove')r.frame.splice(i,1);
  else if(action==='up'&&i>0)[r.frame[i-1],r.frame[i]]=[r.frame[i],r.frame[i-1]];
  else if(action==='down'&&i<r.frame.length-1)[r.frame[i+1],r.frame[i]]=[r.frame[i],r.frame[i+1]];
}

// ---- objects and station binding ---------------------------------------------------------------
// 检测模型输出的类别名可能是编号（如 5）也可能是英文名（如 wrench），取决于训练时的打标签；
// 所以不再在工艺对象上填类别号，而是在“对象 → 检测类别”里直接点选模型类别表中属于这个对象的类名。
export const classKey=value=>String(value??'').trim().toLowerCase().replace(/[\s_-]+/g,'');
// 选模型或换模型时决定对象绑定哪些类别：沿用仍然存在于新模型类别表里的旧绑定；
// 旧绑定都不存在了就按对象标识／名称与类名同名自动选一个（如对象 nut 对上类别 nut），其余由用户点选。
export function matchObjectClasses(objId,objName,current,names){
  const list=(current||[]).map(String);
  if(!names)return list;                       // 还没读到类别表：保留原绑定，读到后再核对
  const known=names.map(String),knownSet=new Set(known);
  const kept=list.filter(c=>knownSet.has(c));
  if(kept.length)return kept;
  const wanted=new Set([classKey(objId),classKey(objName)].filter(Boolean));
  const hit=known.find(c=>wanted.has(classKey(c)));
  return hit?[hit]:[];
}
// 绑定里不在当前模型类别表中的类别（换模型或旧数据留下的），提示用户而不是偷偷删掉。
export function staleClasses(classes,names){
  if(!names)return [];
  const known=new Set(names.map(String));
  return (classes||[]).map(String).filter(c=>!known.has(c));
}

export function references(recipe){
  const counts={};
  const add=o=>{counts[o]=(counts[o]||0)+1;};
  for(const card of recipe.cards)for(const c of card.checks)for(const cond of c.recognition?.frame||[]){
    const [kind,p]=Object.entries(cond)[0];
    if(kind==='held')(p.anyOf||p.allOf||[]).forEach(add);else if(['notHeld','pickedUp','putDown','seen','notSeen'].includes(kind))(p.objects||[]).forEach(add);
    else if(kind==='handMotion')(p.near||[]).forEach(add);
    else if(kind==='contact')[...p.from,...p.to].forEach(add);else{add(p.subject);add(p.region?.of);}
  }
  return counts;
}
const modelsOf=(binding,kind)=>Object.entries(binding.models||{}).filter(([,m])=>m.kind===kind).map(([id])=>id);

// 工位绑定的识别默认值：maxGripDistanceRatio 必须是数字、factsClock 必须是检测模型位置。
// 草稿里缺了（旧草稿，或时钟模型位置已不存在）就补上：优先沿用已发布版本的时钟，其次取第一个检测模型位置。
export function normalizeRecognitionDefaults(binding,published){
  if(!binding)return binding;
  const defaults=binding.recognitionDefaults??={};
  if(typeof defaults.maxGripDistanceRatio!=='number'||!Number.isFinite(defaults.maxGripDistanceRatio))defaults.maxGripDistanceRatio=0.05;
  const detectors=modelsOf(binding,'detector');
  const clock=[published?.recognitionDefaults?.factsClock,defaults.factsClock].find(id=>detectors.includes(id));
  defaults.factsClock=clock||detectors[0]||'';
  return binding;
}

export function bindingEditor(ctx){
  const {recipe,binding}=ctx,refs=references(recipe),objects=recipe.objects||{},mapped=binding.objects||{};
  const detectors=modelsOf(binding,'detector');
  // 对象可选的模型只来自模型库，且必须已在某台边缘端上转换成功（送到了边缘端）；
  // 选中库里的模型时由 /api/models/slot 生成位置，模型页本身不做任何绑定。
  // 对象现在指的模型如果还没送到边缘端，选择框只提示“请重新选”，不再把旧的模型位置列成候选。
  const choices=(kind,current)=>{
    const rows=selectable(kind,ctx.models).map(m=>({path:m.path,label:`${m.name}（模型库）`}));
    const waiting=pending(kind,ctx.models).map(m=>({path:m.path,label:`${m.name}（未转换，先在模型管理送到边缘端并转换）`}));
    const weights=(binding.models||{})[current]?.weights;
    return {rows,waiting,currentPath:weights,stale:Boolean(weights&&!rows.some(r=>r.path===weights))};
  };
  const options=(rows,currentPath,empty,waiting=[])=>{
    const html=rows.map(r=>`<option value="${esc(r.path)}" ${r.path===currentPath?'selected':''}>${esc(r.label)}</option>`).join('')
      +waiting.map(r=>`<option value="" disabled>${esc(r.label)}</option>`).join('');
    return html||empty;
  };
  const staleOption=choice=>choice.stale&&choice.rows.length?'<option value="" selected disabled>当前模型没送到边缘端，请重新选</option>':'';
  const targets=[...new Set(Object.values(binding.roles||{}).flat())];
  const tname=t=>binding.targetNames?.[t]||t;
  const groupUse=g=>recipe.cards.flatMap(card=>card.checks).filter(c=>c.recognition?.exclusiveGroup===g).map(c=>c.title||c.id);
  // 模型类别 → 对象的映射：直接把模型类别表列成可点选的小标签，点一下绑定、再点一下取消。
  const classPicker=(id,spec)=>{
    const names=ctx.classes[spec.model],bound=(spec.classes||[]).map(String),set=new Set(bound);
    if(!names){
      const shown=bound.length?`已绑定类别：${bound.map(c=>`<code>${esc(c)}</code>`).join('、')}。`:'';
      return `<p class="micro">${shown}${ctx.classesLoading?'正在读取这个模型的类别表…':'还没读到这个模型的类别表，选好模型后这里会列出它的类别供点选。'}</p>`;
    }
    if(!names.length)return '<p class="micro rec-warning">这个模型的权重里没有读到类别表。</p>';
    const stale=staleClasses(bound,names);
    const chips=names.map(c=>{const on=set.has(String(c));
      return `<button type="button" class="class-chip ${on?'on':''}" data-bind-action="toggle-class" data-obj="${esc(id)}" data-cls="${esc(c)}" aria-pressed="${on}">${esc(c)}</button>`;}).join('');
    return `<div class="class-pick"><span class="micro">检测类别（点选属于这个对象的类别，可多选；类别名可能是编号或英文名，以模型输出为准）</span>
        <div class="class-chips">${chips}</div></div>
      ${bound.length?`<p class="micro">已绑定类别：${bound.map(c=>`<code>${esc(c)}</code>`).join('、')}</p>`
        :'<p class="micro rec-warning">还没有点选类别：不选的话识别时找不到这个对象</p>'}
      ${stale.length?`<p class="micro rec-warning">已绑定的 ${stale.map(esc).join('、')} 不在这个模型的类别表里，请重新点选</p>`:''}`;
  };
  const objectRow=id=>{
    const spec=mapped[id];
    if(!spec)return `<div class="map-row unmapped"><strong>${esc(objects[id])}</strong> <span class="micro">${esc(id)} · 未映射到检测类别</span><button type="button" class="small-button" data-bind-action="map-object" data-obj="${esc(id)}">映射</button></div>`;
    const summary=`<strong>${esc(objects[id]||id)}</strong><span class="fold-note">${esc(spec.model)} · ${spec.classes?.length?spec.classes.map(esc).join('、'):'<em>未绑定类别</em>'}${spec.instances==='multiple'?' · 多个':''}${spec.keypoints?` · 关键点 ${esc(spec.keypoints)}`:''}</span>${objects[id]?'':'<span class="rec-warning">工艺中已没有该对象</span>'}`;
    const detector=choices('detector',spec.model),keypoint=choices('keypoints',spec.keypoints);
    return fold(`map:${id}`,summary,`<div class="map-head"><span class="micro">${esc(id)} · 被 ${refs[id]||0} 处识别配置引用</span>
      <button type="button" class="small-button" data-bind-action="unmap-object" data-obj="${esc(id)}" ${refs[id]?'disabled title="仍被识别配置引用"':''}>取消映射</button></div>
      <div class="field-row"><label class="field">检测模型<select data-bind="obj-model" data-obj="${esc(id)}" ${detector.rows.length?'':'disabled'}>${(binding.models||{})[spec.model]?'':'<option value="" selected disabled>请选择模型</option>'}${staleOption(detector)}${options(detector.rows,detector.currentPath,'<option value="">还没有送到边缘端并转好的模型</option>',detector.waiting)}</select></label>
        <label class="field"><span>工位上的数量${q('instances')}</span><select data-bind="obj-instances" data-obj="${esc(id)}">${['single','multiple'].map(v=>`<option value="${v}" ${(spec.instances||'single')===v?'selected':''}>${esc(named(v))}</option>`).join('')}</select></label>
        <label class="field">关键点模型<select data-bind="obj-keypoints" data-obj="${esc(id)}"><option value="">无</option>${staleOption(keypoint)}${options(keypoint.rows,keypoint.currentPath,'',keypoint.waiting)}</select></label></div>
      ${classPicker(id,spec)}`,ctx.folds,!spec.classes?.length,'map-row');
  };
  const identityRow=([obj,rule])=>`<div class="map-row"><div class="map-head"><strong>${esc(objects[obj]||obj)}</strong>
      <select data-bind="id-rule" data-obj="${esc(obj)}">${['single','nearer_to'].map(v=>`<option value="${v}" ${rule.rule===v?'selected':''}>${esc(named(v))}</option>`).join('')}</select>
      <button type="button" class="small-button" data-bind-action="remove-identity" data-obj="${esc(obj)}">删除</button></div>
    ${rule.rule==='single'?`<label class="field">对应目标<select data-bind="id-field" data-obj="${esc(obj)}" data-param="target">${targets.map(t=>`<option value="${esc(t)}" ${t===rule.target?'selected':''}>${esc(tname(t))}</option>`).join('')}</select></label>`
      :`<div class="field-row"><label class="field">参照物<select data-bind="id-field" data-obj="${esc(obj)}" data-param="reference">${Object.entries(objects).map(([o,n])=>`<option value="${esc(o)}" ${o===rule.reference?'selected':''}>${esc(n)}</option>`).join('')}</select></label>
        <label class="field">近者为<select data-bind="id-field" data-obj="${esc(obj)}" data-param="nearer">${targets.map(t=>`<option value="${esc(t)}" ${t===rule.nearer?'selected':''}>${esc(tname(t))}</option>`).join('')}</select></label>
        <label class="field">远者为<select data-bind="id-field" data-obj="${esc(obj)}" data-param="farther">${targets.map(t=>`<option value="${esc(t)}" ${t===rule.farther?'selected':''}>${esc(tname(t))}</option>`).join('')}</select></label></div>`}</div>`;
  const d=binding.recognitionDefaults||{};
  const bindingErrors=(ctx.messages.errors||[]).filter(m=>/绑定|对象 \S+ 的身份|recognitionDefaults|标准顺序/.test(m));
  const unmapped=Object.keys(objects).filter(o=>!mapped[o]&&refs[o]).length;
  const tab=ctx.bindingTab||'objects';
  const strip=tabs('binding',[['objects',`工艺对象 <span class="tab-n">${Object.keys(objects).length}</span>`],
    ['mapping','对象 → 检测类别',unmapped?counts(unmapped,0):''],['identity',`身份规则 <span class="tab-n">${Object.keys(binding.identity||{}).length}</span>`],
    ['defaults','默认参数与模型']],tab);
  const panes={
    objects:`<p class="micro">识别配置只引用这些逻辑对象；对象对应检测模型的哪些类别，在“对象 → 检测类别”里选好模型后直接点选模型类别。</p>
    <table class="objects"><thead><tr><th>标识</th><th>名称</th><th>被引用</th><th></th></tr></thead><tbody>
    ${Object.entries(objects).map(([id,name])=>`<tr><td><code>${esc(id)}</code></td><td><input data-bind="object-name" data-obj="${esc(id)}" value="${esc(name)}" aria-label="${esc(id)} 的名称"></td>
      <td>${refs[id]||0}</td>
      <td><button type="button" class="small-button" data-bind-action="remove-object" data-obj="${esc(id)}" ${refs[id]?'disabled title="仍被识别配置引用"':''}>删除</button></td></tr>`).join('')}</tbody></table>
    <div class="add-row"><input id="new-object-id" placeholder="英文标识，如 gloveBox" aria-label="新对象标识"><input id="new-object-name" placeholder="名称" aria-label="新对象名称"><button type="button" class="small-button" data-bind-action="add-object">添加对象</button></div>
    ${fold('groups',`互斥组 <span class="fold-note">${Object.keys(recipe.recognitionGroups||{}).length} 组 · 同组检查项同一帧最多成立一个</span>`,
      `${Object.entries(recipe.recognitionGroups||{}).map(([g,spec])=>`<div class="map-row"><div class="map-head"><strong>${esc(g)}</strong>
      <select data-bind="group-policy" data-obj="${esc(g)}">${ctx.primitives.groups.onConflict.values.map(v=>`<option value="${v}" ${v===spec.onConflict?'selected':''}>${esc(named(v))}</option>`).join('')}</select>
      <button type="button" class="small-button" data-bind-action="remove-group" data-obj="${esc(g)}" ${groupUse(g).length?'disabled title="仍有检查项使用"':''}>删除</button></div>
      <p class="micro">成员：${groupUse(g).map(esc).join('、')||'无'}</p></div>`).join('')}
    <div class="add-row"><input id="new-group" placeholder="组名" aria-label="新互斥组名"><button type="button" class="small-button" data-bind-action="add-group">添加互斥组</button></div>`,ctx.folds,false)}
    ${sequenceFold(ctx)}`,
    mapping:`<p class="micro">点一行展开，先选检测模型（模型只能来自模型库，且必须已在某台边缘端上转换成功），再点选这个对象对应的模型类别；类别名可能是编号也可能是英文名，以模型实际输出的类别为准。选中模型会自动在工位绑定里建一个模型位置。${ctx.classesLoading?'正在读取模型类别表…':''}</p>
    ${Object.keys(objects).map(objectRow).join('')}
    ${Object.keys(mapped).filter(o=>!(o in objects)).map(objectRow).join('')}`,
    identity:`<p class="micro">接触到的对象如何对应到具体目标（如接头A／B）。</p>
    ${Object.entries(binding.identity||{}).map(identityRow).join('')||'<p class="micro">还没有身份规则。</p>'}
    <div class="add-row"><select id="new-identity" aria-label="添加身份规则的对象">${Object.entries(objects).filter(([o])=>!(o in (binding.identity||{}))).map(([o,n])=>`<option value="${esc(o)}">${esc(n)}</option>`).join('')}</select><button type="button" class="small-button" data-bind-action="add-identity">添加身份规则</button></div>`,
    defaults:`<div class="field-row three"><label class="field"><span>握持距离（占物体框对角线）${q('maxGripDistanceRatio')}</span><input type="number" step="0.01" min="0" data-bind="default" data-param="maxGripDistanceRatio" value="${d.maxGripDistanceRatio??''}"></label>
      <label class="field"><span>去抖帧数${q('defaultDebounce')}</span><input type="number" step="1" min="1" data-bind="default" data-param="debounceFrames" value="${d.debounceFrames??''}"></label>
      <label class="field"><span>采样时钟${q('factsClock')}</span><select data-bind="default" data-param="factsClock" ${detectors.length?'':'disabled'}>${detectors.length?detectors.map(m=>`<option value="${m}" ${m===(detectors.includes(d.factsClock)?d.factsClock:detectors[0])?'selected':''}>${esc(m)}</option>`).join(''):'<option value="">无检测模型</option>'}</select></label></div>
    <label class="inline"><input type="checkbox" data-bind="default-flag" data-param="handPoseFilter" ${d.handPoseFilter?'checked':''}> 丢弃形状不像手的手部检测${q('handPoseFilter')}</label>
    ${fold('models',`模型（只读） <span class="fold-note">${Object.keys(binding.models||{}).length} 个 · 换模型：对象的“检测模型”</span>`,
    `<table class="objects"><thead><tr><th>模型</th><th>类型</th><th>权重</th><th>训练用过的录像</th></tr></thead><tbody>
    ${Object.entries(binding.models||{}).map(([m,spec])=>`<tr><td>${esc(m)}</td><td>${esc(spec.kind)}</td><td class="micro">${esc(spec.weights||spec.implementation||'')}${spec.sha256?`<br>${esc(spec.sha256.slice(0,12))}…`:''}</td><td>${(spec.trainedOnVideos||[]).length}</td></tr>`).join('')}</tbody></table>`,ctx.folds,false)}`};
  return `<section class="panel binding-panel"><div class="binding-head"><h2>对象与工位绑定</h2><span class="micro">工艺 ${esc(recipe.title)} · 工位绑定 ${esc(binding.id)} · ${esc(binding.station||'')}</span></div>
    ${bindingErrors.map(m=>`<p class="rec-error">${esc(m)}</p>`).join('')}
    ${strip}<div class="tab-pane">${panes[tab]}</div></section>`;
}

// The recipe's standard order of completions; recognition aligns sequenced checks to it.
function sequenceFold(ctx){
  const {recipe}=ctx,seq=recipe.standardSequence?.checks;
  const recognized=recipe.cards.flatMap(card=>card.checks).filter(c=>c.recognition);
  const title=id=>{const c=recognized.find(x=>x.id===id);return c?`${c.title||id}（${id}）`:id;};
  const options=selected=>recognized.map(c=>`<option value="${esc(c.id)}" ${c.id===selected?'selected':''}>${esc(title(c.id))}</option>`).join('');
  const warnings=(ctx.messages.warnings||[]).filter(m=>m.startsWith('标准顺序'));
  const body=seq?`<p class="micro">${esc(HELP.standardSequence)}</p>${warnings.map(m=>`<p class="rec-warning">${esc(m)}</p>`).join('')}
    <ol class="conds">${seq.map((id,i)=>`<li class="cond"><div class="cond-head"><span class="cond-no">${i+1}</span><select data-bind="seq-check" data-i="${i}" aria-label="第 ${i+1} 步">${options(id)}${recognized.some(c=>c.id===id)?'':`<option value="${esc(id)}" selected>${esc(id)}（已不存在）</option>`}</select>
      <button type="button" class="small-button" data-bind-action="seq-up" data-i="${i}" ${i===0?'disabled':''} aria-label="上移">↑</button><button type="button" class="small-button" data-bind-action="seq-down" data-i="${i}" ${i===seq.length-1?'disabled':''} aria-label="下移">↓</button><button type="button" class="small-button" data-bind-action="seq-remove" data-i="${i}">删除</button></div></li>`).join('')}</ol>
    <div class="add-row"><select id="new-seq-check" aria-label="添加到标准顺序末尾">${options()}</select><button type="button" class="small-button" data-bind-action="seq-add">添加一步</button><button type="button" class="small-button" data-bind-action="seq-clear">删除标准顺序</button></div>`
    :`<p class="micro">${esc(HELP.standardSequence)}</p><p class="micro">未设置：各检查项的识别结果全部送判定，不做对齐。</p><button type="button" class="small-button" data-bind-action="seq-enable" ${recognized.length?'':'disabled'}>设置标准顺序（先按工艺中的顺序列出，再调整）</button>`;
  return fold('sequence',`标准顺序 <span class="fold-note">${seq?`${seq.length} 步 · 识别结果按此顺序对齐`:'未设置'}</span>`,body,ctx.folds,false);
}

export function applyBindingInput(el,ctx){
  const {recipe,binding}=ctx,obj=el.dataset.obj,param=el.dataset.param;
  switch(el.dataset.bind){
    case 'object-name':recipe.objects[obj]=el.value;break;
    case 'obj-model':return false;   // 选模型要走 /api/models/slot 生成模型位置（见 app.mjs chooseObjectModel）
    case 'obj-instances':if(el.value==='single')delete binding.objects[obj].instances;else binding.objects[obj].instances=el.value;break;
    case 'obj-keypoints':if(!el.value)delete binding.objects[obj].keypoints;break;
    case 'id-rule':binding.identity[obj]=el.value==='single'?{rule:'single',target:Object.values(binding.roles)[0]?.[0]}
      :{rule:'nearer_to',reference:Object.keys(recipe.objects)[0],nearer:null,farther:null};break;
    case 'id-field':binding.identity[obj][param]=el.value;break;
    case 'group-policy':recipe.recognitionGroups[obj].onConflict=el.value;break;
    case 'seq-check':recipe.standardSequence.checks[Number(el.dataset.i)]=el.value;break;
    case 'default':binding.recognitionDefaults??={};binding.recognitionDefaults[param]=param==='factsClock'?el.value:Number(el.value);break;
    case 'default-flag':binding.recognitionDefaults??={};if(el.checked)binding.recognitionDefaults[param]=true;else delete binding.recognitionDefaults[param];break;
    default:return false;
  }
  return true;
}

export function applyBindingAction(action,el,ctx,root){
  const {recipe,binding}=ctx,obj=el.dataset.obj;
  const value=id=>root.querySelector(`#${id}`)?.value.trim();
  switch(action){
    case 'add-object':{const id=value('new-object-id'),name=value('new-object-name');
      if(!/^[A-Za-z][A-Za-z0-9]*$/.test(id||''))return '对象标识须为英文字母开头的字母数字';
      if(recipe.objects?.[id])return '该对象已存在';
      recipe.objects??={};recipe.objects[id]=name||id;break;}
    case 'remove-object':delete recipe.objects[obj];break;
    case 'map-object':{const model=modelsOf(binding,'detector')[0];binding.objects??={};
      binding.objects[obj]={model,classes:matchObjectClasses(obj,recipe.objects?.[obj],[],ctx.classes?.[model])};break;}
    case 'unmap-object':delete binding.objects[obj];break;
    case 'toggle-class':{const spec=binding.objects?.[obj];if(!spec)return '对象还没映射到模型';
      const cls=el.dataset.cls,names=ctx.classes?.[spec.model],known=names?new Set(names.map(String)):null;
      const list=(spec.classes||[]).map(String).filter(c=>!known||known.has(c));
      const at=list.indexOf(cls);if(at>=0)list.splice(at,1);else list.push(cls);
      if(names){const order=new Map(names.map((c,i)=>[String(c),i]));
        list.sort((a,b)=>(order.get(a)??1e9)-(order.get(b)??1e9));}
      spec.classes=list;break;}
    case 'add-identity':{const target=value('new-identity');if(!target)return '没有可添加身份规则的对象';
      binding.identity??={};binding.identity[target]={rule:'single',target:Object.values(binding.roles)[0]?.[0]};break;}
    case 'remove-identity':delete binding.identity[obj];break;
    case 'add-group':{const name=value('new-group');if(!/^[A-Za-z][A-Za-z0-9_-]*$/.test(name||''))return '组名须为英文字母开头';
      recipe.recognitionGroups??={};if(recipe.recognitionGroups[name])return '该互斥组已存在';
      recipe.recognitionGroups[name]={onConflict:'unknown'};break;}
    case 'remove-group':delete recipe.recognitionGroups[obj];break;
    case 'seq-enable':recipe.standardSequence={checks:recipe.cards.flatMap(card=>card.checks).filter(c=>c.recognition).map(c=>c.id)};break;
    case 'seq-clear':delete recipe.standardSequence;break;
    case 'seq-add':{const id=value('new-seq-check');if(!id)return '没有可添加的检查项';recipe.standardSequence.checks.push(id);break;}
    case 'seq-remove':recipe.standardSequence.checks.splice(Number(el.dataset.i),1);break;
    case 'seq-up':case 'seq-down':{const list=recipe.standardSequence.checks,i=Number(el.dataset.i),j=action==='seq-up'?i-1:i+1;
      if(j>=0&&j<list.length)[list[i],list[j]]=[list[j],list[i]];break;}
    default:return '未知操作';
  }
  return null;
}
