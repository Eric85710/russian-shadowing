// 在假的瀏覽器環境裡執行真正的 web/app.js。執行：node --test tests/web.test.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const code = readFileSync(new URL('../web/app.js', import.meta.url), 'utf8');
const A = '2026-01-02-aaaaaaaa', B = '2026-01-01-bbbbbbbb';
const E = '2026-01-03-cccccccc';   // 英文故事；另外兩篇是沒有 lang 的舊故事，都是俄文
const LIST = [{ id: E, title: E, title_zh: '', level: 'A0', lang: 'en' }, ...[A, B].map(id => ({ id, title: id, title_zh: '', level: 'A0' }))];

/* 什麼都接受的假元素：設定過的屬性會記住，其他都是空的 */
function node() {
  return new Proxy(function () {}, {
    get(t, k) {
      if (k === Symbol.iterator) return () => [][Symbol.iterator]();
      if (k === Symbol.toPrimitive) return () => '';
      if (typeof k === 'symbol' || k === 'then') return undefined;
      if (!Object.hasOwn(t, k) || k === 'name' || k === 'length') return t[k] = node();
      return t[k];
    },
    set(t, k, v) { Object.defineProperty(t, k, { value: v, writable: true, configurable: true }); return true; },
    apply: () => node(),
  });
}

/* server 記住同一批只算一次，和 userdb.record 一樣 */
const makeServer = user => ({ user, online: true, loseReply: false, seen: new Set(), history: {}, done: {}, posts: 0 });

function open(server, storage, hash = '') {
  const els = { genre: node() }, timers = [], page = { reloaded: false, els, timers };
  els.genre.value = 'story';
  const location = { hash, origin: 'http://x', pathname: '/', reload() { page.reloaded = true; } };
  const reply = data => ({ ok: true, json: async () => structuredClone(data), blob: async () => ({}) });
  async function fetch(url, opts) {
    if (!server.online) throw new TypeError('offline');
    if (url === 'library/index.json') return reply(LIST);
    if (url.startsWith('library/')) return reply({ id: url.split('/')[1], title: url.split('/')[1], lang: url.includes(E) ? 'en' : undefined, sentences: [{ ru: 'дом', zh: 'x', start: 0, end: 1 }] });
    if (url === 'api/me') return reply({ user: server.user, accounts: true });
    if (url === 'api/state') return reply({ prefs: { prefs: {} }, history: server.history, done: server.done });
    if (url === 'api/progress') {
      const x = JSON.parse(opts.body); server.posts++;
      if (!server.seen.has(x.batch)) {
        server.seen.add(x.batch);
        if (x.sentences) { const d = server.history[x.day] ??= {}; d[x.lang] = (d[x.lang] || 0) + x.sentences; }
        if (x.story) server.done[x.story] = (server.done[x.story] || 0) + 1;
      }
      if (server.loseReply) throw new TypeError('connection lost');
      return reply({});
    }
    if (url.startsWith('api/words')) {
      if (!opts) return reply(server.words ?? []);
      const x = JSON.parse(opts.body), rest = (server.words ?? []).filter(y => y.key !== x.key);
      server.words = url === 'api/words' ? [x, ...rest] : rest; return reply({});
    }
    if (url === 'api/generate') {
      if (server.refuse) return { ok: false, json: async () => ({ error: server.refuse }) };
      server.job = { status: 'queued' }; return reply({});
    }
    if (url === 'api/status') return reply({ configured: true, unlocked: !!server.user, left: 1, schedule: {}, job: server.job ?? null });
    return reply([]);
  }
  const context = vm.createContext({
    document: Object.assign(node(), { getElementById: id => els[id] ??= node(), querySelectorAll: () => [], querySelector: node, createElement: node }),
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: k => storage.delete(k) },
    location, history: { replaceState(_, __, url) { location.hash = url.slice(url.indexOf('#')); } },
    navigator: {}, crypto, fetch, structuredClone, console,
    Audio: node, URL: { createObjectURL: () => '', revokeObjectURL() {} },
    matchMedia: () => ({ matches: true }), getComputedStyle: () => ({ getPropertyValue: () => '' }),
    IntersectionObserver: class { observe() {} }, ResizeObserver: class { observe() {} },
    requestAnimationFrame() {}, addEventListener() {}, scrollTo() {}, confirm: () => true,
    setInterval() {}, clearInterval() {}, clearTimeout() {}, setTimeout: f => timers.push(f),
  });
  vm.runInContext(code, context);
  page.run = js => vm.runInContext(js, context);
  page.hash = () => location.hash;
  return page;
}
const settle = () => new Promise(r => setTimeout(r, 30));
/* 開頁面；程式要求重新載入時就用當下的網址再開一次 */
async function visit(server, storage, hash) {
  for (let i = 0; i < 3; i++) {
    const page = open(server, storage, hash);
    await settle();
    if (!page.reloaded) return page;
    hash = page.hash();
  }
  assert.fail('頁面一直重新載入');
}
const outbox = storage => JSON.parse(storage.get('rs.u1.outbox') || '[]');
const total = o => Object.values(o).reduce((s, n) => s + (typeof n === 'number' ? n : total(n)), 0);
const member = () => new Map([['rs.uid', '1']]);

