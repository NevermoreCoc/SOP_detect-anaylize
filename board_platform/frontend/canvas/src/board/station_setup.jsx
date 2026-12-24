// Station setup: register a station on this board (#/setup) and arrange its screen (#/setup/<id>).
// Registering writes only this board's station file: recognition on Orin is started by the PC's deployment, never here.
import React, {useEffect, useId, useRef, useState} from 'react';
import {api, clock, pcBaseUrl} from './api.js';
import {Notice, usePoll} from './common.jsx';
import {Icon} from './icons.jsx';
import {Glyph, LayoutEditor, SaveBar, ScreenPreview, useLayoutDraft} from './layout_editor.jsx';
import {layoutOf} from './layout_model.js';
import {bindingsFor, idProblem, nameProblem, recipeGroups, sameVersion, sectionOf, SOURCE_KINDS, sourceForm, sourceOf,
  sourceProblems, sourceSummary} from './setup_model.js';

const KIND_ICONS = {mvs: 'camera', rtsp: 'network', usb: 'usb', file: 'film'};
const AUTO_OPTIONS = [['', '相机默认'], ['continuous', '一直自动'], ['once', '自动一次后固定'], ['off', '关闭，用固定值']];
const stamp = s => clock(new Date(s * 1000).toISOString());
const pick = ({id, version}) => ({id, version});

// Handed from the create form to the edit page it opens (the route change remounts the component).
let arrival = null;

// Leaving with unsaved input asks first. Every way out of the page (links, buttons, browser back) changes the hash. `popstate`
// comes before the `hashchange` the router listens to: with the address put back here, the router finds this page again.
function useLeaveGuard(dirty) {
  const state = useRef({});
  state.current.dirty = dirty;
  const [target, setTarget] = useState(null);
  useEffect(() => {
    const here = location.href;
    const held = () => state.current.dirty && !state.current.released;
    const onMove = () => {
      if (!held() || location.href === here) return;
      const wanted = location.hash;
      history.pushState(null, '', here);
      setTarget(wanted);
    };
    const onUnload = e => { if (held()) { e.preventDefault(); e.returnValue = ''; } };
    window.addEventListener('popstate', onMove);
    window.addEventListener('beforeunload', onUnload);
    return () => { window.removeEventListener('popstate', onMove); window.removeEventListener('beforeunload', onUnload); };
  }, []);
  const release = () => { state.current.released = true; };
  const dialog = target !== null && <Dialog title="有改动还没保存" onClose={() => setTarget(null)} actions={<>
    <button onClick={() => setTarget(null)}>留下继续编辑</button>
    <button className="su-danger" onClick={() => { release(); location.hash = target; }}>放弃改动并离开</button></>}>
    <p>现在离开，这一页没保存的内容会丢掉。</p></Dialog>;
  return [dialog, release];
}

function Dialog({title, children, actions, onClose}) {
  const ref = useRef(null), id = useId();
  useEffect(() => { ref.current.showModal(); }, []);
  return <dialog className="su-dialog" ref={ref} aria-labelledby={id} onCancel={e => { e.preventDefault(); onClose(); }}>
    <h2 id={id}>{title}</h2>{children}<div className="su-dialog-actions">{actions}</div></dialog>;
}

// A problem shows once the field was left with something in it, or after a failed attempt to save (`tried`).
function Field({label, optional, hint, problem, tried, wide, children, ...input}) {
  const id = useId(), [left, setLeft] = useState(false);
  const shown = problem && (tried || (left && String(input.value ?? '').trim())) ? problem : null;
  const common = {id, 'aria-invalid': Boolean(shown), 'aria-describedby': `${id}-note`};
  return <div className={`su-field${wide ? ' wide' : ''}`}><label htmlFor={id}>{label}{optional && <em>选填</em>}</label>
    {children ? <select {...common} {...input}>{children}</select> :
      <input {...common} autoComplete="off" spellCheck={false} {...input} onBlur={() => setLeft(true)}/>}
    <p id={`${id}-note`} className={shown ? 'su-problem' : 'su-dim'}>{shown ? <><Icon name="alert" size={14}/>{shown}</> : hint}</p></div>;
}

