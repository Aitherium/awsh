import { contextBridge, ipcRenderer, webFrame, webUtils } from 'electron'

import { unwrapCloudSignInIpc } from '../../shared/src/cloud-signin-ipc'

import type { DesktopDefaultProfileChange, DesktopProfileRoute } from './desktop-profile'
import type { GatewayServiceBridge, GatewayServiceStatus } from './gateway-service-types'
import type { HudModifierApi, HudModifierStatus } from './hud-modifier-types'
import { customWindowControlsEnabled } from './window-controls'

// Which translucency the OS can back. Asked synchronously because the renderer
// needs it before its first paint, and answered by main because deciding it
// needs `os.release()` — a sandboxed preload may only require electron, events,
// timers and url, so importing node:os here throws before contextBridge runs
// and takes the ENTIRE bridge down with it (window.aitherDesktop undefined =>
// "Desktop IPC bridge is unavailable"). No reply means no glass, which degrades
// to an ordinary opaque window rather than a page thinned over nothing.
const translucencySupport = ipcRenderer.sendSync('aither:translucency:support')
const hudWindowing = ipcRenderer.sendSync('aither:hud:windowing')
const hudNativeDrag = hudWindowing?.nativeDrag === true

const launchFlags: { localModels?: boolean; assumeFreshInstall?: boolean; launchId?: string } | undefined =
  ipcRenderer.sendSync('aither:feature-flags')

// Local, sanitized skin payload for the first renderer theme paint. This does
// not wait on `gateway.ready`, so an unreachable remote primary cannot force
// the built-in palette over the skin configured on this machine.
const localSkin = ipcRenderer.sendSync('aither:skin:local')

// This machine's UI preferences store (#145213), read before the first paint so
// a preference set in another window or in this machine's Webapp paints at once.
const uiPreferencesSnapshot = ipcRenderer.sendSync('aither:ui-preferences:snapshot')

