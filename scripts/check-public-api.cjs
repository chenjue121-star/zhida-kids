#!/usr/bin/env node
'use strict';
// Read-only public perimeter checks. No configuration files or credentials are read.
const dns = require('node:dns').promises;
const https = require('node:https');
const net = require('node:net');
const tls = require('node:tls');
const { validApi } = require('./check-miniprogram-release.cjs');
const MAX_BODY = 64 * 1024;
const MIN_CERT_LIFETIME = 14 * 86400000;
const PRIVATE_PATHS = ['/ready', '/ops/ready', '/health', '/private-media/'];
const OPERATOR_PLACEHOLDERS = new Set(['个人', '企业', '公司', '个体', '未定', '待配置', 'your_operator']);
const NOTE = '仅验收公网基础配置；付费业务、微信配置和真机验收须另行检查。';
const HELP = `用法：node scripts/check-public-api.cjs --api-base https://公开域名/v2 [--server-ip 公网IP ...]
--api-base 必填；仅接受公开 HTTPS 域名的 /v2 地址。
--server-ip 可重复：所有 DNS A/AAAA 地址必须属于指定集合，用于直连服务器验收。
使用 CDN 时，DNS 返回 CDN 节点；不能把 --server-ip 硬匹配源站 IP。
最多验收 8 个地址；整个检查最多 5 秒，证书须至少剩余 14 天。
${NOTE}
`;

function numericIp(value) {
  if (typeof value !== 'string' || value.includes('%')) return null;
  const family = net.isIP(value);
  if (family === 4) return { family, number: value.split('.').reduce((n, part) => n * 256n + BigInt(part), 0n) };
  if (family !== 6) return null;
  let source = value.toLowerCase();
  if (source.includes('.')) {
    const split = source.lastIndexOf(':');
    const octets = source.slice(split + 1).split('.').map(Number);
    source = source.slice(0, split + 1) + (octets[0] * 256 + octets[1]).toString(16) + ':' +
      (octets[2] * 256 + octets[3]).toString(16);
  }
  const halves = source.split('::');
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves[1] ? halves[1].split(':') : [];
  const parts = halves.length === 1 ? left : [...left, ...Array(8 - left.length - right.length).fill('0'), ...right];
  return { family, number: parts.reduce((n, part) => (n << 16n) + BigInt('0x' + part), 0n) };
}

function inPrefix(number, family, base, bits) {
  const shift = BigInt((family === 4 ? 32 : 128) - bits);
  return number >> shift === numericIp(base).number >> shift;
}

function publicIp(value) {
  const ip = numericIp(value);
  if (!ip) return null;
  const blocked4 = [['0.0.0.0', 8], ['10.0.0.0', 8], ['100.64.0.0', 10], ['127.0.0.0', 8],
    ['169.254.0.0', 16], ['172.16.0.0', 12], ['192.0.0.0', 24], ['192.0.2.0', 24],
    ['192.88.99.0', 24], ['192.168.0.0', 16], ['198.18.0.0', 15], ['198.51.100.0', 24],
    ['203.0.113.0', 24], ['224.0.0.0', 3]];
  // Conservatively accept IPv6 global unicast, excluding protocol, transition,
  // documentation and former experimental ranges; mapped/NAT/local IPv6 fails.
  const blocked6 = [['2001::', 23], ['2001:db8::', 32], ['2002::', 16], ['3ffe::', 16], ['3fff::', 20]];
  if (ip.family === 6 && !inPrefix(ip.number, 6, '2000::', 3)) return null;
  if ((ip.family === 4 ? blocked4 : blocked6).some(([base, bits]) => inPrefix(ip.number, ip.family, base, bits))) return null;
  return { ...ip, address: value, key: ip.family + ':' + ip.number };
}

