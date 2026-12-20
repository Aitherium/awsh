import { spawn } from 'node:child_process'

export interface LaunchResult {
  code: null | number
  error?: string
}

export const resolveAitherBin = () => process.env.AITHER_BIN?.trim() || 'aither'

export const launchAitherCommand = (args: string[]): Promise<LaunchResult> =>
  new Promise(resolve => {
    const child = spawn(resolveAitherBin(), args, { stdio: 'inherit' })

    child.on('error', err => resolve({ code: null, error: err.message }))
    child.on('exit', code => resolve({ code }))
  })
