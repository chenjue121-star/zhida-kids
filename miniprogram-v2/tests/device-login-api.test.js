const { test } = require('node:test');
const assert = require('node:assert/strict');
const config = require('../config');
const { storage } = require('./helpers');
const { createContextStore } = require('../stores/context');
const { createSession } = require('../services/session');
const { createApi } = require('../services/api');

test('development WeChat login requests the deployed HTTPS service', async () => {
  const platform = storage();
  const context = createContextStore();
  const session = createSession(platform, context);
  const identity = { token: 'synthetic-token', user: { id: 'synthetic-user' } };
  let sent;
  platform.request = options => {
    sent = options;
    options.success({ statusCode: 200, data: identity });
  };
  const result = await createApi(platform, session, context).request('/auth/wechat-login', {
    method: 'POST', public: true, data: { code: 'synthetic-wechat-code' }
  });
  assert.equal(sent.url, 'https://api.zhidakids.cn/v2/auth/wechat-login');
  assert.equal(sent.method, 'POST');
  assert.equal(sent.header.Authorization, undefined);
  assert.deepEqual(result, identity);
  assert.equal(config.apiBase, config.resolveApiBase(platform));
});

test('development rejects loopback and insecure addresses before sending a login code', async () => {
  const original = config.environments.develop.apiBase;
  const platform = storage();
  const context = createContextStore();
  const session = createSession(platform, context);
  let calls = 0;
  platform.request = () => { calls += 1; };
  try {
    for (const address of ['http://127.0.0.1:8001/v2', 'https://127.0.0.1/v2', 'http://api.zhidakids.cn/v2', '']) {
      config.environments.develop.apiBase = address;
      const pending = createApi(platform, session, context).request('/auth/wechat-login', {
        method: 'POST', public: true, data: { code: 'synthetic-wechat-code' }
      });
      // A rejected configuration must not enter wx.request at all.
      assert.equal(calls, 0, address);
      await assert.rejects(pending, error => error.code === 'API_NOT_CONFIGURED');
    }
  } finally {
    config.environments.develop.apiBase = original;
  }
});
