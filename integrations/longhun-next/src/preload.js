// This entry is loaded by LiteLoader's sandboxed CommonJS-compatible preload.
const { contextBridge, ipcRenderer } = require('electron');
if (process.isMainFrame !== false) {
  const call = (name, value) => ipcRenderer.invoke('longhun-next:' + name, value);
  contextBridge.exposeInMainWorld('longhunNext', {
    status: () => call('status'),
    stickerAction: value => call('stickerAction',value),
    importLegacy: value => call('importLegacy', value),
    saveConnection: value => call('saveConnection', value),
    testConnection: value => call('testConnection', value),
    testAutoModel: value => call('testAutoModel', value),
    saveSocialV2: value => call('saveSocialV2', value),
    saveV2Tooling: value => call('saveV2Tooling', value),
    saveRoles: value => call('saveRoles', value),
    saveAccess: value => call('saveAccess', value),
    startReception: value => call('startReception', value),
    stopReception: value => call('stopReception', value),
    draftReception: value => call('draftReception', value),
    stageWorkbenchImage: value => call('stageWorkbenchImage', value),
    observeWorkbenchVoice: value => call('observeWorkbenchVoice', value),
    saveMemoryPolicy: value => call('saveMemoryPolicy', value),
    viewMemory: value => call('viewMemory', value),
    reviewMemory: value => call('reviewMemory', value),
    setMemorySharing: value => call('setMemorySharing', value),
    eraseMemory: value => call('eraseMemory', value),
    everythingMemory: value => call('everythingMemory', value),
    saveSearchIndex: value => call('saveSearchIndex', value),
    readAudit: value => call('readAudit', value),
    startAutoReception: value => call('startAutoReception', value),
    startLiveReception: value => call('startLiveReception', value),
    advanceReception: value => call('advanceReception', value),
    changeV2Runtime: value => call('changeV2Runtime', value),
    copyDraftHandoff: value => call('copyDraftHandoff', value),
    copyCalibrationCue: value => call('copyCalibrationCue', value),
    onWorkbenchChanged(callback) {
      if (typeof callback !== 'function') return () => {};
      const listener = () => callback();
      ipcRenderer.on('longhun-next:workbenchChanged', listener);
      return () => ipcRenderer.removeListener('longhun-next:workbenchChanged', listener);
    },
    onSessionChanged(callback) {
      if (typeof callback !== 'function') return () => {};
      const listener = () => callback();
      ipcRenderer.on('longhun-next:sessionChanged', listener);
      return () => ipcRenderer.removeListener('longhun-next:sessionChanged', listener);
    }
  });
}

