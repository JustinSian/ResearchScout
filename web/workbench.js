import { el, esc, openBox } from './common.js';
import { renderShared } from './coauthor.js';

const modal = el('modal'),
  content = el('content'),
  input = el('query');
const unique = () => crypto.randomUUID();
let uid = localStorage.getItem('rs_uid') || unique();
localStorage.setItem('rs_uid', uid);
let sid = sessionStorage.getItem('rs_sid') || unique();
sessionStorage.setItem('rs_sid', sid);
localStorage.removeItem('st_key');
let historyRows = [];
let credentials = {},
  status = {},
  page = 'home',
  controller,
  revision = 0,
  detailRevision = 0;
const fmt = (n) => Number(n || 0).toLocaleString('zh-CN');
const promptPair = '周玉民和冉丕鑫有哪些共著论文？';
const text = (v) => esc(v).replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
let errTimer;
function warn(message) {
  clearTimeout(errTimer);
  el('error').textContent = message;
  el('error').hidden = false;
  errTimer = setTimeout(() => (el('error').hidden = true), 6000);
}
function safe(fn) {
  return (...args) =>
    Promise.resolve()
      .then(() => fn(...args))
      .catch((e) => {
        if (e.name !== 'AbortError') warn(e.message || '请求失败，请稍后重试。');
      });
}
function historyKey() {
  return 'rs_hist_' + uid;
}
function entries() {
  return historyRows;
}
function loadHistory() {
  if (status.user_tokens || status.read_auth) return [];
  try {
    const raw = JSON.parse(sessionStorage.getItem(historyKey()) || '[]');
    // Legacy single-turn records did not store a session identifier.
    return raw
      .filter((r) => r?.meta && Array.isArray(r.cites))
      .map((r) => ({ ...r, sid: r.sid || unique(), id: r.id || unique() }));
  } catch {
    return [];
  }
}
function stash(row) {
  historyRows = [row, ...historyRows].slice(0, 30);
  if (status.user_tokens || status.read_auth) return;
  try {
    sessionStorage.setItem(historyKey(), JSON.stringify(historyRows));
  } catch {
    warn('存储空间不足，刷新页面后可能无法恢复本轮对话。');
  }
}
async function request(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    cache: 'no-store',
    headers: { ...credentials, ...options.headers },
  });
  if (res.ok) return res;
  const error = await res.json().catch(() => ({}));
  if (res.status === 401) {
    if (status.user_tokens || status.read_auth) {
      historyRows = [];
      reset('home');
    }
    access();
  }
  throw new Error(typeof error.detail === 'string' ? error.detail : '服务暂不可用，请稍后重试。');
}
async function get(path) {
  return (await request(path)).json();
}
function access() {
  openBox(
    '访问设置',
    '<p>本地演示无需填写。受保护的实例请使用服务端签发的用户令牌和只读密钥。凭据仅保留在当前页面内存中。</p><form id="login"><label>只读密钥<input autocomplete="off" type="password" name="key"></label><label>用户令牌<input autocomplete="off" type="password" name="token"></label><div class="stack"><button>连接</button><button type="button" id="logout">断开并清除本页历史</button></div></form>',
  );
  el('login').onsubmit = safe(async (e) => {
    const values = new FormData(e.target);
    reset('home');
    credentials = {};
    if (values.get('key')) credentials['X-API-Key'] = values.get('key');
    if (values.get('token')) credentials['X-User-Token'] = values.get('token');
    historyRows = [];
    sessionStorage.removeItem(historyKey());
    resetSession();
    modal.close();
    el('detail').replaceChildren();
    await init();
  });
  el('logout').onclick = () => {
    historyRows = [];
    sessionStorage.removeItem(historyKey());
    sessionStorage.removeItem('rs_sid');
    localStorage.removeItem('rs_uid');
    location.reload();
  };
}
el('auth').onclick = access;
el('modelOpen').onclick = safe(async () => {
  const revisionId = ++detailRevision;
  const current = await get('/model/status');
  if (revisionId !== detailRevision) return;
  openBox(
    '本机模型设置',
    '<p>当前使用 ' + esc(current.model) + '。更改会影响这台服务上的所有会话。</p>' +
      '<form id="modelForm" autocomplete="off">' +
      '<label>服务地址<input type="url" required name="base_url" maxlength="500" value="' + esc(current.base_url) + '"></label>' +
      '<label>模型名称<input name="model" required maxlength="150" value="' + esc(current.model) + '"></label>' +
      '<label>服务密钥<input name="api_key" type="password" autocomplete="new-password" placeholder="同一地址留空可沿用原密钥"></label>' +
      '<label>本机模型设置口令<input name="operator" required type="password" autocomplete="off"></label>' +
      '<p class="mini">口令保存在当前资料库旁的 model-access.key。试连会向填写的服务发送两次短请求，可能产生费用。保存后密钥写入本机密钥文件。</p>' +
      '<p role="status" id="modelMessage"></p><div class="stack"><button>测试连接和工具调用</button>' +
      '<button type="button" id="saveModel" disabled>保存并切换</button></div></form>',
  );
  const form = el('modelForm'), save = el('saveModel'), msg = el('modelMessage');
  let checked = false;
  const abort = new AbortController();
  modal.addEventListener('close', () => {
    abort.abort();
    form.reset();
    form.remove();
  }, { once: true });
  form.oninput = () => {
    checked = false;
    save.disabled = true;
    msg.textContent = '';
  };
  async function submit(commit) {
    if (!form.reportValidity() || (commit && !checked)) return;
    const values = new FormData(form);
    const payload = { model: values.get('model').trim(), base_url: values.get('base_url').trim() };
    if (values.get('api_key').trim()) payload.api_key = values.get('api_key').trim();
    if (!payload.model || !payload.base_url) return;
    const fields = [...form.querySelectorAll('button,input')];
    fields.forEach((n) => (n.disabled = true));
    msg.textContent = commit ? '正在保存…' : '正在核对连接与工具调用…';
    try {
      const res = await request(commit ? '/model/config' : '/model/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Model-Key': values.get('operator').trim() },
        signal: abort.signal,
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || '未能连接服务。');
      if (commit) {
        status = await get('/status');
        mode();
        form.reset();
        form.replaceChildren(msg);
        msg.textContent = '已切换至 ' + data.status.model + '，下次对话生效。';
      } else {
        checked = data.tool_calling === 'callable';
        msg.textContent = checked ? '连接成功，已验证工具调用。' : '服务可访问，但未验证工具调用。请核对模型能力。';
      }
    } catch (error) {
      msg.textContent = error.message;
    } finally {
      fields.forEach((n) => (n.disabled = false));
      save.disabled = !checked;
    }
  }
  form.onsubmit = () => submit(false);
  save.onclick = () => submit(true);
});
function resetSession() {
  sid = unique();
  sessionStorage.setItem('rs_sid', sid);
}
function mode() {
  el('state').textContent =
    (status.auto_expand ? '按需查 OpenAlex' : status.engine === 'llm' ? '模型已启用' : '本地检索') +
    '　' +
    (status.data?.published != null ? fmt(status.data.published) + ' 位可推荐专家' : fmt(status.data?.people) + ' 条作者记录') +
    ' · ' +
    fmt(status.data?.works) +
    ' 篇论文';
  const minimum = status.data?.min_signed_papers;
  el('state').title = '共 ' + fmt(status.data?.people) + ' 条作者记录，含仅有署名的合作者。' +
    (minimum ? '每位已发布专家至少有 ' + fmt(minimum) + ' 篇库内署名论文。' : '');
}
function reset(view) {
  leaveChat();
  controller?.abort();
  controller = null;
  el('prefs').disabled = false;
  el('stop').hidden = true;
  el('send').hidden = false;
  modal.close();
  el('detail').replaceChildren();
  revision++;
  detailRevision++;
  window.scrollTo(0, 0);
  page = view;
  document.querySelectorAll('nav button').forEach((b) => b.classList.toggle('on', b.dataset.page === view));
  el('welcome').hidden = true;
  el('shared').hidden = true;
  el('fresh').hidden = view !== 'home';
  el('composer').hidden = view === 'pairs';
  el('composer').classList.add('compact');
  el('send').textContent = view === 'home' ? '提问' : '搜索';
  input.placeholder =
    {
      home: '继续追问，或输入新问题',
      people: '输入学者姓名、机构或研究主题',
      works: '输入论文标题或研究主题',
    }[view] || '';
  content.replaceChildren();
  mode();
}
const questionButton = (title, q, svg) =>
  '<button class="example" data-ask="' +
  esc(q) +
  '"><i><svg viewBox="0 0 24 24" width="22" height="22" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="none" aria-hidden="true">' +
  svg +
  '</svg></i><span><strong>' +
  esc(title) +
  '</strong><small>' +
  esc(q) +
  '</small></span><span>›</span></button>';
