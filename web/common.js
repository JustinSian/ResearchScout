export const el = (id) => document.getElementById(id);
export const esc = (v) =>
  String(v ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
export function openBox(title, html) {
  el('mtitle').textContent = title;
  el('detail').innerHTML = html;
  if (!el('modal').open) el('modal').showModal();
  el('modal').scrollTop = 0;
}
el('close').onclick = () => el('modal').close();
