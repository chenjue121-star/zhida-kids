const environments = {
  develop: { apiBase: 'https://api.zhidakids.cn/v2' },
  trial: { apiBase: 'https://api.zhidakids.cn/v2' },
  release: { apiBase: 'https://api.zhidakids.cn/v2' }
};

function resolveApiBase(platform) {
  if (!platform || typeof platform.getAccountInfoSync !== 'function') {
    throw new Error('无法识别小程序运行环境，请更新微信后重试');
  }
  let env;
  try { env = platform.getAccountInfoSync().miniProgram.envVersion; }
  catch (e) { throw new Error('无法读取小程序运行环境，请重试'); }
  if (!['develop', 'trial', 'release'].includes(env)) throw new Error('无法识别小程序运行环境，请重试');
  const value = environments[env] && environments[env].apiBase;
  const match = typeof value === 'string' && value.match(/^https:\/\/([a-zA-Z0-9.-]+)(?::443)?\/v2\/?$/);
  const host = match && match[1].toLowerCase();
  const labels = host ? host.split('.') : [];
  const publicDomain = host && host.length <= 253 && labels.length >= 2 &&
    labels.every(label => label.length <= 63 && /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(label)) &&
    /^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$/.test(labels[labels.length - 1]) &&
    !['test', 'invalid', 'example', 'internal', 'local', 'localhost'].includes(labels[labels.length - 1]);
  const privateHost = host && (host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local') ||
    /^(?:127\.|10\.|192\.168\.|169\.254\.|0\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(host));
  if (!match || !publicDomain || privateHost) {
    throw new Error('此版本尚未配置正式 HTTPS 服务地址，请联系运营者');
  }
  return value.replace(/\/$/, '');
}

module.exports = { environments, apiBase: environments.develop.apiBase, resolveApiBase };