function Section({n, icon, title, sub, done, error, children}) {
  return <section className={`su-card su-section${error ? ' bad' : ''}`}><header>
    <span className={`su-badge${done ? ' done' : ''}`}>{done ? <Icon name="check" size={16}/> : n || <Glyph name={icon} size={16}/>}</span>
    <div><h2>{title}</h2>{sub && <p className="su-dim">{sub}</p>}</div></header>
    {error && <Notice tone="danger">{error}</Notice>}{children}</section>;
}

const Problem = ({children}) => <p className="su-problem" role="alert"><Icon name="alert" size={14}/>{children}</p>;

// Recipe version as cards, older versions folded; then the bindings that belong to it.
function VersionPicker({options, recipe, binding, onChange, tried}) {
  const [open, setOpen] = useState({});
  const groups = recipeGroups(options.recipes);
  const fits = bindingsFor(options.bindings, recipe);
  const choose = r => {
    const list = bindingsFor(options.bindings, r);
    onChange({recipe: pick(r), binding: list.length === 1 ? pick(list[0]) : list.some(b => sameVersion(b, binding)) ? binding : null});
  };
  if (!groups.length) return <Notice tone="warn">看板还没有收到任何工艺。先在工程端把工艺和工位绑定下发到看板，再回来登记工位。</Notice>;
  return <>
    <div className="su-choices" role="radiogroup" aria-label="工艺版本">{groups.map(g => {
      const old = g.versions.slice(1), unfolded = open[g.id] || old.some(v => sameVersion(v, recipe));
      return <div key={g.id} className="su-recipe">{(unfolded ? g.versions : g.versions.slice(0, 1)).map((v, i) => {
        const on = sameVersion(v, recipe);
        return <label key={v.version} className={`su-choice${on ? ' on' : ''}${i ? ' older' : ''}`}>
          <input type="radio" name="su-recipe" checked={on} onChange={() => choose(v)}/>
          <span className="su-choice-main"><b>{v.title}</b><small>{v.id} · v{v.version}{!i && old.length ? ' · 最新' : ''}</small></span>
          <span className="su-count"><b>{v.steps}</b>步</span></label>;
      })}
      {old.length > 0 && <button className="link su-older" aria-expanded={Boolean(unfolded)} disabled={old.some(v => sameVersion(v, recipe))}
        onClick={() => setOpen({...open, [g.id]: !unfolded})}>{unfolded ? '收起旧版本' : `旧版本 ${old.length} 个`}</button>}</div>;
    })}</div>
    {tried && !recipe && <Problem>请选择工艺</Problem>}
    {recipe && <div className="su-sub"><h3>工位绑定</h3><p className="su-dim">绑定记着这台相机的机位、区域和模型，由工程端发布。</p>
      {fits.length ? <div className="su-choices" role="radiogroup" aria-label="工位绑定">{fits.map(b => {
        const on = sameVersion(b, binding);
        return <label key={`${b.id}@${b.version}`} className={`su-choice${on ? ' on' : ''}`}><input type="radio" name="su-binding" checked={on}
          onChange={() => onChange({recipe, binding: pick(b)})}/>
          <span className="su-choice-main"><b>{b.station || b.id}</b><small>{b.id} · v{b.version}</small></span></label>;
      })}</div> : <Notice tone="warn">看板没有这个工艺的工位绑定，要先在工程端发布并下发。</Notice>}
      {tried && fits.length > 0 && !binding && <Problem>请选择工位绑定</Problem>}</div>}
  </>;
}

