const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

// Exercise the shipped TypeScript and API transport without adding a second build tool or test dependency.
function assistant(overrides = {}) {
  const modules = new Map();
  const context = vm.createContext({
    process: { env: {} }, AbortSignal, Error, TypeError, DOMException, setTimeout, clearTimeout,
    navigator: { onLine: true }, fetch: async () => { throw new Error('Unexpected network request'); },
    ...overrides,
  });
  function load(name) {
    if (!name.startsWith('@/')) return require(name);
    if (modules.has(name)) return modules.get(name).exports;
    const file = path.join(__dirname, '..', name.slice(2) + '.ts');
    const module = { exports: {} };
    modules.set(name, module);
    const compiled = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText;
    vm.runInContext(`(function(require,module,exports){${compiled}\n})`, context, { filename: file })(load, module, module.exports);
    return module.exports;
  }
  return load('@/lib/assistant');
}

test('chat sends its retry identity and an abort signal through the actual API transport', async () => {
  let sent;
  const api = assistant({ fetch: async (url, options) => {
    sent = { url, ...options };
    return { ok: true, status: 200, json: async () => ({ status: 'answered', answer: 'Drawing answer.' }) };
  } });
  const reply = await api.askAssistant('project', 'Wall material?', 'sheet', [], 'stable-request-1234');
  assert.equal(reply.status, 'answered');
  assert.equal(JSON.parse(sent.body).request_id, 'stable-request-1234');
  assert.equal(JSON.parse(sent.body).sheet_id, 'sheet');
  assert.ok(sent.signal instanceof AbortSignal);
  assert.equal(sent.signal.aborted, false);
  assert.equal(sent.url, 'http://localhost:8000/projects/project/assistant/chat');
});

test('timeout aborts the pending fetch and produces the existing timeout message', async () => {
  let aborted = false;
  const api = assistant({
    AbortSignal: { timeout(ms) {
      assert.equal(ms, 90_000);
      const controller = new AbortController();
      queueMicrotask(() => controller.abort(new DOMException('Timed out', 'TimeoutError')));
      return controller.signal;
    } },
    fetch: (_, options) => new Promise((resolve, reject) => {
      options.signal.addEventListener('abort', () => { aborted = true; reject(options.signal.reason); }, { once: true });
    }),
  });
  await assert.rejects(api.askAssistant('project', 'Question', undefined, []), error => {
    assert.equal(api.describeFailure(error).kind, 'timeout');
    return true;
  });
  assert.equal(aborted, true);
});

test('malformed replies cannot invent height options, citations or successful readiness', () => {
  const api = assistant();
  assert.equal(api.normalizeReply(null).status, 'unavailable');
  const reply = api.normalizeReply({ answer: 'Answer', citations: [null, {}, { label: 'Sheet A', quote: 'source' }],
    height_options: [{ label: 'bad', height_ft: Infinity, source: 'section' }] });
  assert.equal(reply.citations.length, 1);
  assert.equal(reply.heightOptions.length, 0);
  assert.equal(api.normalizeStart(null).ready, false);
  assert.ok(!api.FALLBACK_START.greeting.includes('all the context'));
});

test('clarification survives conversation storage and is sent with the next answer', async () => {
  const saved = new Map();
  let sent;
  const api = assistant({ sessionStorage: { getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value) },
    fetch: async (_, options) => {
      sent = JSON.parse(options.body);
      return { ok: true, status: 200, json: async () => ({ answer: 'Verified answer.', status: 'answered' }) };
    } });
  const pending = { question: 'What is wall 2A made of?', sheet_id: 'sheet', file_id: 'file' };
  const reply = api.normalizeReply({ answer: 'Which drawing?', status: 'clarification', clarification: pending,
    suggestions: ['A-401 · page 12 · plans.pdf'] });
  assert.equal(reply.status, 'clarification');
  api.saveConversation('project', [{ id: 'clarification', role: 'assistant', content: reply.answer,
    clarification: reply.clarification }]);
  const history = api.historyFor(api.loadConversation('project'));
  await api.askAssistant('project', 'A-401 · page 12 · plans.pdf', undefined, history);
  assert.deepEqual(sent.history[0].clarification, pending);
  assert.equal(api.normalizeReply({ answer: 'Question', clarification: { question: 99 } }).clarification, null);
});

test('server and rate-limit failures remain distinct and do not display provider messages', async () => {
  for (const [status, kind] of [[429, 'busy'], [503, 'server']]) {
    const api = assistant({ fetch: async () => ({ ok: false, status,
      json: async () => ({ detail: 'private provider account detail' }) }) });
    await assert.rejects(api.askAssistant('p', 'Question', undefined, []), error => {
      const failure = api.describeFailure(error);
      assert.equal(failure.kind, kind);
      assert.ok(!failure.message.includes('private provider'));
      return true;
    });
  }
});
