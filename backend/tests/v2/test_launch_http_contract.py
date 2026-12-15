"""Shipped privacy/name services call an isolated real HTTP server, no suppliers."""
from pathlib import Path
import socket
import subprocess
import threading
import time

import uvicorn

ROOT = Path(__file__).resolve().parents[3]
SMOKE = r'''
const assert = require('node:assert/strict');
const {storage} = require('./miniprogram-v2/tests/helpers');
const {createContextStore} = require('./miniprogram-v2/stores/context');
const {createSession} = require('./miniprogram-v2/services/session');
const {createApi} = require('./miniprogram-v2/services/api');
const {createPrivacy} = require('./miniprogram-v2/services/privacy');
async function main() {
  const endpoint = process.argv[2], wx = storage(), context = createContextStore();
  let consentRedirects = 0;
  wx.reLaunch = () => { consentRedirects++; };
  wx.request = options => {
    const url = endpoint + options.url.slice(options.url.indexOf('/v2') + 3);
    fetch(url, {method:options.method, headers:options.header,
      body:options.method === 'GET' ? undefined : JSON.stringify(options.data)})
      .then(async response => options.success({statusCode:response.status, data:await response.json()}))
      .catch(options.fail);
  };
  const session = createSession(wx, context), api = createApi(wx, session, context);
  const privacy = createPrivacy(api, session);
  const policy = await privacy.policy();
  assert.equal(policy.ready, true);
  session.set(await api.request('/auth/wechat-login', {method:'POST', public:true, data:{code:'launch-contract'}}));
  assert.equal((await privacy.status()).accepted, false);
  await assert.rejects(api.request('/families', {method:'POST', data:{name:'合成家庭'}}), {code:'PRIVACY_CONSENT_REQUIRED'});
  assert.equal(consentRedirects, 1);
  assert.equal((await privacy.accept(policy.version, true)).guardian_accepted, true);
  const family = await api.request('/families', {method:'POST', data:{name:'合成家庭'}});
  context.select({familyId:family.id, childId:null}); session.capability(family.id, 'admin');
  const child = await api.request('/families/' + family.id + '/children', {method:'POST', data:{nickname:'合成宝贝', age_months:24}});
  const token = session.token(), generation = session.generation();
  assert.equal((await privacy.rename('  合成家长  ')).nickname, '合成家长');
  assert.equal(session.token(), token); assert.equal(session.generation(), generation);
  assert.equal((await api.request('/me')).user.nickname, '合成家长');
  const data = {kind:'child_deletion', family_id:family.id, child_id:child.id, client_id:'launch-child-delete'};
  const request = await privacy.request(data), replay = await privacy.request(data);
  assert.equal(request.status, 'pending'); assert.equal(request.id, replay.id);
  assert.equal((await privacy.requests()).length, 1);
  assert.equal((await api.request('/families/' + family.id + '/children')).length, 1);
  await privacy.revoke();
  await assert.rejects(api.request('/families/' + family.id + '/children'), {code:'PRIVACY_CONSENT_REQUIRED'});
  assert.equal((await privacy.status()).accepted, false);
  assert.equal((await privacy.requests())[0].status, 'pending');
  process.stdout.write(JSON.stringify({status:'passed', consentRedirects}) + '\n');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
'''


def test_native_launch_services_against_real_http(engine, tmp_path):
    from app.v2.core.config import V2Settings
    from app.v2.main import create_app
    settings = V2Settings(_env_file=None, database_url='sqlite://', jwt_secret='fixture', env='test',
        privacy_enforce=True, privacy_operator='合成测试主体', privacy_contact_email='fixture@example.invalid',
        recognition_provider='disabled', outfit_provider='disabled', private_storage_dir=str(tmp_path / 'media'))
    app = create_app(settings, engine, lambda code: {'openid': code, 'nickname': code})
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='off'))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.02)
        assert server.started
        endpoint = f'http://127.0.0.1:{sock.getsockname()[1]}/v2'
        result = subprocess.run(['node', '-', endpoint], input=SMOKE, cwd=ROOT,
            text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        assert '"status":"passed"' in result.stdout
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
