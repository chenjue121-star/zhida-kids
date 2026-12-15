'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { spawnSync } = require('node:child_process');
const path = require('node:path');
const tool = path.resolve(__dirname, '../check-public-api.cjs');
const BASE = 'https://api.launch-check.com/v2';
const HOST = 'api.launch-check.com';
const NOW = Date.parse('2026-10-07T00:00:00Z');
const POLICY = { ready: true, version: '2026-10-06', operator: '测试运营主体',
  contact_email: 'privacy@launch-check.com', sections: [{ title: '隐私', body: '政策正文' }] };

function harness({ a = ['8.8.8.8'], aaaa = [], answer = () => ({}), dnsError } = {}) {
  const calls = [], resolutions = [];
  async function resolve(family, addresses) {
    resolutions.push(family);
    if (dnsError?.[family]) throw Object.assign(new Error('Sensitive resolver diagnostics'), { code: dnsError[family] });
    return addresses;
  }
  function request(options, callback) {
    calls.push(options);
    const req = new EventEmitter();
    let destroyed = false;
    req.destroy = error => { destroyed = true; if (error) queueMicrotask(() => req.emit('error', error)); };
    req.end = () => queueMicrotask(() => {
      if (destroyed) return;
      const reply = answer(options, calls.length) || {};
      if (reply.stall) return;
      if (reply.error) return req.emit('error', new Error('Sensitive TLS error with certificate details'));
      const response = new EventEmitter();
      response.statusCode = reply.status ?? (options.path === '/v2/privacy/policy' ? 200 : 404);
      response.headers = { 'content-type': 'application/json' };
      response.socket = { authorized: reply.authorized ?? true, getPeerCertificate: () => ({
        subjectaltname: 'DNS:' + (reply.certificateHost || HOST),
        valid_to: new Date(reply.expires ?? NOW + 30 * 86400000).toUTCString()
      }) };
      response.destroy = () => { destroyed = true; };
      callback(response);
      if (destroyed) return;
      const body = reply.body ?? JSON.stringify(POLICY);
      response.emit('data', Buffer.from(body));
      if (!destroyed) response.emit('end');
    });
    return req;
  }
  return { calls, resolutions, dependencies: { resolve4: () => resolve(4, a), resolve6: () => resolve(6, aaaa),
    request, now: () => NOW } };
}

async function inspect(base = BASE, expected = [], options = {}) {
  const fixture = harness(options);
  const report = await require(tool).inspect(base, expected, fixture.dependencies);
  return { ...fixture, report };
}

test('all public A/AAAA addresses pass pinned HTTPS and private route checks', async () => {
  const result = await inspect(BASE, ['8.8.8.8', '2606:4700:4700:0:0:0:0:1111'],
    { aaaa: ['2606:4700:4700::1111'] });
  assert.equal(result.report.status, 'ready');
  assert.equal(result.calls.length, 10);
  assert.equal(result.report.checks.every(check => check.status === 'pass'), true);
  for (const call of result.calls) {
    assert.equal(call.hostname, HOST);
    assert.equal(call.servername, HOST);
    assert.equal(call.rejectUnauthorized, true);
    assert.equal(call.agent, false);
    assert.equal(call.method, 'GET');
    assert.equal(typeof call.checkServerIdentity, 'function');
    const pinned = await new Promise((resolve, reject) => call.lookup(HOST, {}, (error, address, family) =>
      error ? reject(error) : resolve({ address, family })));
    assert.ok(['8.8.8.8', '2606:4700:4700::1111'].includes(pinned.address));
    assert.equal(pinned.family, pinned.address.includes(':') ? 6 : 4);
  }
  assert.deepEqual([...new Set(result.calls.map(call => call.path))].sort(),
    ['/health', '/ops/ready', '/private-media/', '/ready', '/v2/privacy/policy'].sort());
  assert.deepEqual(result.resolutions.sort(), [4, 6]);
});

for (const base of [undefined, '', 'http://api.launch-check.com/v2', 'https://localhost/v2',
  'https://127.0.0.1/v2', 'https://api.launch-check.com:8443/v2',
  'https://user:secret@api.launch-check.com/v2', 'https://api.launch-check.com/v2?token=secret',
  'https://api.launch-check.com/v2#secret', 'https://api.launch-check.com/v2/../ready']) {
  test('unsafe or missing API input blocks before DNS: ' + String(base), async () => {
    const fixture = harness();
    const report = await require(tool).inspect(base, [], fixture.dependencies);
    assert.equal(report.status, 'blocked');
    assert.equal(fixture.resolutions.length, 0);
    assert.equal(fixture.calls.length, 0);
    assert.ok(!JSON.stringify(report).includes('secret'));
  });
}

for (const ip of ['127.0.0.1', '10.0.0.1', '172.16.4.1', '192.168.1.1', '169.254.1.1',
  '100.64.0.1', '192.0.2.1', '198.51.100.1', '203.0.113.1', '224.0.0.1',
  '::1', 'fc00::1', 'fe80::1', '2001:db8::1', '::ffff:8.8.8.8', '2002:0808:0808::1', 'not-an-ip']) {
  test('non-public DNS address blocks all connections: ' + ip, async () => {
    const ipv6 = ip.includes(':');
    const result = await inspect(BASE, [], ipv6 ? { aaaa: [ip] } : { a: ['8.8.8.8', ip] });
    assert.equal(result.report.status, 'blocked');
    assert.equal(result.calls.length, 0);
  });
}