// Private main -> calibrated renderer only. The page cannot supply a recipient,
// an IPC channel or text. The bound main-process handler must grant each nonce
// once, checking the running session and account again at claim time.
if (process.isMainFrame === true && ['on', 'invoke', 'send'].every(k => typeof ipcRenderer[k] === 'function')) {
  const group = '9900009901';
  const uuid = s => typeof s === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(s);
  const textOk = text => typeof text === 'string' && text.length > 0 && text.length <= 300 && /[^\s\p{Cf}]/u.test(text) &&
    !/[\p{Cc}\p{Cs}\p{Bidi_Control}\u2028\u2029]/u.test(text) && !/龙魂(?:校准|测试|续句)-[a-f0-9]{12}/i.test(text);
  const shape = ['nonce', 'webContentsId', 'groupId', 'callbackId', 'msgId', 'text', 'expiresAt'];
  const recent = new Set(), waiting = new Set();
  function consume(id) {
    if (recent.has(id)) return false;
    if (recent.size >= 256) recent.delete(recent.values().next().value);
    recent.add(id);
    return true;
  }
  ipcRenderer.on('longhun-next:auto-cancel', (event, nonce) => {
    if ((event?.senderId !== undefined && event.senderId !== 0) || !uuid(nonce)) return;
    waiting.delete(nonce);
    consume(nonce);
  });
  // No generic renderer API. Only the host issues a one-use sticker job;
  // fixed commands below, no command string or path accepted from the page.
  ipcRenderer.on('longhun-next:sticker-ready',async(event,nonce,...extra)=>{
    if((event?.senderId!==undefined&&event.senderId!==0)||extra.length||!uuid(nonce)||!consume(nonce))return;
    const start=Date.now();waiting.add(nonce);
    try {
      const job=await ipcRenderer.invoke('longhun-next:claimSticker',{nonce});
      if(!waiting.delete(nonce)||!job||job.nonce!==nonce||!uuid(job.callbackId)||!Number.isSafeInteger(job.webContentsId)||job.webContentsId<=0||
        !Number.isSafeInteger(job.expiresAt)||Date.now()<start||Date.now()>=job.expiresAt||job.expiresAt>start+3000)return;
      const {body,op,callbackId,webContentsId}=job;
      const methods={list:'fetchFavEmojiList',send:'sendMsg',collect:'addFavEmoji',remark:'modifyFavEmojiDesc'};
      if(!Object.hasOwn(methods,op)||!body||typeof body!=='object'||!consume(callbackId))return;
      const digest=v=>typeof v==='string'&&/^[a-f0-9]{32}$/.test(v);
      if(op==='send'){
        const el=body.msgElements?.[0];
        if(body.peer?.chatType!==2||body.peer.peerUid!==group||body.peer.guildId!==''||!/^7\d{18}$/.test(body.msgId)||!consume(body.msgId)||
           body.msgElements.length!==1||el?.elementType!==2||el.picElement?.picSubType!==1||!digest(el.picElement.md5HexStr)||el.textElement)return;
      }
      if(op==='list'&&(typeof body.resId!=='string'||body.count!==100||body.backwardFetch!==true))return;
      if(op==='collect'&&(!digest(body.req?.md5)||body.req.isMarkFace!==false||typeof body.req.emojiPath!=='string'))return;
      if(op==='remark'){
        const req=body.req??body.request??body;
        if(!digest(req.md5)||!req.resId||typeof req.desc!=='string'||!req.desc||req.desc.length>20)return;
      }
      ipcRenderer.send('RM_IPCFROM_RENDERER'+webContentsId,{type:'request',callbackId,eventName:'ntApi',peerId:webContentsId},
        {cmdName:'nodeIKernelMsgService/'+methods[op],cmdType:'invoke',payload:[body,undefined]});
    } catch { /* A lost claim is not retried. */ } finally {waiting.delete(nonce);}
  });
  // Fixed voice conversion only. Neither this handler nor the one-use grant is exposed to the page.
  ipcRenderer.on('longhun-next:voice-ready', async (event, nonce, ...extra) => {
    if ((event?.senderId !== undefined && event.senderId !== 0) || extra.length || !uuid(nonce) || !consume(nonce)) return;
    const start=Date.now(); waiting.add(nonce);
    const fields=(value,keys)=>value && typeof value==='object' && !Array.isArray(value) && Reflect.ownKeys(value).length===keys.length &&
      keys.every(k=>Object.hasOwn(Object.getOwnPropertyDescriptor(value,k)??{},'value'));
    try {
      const job=await ipcRenderer.invoke('longhun-next:claimVoiceText',{nonce});
      if(!waiting.delete(nonce) || !fields(job,['nonce','callbackId','webContentsId','expiresAt','msgId','peer','msgElement']))return;
      const {callbackId,webContentsId,expiresAt,msgId,peer,msgElement}=job;
      const now=Date.now(),ptt=msgElement?.pttElement;
      if(job.nonce!==nonce || !uuid(callbackId) || !Number.isSafeInteger(webContentsId) || webContentsId<1 ||
         !Number.isSafeInteger(expiresAt) || now<start || now-start>3000 || expiresAt<=now || expiresAt>now+3000 ||
         typeof msgId!=='string' || !/^[1-9]\d{0,21}$/.test(msgId) || !fields(peer,['chatType','peerUid','guildId']) ||
         peer.chatType!==2 || peer.peerUid!==group || !['','0'].includes(peer.guildId) || msgElement?.elementType!==4 ||
         typeof msgElement.elementId!=='string' || !/^[1-9]\d{0,21}$/.test(msgElement.elementId) || !ptt ||
         typeof ptt.fileUuid!=='string' || !ptt.fileUuid || !/^[a-f0-9]{32}$/i.test(ptt.md5HexStr) ||
         !Number.isInteger(ptt.duration) || ptt.duration<1 || ptt.duration>60 ||
         !consume(callbackId))return;
      ipcRenderer.send('RM_IPCFROM_RENDERER'+webContentsId,
        {type:'request',callbackId,eventName:'ntApi',peerId:webContentsId},
        {cmdName:'nodeIKernelMsgService/translatePtt2Text',cmdType:'invoke',payload:[{msgId,peer,msgElement},undefined]});
    } catch { waiting.delete(nonce); } // No retry; the host requires the exact outbound request, result 0 and matching update.
  });
  ipcRenderer.on('longhun-next:auto-ready', async (event, nonce, ...extra) => {
    try {
      if ((event?.senderId !== undefined && event.senderId !== 0) || extra.length || !uuid(nonce) || !consume(nonce)) return;
      const started = Date.now();
      waiting.add(nonce);
      let job;
      try { job = await ipcRenderer.invoke('longhun-next:claimAutoText', { nonce }); }
      catch { waiting.delete(nonce); return; }
      if (!waiting.delete(nonce)) return;
      if (!job || typeof job !== 'object' || Array.isArray(job) || Reflect.ownKeys(job).length !== shape.length ||
          !shape.every(k => Object.hasOwn(Object.getOwnPropertyDescriptor(job, k) ?? {}, 'value'))) return;
      const { webContentsId, groupId, callbackId, msgId, text, expiresAt } = job;
      const now = Date.now();
      if (job.nonce !== nonce || !Number.isSafeInteger(webContentsId) || webContentsId < 1 || groupId !== group ||
          !uuid(callbackId) || typeof msgId !== 'string' || !/^7\d{18}$/.test(msgId) || !textOk(text) ||
          !Number.isSafeInteger(expiresAt) || now < started || now - started > 3000 || expiresAt <= now || expiresAt > now + 3000 ||
          !consume(callbackId) || !consume(msgId)) return;
      const body = { msgId, peer: { chatType: 2, peerUid: group, guildId: '' },
        msgElements: [{ elementType: 1, elementId: '', textElement: { content: text } }], msgAttributeInfos: new Map() };
      ipcRenderer.send('RM_IPCFROM_RENDERER' + webContentsId,
        { type: 'request', callbackId, eventName: 'ntApi', peerId: webContentsId },
        { cmdName: 'nodeIKernelMsgService/sendMsg', cmdType: 'invoke', payload: [body, undefined] });
    } catch { /* No retry. Only the host can confirm a QQ callback and matching echo. */ }
  });
}