async function home() {
  reset('home');
  input.value = '';
  const rows = sessionRows();
  if (rows.length) return restoreChat(rows);
  input.placeholder = '输入研究方向、人名或论文标题';
  el('welcome').hidden = false;
  el('composer').classList.remove('compact');
  el('fresh').hidden = !entries().length;
  const mine = revision;
  const sample = status.data?.demo_db;
  content.innerHTML =
    '<section class="home"><div class="sheet examples"><h2>试试这些问题</h2>' +
    questionButton(
      '按研究方向找学者',
      sample ? '找研究慢阻肺的专家' : '给我推荐几位专家',
      '<circle cx="9" cy="7" r="4"/><path d="M2 20v-2c0-6 12-6 13-2"/><circle cx="17" cy="15" r="4"/><path d="m20 18 3 3"/>',
    ) +
    questionButton(
      sample ? '追踪论文引用' : '阅读学者画像',
      sample ? '论文 8030 引用了哪些论文？' : '介绍一下钟南山',
      '<path d="M5 2h9l5 5v15H5z M14 2v6h5M9 12h6M9 16h5"/>',
    ) +
    questionButton(
      '核对合作关系',
      sample ? promptPair : '钟南山有哪些合作者？',
      '<circle cx="12" cy="5" r="3"/><circle cx="5" cy="18" r="3"/><circle cx="19" cy="18" r="3"/><path d="M6 15l5-7m2 0 5 7M8 18h8"/>',
    ) +
    '</div><div id="spot" class="spot"><h2>合作网络</h2><p>正在核对库内署名…</p></div></section>';
  const seed = status.data?.demo_db ? 527 : (await get('/experts?sort=collab&limit=1')).items[0]?.pid;
  if (mine !== revision) return;
  if (!seed) {
    el('spot').innerHTML = '<h2>当前资料库暂无学者</h2><p>请检查数据源或加载演示库。</p>';
    return;
  }
  const p = await get('/people/' + seed);
  if (mine !== revision) return;
  if (!sample) {
    const examples = document.querySelectorAll('.example');
    const name = p.name_zh || p.name;
    for (const [i, q] of [
      [1, '介绍一下' + name],
      [2, name + '有哪些合作者？'],
    ]) {
      examples[i].dataset.ask = q;
      examples[i].querySelector('small').textContent = q;
    }
  }
  const nodes = p.collaborators.slice(0, 5);
  const coords = [
    [83, 51],
    [390, 47],
    [104, 181],
    [369, 178],
    [465, 114],
  ];
  const label = (p) => esc(p.name_zh || p.name.split(' ').at(-1).slice(0, 13));
  const viz =
    '<svg viewBox="0 0 520 230" role="img" aria-label="与' +
    label(p) +
    '共著的学者"><g fill="none" stroke="#67bca7" opacity=".16"><circle cx="244" cy="112" r="74"/><circle cx="244" cy="112" r="100"/><ellipse cx="244" cy="112" rx="222" ry="86" stroke-dasharray="4 7"/></g>' +
    nodes
      .map((o, i) => {
        const [x, y] = coords[i];
        return (
          '<path d="M244 112 Q' +
          (244 + x) / 2 +
          ' ' +
          (y > 112 ? y - 6 : y + 4) +
          ' ' +
          x +
          ' ' +
          y +
          '" fill="none" stroke="#78cbbe" opacity=".72" stroke-width="' +
          (1 + (o.weight / nodes[0].weight) * 2) +
          '"/>'
        );
      })
      .join('') +
    nodes
      .map((o, i) => {
        const [x, y] = coords[i];
        return (
          '<g transform="translate(' +
          x +
          ' ' +
          y +
          ')" style="cursor:pointer" data-pair="' +
          seed +
          ',' +
          o.pid +
          '"><title>' +
          label(o) +
          ' · 共著 ' +
          o.weight +
          ' 篇</title><circle r="15" fill="#24586b" stroke="#88d1c6"/><circle r="6" fill="#91e0cd"/><text y="' +
          (i < 2 ? -23 : 34) +
          '" fill="white" font-size="15" text-anchor="middle">' +
          label(o) +
          '</text></g>'
        );
      })
      .join('') +
    '<circle cx="244" cy="112" r="46" fill="#77d4bf" opacity=".13"/><circle cx="244" cy="112" r="36" fill="#a2e6d5"/><text x="244" y="117" font-size="15" font-weight="bold" text-anchor="middle" fill="#143950">' +
    label(p) +
    '</text></svg>';
  el('spot').innerHTML =
    '<h2>探索合作网络</h2><p>从' +
    label(p) +
    '出发，查看与合作者共同发表的论文。</p>' +
    viz +
    '<button data-person="' +
    seed +
    '">查看学者与合作者</button>';
}
function row(id, title, desc = '', type = 'person', suffix = '查看') {
  return (
    '<button class="source" data-' +
    type +
    '="' +
    Number(id) +
    '"><span><b>' +
    esc(title) +
    '</b><small>' +
    esc(desc) +
    '</small></span><span>' +
    esc(suffix) +
    ' ›</span></button>'
  );
}
function personRow(p) {
  return row(
    p.pid || p.id,
    (p.name_zh ? p.name_zh + '　' : '') + p.name,
    (p.inst_zh || p.last_inst || p.inst || '机构未收录') +
      '　作品记录 ' +
      fmt(p.works_count ?? p.works) +
      ' 篇　被引 ' +
      fmt(p.cited_by_count ?? p.cites),
    'person',
    '画像',
  );
}
function paperRow(w) {
  const id = w.ref_wid || w.wid || w.id;
  return id
    ? row(
        id,
        w.title,
        [w.year, w.venue, w.in_corpus_cites == null ? '' : '库内被引 ' + w.in_corpus_cites + ' 次']
          .filter(Boolean)
          .join('　'),
        'wid',
        '论文',
      )
    : '<p>库外记录 ' + esc(w.ref_openalex) + '</p>';
}
function waiting() {
  content.innerHTML = '<p role="status">正在查询资料库…</p>';
}
async function profile(id) {
  const m = ++detailRevision;
  const p = await get('/people/' + Number(id));
  if (m !== detailRevision) return;
  const author = /^(?:https:\/\/openalex\.org\/)?(A\d{1,19})$/.exec(p.openalex_id || '');
  const imported = p.source === 'auto_expand';
  const source = author
    ? '<a rel="noopener noreferrer" href="https://openalex.org/' + author[1] + '" target="_blank">核对 OpenAlex 作者记录 ↗</a>'
    : '';
  openBox(
    '学者画像',
    '<h3>' +
      esc(p.name_zh || p.name) +
      '</h3><span class="mini">' +
      (p.name_zh ? esc(p.name) + '　' : '') +
      '编号 ' +
      p.pid +
      '</span><p>' +
      esc(p.inst_zh || p.last_inst || '机构未收录') +
      '</p><p class="hint">' +
      (imported ? '自动补充 · ' : '') +
      '库内关联 ' + fmt(p.local_works_count) +
      (imported ? ' 篇　这些作品合计被引 ' : ' 篇　来源总被引 ') +
      fmt(imported ? p.local_works_cites : p.cited_by_count) +
      ' 次</p>' +
      (p.status === 'published' ? '' : '<p class="hint">作者身份尚未核实，请留意同名记录。</p>') +
      source + '<div class="stack">' +
      (p.topics_zh || [])
        .slice(0, 5)
        .map((t) => '<button data-ask="' + esc('找研究' + t + '的专家') + '">' + esc(t) + '</button>')
        .join('') +
      '</div><h3>主要合作者</h3>' +
      p.collaborators
        .map(
          (o) =>
            '<button class="source" data-pair="' +
            p.pid +
            ',' +
            o.pid +
            '"><span>' +
            esc(o.name_zh || o.name) +
            (o.name_zh ? '　' + esc(o.name) : '') +
            '</span><span>' +
            o.weight +
            ' 篇 ›</span></button>',
        )
        .join('') +
      '<h3>代表论文</h3>' +
      p.works.map(paperRow).join(''),
  );
}
async function paper(id) {
  const m = ++detailRevision;
  const url = '/work/' + Number(id);
  const [info, refs, by] = await Promise.all([get(url), get(url + '/citations'), get(url + '/cited-by')]);
  if (m !== detailRevision) return;
  const w = info.work;
  const link = /^https:\/\/doi\.org\//i.test(w.doi || '')
    ? w.doi
    : /^W\d+$/.test(w.openalex_id)
      ? 'https://openalex.org/' + w.openalex_id
      : '';
  const authors = info.authors
    .map((p) => '<button data-person="' + p.pid + '">' + esc(p.name_zh || p.name) + '</button>')
    .join('');
  openBox(
    '论文与署名',
    '<span class="mini">' +
      esc(w.year) +
      '　' +
      esc(w.venue) +
      '　#' +
      w.wid +
      '</span><h3>' +
      esc(w.title) +
      '</h3><p>库内作者</p><div class="stack">' +
      (authors || '暂无可核对署名') +
      '</div><p class="hint">库内引用 ' +
      info.refs_in_corpus +
      ' 篇，库内被引 ' +
      info.cited_by_in_corpus +
      ' 次。完整作者和引用请以来源页为准。</p>' +
      (link
        ? '<a rel="noopener noreferrer" href="' + esc(link) + '" target="_blank">打开论文来源 ↗</a>'
        : '') +
      '<h3>参考文献 · ' +
      refs.total +
      '</h3>' +
      refs.items.map(paperRow).join('') +
      '<h3>引用这篇论文的作品 · ' +
      by.total +
      '</h3>' +
      by.items.map(paperRow).join('') +
      '<small>每组最多展示 20 条记录</small>',
  );
}
function pairForm() {
  reset('pairs');
  content.innerHTML =
    '<section class="sheet reply"><h2>查看两位学者的共著</h2><form class="pairform" id="two"><label>第一位学者<input required name="a" maxlength="100" placeholder="周玉民"></label><label>第二位学者<input required name="b" maxlength="100" placeholder="冉丕鑫"></label><button class="primary">查找共著</button></form><div class="stack" id="pairExamples"></div><div id="candidates"></div></section>';
  if (status.data?.demo_db)
    el('pairExamples').innerHTML =
      '<button data-pair="36171,36177">周玉民与冉丕鑫</button><button data-pair="493,527">关伟杰与钟南山</button>';
  el('two').onsubmit = safe(async (e) => {
    const mine = ++revision,
      values = new FormData(e.target),
      box = el('candidates');
    const names = [values.get('a').trim(), values.get('b').trim()];
    if (names.some((n) => !n)) throw new Error('请输入两位学者的姓名。');
    el('shared').hidden = true;
    box.textContent = '正在查找作者…';
    const candidates = await Promise.all(
      names.map(async (n) => {
        const { items } = await get('/people?min_works=0&q=' + encodeURIComponent(n));
        const exact = items.filter((p) =>
          [p.name, p.name_zh].some((t) => t?.toLowerCase() === n.toLowerCase()),
        );
        return exact.length ? exact : items;
      }),
    );
    if (mine !== revision) return;
    if (candidates.some((list) => !list.length)) {
      box.textContent = '未找到匹配作者，请核对姓名或尝试英文全名。';
      return;
    }
    if (candidates.every((l) => l.length === 1)) return pairView(candidates[0][0].pid, candidates[1][0].pid);
    box.innerHTML =
      '<p>找到多条候选记录，请按英文名和机构选择。</p><div class="stack">' +
      candidates
        .map(
          (list, i) =>
            '<select aria-label="第' +
            (i + 1) +
            '位候选学者" id="cand' +
            i +
            '">' +
            list
              .map(
                (p) =>
                  '<option value="' + p.pid + '">' + esc(p.name) + ' · ' + esc(p.last_inst) + '</option>',
              )
              .join('') +
            '</select>',
        )
        .join('') +
      '<button id="confirm">确认选择</button></div>';
    el('confirm').onclick = safe(() => pairView(+el('cand0').value, +el('cand1').value));
  });
}
async function pairView(a, b, keep = false, sourceRevision) {
  if (+a === +b) throw new Error('请选择两位不同的学者。');
  if (!keep) pairForm();
  const mine = revision,
    base = '/collaboration?a=' + Number(a) + '&b=' + Number(b) + '&limit=200';
  const data = await get(base);
  if (mine !== revision || (keep && sourceRevision !== evidenceRevision)) return;
  if (!data.total) {
    if (keep) throw new Error('共著数据已变更');
    const graph = await get('/graph/path?a=' + a + '&b=' + b);
    if (mine !== revision || (keep && sourceRevision !== evidenceRevision)) return;
    el('candidates').textContent =
      '本库未找到直接共著记录。' +
      (graph.people.length ? '可查到的合作路径为 ' + graph.people.map((p) => p.name).join(' → ') : '');
    return;
  }
  while (data.works.length < data.total) {
    const next = await get(base + '&offset=' + data.works.length);
    if (mine !== revision || (keep && sourceRevision !== evidenceRevision)) return;
    if (!next.works.length) throw new Error('数据已变化，请重新查询。');
    Object.assign(data.people, next.people);
    data.works.push(...next.works);
  }
  if (!keep) {
    for (const [i, id] of [a, b].entries()) {
      const p = data.people[id];
      el('two').elements[i].value = p.name_zh || p.name;
    }
    el('candidates').replaceChildren();
  }
  renderShared(data);
}
async function browse(kind, q = '', sort = '', offset = 0) {
  reset(kind);
  input.value = q;
  waiting();
  const mine = revision,
    people = kind === 'people';
  let response;
  const params = new URLSearchParams({
    q,
    kind,
    mode: status.data?.vectors ? 'hybrid' : 'bm25',
    limit: q ? 40 : 16,
    sort: sort || 'relevance',
  });
  if (q) {
    response = await get('/search?' + params);
  } else if (people) {
    response = await get('/experts?limit=16&offset=' + offset + '&sort=' + (sort || 'cites'));
  } else {
    response = await get('/citations/top?limit=24&sort=' + (sort || 'count'));
  }
  if (mine !== revision) return;
  const rows = response.items || [];
  let options = people
    ? q
      ? { relevance: '相关度', cites: '被引次数', works: '作品数' }
      : { cites: '被引次数', works: '作品数', collab: '合作人数' }
    : q
      ? {}
      : { count: '库内被引', pagerank: '引用影响力', pagerank_recent: '近期影响力' };
  const select = Object.keys(options).length
    ? '<select id="sort" class="order" aria-label="排序">' +
      Object.entries(options)
        .map(
          ([k, v]) => '<option value="' + k + '" ' + (k === sort ? 'selected' : '') + '>' + v + '</option>',
        )
        .join('') +
      '</select>'
    : '';
  const shortcuts = (status.data?.demo_db ? ['慢阻肺', '哮喘', '肺癌', '免疫学'] : [])
    .map((t) => '<button data-search="' + t + '">' + t + '</button>')
    .join('');
  content.innerHTML =
    '<div class="spread"><h2>' +
    (q ? '检索结果' : people ? '学者目录' : '高影响力论文') +
    '<span class="total">' +
    (q && response.mode === 'hybrid' ? '关键词与向量融合 · ' : q && response.mode === 'dense' ? '语义相近 · ' : '') +
    (q ? '显示 ' + rows.length + ' 条' : people ? fmt(response.total) + ' 位' : '前 ' + rows.length + ' 篇') +
    '</span></h2>' +
    select +
    '</div><div class="stack">' +
    shortcuts +
    (q ? '<button data-search="">清除检索</button>' : '') +
    '</div><section class="collection"><div class="sheet">' +
    (rows.length
      ? rows.map(people ? personRow : paperRow).join('')
      : '<div class="empty">未找到结果。请尝试更短的关键词、英文主题或完整姓名。</div>') +
    '</div></section>';
  if (el('sort')) el('sort').onchange = safe(() => browse(kind, q, el('sort').value));
  if (!q && people)
    content.insertAdjacentHTML(
      'beforeend',
      '<div class="stack">' +
        (offset > 0 ? '<button data-offset="' + (offset - 16) + '">上一页</button>' : '') +
        (offset + rows.length < response.total
          ? '<button data-offset="' + (offset + 16) + '">下一页</button>'
          : '') +
        '</div>',
    );
}
function sourceLink(c) {
  if (c.kind === 'web')
    return /^https?:\/\//i.test(c.url || '')
      ? '<a class="source" rel="noopener noreferrer" target="_blank" href="' +
          esc(c.url) +
          '">' +
          esc(c.label) +
          ' ↗</a>'
      : '';
  const person = c.kind === 'person';
  return row(
    c.id,
    c.label,
    person ? c.inst || '' : [c.year, c.venue, '#' + c.id].filter(Boolean).join('　'),
    person ? 'person' : 'wid',
    person ? '学者' : '论文',
  );
}
const compactScreen = matchMedia('(max-width: 900px)');
const wrap = document.querySelector('.wrap');
const panel = el('evidence');
let activeSource,
  evidenceRevision = 0;
