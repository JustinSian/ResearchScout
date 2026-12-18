import { el, esc, openBox } from './common.js';
const name = (id) => esc(d.people[id].name_zh || d.people[id].name),
  meta = (id) => esc(d.people[id].name);
let d, pair, works, others, year, third, topic;
const topics = [
  ['全部主题', () => true],
  ['慢阻肺', (w) => /COPD|chronic obstructive pulmonary disease/i.test(w.title)],
  ['新冠', (w) => /covid|sars-cov-2/i.test(w.title)],
];
export function renderShared(data) {
  d = data;
  pair = [data.a, data.b];
  works = data.works;
  let [a, b] = pair;
  year = third = topic = 0;
  el('order').value = 'new';
  const counts = {};
  works.forEach((w) =>
    w.authors.filter((i) => !pair.includes(i)).forEach((i) => (counts[i] = (counts[i] || 0) + 1)),
  );
  others = Object.entries(counts)
    .map(([k, v]) => [+k, v])
    .sort((m, n) => n[1] - m[1] || m[0] - n[0])
    .slice(0, 4);

  el('heading').innerHTML = name(a) + '与' + name(b) + '共著 ' + works.length + ' 篇论文';
  const years = works.map((w) => w.year).filter(Boolean);
  const desc = years.length ? '论文发表于 ' + Math.min(...years) + ' 至 ' + Math.max(...years) + ' 年。' : '';
  const copd = works.filter(topics[1][1]).length;
  el('answer').innerHTML =
    desc +
    (others.length ? name(others[0][0]) + '参与其中 ' + others[0][1] + ' 篇。' : '') +
    (copd ? copd + ' 篇的标题提到慢阻肺。' : '');
  el('shared').hidden = false;
  draw();
}
function toggleThird(i) {
  third = third === i ? 0 : i;
  draw();
  if (matchMedia('(max-width:760px)').matches) el('papers').scrollIntoView({ block: 'start' });
}
const tone = ['#08756b', '#396ca4', '#61839c', '#84639a'];
function draw() {
  let distinct = [...new Set(works.map((w) => w.year).filter(Boolean))].sort((a, b) => a - b),
    from = distinct[0],
    to = distinct.at(-1),
    ys = to - from < 26 ? Array.from({ length: to - from + 1 }, (_, i) => i + from) : distinct,
    nums = ys.map((y) => works.filter((w) => w.year === y).length),
    mx = Math.max(...nums);
  el('bars').innerHTML = ys
    .map(
      (y, i) =>
        '<button class="year" ' +
        (!nums[i] ? 'disabled' : '') +
        ' aria-label="' +
        y +
        ' 年 ' +
        nums[i] +
        ' 篇" title="' +
        y +
        ' 年 ' +
        nums[i] +
        ' 篇" aria-pressed="' +
        (year === y) +
        '" data-year="' +
        y +
        '"><em>' +
        (nums[i] || '') +
        '</em><i style="height:' +
        (nums[i] * 54) / mx +
        'px"></i><span>' +
        ((i % Math.ceil(ys.length / 5) === 0 && ys.length - i > 2) || i === ys.length - 1 ? y : '') +
        '</span></button>',
    )
    .join('');
  let [a, b] = pair;
  let coords = [
    [170, 46],
    [60, 198],
    [280, 198],
    [170, 237],
  ];
  let lines = '',
    nodes = '';
  others.forEach(([id, n], i) => {
    let [x, y] = coords[i],
      color = tone[i],
      size = i === 0 ? 18 : 12,
      active = !third || third === id;
    for (let sx of [80, 260])
      lines +=
        '<path d="M' +
        sx +
        ' 116 Q' +
        (x + sx) / 2 +
        ' ' +
        (y > 116 ? y - 10 : y + 1) +
        ' ' +
        x +
        ' ' +
        y +
        '" fill="none" stroke="' +
        color +
        '" opacity="' +
        (active ? 0.52 : 0.12) +
        '" stroke-width="' +
        (1 + 2 * Math.sqrt(n / works.length)) +
        '"/>';
    let label = d.people[id].name_zh || d.people[id].name.split(' ').at(-1);
    nodes +=
      '<g data-n="' +
      id +
      '" style="cursor:pointer"><title>' +
      name(id) +
      ' 共同署名 ' +
      n +
      ' 篇</title><circle cx="' +
      x +
      '" cy="' +
      y +
      '" r="' +
      (size + 6) +
      '" fill="' +
      color +
      '" opacity="' +
      (third === id ? 0.24 : 0.1) +
      '"/><circle cx="' +
      x +
      '" cy="' +
      y +
      '" r="' +
      size +
      '" fill="' +
      color +
      '" stroke="white" stroke-width="2"/><text x="' +
      x +
      '" y="' +
      (y + 4) +
      '" font-size="12" fill="white" font-weight="600">' +
      n +
      '</text><text x="' +
      x +
      '" y="' +
      (i === 0 ? 14 : y + 31) +
      '" font-size="13" font-weight="600" fill="#27475e">' +
      esc(label) +
      '</text></g>';
  });
  let ids = [a, b]
    .map(
      (id, i) =>
        '<g transform="translate(' +
        (i ? 260 : 80) +
        ' 116)"><rect x="-41" y="-19" width="82" height="38" rx="19" fill="#163952" stroke="white" stroke-width="3"/><text y="5" font-size="15" font-weight="600" fill="white">' +
        esc(d.people[id].name_zh || d.people[id].name.split(' ').at(-1).slice(0, 8)) +
        '</text></g>',
    )
    .join('');
  el('net').innerHTML =
    '<svg viewBox="0 0 340 284" aria-hidden="true" text-anchor="middle">' +
    lines +
    '<path d="M80 116H260" stroke="#173954" stroke-width="3"/><rect x="146" y="103" width="48" height="26" rx="10" fill="#e4f4f0" stroke="#8cbab6"/><text x="170" y="120" font-size="13" font-weight="600" fill="#005f58">' +
    works.length +
    ' 篇</text>' +
    ids +
    nodes +
    '</svg>';
  el('others').innerHTML = others
    .map(
      ([id, n], i) =>
        '<button class="other" data-n="' +
        id +
        '" aria-pressed="' +
        (third === id) +
        '"><i class="chip" style="background:' +
        tone[i] +
        '"></i>' +
        name(id) +
        (d.people[id].name_zh ? '<span class="en">' + meta(id) + '</span>' : '') +
        '<span class="count">' +
        n +
        ' 篇</span></button>',
    )
    .join('');
  if (!others.length) el('others').textContent = '没有更多库内作者。';
  list();
}
function list() {
  let items = works.filter(
    (w) => (!year || year === w.year) && (!third || w.authors.includes(third)) && topics[topic][1](w),
  );
  if (el('order').value === 'old') items.reverse();
  if (el('order').value === 'cites') items.sort((a, b) => b.cited - a.cited);
  el('num').textContent = items.length + ' 篇';
  el('filters').innerHTML =
    topics
      .map(([k, f], i) =>
        works.some(f)
          ? '<button data-topic="' + i + '" aria-pressed="' + (topic === i) + '">' + k + '</button>'
          : '',
      )
      .join('') +
    (year ? '<button data-year="' + year + '" aria-pressed="true">' + year + ' ×</button>' : '') +
    (third ? '<button data-n="' + third + '" aria-pressed="true">' + name(third) + ' ×</button>' : '') +
    '<button data-reset="1" ' +
    (year || topic || third ? '' : 'hidden') +
    '>清除筛选</button>';
  el('library').innerHTML =
    items
      .map(
        (w) =>
          '<article><div class="date"><b>' +
          w.year +
          '</b><span>' +
          esc(w.venue || '期刊未标注') +
          '</span></div><button class="paper" data-wid="' +
          w.wid +
          '">' +
          esc(w.title) +
          '</button><div class="artfoot"><div class="authors">' +
          pair.map((p) => '<strong>' + name(p) + '</strong>').join('、') +
          (w.authors.length > 2 ? ' 等 ' + w.authors.length + ' 位库内作者' : '') +
          '　库内被引 ' +
          w.cited +
          ' 次</div><button class="go" data-wid="' +
          w.wid +
          '">核对署名 <svg width="13" height="13" viewBox="0 0 14 14"><path d="M5 2l5 5-5 5" stroke="currentColor" stroke-width="1.5" fill="none"/></svg></button></div></article>',
      )
      .join('') ||
    '<div class="empty">没有同时符合以上条件的论文。<button class="clean" data-reset="1">清除筛选</button></div>';
}
el('shared').addEventListener('click', (e) => {
  const target = e.target.closest('[data-year],[data-n],[data-topic],[data-wid],[data-reset]');
  if (!target) return;
  let t = target.dataset;
  if ('wid' in t) return;
  if ('n' in t) {
    toggleThird(+t.n);
    if (e.detail === 0) document.querySelector('.other[data-n="' + t.n + '"]').focus({ preventScroll: true });
    return;
  }
  let key = ['year', 'reset', 'topic'].find((k) => k in t);
  if ('year' in t) year = year === +t.year ? 0 : +t.year;
  if ('topic' in t) topic = +t.topic;
  if ('reset' in t) year = third = topic = 0;
  draw();
  if (key === 'year' && matchMedia('(max-width:760px)').matches) el('papers').scrollIntoView();
  if (e.detail === 0) {
    let again = document.querySelector('[data-' + key + '="' + t[key] + '"]');
    if (again && !again.hidden) again.focus({ preventScroll: true });
  }
});

el('order').onchange = list;
el('how').onclick = () =>
  openBox(
    '统计依据',
    '<p>两名作者的编号为 ' +
      pair.join(' 和 ') +
      '。共同论文按论文编号去重，只有两人都出现在作者名单中的记录才计入。</p><p>右侧数字是三个人共同署名的论文数。同一篇可以包含多位合作者。年份与合作者统计以全部共同论文为准。</p><p>主题筛选基于标题关键词。引用仅统计库内关系，署名与机构可能不完整。</p>',
  );
