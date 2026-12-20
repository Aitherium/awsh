/**
 * Which persisted keys are machine-level UI preferences (#145213).
 *
 * Only these leave localStorage for the machine's shared store, so native
 * Desktop and every browser that opens this machine's Webapp show the same
 * choices. Scoped families keep their scope inside the key name (a
 * `….profile.<name>` or per-connection suffix): only the location changes.
 *
 * Deliberately NOT here (they stay in this browser/window):
 * - credentials, grants and connection config: gateway registry, custom model
 *   endpoints, plugin decisions and preview-script grants, embed permissions;
 * - per-window or per-device runtime state: layout tree, open tiles and tabs,
 *   last route/session, scroll, zoom, pet and popout geometry, keep-awake;
 * - drafts, queues, journals and caches: composer queue, in-flight turns,
 *   pending/prepared submissions, previews, pricing, backend skin cache, the
 *   "provider configured" onboarding cache (each backend answers that itself);
 * - one-off notices: butterbar, update and real-profile prompts.
 */

const SHARED_KEYS: ReadonlySet<string> = new Set([
  // Appearance.
  'aither-desktop-theme-v2',
  'aither-desktop-mode-v1',
  'aither-desktop-profile-themes-v1',
  'aither-desktop-profile-modes-v1',
  'aither-desktop-user-themes-v1',
  'aither.desktop.backdrop.v1',
  'aither.desktop.chat-text-scale.v1',
  'aither.desktop.interfaceMode.v1',
  'aither.desktop.portalAccent.v1',
  'aither.desktop.portalArtwork.v1',
  'aither.desktop.portalDensity.v1',
  'aither.desktop.portalReadingWidth.v1',
  'aither.desktop.portalSidebarStyle.v1',
  'aither.desktop.textDirection',
  'aither.desktop.translucency.v2',
  'aither.desktop.user-bubble-transparency.v1',
  // Sessions sidebar and profile rail.
  'aither.desktop.agentShell.v1',
  'aither.desktop.agentsGroupedByWorkspace',
  'aither.desktop.profileColors',
  'aither.desktop.profileOrder',
  'aither.desktop.profileRailVisible',
  'aither.desktop.sessionListDensity',
  'aither.desktop.sessionOrder',
  'aither.desktop.sessionOrder.manual',
  'aither.desktop.showAllProfiles',
  'aither.desktop.sidebarAgentsGrouped.allProfiles',
  'aither.desktop.sidebarCardRows',
  'aither.desktop.sidebarGrouping',
  'aither.desktop.sidebarGrouping.allProfiles',
  'aither.desktop.sidebarHideMessaging',
  'aither.desktop.sidebarRowMeta',
  'aither.desktop.sidebarShowAllSessions',
  'aither.desktop.sidebarShowArchived',
  'aither.desktop.sidebarSortKey',
  // Status bar.
  'aither.desktop.statusbarHidden.v2',
  'aither.desktop.statusbarOrder.v1',
  'aither.desktop.statusbarVisible.v2',
  // Transcript and tools.
  'aither.desktop.hideThreadTimeline',
  'aither.desktop.reasoning.collapsedByDefault',
  'aither.desktop.toolView.hideCodeDiffs',
  'aither.desktop.toolView.technical',
  // Shell, panes and behaviour.
  'aither.desktop.alwaysExternalLinks.v1',
  'aither.desktop.capabilities.catalogCardView',
  'aither.desktop.composerPopout.enabled',
  'aither.desktop.composerPopout.gesturesEnabled',
  'aither.desktop.files.showIgnored',
  'aither.desktop.keybinds',
  'aither.desktop.layoutPresets.v2',
  'aither.desktop.panesFlipped',
  'aither.desktop.tabStripDefault',
  'aither.desktop.titlebarAppActions',
  // Guidance: what the user already skipped, saw or dismissed does not come
  // back in every new browser or origin (#145600).
  'aither-onboarding-skipped-v1',
  'aither.desktop.guidance.v1',
  'aither.desktop.tips.last.v1',
  'aither.desktop.tips.next.v1',
  'aither.desktop.tips.retired.v1',
  'aither.desktop.tips.rotation.v1',
  'aither.desktop.tips.shownAt.v1',
  'aither.desktop.tours.v1',
  // Sound and media.
  'aither.desktop.autoSpeakReplies',
  'aither.desktop.completionSoundVariantId',
  'aither.desktop.hapticsMuted',
  'aither.desktop.videoPlaybackSpeed',
  // Model picker.
  'aither.desktop.collapsed-providers',
  'aither.desktop.favorite-models',
  // visible-models is a diff against known-models: they only make sense together.
  'aither.desktop.known-models',
  'aither.desktop.model-presets',
  'aither.desktop.visible-models'
])

/** Families whose scope rides in the key suffix (gateway aliases/order/collapsed). */
const SHARED_PREFIXES: readonly string[] = ['aither.desktop.sidebar.gatewayGroups.v1.']

export function isSharedPreferenceKey(key: string): boolean {
  return SHARED_KEYS.has(key) || SHARED_PREFIXES.some(prefix => key.startsWith(prefix))
}