for (const [name, storage] of [['新裝置', () => new Map()], ['登入過期', member]]) {
  test(`邀請連結：${name}`, async () => {
    const page = await visit(makeServer(null), storage(), '#register=CODE');
    assert.equal(page.els.upCode.value, 'CODE');
    assert.equal(page.hash(), '#account');   // 邀請碼不留在網址列
  });
  test(`分享連結：${name}`, async () => {
    const page = await visit(makeServer(null), storage(), '#s=' + B);
    assert.equal(page.els.title.textContent, B);
    assert.equal(page.hash(), '#story');
  });
}

test('已登入但瀏覽器沒記錄時，分享連結也有效', async () => {
  const page = await visit(makeServer({ id: 1, name: 'kid', role: 'member' }), new Map(), '#s=' + B);
  assert.equal(page.els.title.textContent, B);
});

test('斷線時的紀錄會留著，下次開頁面補送', async () => {
  const server = makeServer({ id: 1, name: 'kid', role: 'member' }), storage = member();
  let page = await visit(server, storage);
  server.online = false;
  page.run('countToday(1); countToday(1)');
  await page.run('flushProgress()');
  page.run('countToday(1)');
  page.run(`pushListen('${A}')`);
  await settle();
  assert.equal(total(server.history), 0);
  assert.equal(outbox(storage).reduce((s, x) => s + (x.sentences || 0), 0), 3);
  server.online = true;
  page = await visit(server, storage);
  assert.equal(total(server.history), 3);
  assert.deepEqual(server.done, { [A]: 1 });
  assert.deepEqual(outbox(storage), []);
  assert.equal(page.run('practiced(readHistory(), today())'), 3);
});

test('伺服器收到但回應遺失，重送不會重複計算', async () => {
  const server = makeServer({ id: 1, name: 'kid', role: 'member' }), storage = member();
  const page = await visit(server, storage);
  server.loseReply = true;
  page.run('countToday(2)');
  await page.run('flushProgress()');
  page.run('countToday(1)');   // 送出過的那批不能再改，要另開一批
  server.loseReply = false;
  await page.run('flushProgress()');
  assert.equal(server.posts, 3);
  assert.equal(total(server.history), 3);
  assert.deepEqual(outbox(storage), []);
});

