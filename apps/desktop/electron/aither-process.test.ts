import { describe, expect, it } from 'vitest'

import { commandLineIsAitherRuntime } from './aither-process'

// HX003: process identity comes from a whole argv TOKEN, never an argv substring.
describe('commandLineIsAitherRuntime (HX003 token matching)', () => {
  it('matches a real Aither gateway command line', () => {
    expect(commandLineIsAitherRuntime('aither\0gateway\0run')).toBe(true)
    expect(commandLineIsAitherRuntime('aither gateway run')).toBe(true)
    expect(commandLineIsAitherRuntime('aither --profile work gateway run')).toBe(true)
  })

  it('matches a Aither launched by an interpreter (basename of a path token)', () => {
    expect(commandLineIsAitherRuntime('/venv/bin/python\0/venv/bin/aither\0gateway\0run')).toBe(true)
    expect(commandLineIsAitherRuntime('C:\\Aither\\aither.exe gateway run')).toBe(true)
  })

  // The bug this replaces: a bare `.includes('aither')` matched any of these.
  it('does NOT match an unrelated process whose path merely contains "aither"', () => {
    expect(commandLineIsAitherRuntime('vim /home/user/aither-notes.txt')).toBe(false)
    expect(commandLineIsAitherRuntime('/opt/aitherbrew/bin/tool --run')).toBe(false)
    expect(commandLineIsAitherRuntime('node /srv/aither-dashboard/server.js')).toBe(false)
    expect(commandLineIsAitherRuntime('cat ~/.aither/config.yaml')).toBe(false)
  })

  // G2 (#150283): the real unmanaged-gateway launch is `python -m aither_cli.main … gateway
  // run`, which the executable-basename-only matcher REJECTED — so findRunningGatewayProfiles
  // missed a live gateway at first launch / profile repair. Mirror the canonical Python matcher
  // (gateway.status.looks_like_gateway_command_line): recognize the module entry point, by argv
  // TOKENS not a substring, carrying the gateway subcommand.
  it('matches a module-launched gateway (python -m aither_cli.main … gateway run)', () => {
    expect(commandLineIsAitherRuntime('python\0-m\0aither_cli.main\0-p\0x\0gateway\0run')).toBe(true)
    expect(commandLineIsAitherRuntime('python -m aither_cli.main -p x gateway run')).toBe(true)
    expect(commandLineIsAitherRuntime('/venv/bin/python /venv/lib/aither_cli/main.py gateway run')).toBe(true)
    expect(commandLineIsAitherRuntime('python -m aither_cli.main --profile work gateway run')).toBe(true)
  })

  it('does NOT match a module entry without the gateway subcommand, nor an unrelated aither-tool path', () => {
    // A aither_cli.main invocation that is not a gateway (e.g. `chat`) is not a running gateway.
    expect(commandLineIsAitherRuntime('python -m aither_cli.main chat')).toBe(false)
    // HX003: no substring; an unrelated tool whose path contains "aither" is never a runtime.
    expect(commandLineIsAitherRuntime('/opt/aither-tool/foo gateway run')).toBe(false)
    // `-p gateway` is a profile value, not a subcommand.
    expect(commandLineIsAitherRuntime('python -m aither_cli.main -p gateway chat')).toBe(false)
  })
})