contextBridge.exposeInMainWorld('aitherDesktop', {
  glassSupported: translucencySupport?.glass === true,
  translucencySupported: translucencySupport?.translucency === true,
  // Launch-flag fact: the app was started with --local, so the renderer may
  // show the local-models surfaces. Static for the window's lifetime.
  localModelsEnabled: launchFlags?.localModels === true,
  // Dev-only launch fact: an unpackaged app started with --fresh-install, so
  // onboarding treats this launch as a fresh install. Always false when packaged.
  assumeFreshInstall: launchFlags?.assumeFreshInstall === true,
  // This app launch's id: the same in every window until the app quits.
  launchId: typeof launchFlags?.launchId === 'string' ? launchFlags.launchId : undefined,
  localSkin: localSkin && typeof localSkin === 'object' ? localSkin : null,
  uiPreferences: {
    snapshot: uiPreferencesSnapshot && typeof uiPreferencesSnapshot === 'object' ? uiPreferencesSnapshot : null,
    read: () => ipcRenderer.invoke('aither:ui-preferences:read'),
    write: payload => ipcRenderer.invoke('aither:ui-preferences:write', payload),
    onChanged: callback => {
      const listener = (_event, snapshot) => callback(snapshot)
      ipcRenderer.on('aither:ui-preferences:changed', listener)

      return () => ipcRenderer.removeListener('aither:ui-preferences:changed', listener)
    }
  },
  getConnection: (profile, opts) => ipcRenderer.invoke('aither:connection', profile, opts).then(unwrapCloudSignInIpc),
  // Loopback origin that hosts YouTube's player for the file:// renderer.
  getEmbedHostOrigin: () => ipcRenderer.invoke('aither:embed-host:origin'),
  // Registry-scoped backend resolution: { connectionId, profile } → descriptor.
  getConnectionFor: payload => ipcRenderer.invoke('aither:connection:for', payload).then(unwrapCloudSignInIpc),
  getProfileRoutes: profiles => ipcRenderer.invoke('aither:plugin-profile-routes', profiles),
  revalidateConnection: (opts?: { connectionId?: null | string; force?: boolean; primary?: boolean }) =>
    ipcRenderer.invoke('aither:connection:revalidate', opts),
  getGatewayWsUrl: (profile, options) =>
    ipcRenderer
      .invoke('aither:gateway:ws-url', profile, options?.wake ? { wake: true } : undefined)
      .then(unwrapCloudSignInIpc),
  // Registry-scoped fresh WS URL: { connectionId, profile } → result shape of
  // getGatewayWsUrl, minted against that connection's backend.
  getGatewayWsUrlFor: payload => ipcRenderer.invoke('aither:gateway:ws-url-for', payload).then(unwrapCloudSignInIpc),
  // { connectionId, profile, pluginId, path } → one-use local plugin socket URL, null, or { refused: 'permission' }.
  getPluginWsUrl: payload => ipcRenderer.invoke('aither:plugin:ws-url', payload),
  // Union agent roster across every registered connection.
  getAgentRoster: () => ipcRenderer.invoke('aither:agents:roster'),
  openSessionWindow: (sessionId, opts) => ipcRenderer.invoke('aither:window:openSession', sessionId, opts),
  openSessionInTerminal: (sessionId, opts) => ipcRenderer.invoke('aither:window:openInTerminal', sessionId, opts),
  openWindow: (options?: DesktopProfileRoute) => ipcRenderer.invoke('aither:window:openInstance', options),
  openBrowserWindow: tabId => ipcRenderer.invoke('aither:window:openBrowser', tabId),
  windowRelay: {
    send: payload => ipcRenderer.send('aither:window:relay', payload),
    onMessage: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:window:relay', listener)

      return () => ipcRenderer.removeListener('aither:window:relay', listener)
    }
  },
  onBrowserPopoutClosed: callback => {
    const listener = (_event, tabId) => callback(tabId)
    ipcRenderer.on('aither:browser-popout:closed', listener)

    return () => ipcRenderer.removeListener('aither:browser-popout:closed', listener)
  },
  claimAmbientCue: key => ipcRenderer.invoke('aither:ambient:claim', key),
  windowControls: {
    custom: customWindowControlsEnabled(),
    minimize: () => ipcRenderer.send('aither:window-control', 'minimize'),
    toggleMaximize: () => ipcRenderer.send('aither:window-control', 'toggle-maximize'),
    close: () => ipcRenderer.send('aither:window-control', 'close')
  },
  wakeIndicator: {
    getState: () => ipcRenderer.invoke('aither:wake-indicator:get'),
    setState: state => ipcRenderer.send('aither:wake-indicator:set', state),
    onState: callback => {
      const listener = (_event, state) => callback(state)
      ipcRenderer.on('aither:wake-indicator:state', listener)

      return () => ipcRenderer.removeListener('aither:wake-indicator:state', listener)
    }
  },
  chatOnboarding: {
    size: mode => ipcRenderer.send('aither:window:size', mode)
  },
  petOverlay: {
    // Main renderer → main process: window lifecycle + drag. `request` is
    // `{ bounds, screen }`; resolves with the screen bounds it actually used.
    open: request => ipcRenderer.invoke('aither:pet-overlay:open', request),
    close: () => ipcRenderer.invoke('aither:pet-overlay:close'),
    setBounds: bounds => ipcRenderer.send('aither:pet-overlay:set-bounds', bounds),
    setIgnoreMouse: ignore => ipcRenderer.send('aither:pet-overlay:ignore-mouse', ignore),
    // Flip the overlay focusable (and focus it) while the composer needs keys.
    setFocusable: focusable => ipcRenderer.send('aither:pet-overlay:set-focusable', focusable),
    // Main renderer → overlay (forwarded by main): push the latest pet state.
    pushState: payload => ipcRenderer.send('aither:pet-overlay:state', payload),
    // Overlay → main renderer (forwarded by main): pop back in / composer submit.
    control: payload => ipcRenderer.send('aither:pet-overlay:control', payload),
    // Overlay subscribes to state pushes.
    onState: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:pet-overlay:state', listener)

      return () => ipcRenderer.removeListener('aither:pet-overlay:state', listener)
    },
    // Main renderer subscribes to overlay control messages.
    onControl: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:pet-overlay:control', listener)

      return () => ipcRenderer.removeListener('aither:pet-overlay:control', listener)
    }
  },
  // HUD mode: the chrome-free floating chat. A full app renderer (own gateway)
  // sized as a floating bar, so it mounts the real composer. Main owns the
  // window; `onChanged` keeps every window's toggle truthful.
  hud: {
    nativeDrag: hudNativeDrag,
    windowing: {
      clientPlacement: hudWindowing?.clientPlacement !== false,
      controlDrag: hudWindowing?.controlDrag === true,
      nativeDrag: hudNativeDrag,
      solid: hudWindowing?.solid === true,
      workspaceTransfer: hudWindowing?.workspaceTransfer === true
    },
    open: request => ipcRenderer.invoke('aither:hud:open', request),
    close: () => ipcRenderer.invoke('aither:hud:close'),
    setIgnoreMouse: ignore => ipcRenderer.send('aither:hud:ignore-mouse', ignore),
    beginMove: () => ipcRenderer.send('aither:hud:begin-move'),
    endMove: () => ipcRenderer.send('aither:hud:end-move'),
    moveBy: delta => ipcRenderer.send('aither:hud:move-by', delta),
    setWorkspaceTransfer: transferring => ipcRenderer.send('aither:hud:workspace-transfer', transferring),
    setBounds: bounds => ipcRenderer.send('aither:hud:set-bounds', bounds),
    resetLayout: () => ipcRenderer.invoke('aither:hud:reset-layout'),
    // Whether the band covers the window below the bar. Main pairs it with the
    // user's translucency setting to decide the native frost (macOS vibrancy /
    // Windows 11 DWM backdrop) — see hudFrostFor.
    setFrost: showing => ipcRenderer.invoke('aither:hud:frost', showing),
    // The HUD tells main which session it is on; main hands that back to the
    // app window when the HUD closes, so the app can re-home onto it.
    setSession: sessionId => ipcRenderer.send('aither:hud:session', sessionId),
    onGoto: callback => {
      const listener = (_event, sessionId) => callback(sessionId)
      ipcRenderer.on('aither:hud:goto', listener)

      return () => ipcRenderer.removeListener('aither:hud:goto', listener)
    },
    onChanged: callback => {
      const listener = (_event, state) => callback(state)
      ipcRenderer.on('aither:hud:changed', listener)

      return () => ipcRenderer.removeListener('aither:hud:changed', listener)
    },
    // Linux only, and silent elsewhere: where the cursor is, in page
    // coordinates, or null when it has left the window. Stands in for the
    // mousemove that `setIgnoreMouseEvents(true, { forward: true })` delivers on
    // macOS and Windows but not here.
    onCursor: callback => {
      const listener = (_event, point) => callback(point)
      ipcRenderer.on('aither:hud:cursor', listener)

      return () => ipcRenderer.removeListener('aither:hud:cursor', listener)
    },
    // Main's game-overlay watch: whether a fullscreen app (a game) is under
    // the HUD, so the renderer can step back to the low-opacity overlay
    // treatment while one owns the screen.
    onGameOverlay: callback => {
      const listener = (_event, state) => callback(state)
      ipcRenderer.on('aither:hud:game-overlay', listener)

      return () => ipcRenderer.removeListener('aither:hud:game-overlay', listener)
    }
  },
  hudModifier: {
    getSettings: () => ipcRenderer.invoke('aither:hud-modifier:settings:get'),
    setEnabled: enabled => ipcRenderer.invoke('aither:hud-modifier:settings:set', enabled),
    openPermissionSettings: () => ipcRenderer.invoke('aither:hud-modifier:permission'),
    onStatus: callback => {
      const listener = (_event: Electron.IpcRendererEvent, status: HudModifierStatus) => callback(status)
      ipcRenderer.on('aither:hud-modifier:status', listener)

      return () => ipcRenderer.removeListener('aither:hud-modifier:status', listener)
    }
  } satisfies HudModifierApi,
  // macOS native screenshot gesture; captures require a main-issued request.
  screenshot:
    process.platform === 'darwin'
      ? {
          getSettings: () => ipcRenderer.invoke('aither:screenshot:settings:get'),
          setEnabled: enabled => ipcRenderer.invoke('aither:screenshot:settings:set', enabled),
          openPermissionSettings: kind => ipcRenderer.invoke('aither:screenshot:permission', kind),
          capture: requestId => ipcRenderer.invoke('aither:screenshot:capture', requestId),
          onStatus: callback => {
            const listener = (_event, status) => callback(status)
            ipcRenderer.on('aither:screenshot:status', listener)

            return () => ipcRenderer.removeListener('aither:screenshot:status', listener)
          },
          onRequest: callback => {
            const channel = 'aither:screenshot:request'
            const listener = (_event, requestId) => callback(requestId)

            if (ipcRenderer.listenerCount(channel) === 0) {
              ipcRenderer.send('aither:screenshot:subscribe', true)
            }

            ipcRenderer.on(channel, listener)

            return () => {
              ipcRenderer.removeListener(channel, listener)

              if (ipcRenderer.listenerCount(channel) === 0) {
                ipcRenderer.send('aither:screenshot:subscribe', false)
              }
            }
          }
        }
      : undefined,
  // Quick Entry: the global-hotkey mini composer window. Main owns the OS
  // shortcut + the persisted preference; the quick window only captures text
  // and hands it back, and the primary renderer submits it through the normal
  // prompt path.
  quickEntry: {
    getSettings: () => ipcRenderer.invoke('aither:quick-entry:settings:get'),
    setSettings: patch => ipcRenderer.invoke('aither:quick-entry:settings:set', patch),
    // Invoke returns the delivery result so the draft is not lost (#85590).
    submit: payload => ipcRenderer.invoke('aither:quick-entry:submit', payload),
    // Main cannot invoke the primary renderer, so it receives this ack (#85590).
    ackSubmit: (correlationId, result) => ipcRenderer.send('aither:quick-entry:ack', { correlationId, result }),
    dismiss: () => ipcRenderer.send('aither:quick-entry:dismiss'),
    // Primary renderer → main → quick window: gateway connection state + the
    // recent-session options the target picker offers. Main caches the latest
    // payload so a freshly spawned quick window starts from truth.
    pushState: payload => ipcRenderer.send('aither:quick-entry:state', payload),
    // Quick window subscribes to those pushes.
    onState: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:quick-entry:state', listener)

      return () => ipcRenderer.removeListener('aither:quick-entry:state', listener)
    },
    // Main → primary renderer: a submit captured by the quick window.
    onSubmit: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:quick-entry:submit', listener)

      return () => ipcRenderer.removeListener('aither:quick-entry:submit', listener)
    },
    // Main → quick window: you were just summoned (reset draft + refocus).
    onShown: callback => {
      const listener = () => callback()
      ipcRenderer.on('aither:quick-entry:shown', listener)

      return () => ipcRenderer.removeListener('aither:quick-entry:shown', listener)
    },
    // Main → quick window: the outcome of a submit whose relay already timed
    // out. Delivery is now KNOWN — reconcile the unknown state instead of
    // leaving the user to resend a prompt that may already be delivered.
    onLateResult: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:quick-entry:late-result', listener)

      return () => ipcRenderer.removeListener('aither:quick-entry:late-result', listener)
    }
  },
  getBootProgress: () => ipcRenderer.invoke('aither:boot-progress:get'),
  getConnectionConfig: profile => ipcRenderer.invoke('aither:connection-config:get', profile),
  saveConnectionConfig: payload => ipcRenderer.invoke('aither:connection-config:save', payload),
  applyConnectionConfig: payload => ipcRenderer.invoke('aither:connection-config:apply', payload),
  testConnectionConfig: payload => ipcRenderer.invoke('aither:connection-config:test', payload),
  // Plugin SDK host.setProfileBackend / clearProfileBackend: main confirms
  // natively before a plugin's backend serves, or stops serving, a profile.
  setProfileBackend: payload => ipcRenderer.invoke('aither:profile-backend:set', payload),
  confirmSetProfileBackend: payload => ipcRenderer.invoke('aither:profile-backend:confirm-set', payload),
  clearProfileBackend: payload => ipcRenderer.invoke('aither:profile-backend:clear', payload),
  confirmClearProfileBackend: payload => ipcRenderer.invoke('aither:profile-backend:confirm-clear', payload),
  // Opt-in OS-keychain encryption for stored gateway secrets (default off —
  // see secret-storage-policy.ts). get never touches the OS keychain.
  getSecretStorageEncryption: () => ipcRenderer.invoke('aither:secret-storage:get'),
  setSecretStorageEncryption: (on: boolean) => ipcRenderer.invoke('aither:secret-storage:set', on),
  // v2 multi-connection registry: named agent sources (local / remote / cloud / ssh).
  connections: {
    list: () => ipcRenderer.invoke('aither:connections:list'),
    save: payload => ipcRenderer.invoke('aither:connections:save', payload),
    remove: id => ipcRenderer.invoke('aither:connections:remove', id),
    setPrimary: id => ipcRenderer.invoke('aither:connections:set-primary', id),
    setLaunchMode: mode => ipcRenderer.invoke('aither:connections:set-launch-mode', mode),
    setLastUsed: id => ipcRenderer.invoke('aither:connections:set-last-used', id),
    test: id => ipcRenderer.invoke('aither:connections:test', id),
    updateManaged: id => ipcRenderer.invoke('aither:connections:update-managed', id),
    // Fan out `aither update` to every eligible registered connection.
    // Optional excludeIds skips rows the caller updates through another path.
    updateAll: options => ipcRenderer.invoke('aither:connections:update-all', options),
    // Registry lifecycle push (main → renderer): a connection was removed or
    // materially edited, so secondaries scoped to it must be disposed (and,
    // for edits, re-dialed at the new target).
    onChanged: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:connections:changed', listener)

      return () => ipcRenderer.removeListener('aither:connections:changed', listener)
    }
  },
  sshConfigHosts: () => ipcRenderer.invoke('aither:ssh-config:hosts'),
  sshResolveHost: host => ipcRenderer.invoke('aither:ssh-config:resolve', host),
  probeConnectionConfig: remoteUrl => ipcRenderer.invoke('aither:connection-config:probe', remoteUrl),
  // `options` lets a registry-editor draft sign in BEFORE it is saved: the
  // main process settles the draft's connection id up front so the login
  // window writes into the per-connection cookie jar the saved entry will
  // read (not the legacy shared jar an unsaved URL would fall back to).
  oauthLoginConnectionConfig: (remoteUrl, options) =>
    ipcRenderer.invoke('aither:connection-config:oauth-login', remoteUrl, options),
  oauthLogoutConnectionConfig: remoteUrl => ipcRenderer.invoke('aither:connection-config:oauth-logout', remoteUrl),
  // Aither Cloud: one system-browser sign-in powers discovery + silent
  // per-agent sign-in (portal token exchange).
  cloud: {
    status: () => ipcRenderer.invoke('aither:cloud:status'),
    login: () => ipcRenderer.invoke('aither:cloud:login'),
    cancelLogin: () => ipcRenderer.invoke('aither:cloud:login-cancel'),
    loginUrl: () => ipcRenderer.invoke('aither:cloud:login-url'),
    logout: () => ipcRenderer.invoke('aither:cloud:logout'),
    discover: () => ipcRenderer.invoke('aither:cloud:discover'),
    agentSignIn: (dashboardUrl, agentId) => ipcRenderer.invoke('aither:cloud:agent-sign-in', dashboardUrl, agentId)
  },
  profile: {
    getDefault: () => ipcRenderer.invoke('aither:profile:default:get'),
    setDefault: (route: DesktopProfileRoute) => ipcRenderer.invoke('aither:profile:default:set', route),
    onDefaultChanged: (callback: (route: DesktopProfileRoute | null, change?: DesktopDefaultProfileChange) => void) => {
      const listener = (
        _event: Electron.IpcRendererEvent,
        route: DesktopProfileRoute | null,
        change?: DesktopDefaultProfileChange
      ) => callback(route, change)
      ipcRenderer.on('aither:profile:default:changed', listener)

      return () => ipcRenderer.removeListener('aither:profile:default:changed', listener)
    },
    get: () => ipcRenderer.invoke('aither:profile:get'),
    remember: name => ipcRenderer.invoke('aither:profile:remember', name),
    importConnections: (record: Record<string, string>) =>
      ipcRenderer.invoke('aither:profile:connections:import', record),
    rememberConnection: (connectionId: string, profile: string) =>
      ipcRenderer.invoke('aither:profile:connections:remember', connectionId, profile),
    set: name => ipcRenderer.invoke('aither:profile:set', name)
  },
  // Main answers with its envelope (apps/shared/src/cloud-signin-ipc.ts): the
  // remote body, a refused Cloud sign-in, or an expected 404 (which Electron
  // would otherwise log with a stack), each its own variant, never by shape.
  api: request => ipcRenderer.invoke('aither:api', request).then(unwrapCloudSignInIpc),
  notify: payload => ipcRenderer.invoke('aither:notify', payload),
  notifySupported: () => ipcRenderer.invoke('aither:notify:supported'),
  claimStartupLatency: () => ipcRenderer.invoke('aither:startup-latency:claim'),
  requestMicrophoneAccess: () => ipcRenderer.invoke('aither:requestMicrophoneAccess'),
  readWindowBelow: () => ipcRenderer.invoke('aither:window:readBelow'),
  readFileDataUrl: filePath => ipcRenderer.invoke('aither:readFileDataUrl', filePath),
  readFileDataUrlForAttach: filePath => ipcRenderer.invoke('aither:readFileDataUrlForAttach', filePath),
  dataUrlReadMax: {
    get: () => ipcRenderer.invoke('aither:data-url-read-max:get'),
    set: maxMb => ipcRenderer.invoke('aither:data-url-read-max:set', maxMb)
  },
  readFileText: filePath => ipcRenderer.invoke('aither:readFileText', filePath),
  readPluginSource: (filePath: string) => ipcRenderer.invoke('aither:readPluginSource', filePath),
  selectPaths: options => ipcRenderer.invoke('aither:selectPaths', options),
  selectSavePath: options => ipcRenderer.invoke('aither:selectSavePath', options),
  saveTextFileAs: request => ipcRenderer.invoke('aither:saveTextFileAs', request),
  writeClipboard: text => ipcRenderer.invoke('aither:writeClipboard', text),
  readClipboard: () => ipcRenderer.invoke('aither:readClipboard'),
  saveGatewayFile: payload => ipcRenderer.invoke('aither:saveGatewayFile', payload),
  saveImageFromUrl: url => ipcRenderer.invoke('aither:saveImageFromUrl', url),
  contextMenuEdit: command => ipcRenderer.invoke('aither:context-menu:edit', command),
  contextMenuCopyImage: () => ipcRenderer.invoke('aither:context-menu:copy-image'),
  contextMenuSpellcheck: action => ipcRenderer.invoke('aither:context-menu:spellcheck', action),
  contextMenuGuestAddWord: payload => ipcRenderer.invoke('aither:context-menu:guest-add-word', payload),
  spellcheckDictionary: (op, word) => ipcRenderer.invoke('aither:spellcheck:dictionary', { op, word }),
  onContextMenuSpellcheck: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:context-menu-spellcheck', listener)

    return () => ipcRenderer.removeListener('aither:context-menu-spellcheck', listener)
  },
  saveImageBuffer: (data, ext, name) => ipcRenderer.invoke('aither:saveImageBuffer', { data, ext, name }),
  capturePreview: payload => ipcRenderer.invoke('aither:capturePreview', payload),
  savePastedText: text => ipcRenderer.invoke('aither:savePastedText', { text }),
  saveClipboardImage: () => ipcRenderer.invoke('aither:saveClipboardImage'),
  getPathForFile: file => {
    try {
      return webUtils.getPathForFile(file) || ''
    } catch {
      return ''
    }
  },
  normalizePreviewTarget: (target, baseDir) => ipcRenderer.invoke('aither:normalizePreviewTarget', target, baseDir),
  watchPreviewFile: url => ipcRenderer.invoke('aither:watchPreviewFile', url),
  watchDirectory: dir => ipcRenderer.invoke('aither:watchDirectory', dir),
  stopPreviewFileWatch: id => ipcRenderer.invoke('aither:stopPreviewFileWatch', id),
  setActiveWork: payload => ipcRenderer.send('aither:active-work', payload),
  scheduleStreamWorkWake: (token, delayMs) => ipcRenderer.send('aither:stream-work-wake', { token, delayMs }),
  onStreamWorkWake: callback => {
    const listener = (_event, token) => callback(token)
    ipcRenderer.on('aither:stream-work-ready', listener)

    return () => ipcRenderer.removeListener('aither:stream-work-ready', listener)
  },
  setTitleBarTheme: payload => ipcRenderer.send('aither:titlebar-theme', payload),
  setNativeTheme: mode => ipcRenderer.send('aither:native-theme', mode),
  setTranslucency: payload => ipcRenderer.send('aither:translucency', payload),
  setKeepAwake: mode => ipcRenderer.send('aither:keep-awake', mode),
  // Once per computer, after a timed sleep interrupted a turn with keep-awake off.
  onKeepAwakeOffer: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:keep-awake-offer', listener)

    return () => ipcRenderer.removeListener('aither:keep-awake-offer', listener)
  },
  minimizeToTray: {
    get: () => ipcRenderer.invoke('aither:minimize-to-tray:get'),
    set: on => ipcRenderer.invoke('aither:minimize-to-tray:set', on),
    onChanged: callback => {
      const listener = (_event, status) => callback(status)
      ipcRenderer.on('aither:minimize-to-tray:changed', listener)

      return () => ipcRenderer.removeListener('aither:minimize-to-tray:changed', listener)
    }
  },
  gatewayService: {
    get: () => ipcRenderer.invoke('aither:gateway-service:get'),
    set: enabled => ipcRenderer.invoke('aither:gateway-service:set', enabled),
    onChanged: callback => {
      const listener = (_event: unknown, status: GatewayServiceStatus) => callback(status)
      ipcRenderer.on('aither:gateway-service:changed', listener)

      return () => ipcRenderer.removeListener('aither:gateway-service:changed', listener)
    }
  } satisfies GatewayServiceBridge,
  setDisableF12: blocked => ipcRenderer.send('aither:devtools:disable-f12', blocked),
  setF12ShortcutActive: active => ipcRenderer.send('aither:f12ShortcutActive', Boolean(active)),
  onF12Shortcut: callback => {
    const listener = (_event, input) => callback(input)
    ipcRenderer.on('aither:f12-shortcut', listener)

    return () => ipcRenderer.removeListener('aither:f12-shortcut', listener)
  },
  setPreviewShortcutActive: active => ipcRenderer.send('aither:previewShortcutActive', Boolean(active)),
  setPreviewGuestHidden: (webContentsId, hidden) =>
    ipcRenderer.send('aither:preview-guest-hidden', { webContentsId, hidden: Boolean(hidden) }),
  beginPreviewGuestActivity: webContentsId => ipcRenderer.invoke('aither:preview-guest-activity:begin', webContentsId),
  endPreviewGuestActivity: token => ipcRenderer.invoke('aither:preview-guest-activity:end', token),
  executePreviewGuestScript: (token, code) => ipcRenderer.invoke('aither:preview-guest-activity:script', token, code),
  syncPreviewSignins: request => ipcRenderer.invoke('aither:preview-signins:sync', request),
  migratePreviewSigninsForProfile: (request: { oldProfile: string; newProfile: string }) =>
    ipcRenderer.invoke('aither:preview-signins:profile-renamed', request),
  dropPreviewSigninsForProfile: (request: { profile: string }) =>
    ipcRenderer.invoke('aither:preview-signins:profile-deleted', request),
  openExternal: url => ipcRenderer.invoke('aither:openExternal', url),
  freeTierChallenge: {
    // Load the account service's challenge page in a hidden window (revealed
    // only if the page asks for the human). Resolves with how it ended.
    run: request => ipcRenderer.invoke('aither:freeTierChallenge:run', request)
  },
  mcpOauth: {
    // One-shot loopback listener for MCP OAuth against remote backends: bind
    // on this machine, hand redirectUri to mcp.servers.oauth.start, then wait
    // for the provider redirect and relay code/state via oauth.callback.
    listen: () => ipcRenderer.invoke('aither:mcp-oauth:listen'),
    wait: (id, timeoutMs) => ipcRenderer.invoke('aither:mcp-oauth:wait', id, timeoutMs),
    cancel: id => ipcRenderer.invoke('aither:mcp-oauth:cancel', id)
  },
  openPreviewInBrowser: url => ipcRenderer.invoke('aither:openPreviewInBrowser', url),
  reachPreviewUrl: url => ipcRenderer.invoke('aither:preview:reach', url),
  setActiveConnectionRoute: route => ipcRenderer.send('aither:connection:active-route', route),
  fetchLinkTitle: url => ipcRenderer.invoke('aither:fetchLinkTitle', url),
  resolveFavicon: url => ipcRenderer.invoke('aither:resolveFavicon', url),
  sanitizeWorkspaceCwd: cwd => ipcRenderer.invoke('aither:workspace:sanitize', cwd),
  settings: {
    getDefaultProjectDir: () => ipcRenderer.invoke('aither:setting:defaultProjectDir:get'),
    setDefaultProjectDir: dir => ipcRenderer.invoke('aither:setting:defaultProjectDir:set', dir),
    pickDefaultProjectDir: () => ipcRenderer.invoke('aither:setting:defaultProjectDir:pick')
  },
  preparedSubmissions: {
    read: () => ipcRenderer.invoke('aither:prepared-submissions:read'),
    update: (key, entry) => ipcRenderer.invoke('aither:prepared-submissions:update', key, entry),
    compareAndSet: (key, expected, entry) =>
      ipcRenderer.invoke('aither:prepared-submissions:compare-and-set', key, expected, entry)
  },
  zoom: {
    // Current zoom of this window, as { level, percent }.
    get: () => ipcRenderer.invoke('aither:zoom:get'),
    // Synchronous zoom factor (1 = 100%). Coordinate math needs it in the
    // same tick as the event it converts, so no IPC round-trip here.
    factor: () => webFrame.getZoomFactor(),
    setPercent: percent => ipcRenderer.send('aither:zoom:set-percent', percent),
    // Fires on every zoom change, including the Ctrl/Cmd +/-/0 shortcuts,
    // so the settings UI can stay in sync with the keyboard.
    onChanged: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:zoom:changed', listener)

      return () => ipcRenderer.removeListener('aither:zoom:changed', listener)
    }
  },
  revealLogs: () => ipcRenderer.invoke('aither:logs:reveal'),
  getRecentLogs: () => ipcRenderer.invoke('aither:logs:recent'),
  // Fire-and-forget: persists a renderer error-boundary catch (with component
  // stack) to desktop.log so crashes survive the window (#79428).
  reportRendererError: report => ipcRenderer.send('aither:logs:renderer-error', report),
  logLine: (line: string): void => ipcRenderer.send('aither:logs:renderer-line', line),
  readDir: dirPath => ipcRenderer.invoke('aither:fs:readDir', dirPath),
  gitRoot: startPath => ipcRenderer.invoke('aither:fs:gitRoot', startPath),
  revealPath: targetPath => ipcRenderer.invoke('aither:fs:reveal', targetPath),
  openDir: dirPath => ipcRenderer.invoke('aither:fs:openDir', dirPath),
  desktopPluginsRoot: () => ipcRenderer.invoke('aither:fs:desktopPluginsRoot'),
  reconcileDesktopPlugins: async () => (await ipcRenderer.invoke('aither:fs:reconcileDesktopPlugins')).published,
  reconcileDesktopPluginsReport: () => ipcRenderer.invoke('aither:fs:reconcileDesktopPlugins'),
  logsRoot: (profile?: string) => ipcRenderer.invoke('aither:fs:logsRoot', profile),
  renamePath: (targetPath, newName) => ipcRenderer.invoke('aither:fs:rename', targetPath, newName),
  writeTextFile: (filePath, content) => ipcRenderer.invoke('aither:fs:writeText', filePath, content),
  trashPath: targetPath => ipcRenderer.invoke('aither:fs:trash', targetPath),
  pluginFiles: {
    request: (pluginId, labels) => ipcRenderer.invoke('aither:pluginFiles:request', pluginId, labels),
    grants: pluginId => ipcRenderer.invoke('aither:pluginFiles:grants', pluginId),
    revoke: (pluginId, folderId) => ipcRenderer.invoke('aither:pluginFiles:revoke', pluginId, folderId),
    op: (pluginId, request) => ipcRenderer.invoke('aither:pluginFiles:op', pluginId, request),
    onChanged: callback => {
      const listener = (_event, change) => callback(change)
      ipcRenderer.on('aither:pluginFiles:changed', listener)

      return () => ipcRenderer.removeListener('aither:pluginFiles:changed', listener)
    }
  },
  git: {
    worktreeList: repoPath => ipcRenderer.invoke('aither:git:worktreeList', repoPath),
    worktreeAdd: (repoPath, options) => ipcRenderer.invoke('aither:git:worktreeAdd', repoPath, options),
    worktreeRemove: (repoPath, worktreePath, options) =>
      ipcRenderer.invoke('aither:git:worktreeRemove', repoPath, worktreePath, options),
    branchSwitch: (repoPath, branch) => ipcRenderer.invoke('aither:git:branchSwitch', repoPath, branch),
    branchList: repoPath => ipcRenderer.invoke('aither:git:branchList', repoPath),
    baseBranchList: repoPath => ipcRenderer.invoke('aither:git:baseBranchList', repoPath),
    repoStatus: repoPath => ipcRenderer.invoke('aither:git:repoStatus', repoPath),
    fileDiff: (repoPath, filePath) => ipcRenderer.invoke('aither:git:fileDiff', repoPath, filePath),
    scanRepos: (roots, options) => ipcRenderer.invoke('aither:git:scanRepos', roots, options),
    review: {
      list: (repoPath, scope, baseRef) => ipcRenderer.invoke('aither:git:review:list', repoPath, scope, baseRef),
      diff: (repoPath, filePath, scope, baseRef, staged) =>
        ipcRenderer.invoke('aither:git:review:diff', repoPath, filePath, scope, baseRef, staged),
      stage: (repoPath, filePath) => ipcRenderer.invoke('aither:git:review:stage', repoPath, filePath),
      unstage: (repoPath, filePath) => ipcRenderer.invoke('aither:git:review:unstage', repoPath, filePath),
      revert: (repoPath, filePath) => ipcRenderer.invoke('aither:git:review:revert', repoPath, filePath),
      revParse: (repoPath, ref) => ipcRenderer.invoke('aither:git:review:revParse', repoPath, ref),
      commit: (repoPath, message, push) => ipcRenderer.invoke('aither:git:review:commit', repoPath, message, push),
      commitContext: repoPath => ipcRenderer.invoke('aither:git:review:commitContext', repoPath),
      push: repoPath => ipcRenderer.invoke('aither:git:review:push', repoPath),
      shipInfo: repoPath => ipcRenderer.invoke('aither:git:review:shipInfo', repoPath),
      prList: (repoPath, branches, numbers) =>
        ipcRenderer.invoke('aither:git:review:prList', repoPath, branches, numbers),
      createPr: repoPath => ipcRenderer.invoke('aither:git:review:createPr', repoPath)
    }
  },
  terminal: {
    attach: id => ipcRenderer.invoke('aither:terminal:attach', id),
    cwd: id => ipcRenderer.invoke('aither:terminal:cwd', id),
    dispose: id => ipcRenderer.invoke('aither:terminal:dispose', id),
    resize: (id, size) => ipcRenderer.invoke('aither:terminal:resize', id, size),
    start: options => ipcRenderer.invoke('aither:terminal:start', options),
    write: (id, data) => ipcRenderer.invoke('aither:terminal:write', id, data),
    onData: (id, callback) => {
      const channel = `aither:terminal:${id}:data`
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on(channel, listener)

      return () => ipcRenderer.removeListener(channel, listener)
    },
    onExit: (id, callback) => {
      const channel = `aither:terminal:${id}:exit`
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on(channel, listener)

      return () => ipcRenderer.removeListener(channel, listener)
    }
  },
  userDevice: {
    state: () => ipcRenderer.invoke('aither:user-device:state'),
    setMode: (agent, mode) => ipcRenderer.invoke('aither:user-device:set-mode', agent, mode),
    forgetAgent: (agent, renamedTo) => ipcRenderer.invoke('aither:user-device:forget-agent', agent, renamedTo),
    authorize: (params, agent) => ipcRenderer.invoke('aither:user-device:authorize', params, agent),
    grant: (agent, sessionId, scope) => ipcRenderer.invoke('aither:user-device:grant', agent, sessionId, scope),
    exec: (params, agent) => ipcRenderer.invoke('aither:user-device:exec', params, agent),
    cancel: (params, agent) => ipcRenderer.invoke('aither:user-device:cancel', params, agent),
    release: (params, agent) => ipcRenderer.invoke('aither:user-device:release', params, agent),
    onChanged: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:user-device:changed', listener)

      return () => ipcRenderer.removeListener('aither:user-device:changed', listener)
    }
  },
  onClosePreviewRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:close-preview-requested', listener)

    return () => ipcRenderer.removeListener('aither:close-preview-requested', listener)
  },
  onPreviewNav: callback => {
    const listener = (_event, command) => callback(command)
    ipcRenderer.on('aither:preview-nav', listener)

    return () => ipcRenderer.removeListener('aither:preview-nav', listener)
  },
  onOpenFolderRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:open-folder-requested', listener)

    return () => ipcRenderer.removeListener('aither:open-folder-requested', listener)
  },
  onOpenUpdatesRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:open-updates', listener)

    return () => ipcRenderer.removeListener('aither:open-updates', listener)
  },
  onDeepLink: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:deep-link', listener)

    return () => ipcRenderer.removeListener('aither:deep-link', listener)
  },
  signalDeepLinkReady: () => ipcRenderer.invoke('aither:deep-link-ready'),
  // A pop-out's Sign in to Nous: the main window runs it (electron/cloud-signin-window.ts).
  requestCloudSignIn: () => ipcRenderer.send('aither:cloud-signin:request'),
  takeCloudSignInRequest: () => ipcRenderer.invoke('aither:cloud-signin:take'),
  onCloudSignInRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:cloud-signin:start', listener)

    return () => ipcRenderer.removeListener('aither:cloud-signin:start', listener)
  },
  // The main window's sign-in succeeded: every window hears it (a parked Cloud machine redials).
  cloudSignInDone: () => ipcRenderer.send('aither:cloud-signin:done'),
  onCloudSignedIn: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:cloud-signin:signed-in', listener)

    return () => ipcRenderer.removeListener('aither:cloud-signin:signed-in', listener)
  },
  probePluginRepo: payload => ipcRenderer.invoke('aither:plugin:probe', payload),
  installDesktopPlugin: payload => ipcRenderer.invoke('aither:plugin:installDesktop', payload),
  removeDesktopPlugin: payload => ipcRenderer.invoke('aither:plugin:removeDesktop', payload),
  onWindowStateChanged: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:window-state-changed', listener)

    return () => ipcRenderer.removeListener('aither:window-state-changed', listener)
  },
  onFocusSession: callback => {
    const listener = (_event, sessionId) => callback(sessionId)
    ipcRenderer.on('aither:focus-session', listener)

    return () => ipcRenderer.removeListener('aither:focus-session', listener)
  },
  onNotificationAction: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:notification-action', listener)

    return () => ipcRenderer.removeListener('aither:notification-action', listener)
  },
  onNotificationActivate: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:notification-activate', listener)

    return () => ipcRenderer.removeListener('aither:notification-activate', listener)
  },
  onExternalOpenFailed: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:external-open-failed', listener)

    return () => ipcRenderer.removeListener('aither:external-open-failed', listener)
  },
  onPreviewFileChanged: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:preview-file-changed', listener)

    return () => ipcRenderer.removeListener('aither:preview-file-changed', listener)
  },
  onBackendExit: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:backend-exit', listener)

    return () => ipcRenderer.removeListener('aither:backend-exit', listener)
  },
  // Soft gateway-mode apply finished tearing down the primary backend. Renderer
  // should wipe session lists + re-dial without a window reload. `detail.profile`
  // names the one profile whose route moved (a plugin's setProfileBackend).
  onConnectionApplied: callback => {
    const listener = (_event, detail) => callback(detail && typeof detail === 'object' ? detail : {})
    ipcRenderer.on('aither:connection:applied', listener)

    return () => ipcRenderer.removeListener('aither:connection:applied', listener)
  },
  onPowerResume: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:power-resume', listener)

    return () => ipcRenderer.removeListener('aither:power-resume', listener)
  },
  // AC ↔ battery transitions; renderers slow their backstop polls on battery.
  getOnBattery: () => ipcRenderer.invoke('aither:power-battery:get'),
  onBatteryChanged: callback => {
    const listener = (_event, onBattery) => callback(Boolean(onBattery))
    ipcRenderer.on('aither:power-battery', listener)

    return () => ipcRenderer.removeListener('aither:power-battery', listener)
  },
  // Whether the user is at this computer, by the OS idle clock where one is trustworthy.
  presence: {
    get: () => ipcRenderer.invoke('aither:presence:get'),
    onChange: callback => {
      const listener = (_event, snapshot) => callback(snapshot)
      ipcRenderer.on('aither:presence', listener)

      return () => ipcRenderer.removeListener('aither:presence', listener)
    }
  },
  onBootProgress: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:boot-progress', listener)

    return () => ipcRenderer.removeListener('aither:boot-progress', listener)
  },
  // First-launch bootstrap progress -- emitted by the install.ps1 stage
  // runner in main.ts (apps/desktop/electron/bootstrap-runner.ts).
  // Renderer's install overlay subscribes to live events and queries the
  // current snapshot via getBootstrapState() to recover after a devtools
  // reload mid-bootstrap.
  getBootstrapState: () => ipcRenderer.invoke('aither:bootstrap:get'),
  probeLocalBackend: () => ipcRenderer.invoke('aither:local-backend:probe'),
  continueBootstrapLocal: () => ipcRenderer.invoke('aither:bootstrap:continue-local'),
  recycleBackend: profile => ipcRenderer.invoke('aither:backend:recycle', profile),
  resetBootstrap: () => ipcRenderer.invoke('aither:bootstrap:reset'),
  updateHold: {
    recheck: () => ipcRenderer.invoke('aither:update-hold:recheck'),
    quit: () => ipcRenderer.invoke('aither:update-hold:quit'),
    startAnyway: (request: { holdId: string; confirmed: true }) =>
      ipcRenderer.invoke('aither:update-hold:start-anyway', request)
  },
  repairBootstrap: () => ipcRenderer.invoke('aither:bootstrap:repair'),
  cancelBootstrap: () => ipcRenderer.invoke('aither:bootstrap:cancel'),
  onBootstrapEvent: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('aither:bootstrap:event', listener)

    return () => ipcRenderer.removeListener('aither:bootstrap:event', listener)
  },
  getVersion: (scope?: { connectionId?: string; profile?: string }) => ipcRenderer.invoke('aither:version', scope),
  relaunchApp: () => ipcRenderer.invoke('aither:app:relaunch'),
  getMachineProfile: () => ipcRenderer.invoke('aither:machine:profile'),
  getRemoteDisplayReason: () => ipcRenderer.invoke('aither:get-remote-display-reason'),
  uninstall: {
    summary: () => ipcRenderer.invoke('aither:uninstall:summary'),
    run: mode => ipcRenderer.invoke('aither:uninstall:run', { mode }),
    openAppsSettings: () => ipcRenderer.invoke('aither:uninstall:openAppsSettings')
  },
  updates: {
    check: opts => ipcRenderer.invoke('aither:updates:check', opts),
    apply: opts => ipcRenderer.invoke('aither:updates:apply', opts),
    setChannel: name => ipcRenderer.invoke('aither:updates:channel:set', name),
    getPrestage: () => ipcRenderer.invoke('aither:updates:prestage:get'),
    setPrestage: enabled => ipcRenderer.invoke('aither:updates:prestage:set', enabled),
    onStatus: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:updates:status', listener)

      return () => ipcRenderer.removeListener('aither:updates:status', listener)
    },
    onProgress: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('aither:updates:progress', listener)

      return () => ipcRenderer.removeListener('aither:updates:progress', listener)
    },
    takePendingRun: () => ipcRenderer.invoke('aither:updates:metric:take'),
    ackPendingRun: sent => ipcRenderer.invoke('aither:updates:metric:ack', sent),
    onPendingRun: callback => {
      const listener = () => callback()
      ipcRenderer.on('aither:updates:metric:pending', listener)

      return () => ipcRenderer.removeListener('aither:updates:metric:pending', listener)
    }
  },
  desktopMetrics: {
    setEnabled: (on, profile) => ipcRenderer.invoke('aither:desktop-metrics:set-enabled', on, profile),
    takeRendererCrashes: () => ipcRenderer.invoke('aither:desktop-metrics:crash:take'),
    ackRendererCrashes: sent => ipcRenderer.invoke('aither:desktop-metrics:crash:ack', sent)
  },
  themes: {
    fetchMarketplace: id => ipcRenderer.invoke('aither:vscode-theme:fetch', id),
    searchMarketplace: query => ipcRenderer.invoke('aither:vscode-theme:search', query)
  },
  // Find-in-page (Ctrl/Cmd+F): delegates to Electron's
  // webContents.findInPage on the IPC sender's window so a Cmd+F pressed
  // in a secondary session window searches THAT window, not the primary.
  // `onFoundInPage` returns the unsubscribe fn; the renderer wires it via
  // `initFindInPageListener` in store/find-in-page.ts and tears it down
  // when the FindBar unmounts.
  findInPage: (query, options) => ipcRenderer.invoke('aither:find-in-page', query, options),
  stopFindInPage: () => ipcRenderer.invoke('aither:stop-find-in-page'),
  onFoundInPage: callback => {
    const listener = (_event, result) => callback(result)
    ipcRenderer.on('aither:found-in-page', listener)

    return () => ipcRenderer.removeListener('aither:found-in-page', listener)
  },
  // Main-process `before-input-event` forwards Ctrl/Cmd+F here so renderer
  // can open the FindBar even when the GTK compositor has already grabbed
  // the chord at the windowing layer (#81727).
  onOpenFindBarRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('aither:open-find-bar', listener)

    return () => ipcRenderer.removeListener('aither:open-find-bar', listener)
  }
})
