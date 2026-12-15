function storage() {
  const data = new Map();
  return { getAccountInfoSync: () => ({ miniProgram: { appId: 'wx1111111111111111', envVersion: 'develop' } }),
    getStorageSync: k => data.get(k), setStorageSync: (k,v) => data.set(k,v),
    removeStorageSync: k => data.delete(k), getStorageInfoSync: () => ({ keys: [...data.keys()] }) };
}
module.exports = { storage };