function SourceFields({form, onChange, videos, tried}) {
  const problems = sourceProblems(form);
  const set = key => e => onChange({...form, [key]: e.target.value});
  const field = (key, label, more = {}) => <Field key={key} label={label} value={form[key] ?? ''} onChange={set(key)} problem={problems[key]}
    tried={tried} {...more}/>;
  const extras = ['width', 'height', 'fps', 'exposureUs', 'gain', 'fourcc'].some(k => problems[k]);
  const missing = form.kind === 'file' && form.video && !videos.some(v => v.sha === form.video);
  return <>
    <div className="su-kinds" role="radiogroup" aria-label="视频源类型">{SOURCE_KINDS.map(k => <label key={k.kind}
      className={`su-kind${form.kind === k.kind ? ' on' : ''}`}><input type="radio" name="su-kind" checked={form.kind === k.kind}
        onChange={() => onChange({kind: k.kind})}/><span className="su-kind-icon"><Glyph name={KIND_ICONS[k.kind]} size={22}/></span>
      <span><b>{k.name}</b><small>{k.hint}</small></span></label>)}</div>
    {tried && problems.kind && <Problem>{problems.kind}</Problem>}
    {form.kind === 'mvs' && <><div className="su-fields">{field('serial', '相机序列号', {optional: true, placeholder: '例如 DA1234567', wide: true,
      hint: '留空时，Orin 上只接了一台相机就自动用它'})}</div>
      <Folded title="相机参数" note="选填，不填就用相机自己的设置" force={extras}><div className="su-fields">
        {field('width', '宽（像素）', {inputMode: 'numeric'})}{field('height', '高（像素）', {inputMode: 'numeric'})}{field('fps', '帧率', {inputMode: 'decimal'})}
        <Field label="自动曝光" value={form.exposureAuto ?? ''} onChange={set('exposureAuto')}>{AUTO_OPTIONS.map(([v, t]) => <option key={v} value={v}>{t}</option>)}</Field>
        {field('exposureUs', '固定曝光（微秒）', {inputMode: 'decimal', hint: '自动曝光开着时不起作用'})}
        <Field label="自动增益" value={form.gainAuto ?? ''} onChange={set('gainAuto')}>{AUTO_OPTIONS.map(([v, t]) => <option key={v} value={v}>{t}</option>)}</Field>
        {field('gain', '固定增益', {inputMode: 'decimal', hint: '自动增益开着时不起作用'})}</div></Folded></>}
    {form.kind === 'rtsp' && <><div className="su-callout"><Icon name="shield" size={20}/><p><b>不要把相机密码写在这里。</b>地址里照抄
      <code>{'{user}:{password}'}</code>，真正的账号密码由 Orin 从环境变量读取。</p></div>
      <div className="su-fields">{field('url', 'RTSP 地址', {wide: true, placeholder: 'rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/101',
        hint: '相机不需要登录时，去掉 {user}:{password}@'})}
        {field('credentials', '环境变量前缀', {wide: true, placeholder: 'HIK_STATION40',
          hint: `Orin 会读 ${form.credentials?.trim() || 'HIK_STATION40'}_USER 和 ${form.credentials?.trim() || 'HIK_STATION40'}_PASSWORD`})}</div>
      <Folded title="取流方式" note="一般不用改" force={false}><div className="su-fields">
        <Field label="视频编码" value={form.codec ?? ''} onChange={set('codec')} hint="在海康相机网页里可以查到"><option value="">默认（H.264）</option>
          <option value="h264">H.264</option><option value="h265">H.265</option></Field>
        <Field label="传输" value={form.transport ?? ''} onChange={set('transport')}><option value="">默认（TCP）</option><option value="tcp">TCP</option>
          <option value="udp">UDP</option></Field>
        <Field label="解码" value={form.decoder ?? ''} onChange={set('decoder')}><option value="">自动选择</option>
          {form.decoder === 'auto' && <option value="auto">自动选择（已指定）</option>}<option value="gstreamer-nv">GStreamer（NVIDIA 硬解）</option>
          <option value="gstreamer">GStreamer</option><option value="ffmpeg">FFmpeg</option></Field></div></Folded></>}
    {form.kind === 'usb' && <><div className="su-fields">{field('device', '摄像头', {wide: true, placeholder: '0 或 /dev/video0',
      hint: 'Orin 上的摄像头序号或设备路径'})}</div>
      <Folded title="画面参数" note="选填，不填就用摄像头默认值" force={extras}><div className="su-fields">
        {field('width', '宽（像素）', {inputMode: 'numeric'})}{field('height', '高（像素）', {inputMode: 'numeric'})}{field('fps', '帧率', {inputMode: 'numeric'})}
        {field('fourcc', '像素格式', {placeholder: 'MJPG'})}</div></Folded></>}
    {form.kind === 'file' && <>{(videos.length > 0 || missing) && <div className="su-choices" role="radiogroup" aria-label="录像">
      {missing && <label className="su-choice on"><input type="radio" name="su-video-file" checked readOnly/><span className="su-choice-main">
        <b>当前录像 {form.video.slice(0, 8)}</b><small>看板的录像库里没有这一段</small></span></label>}
      {videos.map(v => <label key={v.sha} className={`su-choice${v.sha === form.video ? ' on' : ''}`}><input type="radio" name="su-video-file"
        checked={v.sha === form.video} onChange={() => onChange({...form, video: v.sha})}/><span className="su-choice-main">
        <b>录像 {v.sha.slice(0, 8)}</b><small>{(v.bytes / 1048576).toFixed(0)} MB · {stamp(v.savedAt)} 收到</small></span></label>)}</div>}
      {!videos.length && <Notice tone="warn">看板的录像库里还没有录像。录像由工程端下发工位时一起传过来，不能在这里上传；
        先选别的视频源，等下发后再改。</Notice>}
      {tried && problems.video && <Problem>{problems.video}</Problem>}</>}
  </>;
}

