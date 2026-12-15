#!/usr/bin/env node
'use strict';
// Static preflight only. It neither uploads code nor contacts providers/WeChat.
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const KNOWN_TEST_APPID = 'wx33ab8a66217dc933';

function validApi(value) {
  if (typeof value !== 'string' || !/^https:\/\/[a-z0-9.-]+(?::443)?\/v2\/?$/i.test(value)) return false;
  const url = new URL(value);
  const host = url.hostname.toLowerCase();
  const tld = host.split('.').at(-1);
  return host.length <= 253 && host.includes('.') && !net.isIP(host) &&
    /^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$/.test(tld) &&
    !['test', 'invalid', 'example', 'internal', 'local', 'localhost'].includes(tld) &&
    !host.endsWith('.localhost') && !host.endsWith('.local') &&
    host.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label));
}

function inspect(root, expectedApi, expectedAppId) {
  const checks = [];
  const check = (name, passed, message) => checks.push({ name, passed: Boolean(passed), message });
  const readJson = name => JSON.parse(fs.readFileSync(path.join(root, name), 'utf8'));
  const config = require(path.join(root, 'config.js'));
  for (const env of ['trial', 'release']) {
    const value = config.environments && config.environments[env] && config.environments[env].apiBase;
    let passed = validApi(value);
    if (passed && config.resolveApiBase) {
      try {
        passed = config.resolveApiBase({ getAccountInfoSync: () => ({ miniProgram: { envVersion: env } }) }) === value.replace(/\/$/, '');
      } catch { passed = false; }
    }
    check(env + '_api', passed, '填写此环境的公开 HTTPS 域名，以 /v2 结尾；禁止本机地址及 IP');
  }
  if (expectedApi !== undefined) {
    check('backend_api_match', validApi(expectedApi) && ['trial', 'release'].every(env =>
      config.environments?.[env]?.apiBase?.replace(/\/$/, '') === expectedApi.replace(/\/$/, '')),
    '前端体验/正式地址须与 V2_PUBLIC_API_BASE_URL 一致');
  }
  const app = readJson('app.json');
  const pages = app.pages;
  const safePages = Array.isArray(pages) && pages.length > 0 && pages.every(page =>
    typeof page === 'string' && /^pages\/[a-z0-9-]+(?:\/[a-z0-9-]+)?$/.test(page)) && new Set(pages).size === pages.length;
  check('page_files', safePages && pages.every(page => ['.js', '.json', '.wxml'].every(ext =>
    fs.existsSync(path.join(root, page + ext)))), '已注册页面的 JS/JSON/WXML 必须齐全');
  const project = readJson('project.config.json');
  const privateName = 'project.private.config.json';
  const privateProject = fs.existsSync(path.join(root, privateName)) ? readJson(privateName) : {};
  const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  for (const current of [project, privateProject]) {
    if (!isObject(current) || current.setting !== undefined && !isObject(current.setting)) {
      throw new Error('Invalid project settings');
    }
  }
  check('formal_appid', typeof expectedAppId === 'string' && /^wx[0-9a-f]{16}$/.test(expectedAppId) &&
    expectedAppId !== KNOWN_TEST_APPID && project.appid === expectedAppId &&
    (privateProject.appid === undefined || privateProject.appid === expectedAppId),
    '必须通过 --appid 提供在正式小程序后台人工核验的 AppID，且项目和本地私有配置均不得与其冲突。禁止已确认的测试号');
  // Developer Tools gives local private settings precedence over shared settings.
  const effectiveSettings = { ...project.setting, ...privateProject.setting };
  check('domain_validation', effectiveSettings.urlCheck === true,
    '提审项目必须开启合法域名校验；检查 project.private.config.json 本地覆盖');
  const ignores = project.packOptions?.ignore || [];
  check('exclude_tests', ignores.some(item => item.type === 'folder' && item.value === 'tests'), '打包配置必须排除测试目录');
  let sourceBytes = 0;
  function walk(folder) {
    for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
      const full = path.join(folder, entry.name);
      const relative = path.relative(root, full).split(path.sep).join('/');
      if (entry.name.startsWith('.') || relative === 'project.private.config.json' || ignores.some(item =>
        item.type === 'folder' && (relative === item.value || relative.startsWith(item.value + '/')) ||
        item.type === 'file' && relative === item.value)) continue;
      if (entry.isSymbolicLink()) throw new Error('Symlink in package');
      if (entry.isDirectory()) walk(full);
      else if (entry.isFile()) sourceBytes += fs.statSync(full).size;
    }
  }
  walk(root);
  return { status: checks.every(item => item.passed) ? 'ready' : 'blocked', checks, source_bytes: sourceBytes,
    note: 'AppID 静态格式与一致性核对不证明账号资格、备案或微信平台发布状态。源码字节数仅供排查资源。开发者工具编译、上传包大小、后台配置及真机验收仍需单独执行。' };
}

function main(args) {
  let root = path.resolve(__dirname, '../miniprogram-v2');
  let api;
  let appid;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--root' && args[i + 1]) root = path.resolve(args[++i]);
    else if (args[i] === '--api-base' && args[i + 1]) api = args[++i];
    else if (args[i] === '--appid' && appid === undefined && args[i + 1] && !args[i + 1].startsWith('--')) appid = args[++i];
    else throw new Error('Invalid arguments');
  }
  return inspect(root, api, appid);
}
if (require.main === module) {
  try {
    const report = main(process.argv.slice(2));
    process.stdout.write(JSON.stringify(report, null, 2) + '\n');
    process.exitCode = report.status === 'ready' ? 0 : 1;
  } catch {
    process.stdout.write(JSON.stringify({ status: 'blocked', message: '无法读取发布配置或页面；请检查路径与参数' }) + '\n');
    process.exitCode = 1;
  }
}
module.exports = { inspect, validApi };