function goodText(value, max) {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= max && !/[\x00-\x1f\x7f-\x9f\ufeff]/.test(value);
}
function validPolicy(body) {
  let policy;
  try { policy = JSON.parse(body); } catch { return false; }
  if (!policy || policy.ready !== true || !goodText(policy.version, 128) ||
      !/^[a-z0-9][a-z0-9._-]{0,127}$/i.test(policy.version) ||
      !goodText(policy.operator, 300) || OPERATOR_PLACEHOLDERS.has(policy.operator.trim().toLowerCase()) ||
      typeof policy.contact_email !== 'string') return false;
  const email = policy.contact_email.match(/^([a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64})@([a-z0-9.-]+)$/i);
  if (!email || email[1].startsWith('.') || email[1].endsWith('.') || email[1].includes('..') ||
      !validApi('https://' + email[2] + '/v2')) return false;
  return Array.isArray(policy.sections) && policy.sections.length > 0 && policy.sections.length <= 32 &&
    policy.sections.every(section => section && goodText(section.title, 300) && goodText(section.body, 16384));
}

function bounded(promise, remaining) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Budget exhausted')), Math.max(0, remaining));
    Promise.resolve(promise).then(value => { clearTimeout(timer); resolve(value); },
      error => { clearTimeout(timer); reject(error); });
  });
}

function getPinned(host, address, path, dependencies, deadline) {
  return new Promise(resolve => {
    let request, settled = false, tlsValid = false;
    const remaining = deadline - Date.now();
    if (remaining <= 0) return resolve({ ok: false, tlsValid });
    const finish = result => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve({ tlsValid, ...result });
      if (!result.ok) request?.destroy();
    };
    const timer = setTimeout(() => finish({ ok: false }), remaining);
    try {
      request = dependencies.request({ hostname: host, servername: host, port: 443, path, method: 'GET',
        agent: false, family: address.family, rejectUnauthorized: true, checkServerIdentity: tls.checkServerIdentity,
        lookup: (_host, options, callback) => options?.all ? callback(null, [{ address: address.address, family: address.family }]) :
          callback(null, address.address, address.family)
      }, response => {
        if (settled) { response.destroy(); return; }
        try {
          const certificate = response.socket?.getPeerCertificate();
          const expiry = Date.parse(certificate?.valid_to);
          if (response.socket?.authorized !== true || !Number.isFinite(expiry) ||
              expiry - dependencies.now() < MIN_CERT_LIFETIME || tls.checkServerIdentity(host, certificate)) {
            response.destroy(); finish({ ok: false }); return;
          }
          tlsValid = true;
        } catch { response.destroy(); finish({ ok: false }); return; }
        if (response.statusCode >= 300 && response.statusCode < 400) {
          response.destroy(); finish({ ok: false }); return;
        }
        const chunks = [];
        let bytes = 0;
        response.on('data', chunk => {
          if (settled) return;
          const data = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
          bytes += data.length;
          if (bytes > MAX_BODY) { response.destroy(); finish({ ok: false }); return; }
          chunks.push(data);
        });
        response.on('end', () => finish({ ok: true, status: response.statusCode, body: Buffer.concat(chunks).toString('utf8') }));
        response.on('error', () => finish({ ok: false }));
        response.on('aborted', () => finish({ ok: false }));
      });
      request.on('error', () => finish({ ok: false }));
      request.end();
    } catch { finish({ ok: false }); }
  });
}