let turns = [];
function sessionRows() {
  return entries()
    .filter((row) => row.sid === sid)
    .reverse();
}
function leaveChat() {
  document.body.classList.remove('talking');
  wrap.classList.remove('with-sources', 'reading');
  panel.hidden = true;
  content.removeAttribute('role');
  content.removeAttribute('aria-label');
  el('chatHead').hidden = true;
  el('composer').querySelector('.statusline').append(el('fresh'));
  wrap.insertBefore(el('shared'), wrap.querySelector('footer'));
  el('sourceList').replaceChildren();
  el('sourceQuestion').textContent = '';
  el('threadTitle').textContent = '';
  turns = [];
  activeSource = null;
  evidenceRevision++;
}
function setReading(open) {
  wrap.classList.toggle('reading', open);
  el('closeEvidence').textContent = open ? '← 返回对话' : '展开';
  el('closeEvidence').setAttribute('aria-expanded', String(open));
  if (open) el('closeEvidence').focus({ preventScroll: true });
  else if (activeSource)
    content.querySelector('[data-sources="' + activeSource.id + '"]')?.focus({ preventScroll: true });
}
el('closeEvidence').onclick = () => setReading(!wrap.classList.contains('reading'));
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !modal.open && wrap.classList.contains('reading')) setReading(false);
});
function startChat(rows, title) {
  document.body.classList.add('talking');
  el('chatHead').hidden = false;
  el('chatHead').append(el('fresh'));
  el('fresh').hidden = false;
  el('send').textContent = '发送';
  el('threadTitle').textContent = rows[0]?.title || rows[0]?.q || title;
  content.setAttribute('role', 'log');
  content.setAttribute('aria-label', '当前对话');
  el('sourceScroll').append(el('shared'));
  turns = rows;
  for (const item of rows) content.append(bubble(item));
  updateCounter();
}
function updateCounter() {
  el('turnCount').textContent = turns.length + ' 轮';
  el('export').disabled = !turns.length;
}
function scrollTurn(node) {
  if (!node) return;
  const y = node.getBoundingClientRect().top - content.getBoundingClientRect().top + content.scrollTop;
  content.scrollTop = Math.max(0, y - 18);
}
async function selectEvidence(item, fromUser = false) {
  const mine = ++evidenceRevision;
  activeSource = item;
  const relation = item.meta.relation?.shared;
  const available = Boolean(relation || item.cites.length);
  panel.hidden = !available;
  wrap.classList.toggle('with-sources', available);
  el('shared').hidden = true;
  content
    .querySelectorAll('[data-sources]')
    .forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.sources === item.id)));
  if (!available) return;
  el('sourceHeading').textContent = relation ? '共著记录' : '回答来源 · ' + item.cites.length;
  el('sourceQuestion').textContent = item.q;
  el('sourceScroll').scrollTop = 0;
  el('sourceList').innerHTML = relation
    ? '<p role="status">正在核对共同论文…</p>'
    : item.cites.map(sourceLink).join('');
  if (fromUser && compactScreen.matches) setReading(true);
  if (relation) {
    try {
      await pairView(item.meta.relation.a, item.meta.relation.b, true, mine);
      if (mine === evidenceRevision) el('sourceList').replaceChildren();
    } catch (e) {
      if (mine === evidenceRevision)
        el('sourceList').innerHTML =
          '<p>暂时无法加载完整图谱，以下为本轮返回的来源。</p>' + item.cites.map(sourceLink).join('');
    }
  }
}
function answerHtml(answer) {
  // Preserve all evidence in the transcript. Only emit our own markup.
  const parts = [];
  let list = '';
  for (const raw of answer.split('\n')) {
    const line = raw.trim();
    const marker = line.match(/^(?:(\d{1,3})[.、]|[-•*])\s+(.+)$/);
    const next = marker ? (marker[1] ? 'ol' : 'ul') : '';
    if (list && next !== list) parts.push('</' + list + '>');
    if (next && list !== next) parts.push('<' + next + '>');
    list = next;
    if (marker) {
      const value = marker[1] ? ' value="' + Number(marker[1]) + '"' : '';
      parts.push('<li' + value + '>' + text(marker[2]) + '</li>');
    } else if (line) {
      const heading = line.match(/^#{1,4}\s+(.+)$|^\*\*([^*]+)\*\*$/);
      parts.push(heading ? '<h3>' + text(heading[1] || heading[2]) + '</h3>' : '<p>' + text(line) + '</p>');
    }
  }
  if (list) parts.push('</' + list + '>');
  return parts.join('');
}
function importNote(report) {
  if (!report?.notice) return '';
  const added = report.added_people || report.added_works;
  const result = added
    ? 'OpenAlex 新增 ' + fmt(report.added_works) + ' 篇论文、' + fmt(report.added_people) + ' 条作者记录'
    : report.attempted && !report.reason ? '已查询 OpenAlex' : '';
  const receipt = result ? '<strong>' + esc(result) + (report.answered_after_retry ? '，已重新检索' : '') + '</strong>' : '';
  const term = report.kind === 'topic' && report.search_term && report.search_term !== report.topic
    ? '<span>检索词 · ' + esc(report.search_term) + '</span>' : '';
  return '<div class="import-note">' + esc(report.notice) + receipt + term + '</div>';
}
function bubble(item) {
  const { q, answer, meta, cites, refs } = item;
  const node = document.createElement('section');
  node.className = 'turn';
  node.dataset.turn = item.id;
  const icon = '<img class="scout-mark" src="/ui/mark.svg" width="24" height="24" alt="">';
  const prompt = '<div class="ask-bubble"><span class="sr">你提问</span>' + esc(q) + '</div>';
  const brand = '<div class="speaker">' + icon + 'ResearchScout</div>';
  if (!meta) {
    node.innerHTML =
      prompt + brand + '<div class="response" role="status"><div class="import-note" hidden></div><p id="progress">正在连接…</p></div>';
    return node;
  }
  const shared = meta.relation?.shared;
  const scope = meta.context_label
    ? '<span class="scope">正在查看 · ' + esc(meta.context_label) + '</span>'
    : '';
  const openSources =
    shared || cites.length
      ? '<button type="button" class="reference" data-sources="' +
        esc(item.id) +
        '" aria-controls="evidence">' +
        '<svg viewBox="0 0 20 20" width="16" height="16" stroke="currentColor" stroke-width="1.5" fill="none" stroke-linejoin="round"><path d="M3 3h4q3 0 3 3v11q0-3-3-3H3zM17 3h-4q-3 0-3 3v11q0-3 3-3h4z"/></svg>' +
        (shared ? '共著论文 · ' + shared : '核对来源 · ' + cites.length) +
        ' <span>›</span></button>'
      : '';
  const chips = (refs || [])
    .slice(0, meta.expansion && meta.finish_reason === 'clarify' ? 5 : 3)
    .map((r) => '<button data-ask="' + esc(r.query) + '">' + esc(r.label) + '</button>')
    .join('');
  const engine = meta.cached ? '缓存结果' : meta.expansion?.attempted ? 'OpenAlex 检索' : meta.engine === 'llm' ? '模型问答' : '本地检索';
  const usage =
    '<details class="run-info"><summary>' +
    engine +
    (meta.policy_term ? ' · 词表扩展 ' + esc(meta.policy_term) : '') +
    (meta.episode_reused ? ' · 已复核历史候选' : '') +
    ' · ' +
    (Number(meta.ms || 0) / 1000).toFixed(2) +
    ' 秒</summary>' +
    '<p>' +
    Number(meta.tools || 0) +
    ' 次工具调用　估算费用 $' +
    Number(meta.cost_usd || 0).toFixed(5) +
    '</p></details>';
  node.innerHTML =
    prompt +
    '<div class="byline">' +
    brand +
    scope +
    '</div><div class="response">' + importNote(meta.expansion) + '<div class="answer">' +
    answerHtml(answer) +
    '</div>' +
    (meta.degraded ? '<p class="mini">' + esc(meta.degraded) + '</p>' : '') +
    '<div class="answer-actions">' +
    openSources +
    usage +
    '</div>' +
    (chips ? '<div class="stack suggestions">' + chips + '</div>' : '') +
    '</div>';
  return node;
}
async function restoreChat(rows) {
  startChat(rows);
  scrollTurn(content.lastElementChild);
  const latest = rows.at(-1);
  await selectEvidence(latest);
}
el('export').onclick = () => {
  const data = turns
    .map(({ q, answer, cites }) =>
      [
        '你  ' + q,
        'ResearchScout  ' + answer,
        ...cites.map((c) => c.label + ' ' + (c.url || '(#' + c.id + ')')),
      ].join('\n\n'),
    )
    .join('\n\n────────\n\n');
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([data], { type: 'text/plain;charset=utf-8' }));
  link.download = 'ResearchScout-对话.txt';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};