function Folded({title, note, force, children}) {
  const [open, setOpen] = useState(false);
  return <div className="su-folded"><button className="su-fold" aria-expanded={open || force} onClick={() => setOpen(!(open || force))}>
    <Icon name={open || force ? 'down' : 'right'} size={16}/><b>{title}</b><span className="su-dim">{note}</span></button>{(open || force) && children}</div>;
}

// After a refused save, bring the first marked problem into view and focus it.
function showProblem(root) {
  setTimeout(() => {
    const bad = root?.querySelector('[aria-invalid="true"], .su-problem, .notice-danger');
    bad?.scrollIntoView({block: 'center'});
    if (bad?.matches('input, select')) bad.focus({preventScroll: true});
  });
}

function Create({options, stations, reload, onEdit, onBack}) {
  const [form, setForm] = useState({name: '', id: '', line: '', recipe: null, binding: null, source: {kind: ''}});
  const [model, setModel] = useState('');         // the station whose settings were copied
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const root = useRef(null);
  const touched = Boolean(form.name || form.id || form.line || form.recipe || form.source.kind);
  const [dialog, release] = useLeaveGuard(touched);
  const set = more => { setForm(f => ({...f, ...more})); setError(null); };
  const from = stations.find(s => s.id === model);
  const copy = id => {
    setModel(id);
    const s = stations.find(x => x.id === id);
    if (!s) return;
    const recipe = options.recipes.find(r => sameVersion(r, s.deploy?.recipe)), binding = options.bindings.find(b => sameVersion(b, s.deploy?.binding));
    set({line: s.line || '', source: sourceForm(s.source), recipe: recipe ? pick(recipe) : null, binding: recipe && binding ? pick(binding) : null});
  };
  const copiesLayout = Boolean(from?.layout?.custom && sameVersion(from.deploy?.recipe, form.recipe));
  const recipe = options.recipes.find(r => sameVersion(r, form.recipe));
  const lineProblem = form.line.trim().length > 60 ? '产线不能超过 60 个字' : null;
  const done = {info: !nameProblem(form.name) && !idProblem(form.id.trim(), stations) && !lineProblem,
    recipe: Boolean(form.recipe && form.binding), source: !Object.keys(sourceProblems(form.source)).length};
  const parts = [['info', '名称和标识'], ['recipe', '工艺和工位绑定'], ['source', '视频源']];
  const area = error && sectionOf(error);
  const submit = async () => {
    setTried(true);
    setError(null);
    if (!parts.every(([k]) => done[k])) { showProblem(root.current); return; }
    setBusy(true);
    try {
      const made = await api('/api/board/stations', {method: 'POST', body: {id: form.id.trim(), name: form.name.trim(), line: form.line.trim(),
        source: sourceOf(form.source, from?.source), recipe: form.recipe, binding: form.binding}});
      let warning = null;
      if (copiesLayout) {
        const {video, groups, hidden} = from.layout;
        await api(`/api/board/stations/${made.id}/layout`, {method: 'POST', body: {video, groups, hidden}})
          .catch(e => { warning = `工位已登记，但没能复制“${from.name}”的工步分配：${e.message}`; });
      }
      arrival = {id: made.id, warning};
      await reload();
      release();
      onEdit(made.id);
    } catch (e) {
      setError(e.message);
      setBusy(false);
      showProblem(root.current);
    }
  };
  const known = from && sameVersion(from.deploy?.recipe, form.recipe) ? layoutOf(from) : null;
  const groups = known ? known.groups.map(g => ({title: g.title, steps: g.steps.length})) :
    recipe ? [{title: `${recipe.title} · ${recipe.steps} 步`, steps: recipe.steps}] : [];
  return <div className="su-page" ref={root}>
    <Head title="添加工位" sub="在看板上登记一个工位，接着分配它的工位屏显示哪些工步。" onBack={onBack}>
      {stations.length > 0 && <label className="su-copy"><Glyph name="copy" size={18}/>复制设置
        <select value={model} disabled={busy} onChange={e => copy(e.target.value)}><option value="">从空白开始</option>
          {stations.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>}</Head>
    <fieldset className="su-create" disabled={busy}>
      <div className="su-col">
        {from && <Notice>已带入“{from.name}”的产线、工艺、绑定和视频源{copiesLayout ? '，保存时连工步分配一起复制' : ''}。名称和标识要重新填；
          视频源记得换成本工位自己的相机。</Notice>}
        <Section n={1} title="这是哪个工位" done={done.info && area !== 'info'} error={area === 'info' ? error : null}><div className="su-fields">
          <Field label="工位名称" value={form.name} onChange={e => set({name: e.target.value})} problem={nameProblem(form.name)} tried={tried}
            placeholder="例如 41 工位 · 油箱组件" hint="显示在总览和工位屏上，以后可以改"/>
          <Field label="产线" optional value={form.line} onChange={e => set({line: e.target.value})} problem={lineProblem} tried={tried}
            placeholder="例如 油箱组件" hint="不填就用工艺名称"/>
          <Field label="工位标识" wide value={form.id} onChange={e => set({id: e.target.value})} problem={idProblem(form.id.trim(), stations)} tried={tried}
            placeholder="例如 station41" hint="必须和这台 Orin 使用的工位标识一字不差，否则收不到它的数据。登记后不能改。"/></div></Section>
        <Section n={2} title="做什么工艺" sub="只能选看板已经收到的已发布版本。" done={done.recipe && area !== 'recipe'} error={area === 'recipe' ? error : null}>
          <VersionPicker options={options} recipe={form.recipe} binding={form.binding} onChange={set} tried={tried}/></Section>
        <Section n={3} title="画面从哪来" sub="这里登记的是预期的视频源；相机由 Orin 连接。" done={done.source && area !== 'source'} error={area === 'source' ? error : null}>
          <SourceFields form={form.source} onChange={source => set({source})} videos={options.videos} tried={tried}/></Section>
      </div>
      <aside className="su-col su-sticky">
        <section className="su-card su-preview-card"><h2>工位屏示意</h2><ScreenPreview name={form.name.trim()} line={form.line.trim() || recipe?.title}
          groups={groups} video={copiesLayout ? from.layout.video : 'main'} empty="选好工艺后显示工步"/>
          <p className="su-dim">登记后可以分组、调整顺序，或只显示一部分工步。</p></section>
        <section className="su-card su-submit"><ul className="su-checks">{parts.map(([k, name]) => <li key={k} className={done[k] ? 'done' : ''}>
          <span>{done[k] && <Icon name="check" size={14}/>}</span>{name}<em>{done[k] ? '已填好' : '待填写'}</em></li>)}</ul>
          <p className="su-dim">登记只写在看板上，<b>不会启动 Orin 识别</b>。要等工程端把上线版本下发、Orin 用同一个标识上报，工位屏才有实时数据。</p>
          {error && <Notice tone="danger">没有登记：{error}</Notice>}
          <button className="primary su-big" disabled={busy} onClick={submit}>{busy ? '正在登记…' : '登记工位，去分配工步'}</button></section>
      </aside>
    </fieldset>{dialog}</div>;
}

function Head({title, sub, onBack, children}) {
  return <header className="su-head"><button className="ghost su-back" onClick={onBack}><Icon name="left" size={18}/>总览</button>
    <div className="su-head-text"><h1>{title}</h1><div className="su-dim">{sub}</div></div><div className="su-head-tools">{children}</div></header>;
}

// Where the station stands between "registered here" and "data arrives"; only facts the board knows.
function Journey({station}) {
  const live = station.live || {}, up = live.state && live.state !== 'disconnected', seen = up || Boolean(live.lastStatus);
  const {recipe} = station.deploy || {};
  const items = [
    ['station', '看板登记', `标识 ${station.id}`, true],
    ['check', '分配工步', station.layout?.custom ? '已自定义' : '默认按工序分组', true],
    ['gear', '工程端下发', station.registered ? '还没下发到这个标识' : `已下发 ${recipe?.id} v${recipe?.version}`, !station.registered],
    ['link', 'Orin 上报', up ? '正在上报' : seen ? '上报已中断' : '还没收到数据', up],
  ];
  if (items.every(i => i[3])) return null;     // nothing left to wait for
  return <ol className="su-journey">{items.map(([icon, name, note, done]) => <li key={name} className={done ? 'done' : ''}>
    <span className="su-journey-mark"><Icon name={done ? 'check' : icon} size={18}/></span><div><b>{name}</b><small>{note}</small></div></li>)}</ol>;
}

// Edits of name, line and (registered stations) source and versions. Only touched values are kept, so polling cannot overwrite them.
function useInfoDraft(station, reload) {
  const [edits, setEdits] = useState({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [tried, setTried] = useState(false);
  const value = {name: station.name || '', line: station.line || '', source: sourceForm(station.source), recipe: station.deploy?.recipe,
    binding: station.deploy?.binding, ...edits};
  const changed = {};
  if (value.name.trim() !== (station.name || '')) changed.name = value.name.trim();
  if (value.line.trim() !== (station.line || '')) changed.line = value.line.trim();
  if (station.registered) {
    if (edits.source && JSON.stringify(sourceOf(edits.source, station.source)) !== JSON.stringify(sourceOf(sourceForm(station.source), station.source))) {
      changed.source = sourceOf(edits.source, station.source);
    }
    if (edits.recipe && !(sameVersion(value.recipe, station.deploy?.recipe) && sameVersion(value.binding, station.deploy?.binding))) {
      Object.assign(changed, {recipe: value.recipe, binding: value.binding});
    }
  }
  const lineProblem = nameProblem(value.line, '产线');
  const problems = [nameProblem(value.name), lineProblem, changed.source && Object.keys(sourceProblems(value.source)).length ? '视频源还没填对' : null,
    changed.recipe && !value.binding ? '请选择工位绑定' : null].filter(Boolean);
  const set = more => { if (!busy) { setEdits(e => ({...e, ...more})); setNotice(null); } };
  const save = async () => {
    setBusy(true);
    setNotice(null);
    try {
      await api(`/api/board/stations/${station.id}/setup`, {method: 'POST', body: changed});
      await reload();
      setEdits({});
      setTried(false);
      setNotice({tone: 'good', text: '已保存。'});
    } catch (error) { setTried(true); setNotice({tone: 'bad', text: `没有保存：${error.message}`, raw: error.message}); }
    setBusy(false);
  };
  return {value, set, dirty: Object.keys(changed).length > 0, problems, busy, notice, tried: tried || Boolean(changed.source || changed.recipe), save, lineProblem,
    discard: () => { setEdits({}); setNotice(null); setTried(false); }};
}

function InfoTab({station, info, options, optionsError, onRemove}) {
  const {value, set, notice} = info;
  const area = notice?.raw ? sectionOf(notice.raw) : null, at = k => (area === k ? notice.raw : null);
  const {recipe, binding} = station.deploy || {};
  return <div className="su-info"><fieldset disabled={info.busy}>
    <Section icon="tag" title="名称和产线" error={at('info')}><div className="su-fields">
      <Field label="工位名称" value={value.name} onChange={e => set({name: e.target.value})} problem={nameProblem(value.name)} tried hint="显示在总览和工位屏上"/>
      <Field label="产线" value={value.line} onChange={e => set({line: e.target.value})} problem={info.lineProblem} tried/>
      <Field label="工位标识" value={station.id} readOnly wide hint="和 Orin 使用的标识一致，登记后不能改"/></div></Section>
    {station.registered ? <>
      {optionsError && <Notice tone="danger">读不到可选的工艺和录像：{optionsError}</Notice>}
      <Section icon="steps" title="工艺版本" sub="换版本后，已不存在的工步会从工位屏去掉，新增的放进“其他工步”。" error={at('recipe')}>
        {options && <VersionPicker options={options} recipe={value.recipe} binding={value.binding} onChange={set} tried={info.tried}/>}</Section>
      <Section icon="camera" title="视频源" sub="工程端下发后，以工程端的为准。" error={at('source')}>
        <SourceFields form={value.source} onChange={source => set({source})} videos={options?.videos || []} tried={info.tried}/></Section>
      <section className="su-card su-remove"><div><h2>删除登记</h2><p className="su-dim">登记错了才需要删除。只删看板上的工位和工步分配；已有轮记录的工位不能删。</p></div>
        <button className="su-danger ghost" onClick={onRemove}><Glyph name="trash" size={16}/>删除这个工位…</button></section>
    </> : <Section icon="camera" title="视频源和上线版本" sub="由工程端下发，看板上只能看。">
      <dl className="su-facts"><div><dt>视频源</dt><dd>{sourceSummary(station.source)}</dd></div>
        <div><dt>工艺</dt><dd>{recipe ? `${recipe.id} v${recipe.version}` : '未设置'} · {station.steps?.length || 0} 步</dd></div>
        <div><dt>工位绑定</dt><dd>{binding ? `${binding.id} v${binding.version}` : '未设置'}</dd></div></dl>
      <a className="su-out" href={`${pcBaseUrl()}/index.html#stations`} target="_blank" rel="noreferrer">在工程端修改<Icon name="right" size={16}/></a></Section>}
  </fieldset><SaveBar state={info} problems={info.problems} saveText="保存工位信息"/></div>;
}

function Edit({station, options, optionsError, reload, onOpen, onBack}) {
  const [tab, setTab] = useState('steps');
  const [came] = useState(() => (arrival?.id === station.id ? arrival : null));
  const [asking, setAsking] = useState(null);     // 'reset' | 'remove'
  const [removing, setRemoving] = useState({busy: false, error: null});
  useEffect(() => { arrival = null; }, []);
  const layout = useLayoutDraft(station, reload), info = useInfoDraft(station, reload);
  const [dialog, release] = useLeaveGuard(layout.dirty || info.dirty);
  const remove = async () => {
    setRemoving({busy: true, error: null});
    try {
      await api(`/api/board/stations/${station.id}`, {method: 'DELETE'});
      release();
      onBack();
      reload();
    } catch (error) { setRemoving({busy: false, error: error.message}); }
  };
  const tabs = [['steps', '工步分配', layout.dirty], ['info', '工位信息', info.dirty]];
  return <div className="su-page">
    <Head title={station.name} onBack={onBack} sub={<><code>{station.id}</code>{station.line ? ` · ${station.line}` : ''} ·
      {station.registered ? ' 只在看板登记' : ' 由工程端下发'}</>}>
      <button className="primary su-enter" onClick={() => onOpen(station.id)}><Icon name="station" size={18}/>进入工位屏</button></Head>
    {came && <div className="su-welcome" role="status"><Icon name="check" size={24}/><div><b>工位已登记，接着分配工步</b>
      <span>{station.layout?.custom ? '已带上复制来的分组' : '默认按工序分好了组'}。直接用也行，或者拖一拖再保存，然后进入工位屏。</span></div></div>}
    {came?.warning && <Notice tone="warn">{came.warning}</Notice>}
    {station.errors?.length > 0 && <Notice tone="danger">工位配置有问题：{station.errors.join('；')}</Notice>}
    <Journey station={station}/>
    <div className="su-tabs"><div role="tablist">{tabs.map(([id, name, dirty]) => <button key={id} role="tab" id={`su-tab-${id}`} aria-selected={tab === id}
      aria-controls={`su-panel-${id}`} onClick={() => setTab(id)}>{name}{dirty && <em>未保存</em>}</button>)}</div>
      {tab === 'steps' && <p className="su-scope">只决定这块屏显示什么；Orin 仍然判定全部工步，合格与否不受影响</p>}</div>
    <div role="tabpanel" id="su-panel-steps" aria-labelledby="su-tab-steps" hidden={tab !== 'steps'}>
      {station.steps?.length ? <LayoutEditor station={station} state={layout} onReset={() => setAsking('reset')}/> :
        <Notice tone="warn">读不到这个工位的工艺，暂时不能分配工步。请检查“工位信息”里的工艺版本，或在工程端重新下发。</Notice>}</div>
    <div role="tabpanel" id="su-panel-info" aria-labelledby="su-tab-info" hidden={tab !== 'info'}>
      <InfoTab station={station} info={info} options={options} optionsError={optionsError} onRemove={() => { setRemoving({busy: false, error: null}); setAsking('remove'); }}/></div>
    {asking === 'reset' && <Dialog title="恢复按工序分组？" onClose={() => setAsking(null)} actions={<><button onClick={() => setAsking(null)}>不恢复</button>
      <button className="primary" onClick={() => { setAsking(null); layout.reset(); }}>恢复并保存</button></>}>
      <p>现在的分组、顺序、隐藏的工步和画面位置都会换回默认，并立即生效。</p></Dialog>}
    {asking === 'remove' && <Dialog title={`删除“${station.name}”？`} onClose={() => !removing.busy && setAsking(null)} actions={<>
      <button disabled={removing.busy} onClick={() => setAsking(null)}>保留</button>
      <button className="su-danger" disabled={removing.busy} onClick={remove}>{removing.busy ? '正在删除…' : '删除工位和它的工步分配'}</button></>}>
      <p>看板上不再有标识为 <code>{station.id}</code> 的工位，删除后不能恢复，要用只能重新登记。Orin 和工程端不受影响。</p>
      {removing.error && <Notice tone="danger">没有删除：{removing.error}</Notice>}</Dialog>}
    {dialog}</div>;
}

// The list may be a moment behind a station that was just created: ask once more before saying it does not exist.
function Missing({stationId, reload, onBack, onEdit}) {
  const [checked, setChecked] = useState(false);
  useEffect(() => { let on = true; reload().then(() => on && setChecked(true)); return () => { on = false; }; }, []);
  if (!checked) return <p className="empty">正在读取工位…</p>;
  return <div className="su-page"><div className="su-card su-missing"><Icon name="unlink" size={40}/><h1>找不到工位“{stationId}”</h1>
    <p className="su-dim">它可能已被删除，或者链接里的标识写错了。</p>
    <div><button className="primary" onClick={onBack}>回到总览</button><button onClick={() => onEdit(null)}>添加新工位</button></div></div></div>;
}

export function StationSetup({station, stationId, stations, reload, onOpen, onEdit, onBack}) {
  const [options, error, retry] = usePoll(() => api('/api/board/setup-options'), [], 0);
  if (stationId && !station) return <Missing stationId={stationId} reload={reload} onBack={onBack} onEdit={onEdit}/>;
  if (station) return <Edit station={station} options={options} optionsError={error} reload={reload} onOpen={onOpen} onBack={onBack}/>;
  if (error) return <div className="su-page"><Notice tone="danger">读不到可选的工艺：{error} <button className="link" onClick={retry}>重试</button></Notice></div>;
  if (!options) return <p className="empty">加载中…</p>;
  return <Create options={options} stations={stations} reload={reload} onEdit={onEdit} onBack={onBack}/>;
}
