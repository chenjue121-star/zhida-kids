const { getRuntime } = require('./services/runtime');
App({
  onLaunch() { getRuntime(); },
  onHide() { getRuntime().outfitLocation.clear(); }
});