test('點單字只念那個字，不算練完一句', async () => {
  const server = makeServer({ id: 1, name: 'kid', role: 'member' }), page = await visit(server, member());
  page.run(`S = [{ ru: 'Мой — дом', zh: 'x', start: 0, end: 2, words: [[0, .5], null, [.55, 1]] }, { ru: 'кот', zh: 'x', start: 2, end: 3 }];
    ticks = []; setInterval = f => ticks.push(f); audio.pause = () => { stopped = true; }; audio.play = async () => { stopped = false; };`);
  assert.equal(page.run('playWord(0, 1)'), false);   // 破折號
  assert.equal(page.run('playWord(1, 0)'), false);   // 沒有逐字時間
  assert.equal(page.run('playWord(0, 0) && audio.currentTime'), 0);
  assert.equal(page.run('audio.currentTime = .54; ticks[0](); stopped'), false);
  assert.equal(page.run('audio.currentTime = .55; ticks[0](); stopped'), true);   // 下一個字開始前停住
  assert.equal(page.run('wordTimer'), null);
  assert.equal(page.run('practiced(readHistory(), today())'), 0);
});

test('訪客的紀錄不會送到伺服器', async () => {
  const server = makeServer(null), storage = new Map(), page = await visit(server, storage);
  page.run(`countToday(1); pushListen('${A}')`);
  await page.run('flushProgress()');
  assert.equal(server.posts, 0);
});

test('切換語言只列那個語言的故事，並記住各自上次聽的', async () => {
  const storage = new Map(), page = await visit(makeServer(null), storage);
  assert.equal(page.els.title.textContent, A);   // 預設俄文，不會打開最新的英文故事
  page.run(`load('${B}')`); await settle();
  page.run("$('lang').onchange({ target: { value: 'en' } })"); await settle();
  assert.equal(page.els.title.textContent, E);
  page.run("$('lang').onchange({ target: { value: 'ru' } })"); await settle();
  assert.equal(page.els.title.textContent, B);
});

test('英文故事的分享連結會切換到英文', async () => {
  const page = await visit(makeServer(null), new Map(), '#s=' + E);
  assert.equal(page.els.title.textContent, E);
  assert.equal(page.run('lang'), 'en');
});

test('產生文章的卡片：送出就出現，完成或失敗會換狀態', async () => {
  const server = makeServer({ id: 1, name: 'kid', role: 'member' }), page = await visit(server, member());
  const box = page.run("$('making')"), send = () => page.run('sendMake()');
  server.refuse = '今天的額度不夠了';
  await assert.rejects(send());
  assert.notEqual(box.dataset.state, 'busy');
  assert.equal(page.els.makeBtn.disabled, false);   // 被拒絕時可以馬上再按
  server.refuse = '';
  await send();
  assert.deepEqual([box.hidden, box.dataset.state, page.els.mkTitle.textContent], [false, 'busy', '正在產生文章']);
  server.job = { status: 'running', stage: 'voice', done: 2, total: 6, started: 0 };
  await page.run('poll()');
  assert.match(page.els.mkText.textContent, /合成語音第 3 \/ 6 句/);
  server.job = { status: 'failed', error: '額度用完' };
  await page.run('poll()');
  assert.deepEqual([box.dataset.state, page.els.mkRetry.hidden], ['failed', false]);
  await send();
  server.job = { status: 'done', title: 'x', story_id: A };
  await page.run('poll()');
  assert.equal(box.dataset.state, 'done');
});

test('沒登入的訪客看不到別人的產生卡片', async () => {
  const server = makeServer(null);
  server.job = { status: 'running', stage: 'writing' };
  const page = await visit(server, new Map());
  assert.notEqual(page.run("$('making').dataset.state"), 'busy');
});

const word = key => ({ lang: 'ru', key, word: key, base: key, zh: 'x', form: '', story: A, line: 0, text: key, text_zh: 'x', box: 0, due: 0 });

