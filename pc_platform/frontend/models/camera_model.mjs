// 相机源规整：把“视频管理”表单里填的连接信息整理成与工位 source 一致的字段。
// 支持海康/大华 RTSP 模板、通用 RTSP、海康 MVS 工业相机、USB 相机与录像回放；
// 海康/大华按 IP、端口、通道、码流拼出 RTSP 地址（密码用占位符，不写进配置）。
// 抽成纯函数便于测试；后端 cameras.save 再用 stations.source_errors 校验一遍。
export const CAMERA_KIND_SHORT = {rtsp: 'RTSP', mvs: 'MVS', usb: 'USB', file: '录像回放'};
export const PROTOCOLS = {
  hik: {label: '海康威视（RTSP）', short: '海康 RTSP', kind: 'rtsp'},
  dahua: {label: '大华（RTSP）', short: '大华 RTSP', kind: 'rtsp'},
  rtsp: {label: '通用 RTSP', short: '通用 RTSP', kind: 'rtsp'},
  mvs: {label: '海康 MVS 工业相机（边缘端直连）', short: 'MVS', kind: 'mvs'},
  usb: {label: 'USB 相机（UVC）', short: 'USB', kind: 'usb'},
  file: {label: '录像回放', short: '录像回放', kind: 'file'},
};

export function defaultConnection(protocol = 'hik') {
  if (protocol === 'hik') return {protocol, host: '', port: 554, channel: 1, stream: 'main', username: 'admin',
    credentials: 'HIK_CAMERA', transport: 'tcp', codec: 'h264', decoder: 'auto'};
  if (protocol === 'dahua') return {protocol, host: '', port: 554, channel: 1, stream: 'main', username: 'admin',
    credentials: 'DAHUA_CAMERA', transport: 'tcp', codec: 'h264', decoder: 'auto'};
  if (protocol === 'rtsp') return {protocol, url: '', credentials: '', transport: 'tcp', codec: 'h264', decoder: 'auto'};
  if (protocol === 'mvs') return {protocol, serial: '', exposureAuto: 'continuous', gainAuto: 'continuous'};
  if (protocol === 'usb') return {protocol, device: '0', fourcc: 'MJPG'};
  return {protocol: 'file', video: ''};
}

