const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function gate() {
  const env = { TEST_LOGIN_ENABLED: 'true', TEST_LOGIN_USERNAME: 'test-user', TEST_LOGIN_PASSWORD: 'fixture-password',
    TEST_LOGIN_SECRET: 'isolated-test-signing-secret-with-at-least-32-characters' };
  const context = vm.createContext({ process: { env }, Buffer, Date, URL, console });
  const modules = new Map();
  function load(name) {
    if (!name.startsWith('@/')) return require(name);
    if (modules.has(name)) return modules.get(name).exports;
    const file = path.join(__dirname, '..', name.slice(2) + '.ts');
    const module = { exports: {} }; modules.set(name, module);
    const compiled = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText;
    vm.runInContext(`(function(require,module,exports){${compiled}\n})`, context, { filename: file })(load, module, module.exports);
    return module.exports;
  }
  return { access: load('@/lib/test-access'), routes: load('@/app/api/test-access/route'), proxy: load('@/proxy').proxy, env };
}

test('signed testing cookies reject expiry, tampering and credential/signing-key changes', () => {
  const { access, env } = gate();
  const now = Date.now(), token = access.createAccessToken(now);
  assert.equal(access.validAccessToken(token, now), true);
  assert.equal(access.validAccessToken(token, now + access.ACCESS_SECONDS * 1000), false);
  assert.equal(access.validAccessToken(token + 'tampered', now), false);
  assert.equal(access.validAccessToken(token.replace(/^\d+/, '99999999999'), now), false);
  env.TEST_LOGIN_PASSWORD = 'different';
  assert.equal(access.validAccessToken(token, now), false);
  env.TEST_LOGIN_PASSWORD = 'fixture-password'; env.TEST_LOGIN_SECRET = 'rotated-signing-secret-with-at-least-32-characters';
  assert.equal(access.validAccessToken(token, now), false);
});

test('credentials are server configured and redirect targets stay inside known workspace routes', () => {
  const { access, env } = gate();
  assert.equal(access.credentialsMatch('test-user', 'fixture-password'), true);
  assert.equal(access.credentialsMatch('test-user', 'wrong'), false);
  for (const value of [null, ['/projects'], 'https://example.com', '//example.com', '/\\example.com', '/api/test-access', '/login', '/projects\n']) {
    assert.equal(access.safeDestination(value), '/home');
  }
  assert.equal(access.safeDestination('/projects/123/sheets/456?view=plan'), '/projects/123/sheets/456?view=plan');
  env.TEST_LOGIN_SECRET = '';
  assert.equal(access.credentialsMatch('test-user', 'fixture-password'), false);
  assert.equal(access.validAccessToken(''), false);
});

test('login rejects wrong credentials and cross-origin requests; successful cookie is HttpOnly and logs out', async () => {
  const { NextRequest } = require('next/server');
  const { access, routes } = gate();
  const request = (body, origin = 'https://qto.test') => new NextRequest('https://qto.test/api/test-access', {
    method: 'POST', headers: { host: 'qto.test', origin, 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  assert.equal((await routes.POST(request({ username: 'test-user', password: 'wrong' }))).status, 401);
  assert.equal((await routes.POST(request({ username: 'test-user', password: 'fixture-password' }, 'https://elsewhere.test'))).status, 403);
  const response = await routes.POST(request({ username: 'test-user', password: 'fixture-password' }));
  assert.equal(response.status, 200);
  const cookie = response.cookies.get(access.ACCESS_COOKIE).value;
  assert.equal(access.validAccessToken(cookie), true);
  assert.match(response.headers.get('set-cookie'), /HttpOnly/i);
  assert.match(response.headers.get('set-cookie'), /Secure/i);
  assert.match(response.headers.get('set-cookie'), /SameSite=lax/i);
  const anonymous = new NextRequest('https://qto.test/api/test-access');
  assert.equal(routes.GET(anonymous).status, 401);
  const signed = new NextRequest('https://qto.test/api/test-access', { headers: { cookie: `${access.ACCESS_COOKIE}=${cookie}` } });
  assert.equal(routes.GET(signed).status, 200);
  const logout = routes.DELETE(new NextRequest('https://qto.test/api/test-access', {
    method: 'DELETE', headers: { host: 'qto.test', origin: 'https://qto.test' },
  }));
  assert.match(logout.headers.get('set-cookie'), /Max-Age=0/i);
});

test('reverse-proxy HTTPS requests work; invalid JSON and unconfigured gates fail closed', async () => {
  const { NextRequest } = require('next/server');
  const { routes, env } = gate();
  const request = (body) => new NextRequest('http://internal:3000/api/test-access', {
    method: 'POST', headers: { host: 'qto.test', origin: 'https://qto.test', 'x-forwarded-proto': 'https',
      'content-type': 'application/json' }, body,
  });
  const response = await routes.POST(request(JSON.stringify({ username: 'test-user', password: 'fixture-password' })));
  assert.equal(response.status, 200);
  assert.match(response.headers.get('set-cookie'), /Secure/i);
  assert.equal((await routes.POST(request('{'))).status, 400);
  env.TEST_LOGIN_SECRET = '';
  assert.equal((await routes.POST(request('{}'))).status, 503);
  assert.equal(routes.GET(new NextRequest('https://qto.test/api/test-access')).status, 401);
});

test('workspace redirects preserve the public host, HTTPS, deep link and port behind Nginx', () => {
  const { NextRequest } = require('next/server');
  const { proxy, access, env } = gate();
  const request = new NextRequest('http://internal:3000/projects/123?view=plans', {
    headers: { host: 'qto.test:8443', 'x-forwarded-proto': 'https' },
  });
  const response = proxy(request);
  const location = new URL(response.headers.get('location'));
  assert.equal(location.origin, 'https://qto.test:8443');
  assert.equal(location.pathname, '/login');
  assert.equal(location.searchParams.get('next'), '/projects/123?view=plans');
  request.cookies.set(access.ACCESS_COOKIE, access.createAccessToken());
  assert.equal(proxy(request).headers.get('x-middleware-next'), '1');
  env.TEST_LOGIN_ENABLED = 'false';
  assert.equal(proxy(new NextRequest('http://localhost:3000/projects')).headers.get('x-middleware-next'), '1');
});
