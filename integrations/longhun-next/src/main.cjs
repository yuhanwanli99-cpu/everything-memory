const { app, ipcMain, safeStorage, BrowserWindow, nativeImage, clipboard, dialog } = require('electron');

const dataRoot = LiteLoader.path.data;
const qqVersion = LiteLoader.versions?.qqnt;
let qqMediaRoot;
try { qqMediaRoot = require('node:path').join(app.getPath('documents'), 'Tencent Files'); } catch { /* no automatic image support */ }
const names = ['status', 'stickerAction', 'importLegacy', 'saveConnection', 'testConnection', 'testAutoModel', 'saveSocialV2', 'saveV2Tooling', 'saveRoles', 'saveAccess',
  'startReception', 'stopReception', 'draftReception', 'stageWorkbenchImage', 'observeWorkbenchVoice', 'saveMemoryPolicy', 'viewMemory',
  'reviewMemory', 'setMemorySharing', 'eraseMemory', 'everythingMemory', 'saveSearchIndex', 'readAudit', 'startAutoReception', 'startLiveReception', 'advanceReception', 'changeV2Runtime', 'copyDraftHandoff', 'copyCalibrationCue'];
let quitting = false;
const ready = Promise.all([import('./account-config.js'), import('./settings-host.js'), import('./builtin-avatar.js')])
  .then(([{ createConnectionStore }, { createSettingsHost, inspectQQSettingsFrame }, { getBuiltinAvatar }]) => {
    const inspect = event => inspectQQSettingsFrame(event, process.resourcesPath);
    const host = createSettingsHost({
      connections: createConnectionStore({ dataRoot, safeStorage }),
      allowFrame: event => !inspect(event),
      nativeImage, qqMediaRoot, qqVersion, clipboard, builtinAvatar: getBuiltinAvatar,
      async confirmEverything(sender, message, detail) {
        const parent = BrowserWindow.fromWebContents(sender);
        if (!parent || parent.isDestroyed() || !parent.isFocused()) return false;
        const result = await dialog.showMessageBox(parent, {
          type: 'question', title: '龙魂 × Everything', message, detail, noLink: true,
          buttons: ['取消', '确认共享'], defaultId: 0, cancelId: 0
        });
        return result.response === 1 && !parent.isDestroyed();
      },
      getWindows: () => BrowserWindow.getAllWindows()
    });
    return { host, inspect };
  }).catch(() => null);

for (const name of names) {
  ipcMain.handle('longhun-next:' + name, async (event, input) => {
    const runtime = await ready;
    if (!runtime || quitting) return { ok: false, code: 'CONNECTION_HOST_UNAVAILABLE' };
    // Closed diagnostic enum only. Rejections do not load any account state.
    const denied = runtime.inspect(event);
    if (denied) return { ok: false, code: denied };
    return runtime.host.invoke(name, event, input);
  });
}
app.once('before-quit', () => {
  quitting = true;
  void ready.then(runtime => runtime?.host.close());
});

module.exports.onLogin = uid => {
  if (!quitting) void ready.then(runtime => { if (!quitting) runtime?.host.login(uid); });
};
module.exports.onBrowserWindowCreated = window => {
  if (!quitting) void ready.then(runtime => { if (!quitting) runtime?.host.onWindow(window); });
};