async function ask(q) {
  if (!q || controller) return;
  if (!document.body.classList.contains('talking')) {
    reset('home');
    startChat(sessionRows(), q);
  }
  modal.close();
  wrap.classList.remove('reading');
  input.value = '';
  const mine = revision,
    active = (controller = new AbortController());
  el('prefs').disabled = true;
  el('send').hidden = true;
  el('stop').hidden = false;
  const id = unique(),
    pendingNode = bubble({ id, q });
  content.append(pendingNode);
  scrollTurn(pendingNode);
  try {
    const res = await request('/chat', {
      method: 'POST',
      headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json' },
      body: JSON.stringify({ q, sid, uid: credentials['X-User-Token'] ? '' : uid }),
      signal: active.signal,
    });
    const reader = res.body.getReader(),
      decoder = new TextDecoder();
    let pending = '',
      cites = [],
      refs = [],
      expansion = null,
      meta = null;
    const labels = {
      find_expert: '检索学者',
      profile: '查看画像',
      research_area: '分析研究方向',
      works: '匹配论文',
      citations: '核对引用',
      collaborators: '查找合作者',
      relation: '核对共著',
      compare: '对比学者',
      remember: '更新记忆',
    };
    while (true) {
      const { value, done } = await reader.read();
      if (done || mine !== revision) break;
      pending += decoder.decode(value, { stream: true });
      const frames = pending.split(/\r?\n\r?\n/);
      pending = frames.pop();
      for (const frame of frames) {
        const [type, line] = frame.split(/\r?\n/);
        if (!line?.startsWith('data: ')) continue;
        const data = JSON.parse(line.slice(6));
        switch (type.slice(7)) {
          case 'think':
            el('progress').textContent = data.t;
            break;
          case 'local_miss': {
            const note = pendingNode.querySelector('.import-note');
            note.hidden = false;
            note.textContent = data.message;
            el('progress').textContent = '准备核对外部学术记录…';
            break;
          }
          case 'expanding':
            el('progress').textContent = data.message + '…';
            break;
          case 'expansion':
            expansion = data;
            break;
          case 'step':
            el('progress').textContent =
              (labels[data.tool] || '正在查询') + (data.count == null ? '…' : ' · ' + data.count + ' 条');
            break;
          case 'citations':
            cites = data.items || [];
            refs = data.refinements || [];
            break;
          case 'done':
            meta = data;
            break;
        }
      }
    }
    if (mine !== revision) return;
    if (!meta || meta.finish_reason === 'error') throw new Error('查询中断，请稍后重试。');
    if (expansion) meta.expansion = expansion;
    if (expansion?.ok) {
      get('/status').then((latest) => {
        if (latest.data && status.data) {
          status.data = latest.data;
          mode();
        }
      }).catch(() => {});
    }
    const item = {
      sid,
      id,
      title: el('threadTitle').textContent,
      q,
      answer: meta.answer,
      meta,
      cites: meta.refused ? [] : cites,
      refs,
    };
    const node = bubble(item);
    const follow = content.scrollHeight - content.scrollTop - content.clientHeight < 100;
    pendingNode.replaceWith(node);
    turns.push(item);
    if (turns.length > 30) {
      turns.shift();
      content.firstElementChild.remove();
    }
    stash(item);
    updateCounter();
    if (!wrap.classList.contains('reading')) void selectEvidence(item);
    if (follow) scrollTurn(node);
  } catch (e) {
    if (mine !== revision) return;
    if (!input.value) input.value = q;
    const notice = el('progress');
    if (notice) {
      notice.removeAttribute('id');
      notice.textContent = e.name === 'AbortError' ? '已停止查询。' : e.message;
    }
  } finally {
    if (controller === active) {
      controller = null;
      el('prefs').disabled = false;
      el('send').hidden = false;
      el('stop').hidden = true;
    }
  }
}
document.addEventListener('submit', (e) => e.preventDefault(), true);
el('ask').onsubmit = safe(() => {
  const q = input.value.trim();
  if (!q) return;
  if (page !== 'home' && q.length > 500) throw new Error('关键词请控制在 500 字以内。');
  if (page === 'home') return ask(q);
  return browse(page, q);
});
el('fresh').onclick = safe(() => {
  resetSession();
  return home();
});
el('stop').onclick = () => controller?.abort();
function sessions() {
  const grouped = new Map();
  for (const r of entries()) {
    if (!grouped.has(r.sid)) grouped.set(r.sid, { ...r, count: 0 });
    grouped.get(r.sid).count++;
  }
  return [...grouped.values()];
}
el('past').onclick = () => {
  const records = sessions();
  openBox(
    '历史对话',
    '<p class="mini">当前' +
      (status.user_tokens || status.read_auth ? '页面' : '标签页') +
      '保留最近 30 轮，选择会话可以继续提问。30 分钟未活动后，请重新指明查询对象。</p>' +
      (records
        .map(
          (r, i) =>
            '<button class="source history-item" data-history="' +
            i +
            '"><span><b>' +
            esc(r.title || r.q) +
            '</b>' +
            '<small>' +
            esc(r.q) +
            '</small></span><span>' +
            (r.sid === sid ? '当前 · ' : '') +
            r.count +
            ' 轮 ›</span></button>',
        )
        .join('') || '<p>还没有提问记录。</p>') +
      '<div class="stack"><button id="startNew">＋ 新会话</button><button id="clearPast">清空本页历史并新建会话</button></div>',
  );
  el('startNew').onclick = () => el('fresh').click();
  el('clearPast').onclick = safe(() => {
    historyRows = [];
    sessionStorage.removeItem(historyKey());
    resetSession();
    return home();
  });
};
el('prefs').onclick = safe(async () => {
  const mine = ++detailRevision;
  const facts = await get('/memory/facts?uid=' + encodeURIComponent(credentials['X-User-Token'] ? '' : uid));
  if (mine !== detailRevision) return;
  const keys = {
    topic: '研究方向',
    field: '研究领域',
    country: '国家',
    org: '机构',
    role: '角色',
    constraint: '限制',
    preference: '偏好',
  };
  openBox(
    '我的记忆',
    '<p>没有指定主题时，助手会参考你的研究方向。新会话会保留这些偏好。</p>' +
      (facts.items
        .map((f) => '<p class="hint">' + esc(keys[f.key] || f.key) + '　' + esc(f.value) + '</p>')
        .join('') || '<p class="hint">暂无生效的偏好。</p>') +
      '<form id="setTopic"><label>研究方向<input name="topic" required minlength="2" maxlength="20" placeholder="例如 哮喘"></label><div class="stack"><button>记住方向</button>' +
      (facts.items.some((f) => ['topic', 'field'].includes(f.key))
        ? '<button type="button" id="forget">停用研究方向和领域</button>'
        : '') +
      '</div></form><p class="mini">停用后将开启新会话，服务端仍保留历史版本。请勿输入敏感信息。</p>',
  );
  el('setTopic').onsubmit = safe((e) => {
    const topic = new FormData(e.target).get('topic').trim();
    if (topic.length < 2) return;
    modal.close();
    return ask('请记住我的研究方向是' + topic);
  });
  if (el('forget'))
    el('forget').onclick = safe(() => {
      modal.close();
      resetSession();
      return ask('停用我的研究方向和领域');
    });
});
document.addEventListener(
  'click',
  safe((e) => {
    const button = e.target.closest(
      '[data-page],[data-person],[data-wid],[data-ask],[data-pair],[data-search],[data-offset],[data-history],[data-sources]',
    );
    if (!button) return;
    const t = button.dataset;
    if (!status.engine) {
      return init();
    }
    if (t.page === 'home') return home();
    if (t.page === 'pairs') return pairForm();
    if (t.page) return browse(t.page);
    if (t.person) return profile(t.person);
    if (t.wid) return paper(t.wid);
    if (t.ask) return ask(t.ask);
    if (t.pair) return pairView(...t.pair.split(',').map(Number));
    if ('search' in t) return browse(page, t.search);
    if (t.offset) return browse(page, '', el('sort')?.value, +t.offset);
    if ('sources' in t) {
      const row = turns.find((r) => r.id === t.sources);
      if (row) return selectEvidence(row, true);
    }
    if ('history' in t) {
      const record = sessions()[+t.history];
      if (record) {
        sid = record.sid;
        sessionStorage.setItem('rs_sid', sid);
        return home();
      }
    }
  }),
);
async function init() {
  el('advanced').hidden = true;
  status = await get('/status');
  el('modelOpen').hidden = !status.model_panel;
  if (status.user_tokens && !credentials['X-User-Token']) return access();
  el('source').textContent =
    (status.data?.demo_db ? 'OpenAlex 演示样本' : '当前资料库') + ' · 结果仅覆盖已收录的记录';
  el('advanced').hidden = status.public || status.user_tokens || status.read_auth;
  historyRows = loadHistory();
  await home();
}
safe(init)();
