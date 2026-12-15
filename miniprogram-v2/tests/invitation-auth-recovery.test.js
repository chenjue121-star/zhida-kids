const { test } = require('node:test');
const assert = require('node:assert/strict');
const { storage } = require('./helpers');
const { createContextStore } = require('../stores/context');
const { createSession } = require('../services/session');
const { createApi } = require('../services/api');
const { createPrivacy } = require('../services/privacy');
const { resolveEntry } = require('../services/entry');

function harness() {
  const platform = storage();
  const context = createContextStore();
  const session = createSession(platform, context);
  const routes = [];
  const requests = [];
  platform.reLaunch = options => routes.push(options.url);
  platform.request = options => requests.push(options);
  const api = createApi(platform, session, context);
  const privacy = createPrivacy(api, session);
  session.set({ token: 'synthetic-old-session', user: { id: 'synthetic-invitee' } });
  session.pending('synthetic-family-invitation');
  return { platform, context, session, api, privacy, routes, requests };
}

test('an invitation survives policy redirect and expired privacy status through same-account login', async () => {
  const h = harness();
  h.session.write('synthetic-family', 'children', [{ id: 'synthetic-child' }]);
  const paths = [];
  let expired = true;
  h.platform.request = options => {
    const path = new URL(options.url).pathname.replace(/^\/v2/, '');
    paths.push(path);
    if (path === '/invitations/preview') {
      return options.success({ statusCode: 403, data: { error: { code: 'PRIVACY_CONSENT_REQUIRED' } } });
    }
    if (path === '/privacy/status') {
      return options.success(expired
        ? { statusCode: 401, data: { error: { code: 'UNAUTHORIZED' } } }
        : { statusCode: 200, data: { accepted: true, guardian_accepted: true, consent_required: false } });
    }
    if (path === '/me') {
      return options.success({ statusCode: 200, data: { families: [], memberships: [] } });
    }
    assert.fail('Unexpected mocked request: ' + path);
  };

  await assert.rejects(h.api.request('/invitations/preview', {
    method: 'POST', data: { token: h.session.pending() }
  }), error => error.code === 'PRIVACY_CONSENT_REQUIRED');
  assert.equal(h.routes.at(-1), '/pages/privacy/privacy?mode=consent');
  assert.equal(h.session.pending(), 'synthetic-family-invitation');

  await assert.rejects(h.privacy.status(), error => error.status === 401);
  assert.equal(h.routes.at(-1), '/pages/login/login');
  assert.equal(h.session.token(), undefined);
  assert.equal(h.session.read('synthetic-family', 'children'), undefined);
  assert.deepEqual(paths, ['/invitations/preview', '/privacy/status']);

  expired = false;
  h.session.set({ token: 'synthetic-renewed-session', user: { id: 'synthetic-invitee' } });
  assert.equal(await resolveEntry(h), 'invitation',
    'same-account login must resume the invitation after privacy status expires');
  assert.equal(h.session.pending(), 'synthetic-family-invitation');
  assert.deepEqual(paths, ['/invitations/preview', '/privacy/status', '/privacy/status']);
});

test('a late privacy 401 after explicit logout cannot restore an invitation', async () => {
  const h = harness();
  const pending = h.privacy.status();
  assert.equal(h.requests.length, 1);
  h.session.logout();
  const generation = h.session.generation();

  h.requests[0].success({ statusCode: 401, data: { error: { code: 'UNAUTHORIZED' } } });
  await assert.rejects(pending, error => error.code === 'STALE');
  assert.equal(h.session.token(), undefined);
  assert.equal(h.session.user(), null);
  assert.equal(h.session.pending(), undefined);
  assert.equal(h.session.generation(), generation);
  assert.deepEqual(h.routes, []);
});

test('a late privacy 401 from another account cannot change the current session or invitation', async () => {
  const h = harness();
  const pending = h.privacy.status();
  assert.equal(h.requests.length, 1);
  h.session.set({ token: 'synthetic-other-session', user: { id: 'synthetic-other-user' } });
  assert.equal(h.session.pending(), undefined);
  h.session.pending('synthetic-other-invitation');
  h.session.write('synthetic-other-family', 'children', [{ id: 'synthetic-other-child' }]);
  h.context.select({ familyId: 'synthetic-other-family', childId: 'synthetic-other-child' });
  const generation = h.session.generation();
  const context = h.context.capture();

  h.requests[0].success({ statusCode: 401, data: { error: { code: 'UNAUTHORIZED' } } });
  await assert.rejects(pending, error => error.code === 'STALE');
  assert.equal(h.session.token(), 'synthetic-other-session');
  assert.equal(h.session.user().id, 'synthetic-other-user');
  assert.equal(h.session.pending(), 'synthetic-other-invitation');
  assert.deepEqual(h.session.read('synthetic-other-family', 'children'), [{ id: 'synthetic-other-child' }]);
  assert.equal(h.session.generation(), generation);
  assert.deepEqual(h.context.capture(), context);
  assert.deepEqual(h.routes, []);
});