async function inspect(apiBase, expectedIps = [], injected = {}) {
  const checks = [];
  const check = (name, passed, message) => checks.push({ name, status: passed ? 'pass' : 'blocked', message });
  const report = () => ({ status: checks.every(item => item.status === 'pass') ? 'ready' : 'blocked', checks, note: NOTE });
  let safe = false;
  try { safe = validApi(apiBase); } catch { /* malformed input */ }
  const expected = Array.isArray(expectedIps) && expectedIps.length <= 8 ? expectedIps.map(publicIp) : null;
  check('input', safe && expected !== null && expected.every(Boolean),
    '请提供 --api-base https://公开域名/v2；--server-ip 仅允许有效公网 IP。');
  if (checks[0].status === 'blocked') return report();
  const resolver = new dns.Resolver();
  const dependencies = { resolve4: resolver.resolve4.bind(resolver), resolve6: resolver.resolve6.bind(resolver),
    cancelDNS: resolver.cancel.bind(resolver),
    request: https.request, now: Date.now, ...injected };
  const budget = Math.min(5000, Math.max(1, dependencies.timeoutMs || 5000));
  const deadline = Date.now() + budget;
  const host = new URL(apiBase).hostname;
  let addresses;
  try {
    const resolved = await bounded(Promise.allSettled([dependencies.resolve4(host), dependencies.resolve6(host)]),
      deadline - Date.now());
    addresses = resolved.flatMap((result, index) => {
      if (result.status === 'rejected') {
        if (['ENODATA', 'ENOTFOUND'].includes(result.reason?.code)) return [];
        throw new Error('DNS failure');
      }
      if (!Array.isArray(result.value)) throw new Error('DNS failure');
      return result.value.map(value => {
        const address = publicIp(value);
        if (!address || address.family !== (index === 0 ? 4 : 6)) throw new Error('Unsafe DNS');
        return address;
      });
    });
    addresses = [...new Map(addresses.map(address => [address.key, address])).values()];
    const allowed = new Set(expected.map(address => address.key));
    if (!addresses.length || addresses.length > 8 || (allowed.size && addresses.some(address => !allowed.has(address.key)))) {
      throw new Error('DNS mismatch');
    }
    check('dns', true, 'A/AAAA 全部为公开地址，且符合指定服务器集合。');
  } catch {
    try { dependencies.cancelDNS(); } catch { /* do not expose resolver diagnostics */ }
    check('dns', false, '检查 A/AAAA 解析、公网地址及 --server-ip 集合；最多允许 8 个地址，DNS 错误或超时会阻止验收。');
    return report();
  }
  await Promise.all(addresses.map(async (address, index) => {
    const name = 'address_' + (index + 1);
    const response = await getPinned(host, address, '/v2/privacy/policy', dependencies, deadline);
    check(name + '_certificate', response.tlsValid, '证书须可信、匹配域名且至少剩余 14 天；检查 HTTPS 配置或连接超时。');
    const policy = response.ok && response.status === 200 && validPolicy(response.body);
    check(name + '_policy', policy, '公开隐私政策须返回 200，ready 为 true，并完整配置版本、运营主体、邮箱及政策章节。');
    if (!policy) return;
    const routes = await Promise.all(PRIVATE_PATHS.map(async path => {
      const result = await getPinned(host, address, path, dependencies, deadline);
      return result.ok && result.status === 404;
    }));
    check(name + '_private_routes', routes.every(Boolean), '公网 /ready、/ops/ready、/health 和 /private-media/ 均须返回 404；检查反向代理隔离规则。');
  }));
  return report();
}

async function main(args, dependencies) {
  if (args.length === 1 && args[0] === '--help') return { status: 'help', message: HELP };
  let apiBase;
  const expected = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--api-base' && apiBase === undefined && args[i + 1] && !args[i + 1].startsWith('--')) apiBase = args[++i];
    else if (args[i] === '--server-ip' && args[i + 1] && !args[i + 1].startsWith('--')) expected.push(args[++i]);
    else return { status: 'blocked', checks: [{ name: 'input', status: 'blocked',
      message: '参数无效；请使用 --api-base HTTPS域名/v2 和可重复的 --server-ip 公网IP，或查看 --help。' }], note: NOTE };
  }
  return inspect(apiBase, expected, dependencies);
}

if (require.main === module) {
  main(process.argv.slice(2)).then(result => {
    process.stdout.write(result.status === 'help' ? result.message : JSON.stringify(result, null, 2) + '\n');
    process.exitCode = ['ready', 'help'].includes(result.status) ? 0 : 1;
  }).catch(() => {
    process.stdout.write(JSON.stringify({ status: 'blocked', message: '公网验收未完成；检查域名、DNS、HTTPS 及反向代理配置。' }) + '\n');
    process.exitCode = 1;
  });
}
module.exports = { inspect, main };
