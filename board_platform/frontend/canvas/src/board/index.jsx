// Operations board (运营看板): B overview, A station screen, C compliance, D takt, E traceability.
// Routes live in the hash: #/overview, #/station/<id>[?kiosk=1], #/setup (new station), #/setup/<id>, #/quality, #/takt,
// #/cycles?results=&check=&cycle=&station=
import React, {useEffect, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {api, pcBaseUrl, RANGES, setPcBase, SOURCE_NAMES} from './api.js';
import {Notice, save, store, usePoll} from './common.jsx';
import {Icon} from './icons.jsx';
import {Overview} from './overview_page.jsx';
import {Cycles, Quality, Takt} from './report_pages.jsx';
import {StationScreen} from './station_page.jsx';
import {StationSetup} from './station_setup.jsx';

const PAGES = [['overview', '总览'], ['station', '工位屏'], ['quality', '合规报表'], ['takt', '节拍分析'], ['cycles', '追溯']];

function parseHash() {
  const [path, search = ''] = location.hash.replace(/^#\/?/, '').split('?');
  const [page, arg] = path.split('/');
  return {page: page === 'setup' || PAGES.some(p => p[0] === page) ? page : 'overview', arg: arg ? decodeURIComponent(arg) : null,
    params: Object.fromEntries(new URLSearchParams(search))};
}

function toHash(page, arg, params = {}) {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
  return `#/${page}${arg ? `/${encodeURIComponent(arg)}` : ''}${q ? `?${q}` : ''}`;
}

function useHash() {
  const [route, setRoute] = useState(parseHash);
  useEffect(() => {
    const on = () => setRoute(parseHash());
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return route;
}

function Clock() {
  const [now, setNow] = useState(new Date());
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 1000); return () => clearInterval(t); }, []);
  return <span className="clock">{now.toLocaleString()}</span>;
}

const normalizeSources = sources => {
  const list = Array.isArray(sources) ? sources : [];
  return list.length === 1 && list[0] === 'replay' ? ['replay'] : ['live'];
};

function App() {
  const route = useHash();
  const kiosk = route.params.kiosk === '1';
  const [theme, setTheme] = useState(() => store('theme', 'dark'));
  const [filters, setFiltersState] = useState(() => {
    const saved = store('filters', {range: 'today', sources: ['live']});
    return {...saved, sources: normalizeSources(saved.sources)};
  });
  const [pcUrl, setPcUrl] = useState('');
  useEffect(() => {
    api('/api/board/config').then(c => { setPcBase(c.pcUrl); setPcUrl(c.pcUrl || ''); }).catch(() => {});
  }, []);
  const [stationsData, stationsError, reloadStations] = usePoll(() => api('/api/board/stations'), [], 10000);
  const stations = stationsData?.stations || [];
  const [chosen, setChosen] = useState(() => store('station', null));
  const [refresh, setRefresh] = useState(0);
  useEffect(() => { document.documentElement.dataset.theme = theme; save('theme', theme); }, [theme]);
  const setFilters = f => { setFiltersState(f); save('filters', f); };
  const go = (page, arg, params) => { location.hash = toHash(page, arg, params); };
  const stationId = route.page === 'station' && route.arg ? route.arg : (stations.find(s => s.id === route.params.station)?.id ||
    stations.find(s => s.id === chosen)?.id || stations[0]?.id);
  const station = stations.find(s => s.id === stationId);
  const videoMode = filters.sources[0];
  useEffect(() => { if (stationId && stationId !== chosen) { setChosen(stationId); save('station', stationId); } },
    [stationId]);
  const toggleSource = s => setFilters({...filters, sources: [s]});
  const goCycles = params => go('cycles', null, params);
  if (kiosk && station) return <div className="kiosk"><StationScreen station={station} kiosk videoMode={videoMode}/></div>;
  return <div className="board">
    <header className="topbar">
      <div className="brand"><span className="brand-mark"><Icon name="logo"/></span>SOP 运营看板</div>
      <nav>{PAGES.map(([id, name]) => <a key={id} className={route.page === id ? 'active' : ''}
        href={toHash(id, id === 'station' ? stationId : null)}>{name}</a>)}</nav>
      <div className="top-tools">
        {stations.length > 1 && route.page !== 'overview' && route.page !== 'setup' && <select aria-label="选择工位" value={stationId || ''} onChange={e => {
          setChosen(e.target.value); save('station', e.target.value);
          if (route.page === 'station') go('station', e.target.value);
          else if (route.params.station) go(route.page, null, {...route.params, station: e.target.value});
        }}>{stations.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select>}
        {stations.length === 1 && route.page !== 'overview' && <span className="muted">{station?.name}</span>}
        <Clock/>
        <button className="ghost" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
          aria-label="切换深浅色">{theme === 'dark' ? '浅色' : '深色'}</button>
        <a className="ghost" href={`${pcUrl || pcBaseUrl()}/index.html`} title="工程端（编排、模型、回放）">工程端</a>
      </div>
    </header>
    {route.page !== 'station' && route.page !== 'setup' && <div className="filterbar">
      <div className="seg-group" role="group" aria-label="时间范围">{Object.entries(RANGES).map(([k, v]) =>
        <button key={k} className={filters.range === k ? 'on' : ''} onClick={() => setFilters({...filters, range: k})}>{v}</button>)}
      </div>
      <div className="seg-group" role="group" aria-label="数据源">{Object.entries(SOURCE_NAMES).map(([k, v]) =>
        <button key={k} className={filters.sources[0] === k ? 'on' : ''} aria-pressed={filters.sources[0] === k}
          onClick={() => toggleSource(k)}>{v}</button>)}
      </div>
      {filters.sources[0] === 'replay' && <span className="chip chip-replay">只看录像回放</span>}
    </div>}
    <main>
      {stationsError && !(route.page === 'overview' && stationsData) && <Notice tone="danger">{stationsError}</Notice>}
      {!stationsData && !stationsError && <p className="empty">加载中…</p>}
      {stationsData && !station && !['overview', 'setup'].includes(route.page) && <Notice>还没有配置工位。
        <button className="link" onClick={() => go('setup')}>添加工位</button></Notice>}
      {route.page === 'overview' && stationsData && <Overview key={refresh} stations={stations} filters={filters} setFilters={setFilters}
        videoMode={videoMode} openStation={id => go('station', id)} openSetup={id => go('setup', id)} openPage={(page, params) => go(page, null, params)}/>}
      {route.page === 'setup' && stationsData && <StationSetup key={route.arg || 'new'} station={stations.find(s => s.id === route.arg) || null}
        stationId={route.arg} stations={stations} reload={reloadStations} onOpen={id => go('station', id)}
        onEdit={id => go('setup', id)} onBack={() => go('overview')}/>}
      {route.page === 'station' && station && <StationScreen key={station.id} station={station} videoMode={videoMode} openSetup={id => go('setup', id)}/>}
      {route.page === 'quality' && station && <Quality key={refresh} station={station} filters={filters} setFilters={setFilters}
        goCycles={goCycles}/>}
      {route.page === 'takt' && station && <Takt key={refresh} station={station} filters={filters} setFilters={setFilters}
        goCycles={goCycles}/>}
      {route.page === 'cycles' && station && <Cycles key={refresh} station={station} filters={filters} setFilters={setFilters}
        params={route.params} setParams={p => go('cycles', null, p)}/>}
    </main>
  </div>;
}

createRoot(document.getElementById('root')).render(<App/>);
