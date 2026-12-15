function needsConsent(status) {
  return !status || status.consent_required || !status.accepted || !status.guardian_accepted;
}
function createPrivacy(api, session) {
  return {
    policy: () => api.request('/privacy/policy', { public: true }),
    status: () => api.request('/privacy/status'),
    accept: (version, guardian) => api.request('/privacy/consents', {
      method: 'POST', data: { version, accepted: true, guardian: !!guardian }
    }),
    revoke: () => api.request('/privacy/consents/revoke', { method: 'POST', identityOnly: true }),
    async requests() {
      const result = await api.request('/privacy/requests');
      return Array.isArray(result) ? result : result.items || [];
    },
    request: data => api.request('/privacy/requests', { method: 'POST', data }),
    async rename(value) {
      const nickname = (value || '').trim();
      if (!nickname || [...nickname].length > 80) throw new Error('显示名须为 1–80 个字');
      const user = await api.request('/me', { method: 'PUT', data: { nickname } });
      session.updateUser(user);
      return user;
    }
  };
}
module.exports = { createPrivacy, needsConsent };
