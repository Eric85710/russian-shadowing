'use strict';
const $ = id => document.getElementById(id);
const audio = new Audio();
// 登入後各人的資料分開存；同一台裝置多人用也不會混在一起
const uid = (() => { try { return localStorage.getItem('rs.uid') || ''; } catch { return ''; } })();
const space = uid ? `rs.u${uid}.` : 'rs.';
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(space + k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(space + k, JSON.stringify(v)); } catch {} },
};
const prefs = Object.assign({ mode: 'shadow', repeat: 3, pause: 1.4, speed: 1, stress: true, zh: 'show', note: true, ipa: 'kk' }, store.get('prefs', {}));
const done = store.get('done', {});
/* 學習的語言：標題選單切換，故事庫、產生故事都跟著換。沒有 lang 的舊故事是俄文。
   要加語言就在這裡加一項，選單和統計會自己長出來；後端另外要改 common.py 和 pipeline.py */
const LANGS = {
  ru: { name: '俄文', word: /([А-Яа-яЁё\u0301-]+)/, letter: /[А-Яа-яЁё]/, voices: { female: '女聲 Svetlana', male: '男聲 Brian（多語）' },
    dict: ['查 Wiktionary', w => 'https://ru.wiktionary.org/wiki/' + encodeURIComponent(strip(w).toLowerCase())] },
  en: { name: '英文', word: /([\p{L}\p{N}\p{M}'’-]+)/u, letter: /[\p{L}\p{N}]/u, voices: { female: '女聲 Ava', male: '男聲 Andrew' },
    dict: ['查劍橋詞典', w => 'https://dictionary.cambridge.org/search/direct/?datasetsearch=english-chinese-traditional&q=' + encodeURIComponent(w.replace(/’/g, "'"))] },
};
const langOf = x => LANGS[x?.lang] ? x.lang : 'ru';
let lang = langOf({ lang: store.get('lang') });
/* 每天各語言練了幾句：{日期: {語言: 句數}}。舊格式只有一個數字，當時只有俄文 */
const readHistory = () => Object.fromEntries(Object.entries(store.get('history', {})).map(([d, n]) => [d, typeof n === 'number' ? { ru: n } : n]));
const practiced = (h, day, k) => k ? h[day]?.[k] || 0 : Object.values(h[day] || {}).reduce((s, n) => s + n, 0);   // 不指定語言就是全部加總
let linked = null, list = [], story = null, S = [], cur = 0, plays = 1, waiting = null, handled = false;
let abPick = false, a = null, b = null, loadSeq = 0, audioUrl = null;

const today = () => new Date().toLocaleDateString('sv');
const strip = s => s.normalize('NFD').replace(/\u0301/g, '').normalize('NFC');
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
for (const [id, suffix] of [['lang', '跟讀'], ['sLang', '']]) $(id).replaceChildren(...Object.entries(LANGS).map(([k, l]) => {
  const o = el('option', '', l.name + suffix); o.value = k; return o;
}));

/* ---------- 動效 ---------- */
const still = matchMedia('(prefers-reduced-motion: reduce)');
const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const motion = (node, frames, opts) => still.matches ? null : node.animate(frames, opts);
/* 選取底色滑到目前的項目（導覽列、練習模式） */
function slide(box) {
  const ink = box.querySelector('.ink'), on = box.querySelector('[aria-current],[aria-pressed=true]');
  if (!on) { ink.style.width = '0px'; return; }   // 目前頁面不在導覽列上
  if (!on.offsetWidth) return;
  ink.style.width = on.offsetWidth + 'px'; ink.style.height = on.offsetHeight + 'px';
  ink.style.translate = `${on.offsetLeft}px ${on.offsetTop}px`;
  if (!ink.classList.contains('ready')) requestAnimationFrame(() => requestAnimationFrame(() => ink.classList.add('ready')));
}

/* 原文切成單字，可點去查字典；俄文的重音母音另外上色 */
function original(node, text, clickable, gloss) {
  const own = langOf(story), { word, letter } = LANGS[own], marks = own === 'ru';
  node.replaceChildren(); node.lang = own;
  let n = 0;
  for (const token of text.split(/(\s+)/)) {
    if (!token) continue;
    if (/^\s/.test(token)) { node.append(token); continue; }
    const whole = el('span', 'w'), g = gloss?.[n++];   // 一個以空白分隔的單字，念到時整個亮起
    for (const part of token.split(word)) {
      if (!letter.test(part)) { whole.append(part); continue; }
      const box = clickable ? el('button', 'word') : el('span');
      if (clickable) { box.type = 'button'; box.onclick = () => lookUp(box, part, g); }
      for (const piece of !marks ? [part] : (prefs.stress ? part : strip(part)).split(/([^\u0301]\u0301|[ёЁ])/))
        if (piece) box.append(marks && prefs.stress && /\u0301|[ёЁ]/.test(piece) ? el('span', 'st', piece) : piece);
      whole.append(box);
    }
    if (clickable && g) { const hint = el('span', 'g', g[0]); hint.lang = 'zh-Hant'; hint.setAttribute('aria-hidden', 'true'); whole.append(hint); }
    node.append(whole);
  }
}
/* 中文切成小段，念到對應的原文單字時一起亮；沒有逐字資料的句子就整句顯示 */
function chinese(node, s) {
  node.replaceChildren(...(s.parts ? [] : [s.zh]));
  for (const [text, at] of s.parts || []) {
    const z = el('span', at.length ? 'z on' : 'z', text), last = node.lastChild;
    // 會放大的小段是獨立方塊，標點要黏著前一段，才不會被換到下一行開頭
    if (last && /^[^\p{L}\p{N}「『（《〈“]+$/u.test(text)) { const keep = el('span', 'keep'); last.replaceWith(keep); keep.append(last, z); }
    else node.append(z);
  }
}
/* 資料存的是美式 IPA；KK 音標符號幾乎一樣，只差幾個母音的寫法 */
function sound(ipa) {
  if (!ipa || !prefs.ipa) return '';
  if (prefs.ipa === 'ipa') return `/${ipa}/`;
  return '[' + ipa.replace(/[ː.\u0361]/g, '').replace(/ɹ/g, 'r').replace(/ɡ/g, 'g').replace(/ɜr?/g, 'ɝ').replace(/ɝr/g, 'ɝ')
    .replace(/oʊ/g, 'o').replace(/eɪ|e/g, v => v === 'e' ? 'ɛ' : 'e') + ']';
}
/* 點大字區的單字：念一次，並開小卡 */
function lookUp(box, word, g) {
  halt();   // 停下來看，不然念到下一句單字就不見了
  playWord(cur, [...$('nowRu').children].indexOf(box.parentNode));
  const [zh, base, form, ipa] = g || ['', '', ''], card = $('wordCard'), own = langOf(story), [label, url] = LANGS[own].dict;   // 沒有逐字資料時只有單字和連結
  if (own === 'en') word = word.replace(/^['’-]+|['’-]+$/g, '');
  $('wcWord').lang = $('wcBase').lang = own; $('wcWord').textContent = word; $('wcIpa').textContent = sound(ipa); $('wcZh').textContent = zh; $('wcForm').textContent = form;
  $('wcBase').textContent = base ? '原形　' + base : ''; $('wcLink').href = url(base || word); $('wcLink').textContent = label;
  picked = makeWord(own, word, g, story.id, cur, S[cur]); drawSave();
  card.showPopover();
  const at = box.getBoundingClientRect(), w = card.offsetWidth, h = card.offsetHeight, gap = 8;
  card.style.left = Math.max(gap, Math.min(innerWidth - w - gap, at.left + at.width / 2 - w / 2)) + 'px';
  card.style.top = Math.max(gap, at.bottom + gap + h > innerHeight ? at.top - gap - h : at.bottom + gap) + 'px';
}
/* 標出正在念的單字和對應的中文（大字區與全文一起） */
function say(i) {
  for (const w of document.querySelectorAll('.say')) w.classList.remove('say');
  if (i < 0) return;
  (S[cur].parts || []).forEach(([, at], k) => {
    if (!at.includes(i)) return;
    $('nowZh').querySelectorAll('.z')[k]?.classList.add('say');
    $('lines').children[cur]?.querySelectorAll('.z')[k]?.classList.add('say');
  });
  $('nowRu').querySelectorAll('.w')[i]?.classList.add('say');
  $('lines').children[cur]?.querySelectorAll('.ru .w')[i]?.classList.add('say');
}
function follow() {
  const words = S[cur].words || [], t = audio.currentTime + .03;
  let i = -1;
  words.forEach((w, n) => { if (w && w[0] <= t) i = n; });
  if (i >= 0 && t > words[i][1] + .25) i = -1;
  if (!$('nowRu').querySelectorAll('.w')[i]?.classList.contains('say')) say(i);
}

/* ---------- 生字本 ---------- */
// 記得就隔更久再考：1、3、7、14、30、60 天；忘了就回到第一格，這次複習再考一次
const GAPS = [1, 3, 7, 14, 30, 60];
let vocab = store.get('words', []), picked = null, flipped = false;
const sameWord = (x, y) => x.lang === y.lang && x.key === y.key;
function makeWord(own, word, g, id, line, s) {
  const [zh, base, form, ipa = ''] = g || ['', '', ''];
  return { lang: own, key: strip(base || word).toLowerCase().slice(0, 80), word, base, zh, form, ipa, story: id, line, text: s.ru, text_zh: s.zh, box: 0, due: 0 };
}
/* 登入的人先存進帳號，成功才改畫面；訪客只存在這台裝置 */
async function saveWord(x) {
  if (uid) await api('words', x);
  const at = vocab.findIndex(y => sameWord(x, y));
  if (at < 0) vocab.unshift(x); else vocab[at] = x;
  store.set('words', vocab); drawWords();
}
async function dropWord(x) {
  if (uid) await api('words/delete', { lang: x.lang, key: x.key });
  vocab = vocab.filter(y => !sameWord(x, y));
  store.set('words', vocab); drawWords();
}
function drawSave(message) {
  const on = vocab.some(y => sameWord(picked, y));
  $('wcSave').setAttribute('aria-pressed', String(on)); $('wcSave').textContent = message || (on ? '★ 已收藏' : '☆ 收藏');
}
$('wcSave').onclick = async () => {
  const x = picked, old = vocab.find(y => sameWord(x, y));
  $('wcSave').disabled = true;
  let failed = '';
  try { await (old ? dropWord(old) : saveWord(x)); } catch { failed = '沒存成功，再按一次'; }
  $('wcSave').disabled = false; drawSave(failed);
};
const dueWords = () => vocab.filter(x => x.lang === lang && x.due <= Date.now() / 1000).sort((x, y) => x.due - y.due);
function grade(x, known) {
  const day = new Date(); day.setHours(0, 0, 0, 0);
  if (known) day.setDate(day.getDate() + GAPS[Math.min(x.box, GAPS.length - 1)]);
  return { ...x, box: known ? Math.min(x.box + 1, GAPS.length) : 0, due: Math.floor((known ? day : Date.now()) / 1000) };
}
function drawReview() {
  const due = dueWords(), x = due[0], all = vocab.filter(y => y.lang === lang);
  $('rvCard').hidden = !x;
  const next = Math.min(...all.map(y => y.due));
  $('rvDone').textContent = x ? `還有 ${due.length} 個要複習` : all.length ? `都複習完了，下次是 ${new Date(next * 1000).toLocaleDateString('zh-TW')}。` : '收藏單字後，就可以在這裡複習。';
  if (!x) return;
  $('rvWord').lang = $('rvText').lang = x.lang; $('rvWord').textContent = x.word;
  const at = x.text.indexOf(x.word);   // 在原句裡標出這個字
  $('rvText').replaceChildren(...(at < 0 ? [x.text] : [x.text.slice(0, at), el('mark', '', x.word), x.text.slice(at + x.word.length)]));
  $('rvIpa').textContent = sound(x.ipa); $('rvZh').textContent = x.zh; $('rvForm').textContent = [x.base && '原形　' + x.base, x.form].filter(Boolean).join('　'); $('rvTextZh').textContent = x.text_zh;
  $('rvAnswer').hidden = $('rvNo').hidden = $('rvYes').hidden = !flipped; $('rvShow').hidden = flipped;
}
function drawWords() {
  drawReview();
  $('hWords').textContent = LANGS[lang].name + '生字本';
  const rows = vocab.filter(x => x.lang === lang);
  $('wordList').replaceChildren(...(rows.length ? rows.map(x => {
    const li = el('li'), top = el('div'), name = el('b', '', x.word), text = el('p', '', x.text), bar = el('div', 'actions');
    name.lang = text.lang = x.lang;
    top.append(name, el('span', '', x.zh));
    const play = el('button', '', '聽原句'), drop = el('button', 'danger', '移除'); play.type = drop.type = 'button';
    play.disabled = !list.some(e => e.id === x.story); if (play.disabled) play.textContent = '原文已刪除';
    play.onclick = () => openLine(x);
    drop.onclick = async () => { $('wordsMsg').textContent = ''; try { await dropWord(x); } catch (e) { $('wordsMsg').textContent = e.message; } };
    bar.append(play, drop);
    li.append(top, el('small', 'ipa', sound(x.ipa)), el('small', '', [x.base, x.form].filter(Boolean).join('　')), text, el('small', '', x.text_zh), bar);
    return li;
  }) : [el('li', '', '還沒有生字。在故事頁點上方大字的單字，再按「收藏」。')]));
}
async function openLine(x) {
  location.hash = '#story';
  if (story?.id !== x.story) await load(x.story);
  if (story?.id === x.story) { a = b = null; go(x.line); }
}
$('rvShow').onclick = () => { flipped = true; drawReview(); };
for (const [id, known] of [['rvNo', false], ['rvYes', true]]) $(id).onclick = async () => {
  const x = dueWords()[0]; if (!x) return;
  $('wordsMsg').textContent = ''; $('rvNo').disabled = $('rvYes').disabled = true;
  flipped = false;
  try { await saveWord(grade(x, known)); } catch (e) { flipped = true; $('wordsMsg').textContent = e.message; }
  $('rvNo').disabled = $('rvYes').disabled = false;
};
/* 登入後以帳號的生字為準；帳號還沒有生字時，把這台裝置上訪客收藏的搬進去 */
async function syncWords() {
  let mine; try { mine = await api('words'); } catch { return; }
  if (!mine.length) {
    let guest = []; try { guest = JSON.parse(localStorage.getItem('rs.words')) || []; } catch {}
    try { for (const x of [...guest].reverse()) await api('words', x); if (guest.length) { localStorage.removeItem('rs.words'); mine = await api('words'); } } catch { return; }
  }
  vocab = mine; store.set('words', vocab); drawWords();
  if (view === 'usage') drawStats();
}

/* ---------- 故事庫 ---------- */
function drawLibrary() {
  const q = strip($('search').value.trim().toLowerCase()), lv = $('level').value;
  const rows = list.filter(e => langOf(e) === lang && (!lv || e.level === lv) && strip((e.title + ' ' + e.title_zh).toLowerCase()).includes(q));
  $('stories').replaceChildren(...rows.map(e => {
    const li = el('li'), btn = el('button');
    btn.setAttribute('aria-current', String(story?.id === e.id));
    const name = el('b', '', e.title); name.lang = langOf(e);
    btn.append(name, el('small', '', `${e.title_zh}　${e.level}${done[e.id] ? '　聽完 ' + done[e.id] + ' 次' : ''}`));
    btn.onclick = () => load(e.id);
    li.append(btn); return li;
  }));
}
async function refresh(select) {
  try {
    const r = await fetch('library/index.json', { cache: 'no-cache' });
    if (!r.ok) throw new Error(r.status);
    list = await r.json();
  } catch { return showEmpty('讀不到故事庫，請重新整理頁面。'); }
  const asked = linked; linked = null;
  const named = list.find(e => e.id === select) || list.find(e => e.id === asked);
  if (named) setLang(langOf(named));   // 指定的那篇可能是另一個語言
  drawLibrary(); flipped = false; drawWords();
  if (view === 'usage') drawStats();
  const mine = list.filter(e => langOf(e) === lang);
  const want = [select, asked, story?.id, store.get('last.' + lang), store.get('last'), mine[0]?.id].find(id => mine.some(e => e.id === id));
  $('shareMsg').textContent = asked && want !== asked ? '分享的那篇文章已經刪除了。' : '';
  if (!want) return showEmpty(`還沒有${LANGS[lang].name}故事。按右上角「產生故事」建立第一篇。`);
  if (want !== story?.id) await load(want);
}
function setLang(next) {
  lang = next; store.set('lang', lang);
  const { name, voices } = LANGS[lang];
  $('lang').value = lang; document.title = name + '跟讀'; $('genTitle').textContent = `產生${name}故事`;
  for (const o of $('voice').options) o.textContent = voices[o.value];
  countToday(0);
  $('stressBox').hidden = lang !== 'ru'; $('ipaBox').hidden = lang !== 'en';
}
function showEmpty(text) { loadSeq++; halt(); story = null; S = []; $('player').hidden = true; $('empty').hidden = false; $('empty').textContent = text; }

async function load(id) {
  const n = ++loadSeq, base = 'library/' + encodeURIComponent(id) + '/';
  halt();
  let meta, blob;
  try {
    const [m, au] = await Promise.all([fetch(base + 'meta.json', { cache: 'no-cache' }), fetch(base + 'audio.mp3', { cache: 'no-cache' })]);
    if (!m.ok || !au.ok) throw new Error();
    meta = await m.json(); blob = await au.blob();
  } catch { if (n === loadSeq) $('hint').textContent = '這篇讀取失敗，請再點一次。'; return; }
  if (n !== loadSeq) return;
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audio.src = audioUrl = URL.createObjectURL(blob);
  story = meta; S = meta.sentences; cur = 0; a = b = null; abPick = false; plays = 1;
  store.set('last.' + langOf(meta), id);
  if (!$('shareMsg').textContent.startsWith('分享的那篇')) $('shareMsg').textContent = '';
  $('empty').hidden = true; $('player').hidden = false;
  $('title').lang = langOf(meta); $('title').textContent = meta.title; $('titleZh').textContent = `${meta.title_zh || ''}　${meta.level || ''}`;
  drawSources(meta);
  $('dlMp3').href = base + 'audio.mp3'; $('dlSrt').href = base + 'subtitles.srt';
  drawLines(); drawTimeline(); drawNow(); drawLibrary();
}

/* ---------- 畫面 ---------- */
function drawSources(meta) {
  const box = $('sources'), links = (meta.sources || []).filter(s => /^https?:\/\//.test(s.url));
  box.hidden = !links.length && (meta.genre || 'story') === 'story';
  box.replaceChildren(el('p', '', 'AI 撰寫，事實請以原始來源為準。'), ...links.map(s => {
    const x = el('a', '', s.title || s.url); x.href = s.url; x.target = '_blank'; x.rel = 'noopener noreferrer'; return x;
  }));
}
let shown = '';
function drawNow() {
  const s = S[cur]; if (!s) return;
  $('wordCard').hidePopover?.();
  if (shown !== story.id + ':' + cur) {
    shown = story.id + ':' + cur;
    motion(document.querySelector('.now'), [{ opacity: 0, translate: '0 24px' }, { opacity: 1, translate: '0 0' }],
      { duration: 420, easing: css('--ease-enter') });
  }
  original($('nowRu'), s.ru, true, s.gloss);
  $('nowRu').classList.toggle('glossed', !!s.gloss);
  $('nowRu').classList.toggle('long', s.ru.length > 60);
  const zh = $('nowZh'); chinese(zh, s); zh.hidden = prefs.zh === 'hide';
  zh.classList.toggle('veiled', prefs.zh === 'veil'); zh.title = prefs.zh === 'veil' ? '點一下看中文' : '';
  $('nowNote').textContent = prefs.note ? s.note || '' : '';
  [...$('lines').children].forEach((li, i) => { li.classList.toggle('on', i === cur); li.classList.toggle('ab', inAB(i)); });
  [...$('timeline').children].forEach((t, i) => { t.classList.toggle('ab', inAB(i)); t.classList.toggle('on', i === cur); t.firstChild.style.width = i < cur ? '100%' : '0'; });
  $('ab').setAttribute('aria-pressed', String(abPick || a !== null));
}
const inAB = i => a !== null && i >= a && i <= (b ?? a);
function drawLines() {
  $('lines').replaceChildren(...S.map((s, i) => {
    const li = el('li'), ru = el('div', 'ru'); original(ru, s.ru, false);
    const zh = el('div', 'zh'); chinese(zh, s);
    li.tabIndex = 0; li.append(ru, zh, el('div', 'note', s.note || ''));
    li.onclick = e => {   // 點單字只念那個字，點其他地方念整句；選 AB 範圍時一律選句子
      const w = e.shiftKey || abPick ? null : e.target.closest('.w');
      if (!w || !playWord(i, [...ru.children].indexOf(w))) pick(i, e.shiftKey);
    };
    li.onkeydown = e => { if (e.key === 'Enter') pick(i, e.shiftKey); };
    return li;
  }));
}
function drawTimeline() {
  $('timeline').replaceChildren(...S.map((s, i) => {
    const t = el('button'); t.type = 'button'; t.style.flex = `${s.end - s.start} 1 0`;
    t.setAttribute('aria-label', `第 ${i + 1} 句`); t.append(el('i')); t.onclick = e => pick(i, e.shiftKey); return t;
  }));
}
function applyPrefs() {
  store.set('prefs', prefs);
  pushPrefs();
  audio.playbackRate = prefs.speed;
  $('speed').value = prefs.speed; $('speedOut').textContent = (+prefs.speed).toFixed(2) + '×';
  $('pause').value = prefs.pause; $('pauseOut').textContent = (+prefs.pause).toFixed(1) + '×';
  $('repeat').value = prefs.repeat; $('stress').checked = prefs.stress; $('note').checked = prefs.note; $('zh').value = prefs.zh; $('ipa').value = prefs.ipa;
  for (const btn of $('mode').querySelectorAll('button')) btn.setAttribute('aria-pressed', String(btn.dataset.mode === prefs.mode));
  slide($('mode'));
  $('repeatBox').hidden = prefs.mode !== 'loop'; $('pauseBox').hidden = prefs.mode !== 'shadow';
  document.body.classList.toggle('no-zh', prefs.zh === 'hide'); document.body.classList.toggle('veil-zh', prefs.zh === 'veil');
  document.body.classList.toggle('no-note', !prefs.note);
  if (story) { drawLines(); drawNow(); }
  drawWords();
}
function countToday(add) {
  const h = readHistory();
  if (add) {
    const own = langOf(story), day = h[today()] ??= {};
    day[own] = (day[own] || 0) + add; store.set('history', h);
    pushSentences(add, own);
  }
  const n = practiced(h, today(), lang);   // 標題旁邊只算目前的語言
  $('today').textContent = n ? `今天練了 ${n} 句` : '';
}

/* ---------- 播放 ---------- */
let countdown = null, wordTimer = null;
/* 只念第 i 句的第 n 個字，念完停住。沒有這個字的時間就回傳 false */
function playWord(i, n) {
  const words = S[i].words || [], w = words[n];
  if (!w) return false;
  halt();
  if (a !== null && !inAB(i)) a = b = null;
  if (i !== cur) { cur = i; drawNow(); }
  plays = 1; handled = false;   // 之後按播放會從這裡接著念
  say(n);
  for (const x of [$('nowRu'), $('lines').children[i]])
    motion(x.querySelectorAll('.w')[n], [{ scale: 1 }, { scale: css('--pop') }], { duration: 350, easing: css('--spring') });
  const next = words.slice(n + 1).find(Boolean), end = Math.min(w[1] + .08, next ? next[0] : Infinity);
  audio.currentTime = w[0];
  // 單字很短，要比平常查得更密才不會念到下一個字
  wordTimer = setInterval(() => { if (audio.currentTime >= end) { endTurn(); audio.pause(); } }, 15);
  start();
  return true;
}
function endTurn() { clearInterval(wordTimer); wordTimer = null; clearTimeout(waiting); waiting = null; countdown?.cancel(); countdown = null; $('turn').classList.remove('on'); }
function halt() { endTurn(); audio.pause(); $('hint').textContent = ''; }
function start() { audio.playbackRate = prefs.speed; audio.play().catch(() => { $('hint').textContent = '按播放鍵開始'; }); }
function go(i, keep) {
  if (!S.length) return;
  endTurn(); say(-1); $('hint').textContent = '';
  const n = Math.max(0, Math.min(S.length - 1, i));
  if (!keep) plays = 1;
  cur = n; handled = false; audio.currentTime = S[cur].start + .001; drawNow(); start();
}
function pick(i, shift) {
  if (shift || abPick) {
    if (a === null || b !== null) { a = i; b = null; abPick = true; $('hint').textContent = '再點一句當終點'; drawNow(); }
    else { [a, b] = [Math.min(a, i), Math.max(a, i)]; abPick = false; go(a); }
  } else { a = b = null; go(i); }
}
function toggleAB() {
  if (a !== null || abPick) { a = b = null; abPick = false; $('hint').textContent = ''; }
  else { abPick = true; $('hint').textContent = '點起點句子，再點終點句子'; }
  drawNow();
}
function toggle() {
  if (waiting) { halt(); return; }
  if (!audio.paused) { audio.pause(); return; }
  if (audio.ended || audio.currentTime >= S[cur].end - .1) go(cur); else start();
}
function finish() { audio.pause(); done[story.id] = (done[story.id] || 0) + 1; store.set('done', done); pushListen(story.id); drawLibrary(); $('hint').textContent = '聽完整篇了'; }
function advance() {
  if (cur >= S.length - 1) return finish();
  cur++; plays = 1; handled = false; drawNow();
  if (audio.paused) start();
}
function sentenceEnd() {
  handled = true; countToday(1);
  if (b !== null) return go(cur >= b ? a : cur + 1);
  if (prefs.mode === 'loop') {
    if (!+prefs.repeat || plays < +prefs.repeat) { plays++; return go(cur, true); }
    if (cur < S.length - 1) return go(cur + 1);
    return finish();
  }
  if (prefs.mode === 'shadow') {
    audio.pause(); say(-1); $('hint').textContent = '換你唸';
    const ms = (S[cur].end - S[cur].start) / prefs.speed * prefs.pause * 1000;
    $('turn').classList.add('on');
    countdown = $('turn').firstChild.animate([{ scale: '1 1' }, { scale: '0 1' }], { duration: ms, easing: 'linear', fill: 'forwards' });
    waiting = setTimeout(() => { endTurn(); $('hint').textContent = ''; if (cur < S.length - 1) go(cur + 1); else finish(); }, ms);
    return;
  }
  advance();
}
setInterval(() => {
  if (!S.length || audio.paused || wordTimer) return;
  follow();
  const s = S[cur], fill = $('timeline').children[cur]?.firstChild;
  if (fill) fill.style.width = Math.min(100, (audio.currentTime - s.start) / (s.end - s.start) * 100) + '%';
  if (!handled && audio.currentTime >= s.end - .08) sentenceEnd();
}, 60);
audio.onended = () => { if (!handled && !wordTimer && S.length) sentenceEnd(); };
const playState = on => {
  for (const x of [$('play'), $('miniPlay')]) {
    x.classList.toggle('playing', on); x.textContent = on ? '❚❚' : '▶'; x.setAttribute('aria-label', on ? '暫停' : '播放');
    motion(x, [{ scale: .86 }, { scale: 1 }], { duration: 420, easing: css('--spring') });
  }
};
audio.onplay = () => playState(true);
audio.onpause = () => playState(false);

/* ---------- 產生故事 ---------- */
let status = null, polling = null, watching = false;
async function api(path, body) {
  const r = await fetch('api/' + path, body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || '伺服器沒有回應，請稍後再試');
  return data;
}
/* 頁面上方的「正在產生文章」卡片：busy、done、failed，空字串是收起來 */
let makingTimer = null;
function showMaking(state) {
  const box = $('making'), fresh = box.hidden;
  clearTimeout(makingTimer);
  box.hidden = !state; box.dataset.state = state;
  if (!state) return;
  const title = { busy: '正在產生文章', done: '文章完成了', failed: '沒有產生成功' }[state];
  if ($('mkTitle').textContent !== title) $('mkTitle').textContent = title;   // 沒變就不寫，螢幕報讀才不會一直重念
  if (state === 'done') $('mkText').textContent = `「${status.job.title || ''}」可以開始聽了`;
  if (state === 'failed') $('mkText').textContent = status.job?.error || '請再試一次';
  $('mkRetry').hidden = state !== 'failed'; $('mkClose').hidden = state === 'busy';
  if (fresh) motion(box, [{ opacity: 0, translate: '0 -24px', scale: .96 }, { opacity: 1, translate: '0 0', scale: 1 }], { duration: 500, easing: css('--spring') });
  if (state === 'done') makingTimer = setTimeout(() => showMaking(''), 8000);
}
$('mkClose').onclick = () => showMaking('');
$('mkRetry').onclick = () => { showMaking(''); $('openGen').onclick(); };
function makeButton(text, busy, disabled) {
  $('makeBtn').textContent = text; $('makeBtn').disabled = disabled; $('makeBtn').classList.toggle('busy', busy);
}
function drawProgress() {
  const job = status.job || {}, busy = ['queued', 'running'].includes(job.status);
  const step = !busy ? (job.status === 'done' ? 3 : -1) : { voice: 1, merge: 2 }[job.stage] ?? 0;
  for (const id of ['steps', 'mkSteps']) [...$(id).children].forEach((li, i) => { li.classList.toggle('done', i < step); li.toggleAttribute('aria-current', busy && i === step); });
  // 寫文章是在等 AI 回覆，沒有百分比可報，用流動的進度條
  const waiting = busy && step === 0, pct = !busy ? (job.status === 'done' ? 100 : 0)
    : step === 1 ? Math.round(job.done / job.total * 100) : step === 2 ? 100 : 0;
  for (const bar of [$('progBar'), $('mkBar')]) {
    bar.classList.toggle('flow', waiting); bar.firstChild.style.width = waiting ? '' : pct + '%';
    if (waiting) bar.removeAttribute('aria-valuenow'); else bar.setAttribute('aria-valuenow', pct);
  }
  const secs = busy && job.started ? `（已經 ${Math.max(0, Math.round(status.now - job.started))} 秒）` : '';
  $('progText').textContent = $('mkText').textContent = job.status === 'queued' ? '排隊中，馬上開始。'
    : busy && job.stage === 'gloss' ? `AI 正在標每個單字的中文${secs}`
    : busy && step === 0 ? `AI 正在寫文章，長文可能要幾分鐘${secs}`
    : busy && step === 1 ? `合成語音第 ${job.done + 1} / ${job.total} 句，${pct}%${secs}`
    : busy ? `正在整理音檔${secs}`
    : job.status === 'done' ? `上一篇「${job.title || ''}」已完成。`
    : job.status === 'failed' ? `上一篇沒有產生成功：${job.error || '請再試一次'}`
    : '目前沒有正在產生的文章。';
}
async function poll(fill) {
  clearTimeout(polling);
  try { status = await api('status'); } catch (e) { $('genMsg').textContent = e.message; polling = setTimeout(poll, 5000); return; }
  const busy = ['queued', 'running'].includes(status.job?.status);
  drawProgress();
  $('setup').hidden = status.configured || status.unlocked; $('login').hidden = !status.configured || status.unlocked; $('admin').hidden = !status.unlocked;
  $('remove').hidden = !status.admin; $('schedCard').hidden = !status.admin;
  for (const o of $('genre').options) o.disabled = o.value !== 'story' && status.ai?.search === false;
  $('claudeUsage').hidden = (status.ai?.name || 'claude') !== 'claude';
  $('left').textContent = `今日額度剩 ${status.left}（長文算 3）`;
  makeButton(busy ? '產生中…' : '產生故事', busy, busy || !status.left);
  $('openGen').classList.toggle('busy', busy); $('openGen').textContent = busy ? '產生中…' : '產生故事';
  if (fill) { $('sOn').checked = status.schedule.enabled; $('sTime').value = status.schedule.time; $('sLevel').value = status.schedule.level; $('sLang').value = langOf(status.schedule); }
  if (busy) { watching = true; if (status.unlocked) { showMaking('busy'); $('genMsg').textContent = '正在產生上一篇，進度在頁面上方。'; } polling = setTimeout(poll, 1500); }
  else if (watching) {
    watching = false;
    if (status.unlocked) showMaking(status.job?.status === 'done' ? 'done' : 'failed');
    if (status.job?.status === 'done') { $('genMsg').textContent = `已產生「${status.job.title}」`; $('gen').close(); await refresh(status.job.story_id); $('hint').textContent = '新故事好了，按播放開始'; }
    else $('genMsg').textContent = '沒有產生成功：' + (status.job?.error || '請再試一次');
    if (view === 'usage') drawUsage();
  }
  // 停在用量頁時持續更新，排程或別的裝置開始產文也看得到
  if (!busy && view === 'usage') polling = setTimeout(poll, 5000);
}
const submit = (id, fn, msg = 'genMsg') => $(id).addEventListener('submit', async e => { e.preventDefault(); $(msg).textContent = ''; try { await fn(); } catch (err) { $(msg).textContent = err.message; } });
async function sendMake() {
  makeButton('送出中…', true, true);   // 按下去馬上有反應，不等伺服器
  try { await api('generate', { lang, genre: $('genre').value, level: $('gLevel').value, topic: $('topic').value, voice: $('voice').value }); }
  catch (e) { makeButton('產生故事', false, false); throw e; }
  watching = true; status = { ...status, job: { status: 'queued' } };
  $('gen').close(); drawProgress(); showMaking('busy');
  await poll();
}
submit('make', sendMake);
submit('sched', async () => { await api('schedule', { enabled: $('sOn').checked, time: $('sTime').value, level: $('sLevel').value, lang: $('sLang').value }); $('schedMsg').textContent = $('sOn').checked ? `已儲存，每天 ${$('sTime').value} 產生一篇${LANGS[$('sLang').value].name}故事` : '已儲存，自動產生關閉中'; }, 'schedMsg');
const TOPICS = {
  story: [['食物', 'food'], ['家人', 'family'], ['天氣', 'weather'], ['上班', 'work'], ['旅行', 'travel'], ['購物', 'shopping'], ['動物', 'animals']],
  news: [['NVIDIA', 'NVIDIA latest news and strategy'], ['AI 產業', 'the AI industry'], ['國際政治', 'international politics'], ['台灣', 'Taiwan current affairs'], ['俄羅斯', 'Russia current affairs'], ['經濟', 'the world economy']],
  tech: [['GPU 架構', 'GPU architecture'], ['大型語言模型', 'how large language models work'], ['半導體', 'semiconductor manufacturing'], ['資安', 'cybersecurity'], ['Docker', 'Docker containers'], ['太空', 'space technology']],
};
function drawChips() {
  $('chips').replaceChildren(...TOPICS[$('genre').value].map(([label, value]) => {
    const c = el('button', '', label); c.type = 'button'; c.onclick = () => { $('topic').value = value; }; return c;
  }));
}
$('genre').onchange = () => {
  const story = $('genre').value === 'story';
  $('topic').value = ''; $('topic').placeholder = story ? '留空就是日常生活' : '留空就挑近期重要主題';
  $('gLevel').value = story ? 'A0' : 'B2'; drawChips();
};
drawChips();
$('remove').onclick = async () => {
  if (!story || !confirm(`刪除「${story.title}」？檔案會移到伺服器的回收資料夾。`)) return;
  const id = story.id;
  try { await api('delete', { id }); } catch (e) { $('hint').textContent = e.message; return; }
  halt(); $('hint').textContent = '刪除中';
  for (let i = 0; i < 20; i++) {
    await new Promise(r => setTimeout(r, 1000));
    const now = await (await fetch('library/index.json', { cache: 'no-cache' })).json();
    if (!now.some(e => e.id === id)) { story = null; $('hint').textContent = ''; return refresh(); }
  }
  $('hint').textContent = '還沒刪掉，背景服務可能在忙，稍後重新整理。';
};

/* ---------- 事件 ---------- */
$('play').onclick = toggle; $('prev').onclick = () => go(cur - 1); $('next').onclick = () => go(cur + 1);
$('miniPlay').onclick = toggle; $('miniPrev').onclick = () => go(cur - 1); $('miniNext').onclick = () => go(cur + 1);
// 主控制列捲出畫面時才顯示迷你播放器
new IntersectionObserver(([e]) => $('mini').classList.toggle('show', !e.isIntersecting)).observe(document.querySelector('.controls'));
$('replay').onclick = () => go(cur); $('ab').onclick = toggleAB;
$('nowZh').onclick = e => e.currentTarget.classList.remove('veiled');
addEventListener('scroll', () => $('wordCard').hidePopover?.(), { passive: true });   // 小卡是固定位置，捲動後會對不到單字
for (const btn of $('mode').querySelectorAll('button')) btn.onclick = () => { halt(); prefs.mode = btn.dataset.mode; plays = 1; applyPrefs(); };
for (const k of ['speed', 'pause', 'repeat']) $(k).oninput = e => { prefs[k] = +e.target.value; applyPrefs(); };
for (const k of ['stress', 'note']) $(k).onchange = e => { prefs[k] = e.target.checked; applyPrefs(); };
for (const k of ['zh', 'ipa']) $(k).onchange = e => { prefs[k] = e.target.value; applyPrefs(); };
$('lang').onchange = e => { setLang(e.target.value); $('shareMsg').textContent = ''; refresh(); };
$('search').oninput = drawLibrary; $('level').onchange = drawLibrary;
$('openGen').onclick = () => { $('genMsg').textContent = ''; $('gen').showModal(); poll(true); };
for (const x of document.querySelectorAll('[data-close]')) x.onclick = () => x.closest('dialog').close();
/* 明暗與主題色：兩者分開存；沒選明暗就跟隨系統 */
function applyLook(animate) {
  const mode = store.get('theme', ''), accent = store.get('accent', 'cobalt'), root = document.documentElement;
  const apply = () => {
    if (mode) root.dataset.theme = mode; else delete root.dataset.theme;
    if (accent !== 'cobalt') root.dataset.accent = accent; else delete root.dataset.accent;   // 鈷藍是預設色票
  };
  if (animate && document.startViewTransition && !still.matches) document.startViewTransition(apply).ready.catch(() => {}); else apply();   // 連點時前一個過場會中止
  for (const x of $('themeMode').querySelectorAll('button')) x.setAttribute('aria-pressed', String(x.dataset.t === mode));
  for (const x of $('accents').children) x.setAttribute('aria-pressed', String(x.dataset.color === accent));
  slide($('themeMode'));
}
for (const x of $('themeMode').querySelectorAll('button')) x.onclick = () => { store.set('theme', x.dataset.t); applyLook(true); pushPrefs(); };
for (const x of $('accents').children) x.onclick = () => { store.set('accent', x.dataset.color); applyLook(true); pushPrefs(); };
addEventListener('keydown', e => {
  if (view !== 'story' || e.ctrlKey || e.metaKey || e.altKey || document.querySelector('dialog[open]') || e.target.matches('input,select') || !S.length) return;
  if (e.target.matches('button,a') && (e.key === ' ' || e.key === 'Enter')) return;
  const k = e.key.toLowerCase();
  const act = { ' ': toggle, arrowleft: () => go(cur - 1), arrowright: () => go(cur + 1), r: () => go(cur), a: toggleAB }[k];
  if (act) { e.preventDefault(); act(); }
});

/* ---------- 分頁 ---------- */
let view = 'story';
function route() {
  let name = location.hash.slice(1);
  arrival = /^(register|s)=/.test(name) ? '#' + name : '';
  if (name.startsWith('register=')) {   // 邀請連結：帶好邀請碼，並把它從網址列拿掉
    $('upCode').value = name.slice(9); authTab('up'); name = 'account';
    history.replaceState(null, '', '#account');
  }
  if (name.startsWith('s=')) {   // 分享連結：打開那一篇
    linked = name.slice(2); history.replaceState(null, '', '#story');
    if (list.length) refresh();
  }
  view = ['words', 'usage', 'settings', 'account'].includes(name) ? name : 'story';
  if (view !== 'story') { halt(); $('wordCard').hidePopover?.(); }
  for (const v of document.querySelectorAll('.view')) v.hidden = v.id !== 'view-' + view;
  for (const x of document.querySelectorAll('.nav a')) x.toggleAttribute('aria-current', x.hash === '#' + view);
  document.body.dataset.view = view;
  slide(document.querySelector('.nav'));
  scrollTo(0, 0);
  if (view === 'words') { flipped = false; $('wordsMsg').textContent = ''; drawWords(); }
  if (view === 'usage') { drawUsage(); poll(); }
  if (view === 'settings') { $('schedMsg').textContent = ''; poll(true); }
  if (view === 'account') { $('accMsg').textContent = ''; slide($('authMode')); }
}
function authTab(mode) {
  $('signin').hidden = mode !== 'in'; $('signup').hidden = mode !== 'up'; $('accMsg').textContent = '';
  if (!$('guest').hidden) $('hAcc').textContent = mode === 'in' ? '登入' : '註冊';
  for (const x of $('authMode').querySelectorAll('button')) x.setAttribute('aria-pressed', String(x.dataset.auth === mode));
  slide($('authMode'));
}
for (const x of $('authMode').querySelectorAll('button')) x.onclick = () => authTab(x.dataset.auth);
/* ---------- 帳號與同步 ---------- */
var synced = false, prefsTimer = null, sentenceTimer = null, arrival = '';
function pushPrefs() {
  if (!synced) return;
  clearTimeout(prefsTimer);
  prefsTimer = setTimeout(() => api('prefs', { prefs, theme: store.get('theme', ''), accent: store.get('accent', 'cobalt') }).catch(() => {}), 800);
}
/* 還沒送到伺服器的紀錄先存在這台裝置，伺服器確認後才刪，斷線也不會不見。
   送出過的那批（sent）內容不再改；重送時編號相同，伺服器只會算一次。 */
const newBatch = () => [...crypto.getRandomValues(new Uint8Array(12))].map(x => x.toString(16).padStart(2, '0')).join('');
async function flushProgress(keepalive) {
  clearTimeout(sentenceTimer);
  const box = store.get('outbox', []);
  if (!uid || !box.length || navigator.onLine === false) return;
  for (const x of box) x.sent = true;
  store.set('outbox', box);
  await Promise.all(box.map(async ({ sent, ...x }) => {
    try {
      const r = await fetch('api/progress', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(x), keepalive });
      if (r.ok) store.set('outbox', store.get('outbox', []).filter(y => y.batch !== x.batch));
    } catch {}
  }));
}
function pushSentences(n, own) {
  if (!uid) return;
  const box = store.get('outbox', []), day = today();
  let last = box.at(-1);
  if (!last || last.sent || last.story || last.day !== day || last.lang !== own || last.sentences >= 1000) box.push(last = { batch: newBatch(), day, lang: own, sentences: 0 });
  last.sentences += n; store.set('outbox', box);
  clearTimeout(sentenceTimer); sentenceTimer = setTimeout(() => flushProgress(), 3000);
}
function pushListen(id) {
  if (!uid) return;
  store.set('outbox', [...store.get('outbox', []), { batch: newBatch(), story: id }]);
  flushProgress();
}
addEventListener('pagehide', () => flushProgress(true));
addEventListener('online', () => flushProgress());

function switchUser(id) {
  try { if (id) localStorage.setItem('rs.uid', id); else localStorage.removeItem('rs.uid'); } catch {}
  if (arrival) history.replaceState(null, '', arrival);   // 重新載入後還要再處理一次邀請或分享連結
  location.reload();
}
async function account() {
  let me; try { me = await api('me'); } catch { return; }
  const id = me.user ? String(me.user.id) : '';
  if (id !== uid) return switchUser(id);
  $('guest').hidden = !!me.user; $('me').hidden = !me.user; $('noAccounts').hidden = me.accounts;
  $('accountBtn').textContent = me.user ? me.user.name : '登入';
  if (!me.user) return authTab($('upCode').value || !me.accounts ? 'up' : 'in');
  $('hAcc').textContent = '帳號';
  const admin = me.user.role === 'admin';
  $('meName').textContent = `登入中：${me.user.name}${admin ? '（管理員）' : ''}`;
  $('uWhere').textContent = '記在你的帳號'; $('wordsWhere').textContent = '存在你的帳號，每台裝置都看得到。';
  $('adminBox').hidden = !admin; if (admin) drawMembers(me.user.id);
  await flushProgress();   // 先補送上次沒送成的，再讀伺服器的數字
  let s = await api('state');
  const read = k => { try { return JSON.parse(localStorage.getItem('rs.' + k)); } catch { return null; } };
  if (!Object.keys(s.history).length && !Object.keys(s.done).length) {   // 第一次登入：帶上訪客紀錄
    await api('import', { history: read('history') || {}, done: read('done') || {} });
    s = await api('state');
    // 搬進帳號後就清掉，下一位在同一台裝置登入的人不會再拿到
    if (Object.keys(s.history).length || Object.keys(s.done).length) try { localStorage.removeItem('rs.history'); localStorage.removeItem('rs.done'); localStorage.removeItem('rs.today'); } catch {}
  }
  if (!s.prefs.prefs) {   // 新帳號沿用這台裝置目前的外觀和顯示設定
    Object.assign(prefs, read('prefs') || {});
    for (const k of ['theme', 'accent']) if (read(k) != null) store.set(k, read(k));
  }
  for (const x of store.get('outbox', [])) {   // 還是送不出去的，先加在畫面上
    if (x.story) s.done[x.story] = (s.done[x.story] || 0) + 1;
    else { const d = s.history[x.day] ??= {}, k = langOf(x); d[k] = (d[k] || 0) + x.sentences; }
  }
  store.set('history', s.history);
  Object.assign(done, s.done); store.set('done', done);
  if (s.prefs.prefs) { Object.assign(prefs, s.prefs.prefs); store.set('theme', s.prefs.theme); store.set('accent', s.prefs.accent); }
  applyLook(); applyPrefs(); countToday(0); drawLibrary(); synced = true;
  syncWords();
  if (!s.prefs.prefs) pushPrefs();
  if (view === 'usage') drawStats();
}
async function drawMembers(self) {
  const users = await api('users');
  $('members').replaceChildren(...users.filter(u => u.id !== self).map(u => {
    const li = el('li', '', u.name + (u.role === 'admin' ? '（管理員）' : ''));
    if (u.role !== 'admin') {
      const x = el('button', 'danger', '移除'); x.type = 'button';
      x.onclick = async () => { if (confirm(`移除「${u.name}」？學習紀錄會一併刪除。`)) { await api('users/delete', { id: u.id }); drawMembers(self); } };
      li.append(x);
    }
    return li;
  }));
}
const who = async (path, body, then) => { await api(path, body); arrival = ''; if (then) history.replaceState(null, '', then); await account(); };   // 身分改變會重新載入
submit('signin', () => who('login', { name: $('inName').value, password: $('inPass').value }, '#story'), 'accMsg');
submit('signup', async () => {
  if ($('upPass').value !== $('upPass2').value) throw new Error('兩次密碼不一樣');
  await who('register', { invite: $('upCode').value, name: $('upName').value, password: $('upPass').value }, '#story');
}, 'accMsg');
submit('chpw', async () => { await api('password', { old: $('oldPass').value, new: $('newPass').value }); $('chpw').reset(); $('accMsg').textContent = '密碼已更新，其他裝置已登出。'; }, 'accMsg');
$('signout').onclick = async () => { await flushProgress(); await who('logout', {}); };
$('mkInvite').onclick = async () => {
  try {
    const r = await api('invite', {});
    $('code').hidden = false; $('code').textContent = `${location.origin}${location.pathname}#register=${r.code}`;
    $('copyInvite').hidden = false; $('copyInvite').textContent = '複製連結';
    $('accMsg').textContent = '';
    $('codeHint').hidden = false; $('codeHint').textContent = `把連結傳給家人，${r.days} 天內有效，只能用一次。離開這頁就看不到了。`;
  } catch (e) { $('accMsg').textContent = e.message; }
};
$('copyInvite').onclick = async () => {
  try { await navigator.clipboard.writeText($('code').textContent); $('copyInvite').textContent = '已複製'; }
  catch { $('accMsg').textContent = '沒辦法自動複製，請長按連結選取。'; }
};
for (const a of document.querySelectorAll('[data-go]')) a.onclick = () => $('gen').close();

const GENRE = { story: '分級故事', news: '時事分析', tech: '技術文章' };
const num = n => n >= 10000 ? (n / 1000).toFixed(0) + 'k' : String(n);
/* 各語言一列，點一下圖表就只看那個語言；只列用過的語言，練得多的在前面 */
let statLang = '';
const last14 = (h, k) => [...Array(14)].map((_, i) => { const d = new Date(); d.setDate(d.getDate() - 13 + i); return [d, practiced(h, d.toLocaleDateString('sv'), k)]; });
function drawStats() {
  const h = readHistory(), all = last14(h, '').reduce((s, d) => s + d[1], 0);
  const rows = Object.keys(LANGS).map(k => ({ k, name: LANGS[k].name, sum: last14(h, k).reduce((s, d) => s + d[1], 0), now: practiced(h, today(), k),
    stories: list.filter(e => langOf(e) === k).length, words: vocab.filter(x => x.lang === k).length }))
    .filter(r => r.k === lang || r.sum || r.stories || r.words).sort((x, y) => y.sum - x.sum);
  if (!rows.some(r => r.k === statLang)) statLang = '';
  const total = k => rows.reduce((s, r) => s + r[k], 0);
  if (rows.length > 1) rows.unshift({ k: '', name: '全部', sum: all, now: total('now'), stories: total('stories'), words: total('words') });
  else statLang = rows[0].k;
  $('langStats').replaceChildren(...rows.map(r => {
    const x = el('button', 'lang-stat'), bar = el('span', 'meter'), fill = el('i'); x.type = 'button';
    x.setAttribute('aria-pressed', String(r.k === statLang));
    fill.style.width = (all ? r.sum / all * 100 : 0) + '%'; bar.append(fill);
    x.append(el('b', '', r.name), el('span', 'lang-sum', `${r.sum} 句`), bar, el('small', '', `今天 ${r.now} 句　故事 ${r.stories} 篇　生字 ${r.words} 個`));
    x.onclick = () => {   // 不重畫整排，捲動位置和鍵盤焦點才會留著
      statLang = r.k; for (const y of $('langStats').children) y.setAttribute('aria-pressed', String(y === x));
      drawChart(h);
    };
    return x;
  }));
  drawChart(h);
}
function drawChart(h) {
  const days = last14(h, statLang);
  const max = Math.max(1, ...days.map(d => d[1]));
  $('chart').replaceChildren(...days.map(([d, n]) => {
    const li = el('li'), bar = el('i'), label = `${d.getMonth() + 1}/${d.getDate()}`;
    bar.style.height = (n / max * 100) + '%'; li.title = `${label}：${n} 句`; li.setAttribute('aria-label', li.title);
    const track = el('div'); track.append(bar);
    li.append(el('b', '', n && (n === max || d.toDateString() === new Date().toDateString()) ? n : ''), track, el('small', '', d.getDate()));
    return li;
  }));
  $('uToday').textContent = practiced(h, today()) + ' 句';
  [...$('chart').querySelectorAll('i')].forEach((bar, i) => motion(bar, [{ scale: '1 0' }, { scale: '1 1' }],
    { duration: 600, delay: i * 25, easing: css('--ease-enter'), fill: 'backwards' }));
}
/* ---------- 分享 ---------- */
const shareUrl = id => `${location.origin}${location.pathname}#s=${id}`;
async function copyText(text) { try { await navigator.clipboard.writeText(text); return true; } catch { return false; } }
$('share').onclick = async () => {
  if (!story) return;
  const id = story.id, url = shareUrl(id);
  if (navigator.share && matchMedia('(pointer:coarse)').matches) {   // 手機用系統的分享選單
    try { await navigator.share({ title: story.title, url }); $('shareMsg').textContent = ''; }
    catch (e) { if (e.name === 'AbortError') return; $('shareMsg').textContent = url; }
  } else $('shareMsg').textContent = await copyText(url) ? '連結已複製，貼給想分享的人。' : url;
  if (uid) api('share', { story: id }).catch(() => {});   // 登入的人分享的會列在用量頁
};
async function drawShares() {
  $('shareCard').hidden = !uid;
  if (!uid) return;
  let rows; try { rows = await api('shares'); } catch { return; }
  $('shares').replaceChildren(...(rows.length ? rows.map(r => {
    const li = el('li'), top = el('div'), link = el('a', '', r.title), bar = el('div', 'actions');
    link.href = `#s=${r.story}`; link.lang = langOf(r);
    top.append(link, el('span', '', r.level));
    const copy = el('button', '', '複製連結'); copy.type = 'button';
    copy.onclick = async () => { copy.textContent = await copyText(shareUrl(r.story)) ? '已複製' : shareUrl(r.story); };
    bar.append(copy);
    if (r.removable) {
      const x = el('button', 'danger', '從清單移除'); x.type = 'button';
      x.onclick = async () => { await api('unshare', { story: r.story }); drawShares(); };
      bar.append(x);
    }
    li.append(top, el('small', '', `${r.by} 分享於 ${new Date(r.created * 1000).toLocaleDateString('zh-TW')}`), bar);
    return li;
  }) : [el('li', '', '還沒有分享中的文章。在故事頁按「分享」就會出現在這裡。')]));
}
async function drawUsage() {
  drawShares();
  drawStats(); $('usageMsg').textContent = '';
  let u; try { u = await api('usage'); } catch (e) { $('usageMsg').textContent = e.message; return; }
  $('uQuota').textContent = `${u.used} / ${u.limit}`; $('uMeter').style.width = Math.min(100, u.used / u.limit * 100) + '%';
  $('uStories').textContent = Object.values(u.levels).reduce((s, n) => s + n, 0) + ' 篇';
  $('uLevels').textContent = [`音訊 ${Math.round(u.seconds / 60)} 分鐘`, ...Object.entries(u.levels).sort().map(([k, n]) => `${k} ${n} 篇`)].join('，');
  const sum = k => u.log.reduce((s, r) => s + (r[k] || 0), 0);
  $('uCost').textContent = 'US$' + sum('cost_usd').toFixed(2);
  $('uTokens').textContent = `${u.log.length} 次產文，輸入 ${num(sum('input'))}、輸出 ${num(sum('output'))} token，搜尋 ${sum('searches')} 次`;
  $('log').replaceChildren(...(u.log.length ? u.log.slice(0, 30).map(r => {
    const li = el('li'), top = el('div'), name = el('b', '', r.title || r.topic);
    top.append(name, el('span', r.status === 'done' ? '' : 'bad', r.status === 'done' ? '完成' : '失敗'));
    li.append(top, el('small', '', `${r.time.replace('T', ' ')}　${r.by ? r.by + '　' : ''}${LANGS[langOf(r)].name}${GENRE[r.genre] || r.genre} ${r.level}　${r.seconds} 秒　${num((r.input || 0) + (r.output || 0))} token　US$${(r.cost_usd || 0).toFixed(3)}`));
    return li;
  }) : [el('li', '', '還沒有紀錄。從現在起產生的文章會列在這裡。')]));
}
addEventListener('hashchange', route);
const watcher = new ResizeObserver(entries => entries.forEach(e => slide(e.target)));
for (const box of [document.querySelector('.nav'), $('mode'), $('themeMode'), $('authMode')]) watcher.observe(box);

applyLook(); setLang(lang);
applyPrefs(); countToday(0); route(); refresh(); poll(true); account();