test('複習：記得就隔更久，忘了回到第一格並排到最後', async () => {
  const page = await visit(makeServer(null), new Map([['rs.words', JSON.stringify([word('дом'), word('кот')])]]));
  assert.equal(page.run('dueWords().length'), 2);
  await page.run('$("rvNo").onclick()');
  assert.equal(page.run('dueWords().map(x => x.key).join()'), 'кот,дом');
  await page.run('$("rvYes").onclick()');
  assert.equal(page.run('dueWords().map(x => x.key).join()'), 'дом');
  assert.equal(page.run('let x = vocab.find(y => y.key === "кот"); x.box'), 1);
  const days = () => page.run('Math.round((x.due - new Date().setHours(0, 0, 0, 0) / 1000) / 86400)');
  const gaps = [days()];
  for (let i = 0; i < 6; i++) { page.run('x = grade(x, true)'); gaps.push(days()); }
  assert.deepEqual(gaps, [1, 3, 7, 14, 30, 60, 60]);
  assert.equal(page.run('x.box'), 6);
});

test('訪客的生字在第一次登入時搬進帳號，帳號已有生字就不動', async () => {
  const user = { id: 1, name: 'kid', role: 'member' }, guest = () => new Map([['rs.words', JSON.stringify([word('дом')])]]);
  let server = makeServer(user), storage = guest(), page = await visit(server, storage);
  assert.deepEqual(server.words.map(x => x.key), ['дом']);
  assert.equal(storage.has('rs.words'), false);
  server = makeServer(user); server.words = [word('кот')]; page = await visit(server, guest());
  assert.equal(page.run('vocab.map(x => x.key).join()'), 'кот');
  assert.equal(server.words.length, 1);
});

test('連不上伺服器時不會假裝收藏成功', async () => {
  const server = makeServer({ id: 1, name: 'kid', role: 'member' }), page = await visit(server, member());
  page.run(`picked = ${JSON.stringify(word('дом'))}`);
  server.online = false;
  await page.run('$("wcSave").onclick()');
  assert.equal(page.run('vocab.length'), 0);
  assert.match(page.els.wcSave.textContent, /沒存成功/);
  server.online = true;
  await page.run('$("wcSave").onclick()');
  assert.equal(server.words.length, 1);
  await page.run('$("wcSave").onclick()');   // 再按一次是取消收藏
  assert.equal(server.words.length, 0);
});

test('音標：存 IPA，可以改用 KK 顯示或不顯示', async () => {
  const page = await visit(makeServer(null), new Map());
  const show = (kind, ipa) => page.run(`prefs.ipa = '${kind}'; sound(${JSON.stringify(ipa)})`);
  for (const [ipa, kk] of [['neɪm', '[nem]'], ['ˈoʊpən', '[ˈopən]'], ['rɛd', '[rɛd]'], ['red', '[rɛd]'], ['wɝk', '[wɝk]'], ['wɜːrk', '[wɝk]'], ['ˈwɔtɚ', '[ˈwɔtɚ]'], ['haʊs', '[haʊs]'], ['bɔɪ', '[bɔɪ]']]) {
    assert.equal(show('kk', ipa), kk);
    assert.equal(show('ipa', ipa), `/${ipa}/`);
  }
  assert.equal(show('', 'neɪm'), '');
  assert.equal(page.run('prefs.ipa = "kk"; sound(undefined)'), '');   // 舊故事沒有音標
});

test('跟讀句數依語言分開記，舊紀錄當成俄文', async () => {
  const day = new Date().toLocaleDateString('sv'), server = makeServer({ id: 1, name: 'kid', role: 'member' });
  const page = await visit(server, member());
  page.run('countToday(2)');
  page.run(`load('${E}')`); await settle();
  page.run('countToday(1); countToday(1); countToday(1)');
  await page.run('flushProgress()');
  assert.deepEqual(server.history, { [day]: { ru: 2, en: 3 } });
  const count = k => page.run(`practiced(readHistory(), today(), '${k}')`);
  assert.deepEqual([count('ru'), count('en'), count('')], [2, 3, 5]);
  page.run("setLang('en')");
  assert.equal(page.els.today.textContent, '今天練了 3 句');
  page.run(`store.set('history', { '${day}': 7 })`);
  assert.deepEqual([count('ru'), count('en'), count('')], [7, 0, 7]);
});