test('one mismatched DNS record blocks the entire expected server set', async () => {
  const result = await inspect(BASE, ['8.8.8.8'], { a: ['8.8.8.8', '1.1.1.1'] });
  assert.equal(result.report.status, 'blocked');
  assert.equal(result.calls.length, 0);
});
test('invalid expected IP blocks before DNS', async () => {
  const result = await inspect(BASE, ['127.0.0.1']);
  assert.equal(result.report.status, 'blocked');
  assert.equal(result.resolutions.length, 0);
});
test('AAAA must contain IPv6, and a resolver error cannot omit an address family', async () => {
  for (const options of [{ aaaa: ['8.8.4.4'] }, { dnsError: { 6: 'ESERVFAIL' } }, { a: [] },
    { a: Array.from({ length: 9 }, (_, i) => '8.8.8.' + (i + 1)) }]) {
    const result = await inspect(BASE, [], options);
    assert.equal(result.report.status, 'blocked');
    assert.equal(result.calls.length, 0);
  }
});
test('a genuinely absent AAAA record is allowed', async () => {
  assert.equal((await inspect(BASE, [], { dnsError: { 6: 'ENODATA' } })).report.status, 'ready');
});

for (const reply of [{ error: true }, { authorized: false }, { certificateHost: 'wrong.launch-check.com' },
  { expires: NOW - 1 }, { expires: NOW + 13 * 86400000 }, { expires: 'invalid' }, { status: 302 },
  { status: 503 }, { body: 'not-json' }, { body: 'x'.repeat(65537) },
  ...[ { ready: false }, { version: '' }, { version: 20261006 }, { version: '2026-10-06\n' },
    { operator: '' }, { contact_email: 'invalid' }, { contact_email: 'privacy@launch-check.com\n' },
    { sections: [] }, { sections: [{ title: 'Missing body' }] } ].map(change => ({ body: JSON.stringify({ ...POLICY, ...change }) }))]) {
  test('TLS, status, size or policy failure prevents ready: ' + JSON.stringify(reply).slice(0, 80), async () => {
    const result = await inspect(BASE, [], { answer: () => reply });
    assert.equal(result.report.status, 'blocked');
    assert.equal(result.calls.length, 1, 'A failed public policy must not trigger further probes');
    assert.ok(!JSON.stringify(result.report).includes('Sensitive'));
    assert.ok(!JSON.stringify(result.report).includes('wrong.launch-check.com'));
  });
}
for (const exposed of ['/ready', '/ops/ready', '/health', '/private-media/']) {
  test('exposed private path prevents ready: ' + exposed, async () => {
    const result = await inspect(BASE, [], { answer: options => options.path === exposed ? { status: 200 } : {} });
    assert.equal(result.report.status, 'blocked');
  });
}
for (const operator of ['个人', '  个人  ', '企业', '公司', '个体', '未定', '待配置', 'your_operator',
  '测试\u0085运营主体', '\ufeff个人\ufeff', '测试\ufeff运营主体']) {
  test('an operator type or placeholder cannot pass even when the server reports ready: ' + operator, async () => {
    const result = await inspect(BASE, [], { answer: () => ({
      body: JSON.stringify({ ...POLICY, operator })
    }) });
    assert.equal(result.report.status, 'blocked');
    assert.equal(result.calls.length, 1);
  });
}
test('an unhealthy IPv6 endpoint prevents ready even when IPv4 passes', async () => {
  const result = await inspect(BASE, [], { aaaa: ['2606:4700:4700::1111'],
    answer: options => options.family === 6 ? { error: true } : {} });
  assert.equal(result.report.status, 'blocked');
});
test('absolute budget stops stalled DNS and stalled HTTPS', async () => {
  const api = require(tool);
  for (const stalledDns of [false, true]) {
    const fixture = harness({ answer: () => ({ stall: true }) });
    let cancellations = 0;
    fixture.dependencies.timeoutMs = 20;
    fixture.dependencies.cancelDNS = () => { cancellations++; };
    if (stalledDns) fixture.dependencies.resolve4 = () => new Promise(() => {});
    const report = await api.inspect(BASE, [], fixture.dependencies);
    assert.equal(report.status, 'blocked');
    assert.ok(fixture.calls.length <= 1);
    assert.equal(cancellations, stalledDns ? 1 : 0, 'Cancel DNS retries so the CLI can finish within its budget');
  }
});
test('CLI requires API base, refuses unknown arguments and repeated API values', async () => {
  const api = require(tool), fixture = harness();
  for (const args of [[], ['--api-base'], ['--server-ip', '8.8.8.8'], ['--unknown'],
    ['--api-base', BASE, '--api-base', BASE]]) {
    assert.equal((await api.main(args, fixture.dependencies)).status, 'blocked');
  }
  assert.equal(fixture.resolutions.length, 0);
  const ready = await api.main(['--api-base', BASE, '--server-ip', '8.8.8.8', '--server-ip', '1.1.1.1'],
    fixture.dependencies);
  assert.equal(ready.status, 'ready');
});
test('help explains CDN expected IP caveat and limited public scope without networking', () => {
  const run = spawnSync(process.execPath, [tool, '--help'], { encoding: 'utf8' });
  assert.equal(run.status, 0);
  assert.match(run.stdout, /CDN/);
  assert.match(run.stdout, /源站/);
  assert.match(run.stdout, /真机/);
  assert.match(run.stdout, /付费/);
  const missing = spawnSync(process.execPath, [tool], { encoding: 'utf8' });
  assert.equal(missing.status, 1);
  assert.equal(JSON.parse(missing.stdout).status, 'blocked');
  assert.match(missing.stdout, /--api-base/);
});