function parseRtsp(url) {
  const match = /^rtsp:\/\/(?:([^@/]*?)@)?([^:/?#]+)(?::(\d+))?(\/[^?#]*)?(\?[^#]*)?/i.exec(String(url || '').trim());
  if (!match) return null;
  return {auth: match[1] || '', host: match[2] || '', port: match[3] ? Number(match[3]) : 554,
    path: match[4] || '', query: match[5] || ''};
}

// 把已保存的相机记录还原成表单可编辑的连接信息；老记录只有 source 时按 URL 识别海康/大华/通用 RTSP。
export function connectionFromSource(record) {
  const source = record?.source || {};
  const saved = record?.connection;
  if (saved && saved.protocol && PROTOCOLS[saved.protocol]) {
    return {...defaultConnection(saved.protocol), ...saved};
  }
  const kind = source.kind || 'rtsp';
  if (kind === 'file') return {...defaultConnection('file'), video: source.video || ''};
  if (kind === 'mvs') {
    const out = defaultConnection('mvs');
    for (const key of ['serial', 'width', 'height', 'fps', 'exposureUs', 'gain', 'exposureAuto', 'gainAuto']) {
      if (source[key] !== undefined) out[key] = source[key];
    }
    return out;
  }
  if (kind === 'usb') {
    const out = defaultConnection('usb');
    for (const key of ['device', 'width', 'height', 'fps', 'fourcc']) {
      if (source[key] !== undefined) out[key] = source[key];
    }
    return out;
  }
  const parsed = parseRtsp(source.url);
  const common = {transport: source.transport || 'tcp', decoder: source.decoder || 'auto',
    codec: source.codec || 'h264', credentials: source.credentials || ''};
  if (parsed) {
    const username = parsed.auth && !parsed.auth.includes('{') ? parsed.auth.split(':')[0] : 'admin';
    const hik = /\/Streaming\/Channels\/(\d+)/i.exec(parsed.path);
    if (hik) {
      const digits = hik[1];
      const stream = digits.endsWith('02') ? 'sub' : 'main';
      const channel = Number(digits.slice(0, -2)) || 1;
      return {...defaultConnection('hik'), ...common, host: parsed.host, port: parsed.port, channel, stream, username};
    }
    if (/\/cam\/realmonitor/i.test(parsed.path) && parsed.query) {
      const params = new URLSearchParams(parsed.query.slice(1));
      const channel = Number(params.get('channel')) || 1;
      const stream = params.get('subtype') === '1' ? 'sub' : 'main';
      return {...defaultConnection('dahua'), ...common, host: parsed.host, port: parsed.port, channel, stream, username};
    }
  }
  return {...defaultConnection('rtsp'), url: source.url || '', ...common};
}

// 只用于表单里展示将生成的 RTSP 地址（不含真实密码）。
export function sourcePreview(connection) {
  const c = connection || {};
  const protocol = c.protocol || 'rtsp';
  const host = String(c.host ?? '').trim();
  const port = Number(c.port) > 0 ? Number(c.port) : 554;
  const channel = Number(c.channel) > 0 ? Math.trunc(Number(c.channel)) : 1;
  const stream = c.stream === 'sub' ? 'sub' : 'main';
  if (protocol === 'hik') return `rtsp://{user}:{password}@${host || '<设备IP>'}:${port}/Streaming/Channels/${channel}0${stream === 'sub' ? 2 : 1}`;
  if (protocol === 'dahua') return `rtsp://{user}:{password}@${host || '<设备IP>'}:${port}/cam/realmonitor?channel=${channel}&subtype=${stream === 'sub' ? 1 : 0}`;
  return String(c.url ?? '').trim();
}

export function connectionSummary(connection) {
  const c = connection || {};
  const protocol = c.protocol || 'rtsp';
  if (protocol === 'hik' || protocol === 'dahua') {
    const port = Number(c.port) > 0 ? Number(c.port) : 554;
    return `${String(c.host || '').trim() || '未填地址'}:${port} · 通道 ${Number(c.channel) || 1} ${c.stream === 'sub' ? '子码流' : '主码流'}`;
  }
  if (protocol === 'rtsp') return String(c.url || '').trim() || '未填 RTSP 地址';
  if (protocol === 'mvs') return `序列号 ${String(c.serial || '').trim() || '单机自动选择'}`;
  if (protocol === 'usb') return `设备 ${c.device ?? '未填'}`;
  if (protocol === 'file') return '录像回放';
  return '';
}

export function protocolOf(record) {
  const saved = record?.connection?.protocol;
  if (saved && PROTOCOLS[saved]) return saved;
  return connectionFromSource(record).protocol || 'rtsp';
}

export function protocolLabel(record) {
  return PROTOCOLS[protocolOf(record)]?.short || '未知类型';
}

// 表单连接信息 → 与工位一致的 source 与可回填的 connection；不合法时抛出中文原因。
export function buildSource(input) {
  const connection = input || {};
  const protocol = connection.protocol || 'rtsp';
  const text = key => String(connection[key] ?? '').trim();
  const num = key => {
    const raw = text(key);
    const value = Number(raw);
    return raw === '' || !Number.isFinite(value) ? null : value;
  };
  if (protocol === 'file') {
    const video = text('video');
    if (!video) throw new Error('请选择一段录像');
    return {source: {kind: 'file', video, loop: true}, connection: {protocol: 'file', video}};
  }
  if (protocol === 'mvs') {
    const source = {kind: 'mvs', exposureAuto: text('exposureAuto') || 'continuous',
      gainAuto: text('gainAuto') || 'continuous'};
    if (text('serial')) source.serial = text('serial');
    for (const key of ['width', 'height']) {
      const value = num(key);
      if (Number.isInteger(value) && value > 0) source[key] = value;
    }
    const fps = num('fps');
    if (fps !== null && fps > 0) source.fps = fps;
    const exposureUs = num('exposureUs');
    if (exposureUs !== null && exposureUs > 0) source.exposureUs = exposureUs;
    const gain = num('gain');
    if (gain !== null && gain >= 0) source.gain = gain;
    const {kind: _kind, ...rest} = source;
    return {source, connection: {protocol: 'mvs', ...rest}};
  }
  if (protocol === 'usb') {
    const device = text('device');
    if (!device) throw new Error('请填写 USB 相机设备，例如 0 或 /dev/video0');
    const source = {kind: 'usb', device: /^\d+$/.test(device) ? Number(device) : device};
    for (const key of ['width', 'height', 'fps']) {
      const value = num(key);
      if (Number.isInteger(value) && value > 0) source[key] = value;
    }
    if (text('fourcc')) source.fourcc = text('fourcc');
    const {kind: _kind, ...rest} = source;
    return {source, connection: {protocol: 'usb', ...rest}};
  }
  if (protocol === 'hik' || protocol === 'dahua') {
    const host = text('host');
    if (!host) throw new Error('请填写设备 IP 或域名');
    if (/[\s/]/.test(host) || /^rtsp:/i.test(host)) throw new Error('设备地址只填 IP 或域名，不要带 rtsp:// 或路径');
    const port = num('port');
    if (port !== null && (!Number.isInteger(port) || port <= 0 || port > 65535)) throw new Error('端口须是 1～65535 的整数');
    const channel = num('channel');
    if (channel !== null && (!Number.isInteger(channel) || channel <= 0)) throw new Error('通道号须是正整数');
    const portValue = port ?? 554;
    const channelValue = channel ?? 1;
    const stream = text('stream') === 'sub' ? 'sub' : 'main';
    const username = text('username') || 'admin';
    const credentials = text('credentials') || (protocol === 'hik' ? 'HIK_CAMERA' : 'DAHUA_CAMERA');
    if (!/^[A-Z][A-Z0-9_]*$/.test(credentials)) throw new Error('凭据前缀须是大写字母、数字和下划线，如 HIK_STATION40');
    const transport = text('transport') || 'tcp';
    const codec = text('codec') || 'h264';
    const decoder = text('decoder') || 'auto';
    const url = protocol === 'hik'
      ? `rtsp://{user}:{password}@${host}:${portValue}/Streaming/Channels/${channelValue}0${stream === 'sub' ? 2 : 1}`
      : `rtsp://{user}:{password}@${host}:${portValue}/cam/realmonitor?channel=${channelValue}&subtype=${stream === 'sub' ? 1 : 0}`;
    const cleaned = {protocol, host, port: portValue, channel: channelValue, stream, username,
      credentials, transport, codec, decoder};
    return {source: {kind: 'rtsp', url, credentials, transport, codec, decoder}, connection: cleaned};
  }
  const url = text('url');
  if (!url) throw new Error('请填写 RTSP 地址，例如 rtsp://{user}:{password}@192.168.1.20:554/…');
  if (!/^rtsp:\/\//i.test(url)) throw new Error('RTSP 地址必须以 rtsp:// 开头');
  const cleaned = {protocol: 'rtsp', url};
  const source = {kind: 'rtsp', url};
  for (const key of ['credentials', 'transport', 'decoder', 'codec']) {
    const value = text(key);
    if (value) { cleaned[key] = value; source[key] = value; }
  }
  if (text('username')) cleaned.username = text('username');
  if (/\{user\}|\{password\}/.test(url) && !cleaned.credentials) {
    throw new Error('地址含 {user}/{password} 占位时需要填写凭据前缀');
  }
  return {source, connection: cleaned};
}

// 兼容旧调用：只把 source 字段规整成与工位 source 一致的口径。
export function cleanSource(input) {
  const source = input || {};
  const kind = source.kind || 'rtsp';
  if (kind === 'file' || kind === 'mvs' || kind === 'usb') return buildSource({...source, protocol: kind}).source;
  const get = key => {
    const raw = source[key];
    return raw === undefined || raw === null ? '' : String(raw).trim();
  };
  const out = {kind};
  out.url = get('url');
  for (const key of ['credentials', 'transport', 'decoder', 'codec']) {
    const value = get(key);
    if (value) out[key] = value;
  }
  if (!out.url) throw new Error('请填写 RTSP 地址，例如 rtsp://{user}:{password}@192.168.1.20:554/…');
  return out;
}
