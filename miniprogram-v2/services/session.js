// The IDE can reuse storage when a project changes AppID. Legacy JWTs can
// still be valid on the server, so never infer their origin from the project.
function entryStorage(platform) {
  let appId;
  try { appId = platform.getAccountInfoSync().miniProgram.appId; }
  catch (_) { /* An unsupported client cannot restore a saved identity. */ }
  if (typeof appId !== 'string' || !appId) return new Map();
  const prefix = 'v2:app:' + appId + ':';
  // Old account-scoped data remains available to its original server user
  // after a fresh login. No unscoped credential or form can be adopted.
  for (const key of ['v2:auth', 'v2:pending-invitation', 'v2:first-child-draft']) {
    if (platform.getStorageSync(key)) platform.removeStorageSync(key);
  }
  return {
    get: key => platform.getStorageSync(prefix + key),
    set: (key, value) => platform.setStorageSync(prefix + key, value),
    delete: key => platform.removeStorageSync(prefix + key)
  };
}
const AUTH = 'auth';
const PENDING = 'pending-invitation';
const FIRST_CHILD_DRAFT = 'first-child-draft';
function createSession(storage, context) {
  const entry = entryStorage(storage);
  const saved = entry.get(AUTH);
  let identity = saved && saved.token && saved.user && typeof saved.user.id === 'string' ? saved : null;
  let generation = 0;
  // A privacy restriction invalidates family access, but not the login that
  // owns a pending consent withdrawal or file cleanup.
  let loginGeneration = 0;
  const capabilities = new Map();
  function anonymousDraft() {
    const draft = entry.get(FIRST_CHILD_DRAFT);
    if (draft && draft.owner === 'anonymous' && draft.form && typeof draft.form === 'object') return draft.form;
    if (draft) entry.delete(FIRST_CHILD_DRAFT);
  }
  // A legacy unowned form cannot safely be assigned to the restored account.
  if (identity) entry.delete(FIRST_CHILD_DRAFT);
  else anonymousDraft();
  function cleanFiles(k) {
    if (!k.endsWith(':media-files') && !k.endsWith(':media-tempfiles')) return;
    const paths = storage.getStorageSync(k) || [];
    for (const filePath of paths) {
      try {
        if(k.endsWith(':media-files') && storage.removeSavedFile)storage.removeSavedFile({filePath,fail(){}});
        if(k.endsWith(':media-tempfiles') && storage.getFileSystemManager)storage.getFileSystemManager().unlink({filePath,fail(){}});
      } catch (_) {
        // Continue clearing the other files and credentials even if a platform API throws.
      }
    }
  }
  function purge(id) {
    if (!id) return;
    const prefix = 'v2:' + id + ':';
    storage.getStorageInfoSync().keys.filter(k => k.startsWith(prefix)).forEach(k => {cleanFiles(k);storage.removeStorageSync(k);});
  }
  function key(family, name) {
    if (!identity) throw new Error('尚未登录');
    return 'v2:' + identity.user.id + ':' + (family || '_') + ':' + name;
  }
  return {
    token: () => identity ? identity.token : undefined,
    user: () => identity ? identity.user : null,
    generation: () => generation,
    loginGeneration: () => loginGeneration,
    updateUser(user) {
      if (!identity || !user || user.id !== identity.user.id) throw new Error('账号已变化，请重新读取资料');
      identity = { ...identity, user: { ...identity.user, ...user } };
      entry.set(AUTH, identity);
    },
    restrictPrivacy() {
      // Keep same-account drafts and unknown-operation keys for recovery after renewed consent.
      generation += 1; capabilities.clear(); context.clear();
    },
    set(value) {
      if (!value.token || !value.user || typeof value.user.id !== 'string') throw new Error('登录响应格式错误');
      const draft = !identity ? anonymousDraft() : undefined;
      if (identity && identity.user.id !== value.user.id) {
        purge(identity.user.id); entry.delete(PENDING);
      }
      const invitation = entry.get(PENDING);
      if (invitation && invitation.userId && invitation.userId !== value.user.id) entry.delete(PENDING);
      else if (invitation && !invitation.userId) entry.set(PENDING, { token: invitation.token, userId: value.user.id });
      identity = { token: value.token, user: value.user, expires_at: value.expires_at };
      if (draft) storage.setStorageSync(key('_', 'first-child-draft'), draft);
      entry.delete(FIRST_CHILD_DRAFT);
      entry.set(AUTH, identity); loginGeneration = ++generation; capabilities.clear(); context.clear();
    },
    logout({ preserveInvitation = false } = {}) {
      purge(identity && identity.user.id); identity = null; loginGeneration = ++generation;
      if (!preserveInvitation) entry.delete(PENDING);
      entry.delete(AUTH); entry.delete(FIRST_CHILD_DRAFT); capabilities.clear(); context.clear();
    },
    firstChildDraft(value) {
      if (!arguments.length) return identity ? storage.getStorageSync(key('_', 'first-child-draft')) : anonymousDraft();
      if (identity) {
        if (value) storage.setStorageSync(key('_', 'first-child-draft'), value);
        else storage.removeStorageSync(key('_', 'first-child-draft'));
        entry.delete(FIRST_CHILD_DRAFT);
      } else if (value) entry.set(FIRST_CHILD_DRAFT, { owner: 'anonymous', form: value });
      else entry.delete(FIRST_CHILD_DRAFT);
    },
    pending(value) {
      if (arguments.length) {
        if (value) entry.set(PENDING, { token: value, userId: identity && identity.user.id });
        else entry.delete(PENDING);
      }
      const invitation = entry.get(PENDING);
      if (invitation && (!identity || identity.user.id === invitation.userId)) return invitation.token;
    },
    names(family, prefix) {
      if (!identity || !family || !prefix) return [];
      const start = key(family, prefix);
      return storage.getStorageInfoSync().keys.filter(k => k.startsWith(start))
        .map(k => k.slice(start.length)).filter(Boolean);
    },
    read(family, name) { return identity ? storage.getStorageSync(key(family, name)) : undefined; },
    write(family, name, value) { storage.setStorageSync(key(family, name), value); },
    remove(family, name) { if (identity) storage.removeStorageSync(key(family, name)); },
    capability(family, role) {
      const previous = capabilities.get(family) || {role:null,epoch:0};
      if (arguments.length > 1 && previous.role !== role) {
        capabilities.set(family,{role,epoch:previous.epoch+1});
        // Role history is in memory only. A confirmed viewer on a cold
        // start may still have editor-only photos from the last session.
        if(identity && (role==='viewer' || (role===null && ['admin','editor'].includes(previous.role)))){
          const prefix=key(family,'');
          storage.getStorageInfoSync().keys.filter(k=>k.startsWith(prefix) && (k===prefix+'media-files' || k.startsWith(prefix+'intake-local:') || k.startsWith(prefix+'duplicate-choices:'))).forEach(k=>{cleanFiles(k);storage.removeStorageSync(k);});
        }
      }
      return capabilities.get(family) || previous;
    },
    canEdit(family) {return ['admin','editor'].includes(this.capability(family).role);},
    clearFamily(family) {
      if (!identity) return;
      const prefix = key(family, '');
      storage.getStorageInfoSync().keys.filter(k => k.startsWith(prefix)).forEach(k => {cleanFiles(k);storage.removeStorageSync(k);});
      this.capability(family, null);
      const families = this.read('_', 'families');
      if (families) this.write('_', 'families', families.filter(f => f.id !== family));
      if (this.read('_', 'family') === family) this.remove('_', 'family');
      if (context.capture().current && context.capture().current.familyId === family) context.clear();
    },
    mutationKey(family, operation, payload) {
      const k = key(family, 'mutation:' + operation);
      const signature = JSON.stringify(payload);
      const previous = storage.getStorageSync(k);
      if (previous && previous.signature === signature) return previous.value;
      const value = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2) + '-' + Math.random().toString(36).slice(2);
      storage.setStorageSync(k, { signature, value });
      return value;
    },
    pendingMutation(family, operation) {
      const record = this.read(family, 'mutation:' + operation);
      if (!record || !record.value || typeof record.signature !== 'string') return null;
      try { return { payload: JSON.parse(record.signature), value: record.value }; }
      catch (_) { return null; }
    },
    completeMutation(family, operation) { storage.removeStorageSync(key(family, 'mutation:' + operation)); }
  };
}
module.exports = { createSession };
