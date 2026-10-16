// Genuine variation at one interface: reference review, LSTM candidate and demo fixture.
import {checksOf,targetsOf} from './engine.mjs';

export function simulate(recipe,caseName='normal') {
  const run={id:'demo-run',recipeId:recipe.id,source:'simulation',closed:false,events:[]};
  const pending=[];
  for(const c of checksOf(recipe))for(const target of targetsOf(recipe,c)) {
    const n=c.requirement.type==='count'?c.requirement.count:1;
    for(let i=0;i<n;i++)pending.push({check:c,target,unit:i});
  }
  let t=1;
  while(pending.length) {
    const index=pending.findIndex(p=>p.check.requires.every(dep=>dep.from.every(id=>
      !pending.some(q=>q.check.id===id && (dep.scope==='all'||q.target===p.target)))));
    if(index<0)throw new Error('无法生成演示事件：依赖存在环路');
    const {check:c,target,unit}=pending.splice(index,1)[0];
    run.events.push({id:`event-${t}`,occurrenceId:`occurrence-${t}`,runId:run.id,recipeId:recipe.id,recipeVersion:recipe.version,
      bindingId:recipe.bindingId,action:c.atom,subject:c.subject,target,startS:t*2,endS:t*2+1,
      verdict:'confirmed',units:1,provider:'演示输入',fixtureCheckId:c.id,evidence:[{kind:'simulation',note:'合成完成证据，不是模型识别'}],
      ...(c.params?.torqueVerification?{measurement:{verification:'manual',valueNm:c.params.targetTorqueNm}}:{})});t++;
  }
  const marks=run.events.filter(e=>e.action==='surface.mark');
  if(caseName==='repeat' && marks.length>1)marks[marks.length-1].target=marks[0].target;
  if(caseName==='unknown' && marks.length) {marks[marks.length-1].verdict='candidate';marks[marks.length-1].target=null;}
  if(caseName==='missing'){
    const dependent=checksOf(recipe).find(c=>c.atom==='surface.mark'&&c.requires.length)||checksOf(recipe).find(c=>c.requires.length);
    const missingId=dependent?.requires[0].from[0];
    run.events=run.events.filter(e=>e.fixtureCheckId!==missingId);
  }
  if(caseName==='early' && marks.length) {marks[0].startS=0;marks[0].endS=.5;}
  return run;
}

export function adaptReference(recipe,payload,mode) {
  const run={id:`reference-${mode}`,recipeId:recipe.id,source:mode,closed:false,events:[]};
  const rows=mode==='manual_reference'?payload.manual:payload.candidates;
  for(const [index,row] of rows.entries()) {
    const action=row.label===14?'tool.dip':[11,12].includes(row.label)?'surface.mark':null;
    if(!action)continue;
    // Only the original physical binding is supported; never relabel another station.
    const verified=mode==='manual_reference' && row.status==='manual' && row.completed===true;
    run.events.push({id:`${mode}-${index}`,occurrenceId:verified?`${mode}-${index}`:null,runId:run.id,
      recipeId:recipe.id,recipeVersion:recipe.version,bindingId:payload.bindingId,
      action,subject:action==='tool.dip'?'paint_pen':'marker',target:verified?(action==='tool.dip'?'paint_can':row.target_id):null,
      startS:row.start_s,endS:row.end_s,verdict:verified?'confirmed':'candidate',units:verified?1:null,
      provider:verified?'本轮人工复核':'LSTM候选',confidence:row.confidence===null||row.confidence===undefined||row.confidence===''?null:Number(row.confidence),
      evidence:[{kind:verified?'review':'model_candidate',sourceVideo:payload.sourceVideo,note:verified?'仅工步6片段，未提供此前紧固证据':'位置、完成、次数未确认'}]});
  }
  return run;
}
