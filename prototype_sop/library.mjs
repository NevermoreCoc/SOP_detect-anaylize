// Shared semantic atoms. Neither model class IDs nor recipe step IDs live here.
export const LIBRARY_VERSION = '1.0-demo';
export const ATOMS = Object.freeze({
  'inspect.orbit': {name:'环绕检查',description:'独立确认的环绕次数；连续帧不能当多圈。',defaultSubject:'hand',defaultMode:'count',unit:'圈'},
  'assemble.install': {name:'安装',description:'把指定零件安装到绑定位置。',defaultSubject:'part',defaultMode:'coverage',unit:'处'},
  'fastener.tighten': {name:'紧固',description:'在指定紧固位置执行操作；实际扭矩需要另行确认。',defaultSubject:'fastener',defaultMode:'coverage',unit:'处'},
  'material.dispense': {name:'倾倒／润湿',description:'材料到达绑定的接收对象。',defaultSubject:'alcohol',defaultMode:'coverage',unit:'处'},
  'surface.wipe': {name:'擦拭清洁',description:'对绑定表面执行擦拭。',defaultSubject:'cleaning_pad',defaultMode:'coverage',unit:'处'},
  'surface.air_clean': {name:'气枪清洁',description:'对绑定位置执行气枪清洁。',defaultSubject:'air_gun',defaultMode:'coverage',unit:'处'},
  'tool.dip': {name:'蘸取材料',description:'确认工具进入、离开容器的一次完整过程。',defaultSubject:'paint_pen',defaultMode:'count',unit:'次'},
  'surface.mark': {name:'作标记',description:'确认工具在绑定位置作标记；同处重做不补齐其他位置。',defaultSubject:'marker',defaultMode:'coverage',unit:'处'}
});
export const labelOf = id => ATOMS[id]?.name || id;
export const SUBJECTS = Object.freeze({hand:'手',part:'零件',coupling_assembly:'接头组件',nut:'螺母',
  indicator:'油位指示器',fastener:'紧固件',alcohol:'酒精',cleaning_pad:'百洁布',air_gun:'气枪',
  seal:'密封圈',paint_pen:'油漆笔',marker:'标记工具',cover:'端盖'});
