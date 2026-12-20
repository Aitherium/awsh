// data-paths.mjs — the pure path-resolution core, shared by the desktop app
// (via data-paths.ts, a typed re-export) and the CI smoke driver (which runs
// under Node's type-stripping and therefore cannot import the app's
// extensionless TypeScript directly). No Electron imports here; only node:path.
//
// data-paths.ts re-exports these names and adds the TypeScript-facing
// `AitherHomeOptions` interface. Keep the two in lockstep: every behavior in
// this file is exercised by data-paths.test.ts through the re-export.

import path from 'node:path'

/** A AITHER_HOME rooted inside a `profiles/` directory names the profile's
 * parent (the home), not the profile directory itself. */
function normalizeAitherHomeRoot(aitherHome, pathModule) {
  if (!aitherHome) {
    return aitherHome
  }
  const resolved = pathModule.resolve(String(aitherHome))
  const parent = pathModule.dirname(resolved)
  if (pathModule.basename(parent).toLowerCase() === 'profiles') {
    return pathModule.dirname(parent)
  }
  return resolved
}

export function platformDefaultAitherHome(home, env = process.env, platform = process.platform) {
  const suffix = env.AITHER_DATA_DIR_SUFFIX || ''
  if (platform === 'win32') {
    const base = (env.LOCALAPPDATA || '').trim() || path.win32.join(home, 'AppData', 'Local')
    return path.win32.join(base, 'aither') + suffix
  }
  return path.posix.join(home, '.aither') + suffix
}

export function resolveDesktopUserData(defaultPath, env = process.env) {
  return env.AITHER_DESKTOP_USER_DATA_DIR
    ? path.resolve(env.AITHER_DESKTOP_USER_DATA_DIR)
    : defaultPath + (env.AITHER_DATA_DIR_SUFFIX || '')
}

export function resolveDesktopAitherHome({ home, env = process.env, platform = process.platform, directoryExists = () => false, readWindowsHome = () => null }) {
  const paths = platform === 'win32' ? path.win32 : path.posix
  const explicitHome = env.AITHER_HOME || env.HERMES_HOME
  if (explicitHome) {
    return normalizeAitherHomeRoot(explicitHome, paths)
  }
  // Fresh-install rehearsals must not touch the real Aither home.
  if (env.AITHER_DESKTOP_USER_DATA_DIR) {
    return paths.join(paths.resolve(env.AITHER_DESKTOP_USER_DATA_DIR), 'aither-home')
  }
  if (platform === 'win32' && env.AITHER_HOME === undefined && env.HERMES_HOME === undefined) {
    // Explorer can miss setx changes. An explicit empty value opts out of that fallback.
    const registryHome = readWindowsHome()
    if (registryHome) {
      return normalizeAitherHomeRoot(registryHome, paths)
    }
  }
  const defaultHome = platformDefaultAitherHome(home, env, platform)
  // Keep the legacy migration for ordinary installs, not isolated suffix runs.
  if (platform === 'win32' && !env.AITHER_DATA_DIR_SUFFIX) {
    const legacy = paths.join(home, '.aither')
    if (!directoryExists(defaultHome) && directoryExists(legacy)) {
      return legacy
    }
  }
  return defaultHome
}
