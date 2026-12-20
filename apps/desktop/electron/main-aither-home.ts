// The Aither home the desktop main process runs against, resolved once at boot.
// Resolving it here also registers it with the file-preview read guard, so the
// home's (and every profile's) credential stores are refused before any IPC
// read can be served.

import { resolveDesktopAitherHome } from './data-paths'
import { directoryExists } from './fs-probes'
import { setSensitiveAitherHome } from './hardening'
import { readWindowsUserEnvVar } from './windows-user-env'

export function resolveMainAitherHome(home: string): string {
  const aitherHome = resolveDesktopAitherHome({
    home,
    directoryExists,
    readWindowsHome: (): string | null =>
      readWindowsUserEnvVar('AITHER_HOME') || readWindowsUserEnvVar('HERMES_HOME')
  })

  setSensitiveAitherHome(aitherHome)

  return aitherHome
}
